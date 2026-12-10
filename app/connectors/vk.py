from datetime import datetime, timezone
from typing import Any
import httpx

from app.connectors.base import BaseConnector, ConfigField, ParsedItem


class VKConnector(BaseConnector):
    type_name = "vk"
    display_name = "ВКонтакте (VK)"
    description = "Парсинг новых записей со стены групп, пабликов и профилей через VK API (wall.get)."
    config_fields = [
        ConfigField(
            key="domain_or_id",
            label="Короткое имя (domain) или owner_id",
            placeholder="habr или -20629724",
            required=True,
            help_text="Короткий адрес паблика (например, habr) или числовой ID (с минусом для групп)",
        ),
        ConfigField(
            key="access_token",
            label="VK Access Token (сервисный или пользовательский)",
            field_type="password",
            required=False,
            placeholder="Оставьте пустым, чтобы взять из общих настроек",
        ),
        ConfigField(
            key="count",
            label="Лимит постов за проход",
            field_type="number",
            required=False,
            default=15,
        ),
    ]

    async def fetch(self, config: dict[str, Any], defaults: dict[str, Any]) -> list[ParsedItem]:
        target = str(config.get("domain_or_id", "")).strip()
        if not target:
            raise ValueError("Не указан domain или owner_id для VK")

        token = str(config.get("access_token") or defaults.get("vk_default_token") or "").strip()
        if not token:
            raise ValueError("Не задан VK Access Token (укажите в источнике или в Настройках)")

        count = max(1, min(int(config.get("count") or 15), 100))
        params: dict[str, Any] = {
            "access_token": token,
            "v": "5.199",
            "count": count,
        }
        # Если число (включая отрицательное) — owner_id, иначе domain
        if target.lstrip("-").isdigit():
            params["owner_id"] = int(target)
        else:
            cleaned = target
            for prefix in ("https://", "http://", "vk.com/", "vk.ru/"):
                cleaned = cleaned.replace(prefix, "")
            params["domain"] = cleaned.split("?")[0].strip("/")

        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get("https://api.vk.com/method/wall.get", params=params)
            resp.raise_for_status()
            data = resp.json()

        if "error" in data:
            err_msg = data["error"].get("error_msg", "Unknown VK API error")
            raise RuntimeError(f"VK API error: {err_msg}")

        posts = data.get("response", {}).get("items", [])
        items: list[ParsedItem] = []
        for post in posts:
            owner_id = post.get("owner_id")
            post_id = post.get("id")
            if owner_id is None or post_id is None:
                continue

            # Если репост без своего текста/вложений — берём из оригинала
            src_post = post
            if not post.get("text") and not post.get("attachments") and post.get("copy_history"):
                src_post = post["copy_history"][0]

            text = str(src_post.get("text") or post.get("text") or "").strip()
            first_line = text.splitlines()[0][:120] if text else f"Запись #{post_id}"
            ts = post.get("date")
            published_at = datetime.fromtimestamp(float(ts), tz=timezone.utc) if ts else None

            images: list[str] = []
            for att in src_post.get("attachments", []) or []:
                if att.get("type") == "photo":
                    sizes = att.get("photo", {}).get("sizes", [])
                    if sizes:
                        best = max(sizes, key=lambda s: int(s.get("width", 0)) * int(s.get("height", 0)))
                        if best.get("url"):
                            images.append(best["url"])

            items.append(
                ParsedItem(
                    external_id=f"vk_{owner_id}_{post_id}",
                    title=first_line,
                    text=text[:2000],
                    url=f"https://vk.com/wall{owner_id}_{post_id}",
                    author=target,
                    published_at=published_at,
                    images=images[:10],
                )
            )
        return items
