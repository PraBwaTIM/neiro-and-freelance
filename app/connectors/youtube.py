import re
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Any
import httpx

from app.connectors.base import BaseConnector, ConfigField, ParsedItem

ATOM_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


class YouTubeConnector(BaseConnector):
    type_name = "youtube"
    display_name = "YouTube"
    description = "Отслеживание новых видео на YouTube-канале через официальный Atom-фид (без квот и API-ключа)."
    config_fields = [
        ConfigField(
            key="channel",
            label="Channel ID или @handle / URL",
            placeholder="UC_x5XG1OV2P6uZZ5FSM9Ttw или @GoogleDevelopers",
            required=True,
            help_text="Можно указать UC... ID канала, @handle или полную ссылку на канал",
        ),
        ConfigField(
            key="limit",
            label="Лимит видео за проход",
            field_type="number",
            required=False,
            default=15,
        ),
    ]

    async def _resolve_channel_id(self, client: httpx.AsyncClient, raw: str) -> str:
        raw = raw.strip()
        if raw.startswith("UC") and len(raw) >= 20 and "/" not in raw:
            return raw

        # Если передали URL вида youtube.com/channel/UC...
        m = re.search(r"/channel/(UC[a-zA-Z0-9_-]{18,})", raw)
        if m:
            return m.group(1)

        # Иначе пробуем открыть страницу канала (@handle или URL) и вытащить externalId / channelId
        url = raw if raw.startswith("http") else f"https://www.youtube.com/{raw.lstrip('/')}"
        resp = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        html = resp.text

        for pattern in (
            r'"externalId":"(UC[a-zA-Z0-9_-]{18,})"',
            r'"channelId":"(UC[a-zA-Z0-9_-]{18,})"',
            r'channel_id=(UC[a-zA-Z0-9_-]{18,})',
        ):
            match = re.search(pattern, html)
            if match:
                return match.group(1)

        raise ValueError(f"Не удалось определить Channel ID для '{raw}'. Укажите ID вида UC...")

    async def fetch(self, config: dict[str, Any], defaults: dict[str, Any]) -> list[ParsedItem]:
        channel_input = str(config.get("channel", "")).strip()
        if not channel_input:
            raise ValueError("Не указан YouTube-канал")

        limit = max(1, min(int(config.get("limit") or 15), 50))
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            channel_id = await self._resolve_channel_id(client, channel_input)
            feed_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
            resp = await client.get(feed_url, headers={"User-Agent": "OmniParser/1.0"})
            resp.raise_for_status()
            xml_text = resp.text

        root = ET.fromstring(xml_text)
        entries = root.findall("atom:entry", ATOM_NS)[:limit]
        items: list[ParsedItem] = []

        for entry in entries:
            video_id = entry.findtext("yt:videoId", default="", namespaces=ATOM_NS).strip()
            if not video_id:
                continue
            title = entry.findtext("atom:title", default="", namespaces=ATOM_NS).strip()
            author = entry.findtext("atom:author/atom:name", default="", namespaces=ATOM_NS).strip()
            published_raw = entry.findtext("atom:published", default="", namespaces=ATOM_NS).strip()
            description = entry.findtext(
                "media:group/media:description", default="", namespaces=ATOM_NS
            ).strip()

            published_at = None
            if published_raw:
                try:
                    published_at = datetime.fromisoformat(published_raw.replace("Z", "+00:00"))
                except ValueError:
                    published_at = None

            items.append(
                ParsedItem(
                    external_id=f"yt_{video_id}",
                    title=title,
                    text=description[:2000],
                    url=f"https://www.youtube.com/watch?v={video_id}",
                    author=author,
                    published_at=published_at,
                )
            )
        return items
