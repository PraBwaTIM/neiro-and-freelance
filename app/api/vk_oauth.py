import base64
import hashlib
import hmac
import logging
import re
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Cookie, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import models
from app.core.settings_store import (
    get_runtime_setting,
    get_vk_post_config,
    set_runtime_setting,
)
from app.database import get_db

logger = logging.getLogger("omniparser.vk_oauth")

auth_router = APIRouter()

# Временное хранилище PKCE-сессий (state -> {verifier, created_at})
_PKCE_STORE: dict[str, dict] = {}
_CACHED_COOKIE_SECRET: str | None = None


def _get_cookie_secret() -> str:
    global _CACHED_COOKIE_SECRET
    if _CACHED_COOKIE_SECRET:
        return _CACHED_COOKIE_SECRET
    secret = get_runtime_setting("cookie_secret", "")
    if not secret:
        secret = secrets.token_hex(32)
        set_runtime_setting("cookie_secret", secret)
    _CACHED_COOKIE_SECRET = secret
    return secret


def _sign_client_id(cid: int) -> str:
    secret = _get_cookie_secret()
    sig = hmac.new(secret.encode(), str(cid).encode(), hashlib.sha256).hexdigest()[:24]
    return f"{cid}.{sig}"


def _verify_client_cookie(raw: str | None) -> int | None:
    if not raw or "." not in raw:
        return None
    cid_str, _sig = raw.split(".", 1)
    if not cid_str.isdigit():
        return None
    expected = _sign_client_id(int(cid_str))
    if hmac.compare_digest(raw, expected):
        return int(cid_str)
    return None


def _is_superadmin_vk_id(vk_uid: str | None) -> bool:
    uid = str(vk_uid or "").strip()
    if not uid:
        return False
    cfg = get_vk_post_config()
    raw_ids = str(cfg.get("superadmin_vk_ids") or "456928691")
    allowed = {x.strip() for x in re.split(r"[,;\s]+", raw_ids) if x.strip()}
    return uid in allowed


def _is_local_direct_request(request: Request) -> bool:
    """Локальный прямой доступ с самого ПК (127.0.0.1 / localhost) БЕЗ внешнего прокси/ngrok."""
    if request.headers.get("x-forwarded-for") or request.headers.get("x-forwarded-host"):
        return False
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if host not in {"127.0.0.1", "localhost", "testserver"}:
        return False
    client_host = request.client.host if request.client else ""
    return client_host in {"127.0.0.1", "::1", "testclient", ""}


def get_auth_context(
    request: Request,
    omni_vk_client: str | None = Cookie(default=None),
    db: Session = Depends(get_db),
) -> dict:
    """Возвращает контекст текущего пользователя и его роль (admin / user / guest)."""
    cid = _verify_client_cookie(omni_vk_client)
    if cid:
        cl = db.query(models.VkClient).filter(models.VkClient.id == cid).first()
        if cl and cl.is_active:
            is_admin = (cl.role == "admin") or _is_superadmin_vk_id(cl.vk_user_id)
            return {
                "authenticated": True,
                "is_admin": is_admin,
                "role": "admin" if is_admin else "user",
                "client": cl,
                "local_admin": False,
            }
        # Если аккаунт заблокирован (is_active == False) — не пускаем
        return {
            "authenticated": False,
            "is_admin": False,
            "role": "guest",
            "client": None,
            "local_admin": False,
            "blocked": bool(cl and not cl.is_active),
        }

    # Без cookie: прямой доступ с самого ПК (127.0.0.1) даёт доступ владельцу,
    # а через ngrok / домен требует вход через VK ID
    if _is_local_direct_request(request):
        return {
            "authenticated": True,
            "is_admin": True,
            "role": "admin",
            "client": None,
            "local_admin": True,
        }

    return {
        "authenticated": False,
        "is_admin": False,
        "role": "guest",
        "client": None,
        "local_admin": False,
    }


def require_authenticated(ctx: dict = Depends(get_auth_context)) -> dict:
    if not ctx["authenticated"]:
        raise HTTPException(status_code=401, detail="Требуется вход через ВКонтакте")
    return ctx


def require_admin(ctx: dict = Depends(get_auth_context)) -> dict:
    if not ctx["authenticated"]:
        raise HTTPException(status_code=401, detail="Требуется вход через ВКонтакте")
    if not ctx["is_admin"]:
        raise HTTPException(status_code=403, detail="Доступ запрещён: требуются права супер-админа")
    return ctx


def _cleanup_pkce():
    now = time.time()
    expired = [k for k, v in _PKCE_STORE.items() if now - v["created_at"] > 600]
    for k in expired:
        _PKCE_STORE.pop(k, None)


@auth_router.get("/auth/vk/login")
def vk_id_login():
    """Автоматический редирект на официальную авторизацию VK ID (PKCE)."""
    cfg = get_vk_post_config()
    app_id = str(cfg.get("vk_id_app_id") or "").strip()
    if not app_id:
        return RedirectResponse(
            url="/connect?error=" + urlencode({"msg": "Администратор ещё не указал VK ID App ID в Настройках"})[4:]
        )

    redirect_uri = str(cfg.get("vk_id_redirect_uri") or "http://127.0.0.1:8000/auth/vk/callback").strip()
    scope = str(cfg.get("vk_id_scope") or "vkid.personal_info").strip()

    _cleanup_pkce()
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()

    _PKCE_STORE[state] = {
        "verifier": verifier,
        "redirect_uri": redirect_uri,
        "app_id": app_id,
        "created_at": time.time(),
    }

    params = {
        "response_type": "code",
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "scope": scope,
    }
    return RedirectResponse(url=f"https://id.vk.com/authorize?{urlencode(params)}")


@auth_router.get("/auth/vk/callback")
async def vk_id_callback(
    request: Request,
    code: str = "",
    state: str = "",
    device_id: str = "",
    error: str = "",
    error_description: str = "",
    db: Session = Depends(get_db),
):
    """Принимает код от VK ID, меняет на токен, регистрирует клиента и кидает на сайт (/)."""
    if error:
        msg = error_description or error
        return RedirectResponse(url="/connect?" + urlencode({"error": msg}))

    pkce = _PKCE_STORE.pop(state, None)
    if not pkce or not code:
        return RedirectResponse(url="/connect?" + urlencode({"error": "Сессия авторизации истекла, попробуйте снова"}))

    app_id = pkce["app_id"]
    redirect_uri = pkce["redirect_uri"]
    verifier = pkce["verifier"]

    async with httpx.AsyncClient(timeout=20.0) as client:
        token_resp = await client.post(
            "https://id.vk.com/oauth2/auth",
            data={
                "grant_type": "authorization_code",
                "code_verifier": verifier,
                "redirect_uri": redirect_uri,
                "code": code,
                "client_id": app_id,
                "device_id": device_id,
                "state": state,
            },
        )
        token_data = token_resp.json()
        if not token_resp.is_success or "access_token" not in token_data:
            err_msg = token_data.get("error_description") or token_data.get("error") or "Не удалось получить токен VK ID"
            logger.warning("VK ID token exchange failed: %s", token_data)
            return RedirectResponse(url="/connect?" + urlencode({"error": err_msg}))

        access_token = token_data["access_token"]
        vk_uid = str(token_data.get("user_id") or "")

        full_name = f"VK {vk_uid}" if vk_uid else "VK Клиент"
        try:
            ui_resp = await client.post(
                "https://id.vk.com/oauth2/user_info",
                data={"client_id": app_id, "access_token": access_token},
            )
            ui_data = ui_resp.json()
            u = ui_data.get("user") or {}
            if u.get("user_id"):
                vk_uid = str(u["user_id"])
            name_parts = [u.get("first_name", ""), u.get("last_name", "")]
            joined = " ".join(p for p in name_parts if p).strip()
            if joined:
                full_name = joined
        except Exception as exc:
            logger.warning("VK ID user_info warning: %s", exc)

    # Создаём или обновляем клиента в БД
    cl = None
    if vk_uid:
        cl = db.query(models.VkClient).filter(models.VkClient.vk_user_id == vk_uid).first()

    should_be_admin = _is_superadmin_vk_id(vk_uid)

    if cl:
        if should_be_admin:
            cl.role = "admin"
            cl.is_active = True
        elif not cl.is_active:
            return RedirectResponse(url="/connect?" + urlencode({"error": "Ваш аккаунт отключён администратором"}))
        cl.name = full_name
        # Не затираем вручную заданный токен публикации, если у нового VK ID нет прав wall
        if not cl.access_token or "wall" in str(get_vk_post_config().get("vk_id_scope") or ""):
            cl.access_token = access_token
    else:
        cl = models.VkClient(
            owner_id=1,
            name=full_name,
            access_token=access_token,
            target_owner_id="",
            price_source="retail",
            markup_percent=30.0,
            markup_fixed=0,
            round_step=10,
            is_active=True,
            autopost_enabled=True,
            source_ids=[],
            vk_user_id=vk_uid,
            role="admin" if should_be_admin else "user",
        )
        db.add(cl)

    db.commit()
    db.refresh(cl)

    resp = RedirectResponse(url="/")
    resp.set_cookie(
        key="omni_vk_client",
        value=_sign_client_id(cl.id),
        httponly=True,
        samesite="lax",
        max_age=60 * 60 * 24 * 30,
    )
    return resp


class MeUpdate(BaseModel):
    price_source: str = "retail"
    markup_percent: float = Field(default=30.0, ge=0, le=10000)
    markup_fixed: int = Field(default=0, ge=0, le=1000000)
    round_step: int = Field(default=10, ge=1, le=1000)
    autopost_enabled: bool = True
    source_ids: list[int] = Field(default_factory=list)
    target_owner_id: str | None = None
    access_token: str | None = None


@auth_router.get("/api/public/me")
def get_public_me(ctx: dict = Depends(get_auth_context)):
    if not ctx["authenticated"]:
        return {"authenticated": False, "role": "guest", "is_admin": False}
    cl = ctx["client"]
    if not cl:
        return {
            "authenticated": True,
            "role": "admin",
            "is_admin": True,
            "local_admin": True,
            "client": {
                "id": 0,
                "name": "Супер-админ (локально)",
                "vk_user_id": "",
                "role": "admin",
                "price_source": "retail",
                "markup_percent": 30.0,
                "markup_fixed": 0,
                "round_step": 10,
                "autopost_enabled": False,
                "source_ids": [],
                "target_owner_id": "",
            },
        }
    return {
        "authenticated": True,
        "role": ctx["role"],
        "is_admin": ctx["is_admin"],
        "local_admin": False,
        "client": {
            "id": cl.id,
            "name": cl.name,
            "vk_user_id": cl.vk_user_id,
            "role": ctx["role"],
            "price_source": cl.price_source,
            "markup_percent": cl.markup_percent,
            "markup_fixed": cl.markup_fixed,
            "round_step": cl.round_step,
            "autopost_enabled": cl.autopost_enabled,
            "source_ids": list(cl.source_ids or []),
            "target_owner_id": cl.target_owner_id or "",
        },
    }


@auth_router.post("/api/public/me/save")
def save_public_me(
    payload: MeUpdate,
    ctx: dict = Depends(require_authenticated),
    db: Session = Depends(get_db),
):
    cl = ctx["client"]
    if not cl:
        raise HTTPException(status_code=400, detail="Войдите через ВКонтакте, чтобы менять личные настройки")

    cl.price_source = payload.price_source
    cl.markup_percent = payload.markup_percent
    cl.markup_fixed = payload.markup_fixed
    cl.round_step = payload.round_step
    cl.autopost_enabled = payload.autopost_enabled
    cl.source_ids = list(payload.source_ids)
    if payload.target_owner_id is not None:
        cl.target_owner_id = payload.target_owner_id.strip()
    if payload.access_token and payload.access_token.strip():
        raw = payload.access_token.strip()
        m = re.search(r"access_token=([^&\s#]+)", raw)
        cl.access_token = m.group(1).strip() if m else raw
    db.commit()
    return {"ok": True}


@auth_router.post("/api/public/logout")
def public_logout():
    resp = RedirectResponse(url="/connect", status_code=303)
    resp.delete_cookie("omni_vk_client")
    return resp
