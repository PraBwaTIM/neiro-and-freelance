import json
from typing import Any
import httpx

from app.connectors.base import BaseConnector, ConfigField, ParsedItem


def _extract_path(obj: Any, path: str) -> Any:
    """Достаёт вложенное значение по пути вида 'data.items.0.title'."""
    if not path:
        return obj
    cur = obj
    for part in path.split("."):
        part = part.strip()
        if not part:
            continue
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
        if cur is None:
            return None
    return cur


class JsonApiConnector(BaseConnector):
    type_name = "json_api"
    display_name = "Универсальный JSON API"
    description = "Подключение любого REST / JSON API с настраиваемым маппингом полей."
    config_fields = [
        ConfigField(
            key="url",
            label="URL эндпоинта",
            placeholder="https://api.github.com/repos/fastapi/fastapi/releases",
            required=True,
        ),
        ConfigField(
            key="headers_json",
            label="HTTP-заголовки (JSON, опционально)",
            field_type="textarea",
            required=False,
            placeholder='{"Authorization": "Bearer ..."}',
        ),
        ConfigField(
            key="items_path",
            label="Путь к массиву записей",
            required=False,
            placeholder="Оставьте пустым, если корень — массив; иначе например data.items",
        ),
        ConfigField(key="id_field", label="Поле ID", required=False, default="id", placeholder="id"),
        ConfigField(key="title_field", label="Поле заголовка", required=False, default="title", placeholder="title или name"),
        ConfigField(key="text_field", label="Поле текста", required=False, default="body", placeholder="body или description"),
        ConfigField(key="url_field", label="Поле ссылки", required=False, default="html_url", placeholder="url или html_url"),
        ConfigField(key="author_field", label="Поле автора", required=False, default="", placeholder="user.login"),
        ConfigField(key="limit", label="Лимит записей", field_type="number", required=False, default=20),
    ]

    async def fetch(self, config: dict[str, Any], defaults: dict[str, Any]) -> list[ParsedItem]:
        url = str(config.get("url", "")).strip()
        if not url:
            raise ValueError("Не указан URL для JSON API")

        headers: dict[str, str] = {"User-Agent": "OmniParser/1.0"}
        raw_headers = str(config.get("headers_json") or "").strip()
        if raw_headers:
            parsed_headers = json.loads(raw_headers)
            if not isinstance(parsed_headers, dict):
                raise ValueError("headers_json должен быть JSON-объектом")
            headers.update({str(k): str(v) for k, v in parsed_headers.items()})

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            payload = resp.json()

        items_path = str(config.get("items_path") or "").strip()
        raw_items = _extract_path(payload, items_path)
        if not isinstance(raw_items, list):
            raise ValueError(
                f"По пути '{items_path or '(root)'}' ожидался JSON-массив, получено: {type(raw_items).__name__}"
            )

        limit = max(1, min(int(config.get("limit") or 20), 200))
        id_field = str(config.get("id_field") or "id").strip()
        title_field = str(config.get("title_field") or "title").strip()
        text_field = str(config.get("text_field") or "body").strip()
        url_field = str(config.get("url_field") or "html_url").strip()
        author_field = str(config.get("author_field") or "").strip()

        results: list[ParsedItem] = []
        for idx, entry in enumerate(raw_items[:limit]):
            if not isinstance(entry, dict):
                continue
            ext_val = _extract_path(entry, id_field)
            title_val = _extract_path(entry, title_field)
            text_val = _extract_path(entry, text_field)
            url_val = _extract_path(entry, url_field)
            author_val = _extract_path(entry, author_field) if author_field else ""

            ext_id = str(ext_val) if ext_val is not None else str(url_val or title_val or idx)
            results.append(
                ParsedItem(
                    external_id=f"json_{ext_id}"[:240],
                    title=str(title_val or "").strip()[:480],
                    text=str(text_val or "").strip()[:2000],
                    url=str(url_val or url).strip()[:980],
                    author=str(author_val or "").strip()[:240],
                )
            )
        return results
