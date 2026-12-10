from datetime import datetime
from typing import Any, Optional
from pydantic import BaseModel, Field


class SourceCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    connector_type: str = Field(..., min_length=1, max_length=50)
    config: dict[str, Any] = Field(default_factory=dict)
    interval_minutes: int = Field(default=10, ge=1, le=1440)
    is_active: bool = True


class SourceUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    config: Optional[dict[str, Any]] = None
    interval_minutes: Optional[int] = Field(None, ge=1, le=1440)
    is_active: Optional[bool] = None


class SourceOut(BaseModel):
    id: int
    name: str
    connector_type: str
    config: dict[str, Any]
    interval_minutes: int
    is_active: bool
    last_run_at: Optional[datetime] = None
    last_status: str
    last_error: Optional[str] = None
    items_count: int
    created_at: datetime

    model_config = {"from_attributes": True}


class DestinationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    dest_type: str = Field(default="telegram_dm")
    chat_id: str = Field(..., min_length=1, max_length=100)
    thread_id: Optional[int] = None
    bot_token: Optional[str] = None
    is_active: bool = True


class DestinationUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    dest_type: Optional[str] = None
    chat_id: Optional[str] = None
    thread_id: Optional[int] = None
    bot_token: Optional[str] = None
    is_active: Optional[bool] = None


class DestinationOut(BaseModel):
    id: int
    name: str
    dest_type: str
    chat_id: str
    thread_id: Optional[int] = None
    has_custom_token: bool = False
    is_active: bool
    created_at: datetime

    model_config = {"from_attributes": True}


class RouteCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    source_id: int
    destination_id: Optional[int] = None  # None = всем активным получателям
    keywords_include: list[str] = Field(default_factory=list)
    keywords_exclude: list[str] = Field(default_factory=list)
    is_active: bool = True


class RouteUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    destination_id: Optional[int] = None
    keywords_include: Optional[list[str]] = None
    keywords_exclude: Optional[list[str]] = None
    is_active: Optional[bool] = None


class RouteOut(BaseModel):
    id: int
    name: str
    source_id: int
    source_name: str = ""
    destination_id: Optional[int] = None
    destination_name: str = "Все активные получатели"
    keywords_include: list[str]
    keywords_exclude: list[str]
    is_active: bool
    created_at: datetime


class ParsedItemOut(BaseModel):
    id: int
    source_id: int
    source_name: str = ""
    external_id: str
    title: str
    text: str
    url: str
    author: str
    published_at: Optional[datetime] = None
    fetched_at: datetime
    images: list[str] = Field(default_factory=list)
    product_name: str = ""
    sizes: str = ""
    base_price: Optional[int] = None
    final_price: Optional[int] = None
    formatted_post: str = ""
    vk_post_url: str = ""


class VkPublishRequest(BaseModel):
    client_id: Optional[int] = None  # None = всем активным VK-клиентам
    message: Optional[str] = None
    images: Optional[list[str]] = None


class BulkSourcesCreate(BaseModel):
    urls_text: str = Field(..., min_length=1)
    interval_minutes: int = Field(default=10, ge=1, le=1440)


class VkClientCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    access_token: str = Field(..., min_length=10, max_length=2000)
    target_owner_id: str = ""
    price_source: str = "retail"
    markup_percent: float = Field(default=30.0, ge=0, le=10000)
    markup_fixed: int = Field(default=0, ge=0, le=1000000)
    round_step: int = Field(default=10, ge=1, le=1000)
    is_active: bool = True
    autopost_enabled: bool = True
    source_ids: list[int] = Field(default_factory=list)


class VkClientUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=200)
    access_token: Optional[str] = None
    target_owner_id: Optional[str] = None
    price_source: Optional[str] = None
    markup_percent: Optional[float] = Field(None, ge=0, le=10000)
    markup_fixed: Optional[int] = Field(None, ge=0, le=1000000)
    round_step: Optional[int] = Field(None, ge=1, le=1000)
    is_active: Optional[bool] = None
    autopost_enabled: Optional[bool] = None
    source_ids: Optional[list[int]] = None
    role: Optional[str] = None


class VkClientOut(BaseModel):
    id: int
    name: str
    token_masked: str
    target_owner_id: str
    price_source: str
    markup_percent: float
    markup_fixed: int
    round_step: int
    is_active: bool
    autopost_enabled: bool
    source_ids: list[int] = Field(default_factory=list)
    vk_user_id: str = ""
    role: str = "user"
    created_at: datetime


class VkPublishLogOut(BaseModel):
    id: int
    item_id: int
    item_title: str = ""
    client_id: Optional[int] = None
    client_name: str = ""
    post_url: str = ""
    status: str
    error: Optional[str] = None
    published_at: datetime


class DeliveryLogOut(BaseModel):
    id: int
    item_id: int
    item_title: str = ""
    route_id: Optional[int] = None
    destination_id: Optional[int] = None
    destination_name: str = ""
    status: str
    error: Optional[str] = None
    sent_at: datetime


class SettingsUpdate(BaseModel):
    telegram_bot_token: Optional[str] = None
    vk_default_token: Optional[str] = None
    telegram_polling_enabled: Optional[bool] = None
    tg_format: Optional[dict[str, Any]] = None
    vk_post_config: Optional[dict[str, Any]] = None
