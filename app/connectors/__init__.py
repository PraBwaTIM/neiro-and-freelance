from app.connectors.base import BaseConnector
from app.connectors.reddit import RedditConnector
from app.connectors.youtube import YouTubeConnector
from app.connectors.vk import VKConnector
from app.connectors.json_api import JsonApiConnector
from app.connectors.rss import RSSConnector

# Реестр всех доступных плагинов-источников.
# Чтобы добавить новый источник (Telegram, Avito, HH, Twitter и т.д.),
# просто добавьте его экземпляр в этот список.
_ALL_CONNECTORS: list[BaseConnector] = [
    RedditConnector(),
    YouTubeConnector(),
    VKConnector(),
    JsonApiConnector(),
    RSSConnector(),
]

CONNECTORS: dict[str, BaseConnector] = {c.type_name: c for c in _ALL_CONNECTORS}


def get_connector(type_name: str) -> BaseConnector:
    connector = CONNECTORS.get(type_name)
    if not connector:
        raise ValueError(f"Неизвестный тип источника: {type_name}")
    return connector


def list_connectors_meta() -> list[dict]:
    return [c.meta() for c in _ALL_CONNECTORS]
