from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    Index,
)
from sqlalchemy.orm import relationship

from app.database import Base


def utcnow():
    return datetime.now(timezone.utc)


class User(Base):
    """Пользователь / аккаунт (задел под коммерциализацию и тарифы SaaS)."""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(100), unique=True, nullable=False, index=True)
    email = Column(String(255), nullable=True)
    plan = Column(String(32), default="free", nullable=False)  # free | pro | enterprise
    max_sources = Column(Integer, default=5, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    sources = relationship("Source", back_populates="owner", cascade="all, delete-orphan")
    destinations = relationship("Destination", back_populates="owner", cascade="all, delete-orphan")
    routes = relationship("Route", back_populates="owner", cascade="all, delete-orphan")


class AppSetting(Base):
    """Настройки приложения, редактируемые прямо из веб-панели."""
    __tablename__ = "app_settings"

    key = Column(String(100), primary_key=True)
    value = Column(Text, default="", nullable=False)
    updated_at = Column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class Source(Base):
    """Подключённый источник данных (Reddit, YouTube, VK, JSON API, RSS и т.д.)."""
    __tablename__ = "sources"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, default=1)
    name = Column(String(200), nullable=False)
    connector_type = Column(String(50), nullable=False, index=True)
    config = Column(JSON, default=dict, nullable=False)
    interval_minutes = Column(Integer, default=10, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)

    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_status = Column(String(32), default="idle", nullable=False)  # idle | ok | error
    last_error = Column(Text, nullable=True)
    items_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    owner = relationship("User", back_populates="sources")
    routes = relationship("Route", back_populates="source", cascade="all, delete-orphan")
    items = relationship("ParsedItemRecord", back_populates="source", cascade="all, delete-orphan")


class Destination(Base):
    """Получатель уведомлений: ЛС в Telegram, групповой чат или канал."""
    __tablename__ = "destinations"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, default=1)
    name = Column(String(200), nullable=False)
    dest_type = Column(String(32), default="telegram_dm", nullable=False)  # telegram_dm | telegram_chat | telegram_channel
    chat_id = Column(String(100), nullable=False, index=True)
    thread_id = Column(Integer, nullable=True)  # message_thread_id для веток супергрупп
    bot_token = Column(String(255), nullable=True)  # опционально: свой токен бота
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    owner = relationship("User", back_populates="destinations")
    routes = relationship("Route", back_populates="destination", cascade="all, delete-orphan")


class Route(Base):
    """Правило маршрутизации и фильтрации: Источник -> Получатель (или ВСЕМ активным получателям)."""
    __tablename__ = "routes"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, default=1)
    name = Column(String(200), nullable=False)
    source_id = Column(Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False)
    # Если destination_id is None -> отправка ВСЕМ активным получателям (рассылка)
    destination_id = Column(Integer, ForeignKey("destinations.id", ondelete="CASCADE"), nullable=True)

    keywords_include = Column(JSON, default=list, nullable=False)  # список слов (хотя бы одно)
    keywords_exclude = Column(JSON, default=list, nullable=False)  # стоп-слова (ни одного)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)

    owner = relationship("User", back_populates="routes")
    source = relationship("Source", back_populates="routes")
    destination = relationship("Destination", back_populates="routes")


class ParsedItemRecord(Base):
    """История собранных записей + таблица дедупликации."""
    __tablename__ = "parsed_items"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id", name="uq_source_external_id"),
        Index("ix_source_content_hash", "source_id", "content_hash"),
    )

    id = Column(Integer, primary_key=True, index=True)
    source_id = Column(Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False)
    external_id = Column(String(255), nullable=False)
    content_hash = Column(String(64), nullable=False)

    title = Column(String(500), default="", nullable=False)
    text = Column(Text, default="", nullable=False)
    url = Column(String(1000), default="", nullable=False)
    author = Column(String(255), default="", nullable=False)
    published_at = Column(DateTime(timezone=True), nullable=True)
    fetched_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    images_json = Column(JSON, default=list, nullable=False)
    product_name = Column(String(255), default="", nullable=False)
    sizes = Column(String(255), default="", nullable=False)
    base_price = Column(Integer, nullable=True)
    vk_post_url = Column(String(500), default="", nullable=False)

    source = relationship("Source", back_populates="items")
    deliveries = relationship("DeliveryLog", back_populates="item", cascade="all, delete-orphan")


class DeliveryLog(Base):
    """Журнал отправок в Telegram."""
    __tablename__ = "delivery_logs"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, ForeignKey("parsed_items.id", ondelete="CASCADE"), nullable=False)
    route_id = Column(Integer, ForeignKey("routes.id", ondelete="SET NULL"), nullable=True)
    destination_id = Column(Integer, ForeignKey("destinations.id", ondelete="SET NULL"), nullable=True)
    status = Column(String(32), nullable=False)  # sent | failed
    error = Column(Text, nullable=True)
    sent_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    item = relationship("ParsedItemRecord", back_populates="deliveries")


class VkClient(Base):
    """Клиент ВКонтакте, на страницу которого публикуются посты с картинками и наценкой."""
    __tablename__ = "vk_clients"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, default=1)
    name = Column(String(200), nullable=False)
    access_token = Column(String(500), nullable=False)
    target_owner_id = Column(String(64), default="", nullable=False)  # пусто = личная стена владельца токена
    price_source = Column(String(32), default="retail", nullable=False)  # retail | wholesale
    markup_percent = Column(Float, default=30.0, nullable=False)
    markup_fixed = Column(Integer, default=0, nullable=False)
    round_step = Column(Integer, default=10, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    autopost_enabled = Column(Boolean, default=True, nullable=False)
    source_ids = Column(JSON, default=list, nullable=False)  # [] = все источники
    vk_user_id = Column(String(64), default="", nullable=False)
    role = Column(String(32), default="user", nullable=False)  # admin | user
    created_at = Column(DateTime(timezone=True), default=utcnow, nullable=False)


class VkPublishLog(Base):
    """Журнал публикаций товаров на страницы клиентов ВКонтакте."""
    __tablename__ = "vk_publish_logs"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, ForeignKey("parsed_items.id", ondelete="CASCADE"), nullable=False)
    client_id = Column(Integer, ForeignKey("vk_clients.id", ondelete="SET NULL"), nullable=True)
    client_name = Column(String(200), default="", nullable=False)
    post_url = Column(String(500), default="", nullable=False)
    status = Column(String(32), nullable=False)  # posted | failed
    error = Column(Text, nullable=True)
    published_at = Column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)

    item = relationship("ParsedItemRecord")
