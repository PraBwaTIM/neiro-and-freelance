import asyncio
import html
import logging
from typing import Optional
import httpx

from app.connectors.base import ParsedItem
from app.database import SessionLocal
from app import models

logger = logging.getLogger("omniparser.telegram")


def format_item_html(
    source_name: str,
    item: ParsedItem | models.ParsedItemRecord,
    fmt: Optional[dict] = None,
) -> str:
    opts = {
        "show_source": True,
        "show_title": True,
        "show_text": True,
        "show_author": False,
        "show_url": True,
        "show_date": False,
        "dedup_title": True,
        "max_text_len": 400,
    }
    if fmt:
        opts.update(fmt)

    raw_title = (item.title or "Без заголовка").strip()
    title = html.escape(raw_title)
    source = html.escape(source_name.strip())
    author = html.escape((item.author or "").strip())
    url = (item.url or "").strip()

    raw_text = (item.text or "").strip()
    if opts.get("dedup_title") and raw_title and raw_text.startswith(raw_title):
        raw_text = raw_text[len(raw_title):].lstrip(" \n\r:-—")

    max_len = max(50, int(opts.get("max_text_len") or 400))
    if len(raw_text) > max_len:
        raw_text = raw_text[:max_len].rstrip() + "…"
    body = html.escape(raw_text)

    lines: list[str] = []
    if opts.get("show_source"):
        lines.append(f"<b>[{source}]</b>")

    if opts.get("show_title"):
        if url and opts.get("show_url"):
            lines.append(f'<a href="{html.escape(url, quote=True)}"><b>{title}</b></a>')
        else:
            lines.append(f"<b>{title}</b>")

    if opts.get("show_author") and author:
        lines.append(f"<i>Автор: {author}</i>")

    if opts.get("show_date") and getattr(item, "published_at", None):
        dt_str = item.published_at.strftime("%d.%m.%Y %H:%M")
        lines.append(f"<i>Дата: {dt_str}</i>")

    if opts.get("show_text") and body:
        if lines:
            lines.append("")
        lines.append(body)

    if opts.get("show_url") and url:
        lines.append("")
        lines.append(f"🔗 {html.escape(url)}")

    return "\n".join(lines) or title


async def send_telegram_message(
    bot_token: str,
    chat_id: str,
    html_text: str,
    thread_id: Optional[int] = None,
) -> dict:
    if not bot_token:
        raise ValueError("Не задан Telegram Bot Token (укажите в Настройках или у получателя)")
    if not chat_id:
        raise ValueError("Не указан chat_id получателя")

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload: dict = {
        "chat_id": chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    if thread_id is not None:
        payload["message_thread_id"] = thread_id

    async with httpx.AsyncClient(timeout=20.0) as client:
        for attempt in range(2):
            resp = await client.post(url, json=payload)
            data = resp.json()
            if resp.status_code == 429 and attempt == 0:
                retry_after = int(data.get("parameters", {}).get("retry_after", 2))
                await asyncio.sleep(min(retry_after, 10))
                continue
            if not resp.is_success or not data.get("ok"):
                desc = data.get("description") or resp.text
                raise RuntimeError(f"Telegram API error: {desc}")
            return data
    raise RuntimeError("Не удалось отправить сообщение в Telegram")


class TelegramSubscriberPoller:
    """Фоновый поллинг /start: любой пользователь, написавший боту /start в ЛС
    (или добавивший бота в чат и написавший /start), автоматически добавляется
    в таблицу Получателей (destinations)."""

    def __init__(self, get_token_fn, is_enabled_fn):
        self._get_token = get_token_fn
        self._is_enabled = is_enabled_fn
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._offset: int = 0

    def start(self):
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self):
        logger.info("Telegram subscriber poller started")
        async with httpx.AsyncClient(timeout=35.0) as client:
            while not self._stop_event.is_set():
                try:
                    if not self._is_enabled():
                        await asyncio.sleep(5)
                        continue
                    token = self._get_token()
                    if not token:
                        await asyncio.sleep(5)
                        continue

                    url = f"https://api.telegram.org/bot{token}/getUpdates"
                    params = {"timeout": 20, "offset": self._offset}
                    resp = await client.get(url, params=params)
                    if not resp.is_success:
                        await asyncio.sleep(5)
                        continue

                    data = resp.json()
                    if not data.get("ok"):
                        await asyncio.sleep(5)
                        continue

                    for update in data.get("result", []):
                        self._offset = max(self._offset, int(update["update_id"]) + 1)
                        await self._handle_update(token, update)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.warning("Telegram polling error: %s", exc)
                    await asyncio.sleep(5)

    async def _handle_update(self, token: str, update: dict):
        msg = update.get("message") or update.get("channel_post")
        if not msg:
            return
        text = str(msg.get("text") or "").strip()
        if not text.startswith("/start"):
            return

        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "")
        if not chat_id:
            return

        chat_type = chat.get("type", "private")
        if chat_type == "private":
            dest_type = "telegram_dm"
            name = (
                " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
                or chat.get("username")
                or f"User {chat_id}"
            )
            if chat.get("username"):
                name = f"{name} (@{chat['username']})"
        elif chat_type == "channel":
            dest_type = "telegram_channel"
            name = chat.get("title") or f"Channel {chat_id}"
        else:
            dest_type = "telegram_chat"
            name = chat.get("title") or f"Chat {chat_id}"

        db = SessionLocal()
        try:
            existing = (
                db.query(models.Destination)
                .filter(models.Destination.chat_id == chat_id)
                .first()
            )
            if not existing:
                db.add(
                    models.Destination(
                        owner_id=1,
                        name=name[:190],
                        dest_type=dest_type,
                        chat_id=chat_id,
                        is_active=True,
                    )
                )
                db.commit()
                reply = (
                    "✅ Вы успешно подписаны на рассылку OmniParser!\n"
                    f"Ваш <code>chat_id</code>: <code>{chat_id}</code>"
                )
            else:
                existing.is_active = True
                db.commit()
                reply = (
                    "✅ Подписка уже активна!\n"
                    f"Ваш <code>chat_id</code>: <code>{chat_id}</code>"
                )
        finally:
            db.close()

        try:
            await send_telegram_message(token, chat_id, reply)
        except Exception as exc:
            logger.warning("Failed to reply to /start: %s", exc)
