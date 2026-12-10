import json
from app.config import settings
from app.database import SessionLocal
from app import models

DEFAULT_TG_FORMAT = {
    "show_source": True,
    "show_title": True,
    "show_text": True,
    "show_author": False,
    "show_url": True,
    "show_date": False,
    "dedup_title": True,
    "max_text_len": 400,
}


def get_runtime_setting(key: str, fallback: str = "") -> str:
    db = SessionLocal()
    try:
        row = db.query(models.AppSetting).filter(models.AppSetting.key == key).first()
        if row and row.value:
            return row.value
        return fallback
    finally:
        db.close()


def set_runtime_setting(key: str, value: str) -> None:
    db = SessionLocal()
    try:
        row = db.query(models.AppSetting).filter(models.AppSetting.key == key).first()
        if row:
            row.value = value
        else:
            db.add(models.AppSetting(key=key, value=value))
        db.commit()
    finally:
        db.close()


def get_telegram_bot_token() -> str:
    return get_runtime_setting("telegram_bot_token", settings.telegram_bot_token)


def get_vk_default_token() -> str:
    return get_runtime_setting("vk_default_token", settings.vk_default_token)


def is_telegram_polling_enabled() -> bool:
    raw = get_runtime_setting(
        "telegram_polling_enabled",
        "true" if settings.telegram_polling_enabled else "false",
    )
    return raw.lower() in {"1", "true", "yes", "on"}


def get_tg_format_options() -> dict:
    raw = get_runtime_setting("tg_format_options", "")
    opts = dict(DEFAULT_TG_FORMAT)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                opts.update(parsed)
        except Exception:
            pass
    return opts


def set_tg_format_options(data: dict) -> dict:
    merged = get_tg_format_options()
    merged.update(data)
    set_runtime_setting("tg_format_options", json.dumps(merged, ensure_ascii=False))
    return merged


DEFAULT_VK_POST_CONFIG = {
    "vk_publish_token": "",
    "vk_target_owner_id": "",
    "vk_autopost_enabled": False,
    "vk_oauth_client_id": "6287487",
    "vk_id_app_id": "",
    "vk_id_redirect_uri": "http://127.0.0.1:8000/auth/vk/callback",
    "vk_id_scope": "vkid.personal_info",
    "superadmin_vk_ids": "456928691",
    "markup_percent": 30.0,
    "markup_fixed": 0,
    "round_step": 10,
    "price_source": "retail",  # retail | wholesale
}


def get_vk_post_config() -> dict:
    raw = get_runtime_setting("vk_post_config", "")
    opts = dict(DEFAULT_VK_POST_CONFIG)
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                opts.update(parsed)
        except Exception:
            pass
    return opts


def set_vk_post_config(data: dict) -> dict:
    merged = get_vk_post_config()
    for k, v in data.items():
        if k == "vk_publish_token" and not str(v or "").strip():
            # Не затираем токен пустой строкой при обычном сохранении формы
            continue
        merged[k] = v
    set_runtime_setting("vk_post_config", json.dumps(merged, ensure_ascii=False))
    return merged
