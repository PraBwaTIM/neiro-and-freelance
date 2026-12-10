import asyncio
import logging
from typing import Optional
import httpx

logger = logging.getLogger("omniparser.vk_poster")


async def _vk_call(client: httpx.AsyncClient, method: str, params: dict) -> dict:
    resp = await client.post(f"https://api.vk.com/method/{method}", data=params)
    resp.raise_for_status()
    data = resp.json()
    if "error" in data:
        err = data["error"]
        raise RuntimeError(f"VK API ({method}): [{err.get('error_code')}] {err.get('error_msg')}")
    return data.get("response", {})


async def _upload_wall_photo(
    client: httpx.AsyncClient,
    access_token: str,
    image_url: str,
    group_id: Optional[int] = None,
) -> Optional[str]:
    """Скачивает картинку по URL и загружает её на сервер VK для поста на стене."""
    try:
        img_resp = await client.get(image_url, follow_redirects=True)
        img_resp.raise_for_status()
        img_bytes = img_resp.content
        if not img_bytes:
            return None

        srv_params: dict = {"access_token": access_token, "v": "5.199"}
        if group_id:
            srv_params["group_id"] = group_id
        srv = await _vk_call(client, "photos.getWallUploadServer", srv_params)
        upload_url = srv.get("upload_url")
        if not upload_url:
            return None

        up_resp = await client.post(
            upload_url,
            files={"photo": ("image.jpg", img_bytes, "image/jpeg")},
        )
        up_resp.raise_for_status()
        up_data = up_resp.json()
        if not up_data.get("photo") or up_data.get("photo") == "[]":
            return None

        save_params: dict = {
            "access_token": access_token,
            "v": "5.199",
            "photo": up_data["photo"],
            "server": up_data["server"],
            "hash": up_data["hash"],
        }
        if group_id:
            save_params["group_id"] = group_id
        saved = await _vk_call(client, "photos.saveWallPhoto", save_params)
        if not saved:
            return None
        ph = saved[0]
        return f"photo{ph['owner_id']}_{ph['id']}"
    except Exception as exc:
        logger.warning("Failed to upload photo %s: %s", image_url, exc)
        return None


async def publish_vk_wall_post(
    access_token: str,
    message: str,
    image_urls: list[str] | None = None,
    target_owner_id: Optional[int] = None,
) -> dict:
    """Публикует пост с картинками на личную страницу (или в группу) ВКонтакте."""
    token = (access_token or "").strip()
    if not token:
        raise ValueError(
            "Не задан пользовательский VK Token для публикации (укажите его в Настройках автопостинга)"
        )

    group_id = abs(target_owner_id) if target_owner_id and target_owner_id < 0 else None
    attachments: list[str] = []

    async with httpx.AsyncClient(timeout=30.0) as client:
        for url in (image_urls or [])[:10]:
            att = await _upload_wall_photo(client, token, url, group_id=group_id)
            if att:
                attachments.append(att)
            await asyncio.sleep(0.35)  # соблюдаем rate-limit VK (3 req/sec)

        post_params: dict = {
            "access_token": token,
            "v": "5.199",
            "message": message,
        }
        if target_owner_id:
            post_params["owner_id"] = target_owner_id
        if group_id:
            post_params["from_group"] = 1
        if attachments:
            post_params["attachments"] = ",".join(attachments)

        res = await _vk_call(client, "wall.post", post_params)
        post_id = res.get("post_id")

        # Определяем owner_id для ссылки на пост
        resolved_owner = target_owner_id
        if not resolved_owner:
            try:
                users = await _vk_call(client, "users.get", {"access_token": token, "v": "5.199"})
                if users:
                    resolved_owner = users[0].get("id")
            except Exception:
                resolved_owner = None

        post_url = (
            f"https://vk.com/wall{resolved_owner}_{post_id}"
            if resolved_owner and post_id
            else ""
        )
        return {
            "ok": True,
            "post_id": post_id,
            "owner_id": resolved_owner,
            "attachments_count": len(attachments),
            "post_url": post_url,
        }


async def verify_vk_token(access_token: str) -> dict:
    """Проверяет пользовательский токен через users.get и возвращает имя владельца."""
    token = (access_token or "").strip()
    if not token:
        raise ValueError("Токен не задан")
    async with httpx.AsyncClient(timeout=15.0) as client:
        users = await _vk_call(client, "users.get", {"access_token": token, "v": "5.199"})
    if not users:
        raise RuntimeError("Не удалось получить профиль пользователя VK")
    u = users[0]
    full_name = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
    return {"ok": True, "user_id": u.get("id"), "full_name": full_name}
