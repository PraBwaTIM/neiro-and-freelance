from datetime import datetime, timezone
from typing import Any
import httpx

from app.connectors.base import BaseConnector, ConfigField, ParsedItem


class RedditConnector(BaseConnector):
    type_name = "reddit"
    display_name = "Reddit"
    description = "Мониторинг постов из любого сабреддита через публичный JSON API (без API-ключа)."
    config_fields = [
        ConfigField(
            key="subreddit",
            label="Сабреддит",
            placeholder="python (без r/)",
            required=True,
            help_text="Название сабреддита, например: python, freelance, forhire",
        ),
        ConfigField(
            key="sort",
            label="Сортировка",
            field_type="select",
            required=False,
            default="new",
            options=["new", "hot", "top", "rising"],
        ),
        ConfigField(
            key="limit",
            label="Лимит постов за проход",
            field_type="number",
            required=False,
            default=15,
        ),
    ]

    async def fetch(self, config: dict[str, Any], defaults: dict[str, Any]) -> list[ParsedItem]:
        subreddit = str(config.get("subreddit", "")).strip().lstrip("r/").strip("/")
        if not subreddit:
            raise ValueError("Не указан subreddit")

        sort = str(config.get("sort") or "new").strip().lower()
        if sort not in {"new", "hot", "top", "rising"}:
            sort = "new"

        limit = max(1, min(int(config.get("limit") or 15), 100))
        url = f"https://www.reddit.com/r/{subreddit}/{sort}.json?limit={limit}"

        headers = {
            "User-Agent": "OmniParser/1.0 (Personal & Commercial Aggregator; +https://localhost)"
        }
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
            resp.raise_for_status()
            payload = resp.json()

        children = payload.get("data", {}).get("children", [])
        items: list[ParsedItem] = []
        for child in children:
            post = child.get("data", {})
            post_id = str(post.get("id") or "")
            if not post_id:
                continue
            created_utc = post.get("created_utc")
            published_at = (
                datetime.fromtimestamp(float(created_utc), tz=timezone.utc)
                if created_utc
                else None
            )
            permalink = post.get("permalink", "")
            post_url = f"https://www.reddit.com{permalink}" if permalink else str(post.get("url") or "")
            selftext = str(post.get("selftext") or "").strip()
            items.append(
                ParsedItem(
                    external_id=f"reddit_{post_id}",
                    title=str(post.get("title") or "").strip(),
                    text=selftext[:2000],
                    url=post_url,
                    author=f"u/{post.get('author', 'unknown')}",
                    published_at=published_at,
                )
            )
        return items
