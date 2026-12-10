import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any
import httpx

from app.connectors.base import BaseConnector, ConfigField, ParsedItem

HTML_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str) -> str:
    return HTML_TAG_RE.sub("", text or "").strip()


class RSSConnector(BaseConnector):
    type_name = "rss"
    display_name = "RSS / Atom лента"
    description = "Сбор новостей, блогов и любых сайтов с RSS 2.0 или Atom фидом."
    config_fields = [
        ConfigField(
            key="feed_url",
            label="URL RSS/Atom ленты",
            placeholder="https://habr.com/ru/rss/articles/",
            required=True,
        ),
        ConfigField(
            key="limit",
            label="Лимит записей за проход",
            field_type="number",
            required=False,
            default=20,
        ),
    ]

    async def fetch(self, config: dict[str, Any], defaults: dict[str, Any]) -> list[ParsedItem]:
        feed_url = str(config.get("feed_url", "")).strip()
        if not feed_url:
            raise ValueError("Не указан feed_url")

        limit = max(1, min(int(config.get("limit") or 20), 100))
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            resp = await client.get(feed_url, headers={"User-Agent": "OmniParser/1.0"})
            resp.raise_for_status()
            xml_text = resp.text

        root = ET.fromstring(xml_text)
        items: list[ParsedItem] = []

        # RSS 2.0 (<rss><channel><item>)
        rss_items = root.findall(".//item")
        if rss_items:
            for elem in rss_items[:limit]:
                guid = (elem.findtext("guid") or elem.findtext("link") or "").strip()
                title = (elem.findtext("title") or "").strip()
                link = (elem.findtext("link") or "").strip()
                desc = _strip_html(elem.findtext("description") or "")
                author = (elem.findtext("author") or "").strip()
                pub_raw = (elem.findtext("pubDate") or "").strip()
                published_at = None
                if pub_raw:
                    try:
                        published_at = parsedate_to_datetime(pub_raw)
                    except Exception:
                        published_at = None
                if not guid and not title:
                    continue
                items.append(
                    ParsedItem(
                        external_id=f"rss_{guid or title}"[:240],
                        title=title[:480],
                        text=desc[:2000],
                        url=link[:980],
                        author=author[:240],
                        published_at=published_at,
                    )
                )
            return items

        # Atom (<feed><entry>)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        atom_entries = root.findall("atom:entry", ns) or root.findall("entry")
        for entry in atom_entries[:limit]:
            entry_id = (
                entry.findtext("atom:id", default="", namespaces=ns)
                or entry.findtext("id")
                or ""
            ).strip()
            title = (
                entry.findtext("atom:title", default="", namespaces=ns)
                or entry.findtext("title")
                or ""
            ).strip()
            summary = _strip_html(
                entry.findtext("atom:summary", default="", namespaces=ns)
                or entry.findtext("atom:content", default="", namespaces=ns)
                or entry.findtext("summary")
                or ""
            )
            link_el = entry.find("atom:link", ns) or entry.find("link")
            link = (link_el.attrib.get("href", "") if link_el is not None else "").strip()
            if not entry_id and not title:
                continue
            items.append(
                ParsedItem(
                    external_id=f"atom_{entry_id or link or title}"[:240],
                    title=title[:480],
                    text=summary[:2000],
                    url=link[:980],
                )
            )
        return items
