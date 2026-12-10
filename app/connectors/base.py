from abc import ABC, abstractmethod
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Any, Optional


@dataclass
class ParsedItem:
    external_id: str
    title: str = ""
    text: str = ""
    url: str = ""
    author: str = ""
    published_at: Optional[datetime] = None
    images: list[str] = field(default_factory=list)


@dataclass
class ConfigField:
    key: str
    label: str
    field_type: str = "text"  # text | password | number | select | textarea
    required: bool = True
    placeholder: str = ""
    default: Any = ""
    options: list[str] = field(default_factory=list)
    help_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BaseConnector(ABC):
    """Базовый класс плагина-источника. Чтобы добавить новый источник,
    достаточно унаследоваться от BaseConnector и зарегистрировать его в CONNECTORS."""

    type_name: str = ""
    display_name: str = ""
    description: str = ""
    config_fields: list[ConfigField] = []

    @abstractmethod
    async def fetch(self, config: dict[str, Any], defaults: dict[str, Any]) -> list[ParsedItem]:
        """Получает свежие записи из источника."""
        raise NotImplementedError

    def meta(self) -> dict[str, Any]:
        return {
            "type_name": self.type_name,
            "display_name": self.display_name,
            "description": self.description,
            "config_fields": [f.to_dict() for f in self.config_fields],
        }
