import asyncio
import logging
from datetime import datetime, timezone

from app.connectors import get_connector
from app.core.filters import compute_content_hash
from app.core.product_parser import (
    apply_markup,
    extract_product_fields,
    format_three_point_post,
)
from app.core.settings_store import get_vk_default_token, get_vk_post_config
from app.database import SessionLocal
from app.delivery.vk_poster import publish_vk_wall_post
from app import models

logger = logging.getLogger("omniparser.pipeline")


async def run_source(source_id: int, max_deliver_per_route: int = 10) -> dict:
    """Выполняет полный цикл обработки одного источника:
    1. Сбор данных через коннектор
    2. Дедупликация (external_id + content_hash)
    3. Сохранение новых записей в БД
    4. Проверка маршрутов и фильтров по ключевым словам
    5. Отправка в Telegram (конкретному получателю или ВСЕМ активным)
    """
    db = SessionLocal()
    try:
        source = db.query(models.Source).filter(models.Source.id == source_id).first()
        if not source:
            return {"ok": False, "error": "Источник не найден"}

        source_name = source.name
        connector_type = source.connector_type
        config = dict(source.config or {})
        owner_id = source.owner_id
    finally:
        db.close()

    defaults = {
        "vk_default_token": get_vk_default_token(),
    }

    try:
        connector = get_connector(connector_type)
        fetched_items = await connector.fetch(config, defaults)
    except Exception as exc:
        logger.exception("Error fetching source %s (%s)", source_id, source_name)
        db = SessionLocal()
        try:
            src = db.query(models.Source).filter(models.Source.id == source_id).first()
            if src:
                src.last_run_at = datetime.now(timezone.utc)
                src.last_status = "error"
                src.last_error = str(exc)[:1000]
                db.commit()
        finally:
            db.close()
        return {"ok": False, "error": str(exc), "fetched": 0, "new_items": 0, "sent": 0}

    # Дедупликация и сохранение новых записей
    new_records: list[models.ParsedItemRecord] = []
    db = SessionLocal()
    try:
        existing_ext_ids = {
            row[0]
            for row in db.query(models.ParsedItemRecord.external_id)
            .filter(models.ParsedItemRecord.source_id == source_id)
            .all()
        }
        existing_hashes = {
            row[0]
            for row in db.query(models.ParsedItemRecord.content_hash)
            .filter(models.ParsedItemRecord.source_id == source_id)
            .all()
        }

        vk_cfg = get_vk_post_config()
        price_src = vk_cfg.get("price_source", "retail")

        for item in fetched_items:
            ext_id = str(item.external_id)[:250]
            c_hash = compute_content_hash(item.title, item.text, item.url)
            if ext_id in existing_ext_ids or c_hash in existing_hashes:
                continue

            parsed_fields = extract_product_fields(item.title, item.text)
            if price_src == "wholesale" and parsed_fields.get("wholesale_price") is not None:
                chosen_base = parsed_fields["wholesale_price"]
            else:
                chosen_base = parsed_fields.get("base_price")

            existing_ext_ids.add(ext_id)
            existing_hashes.add(c_hash)
            rec = models.ParsedItemRecord(
                source_id=source_id,
                external_id=ext_id,
                content_hash=c_hash,
                title=(item.title or "")[:490],
                text=(item.text or "")[:4000],
                url=(item.url or "")[:990],
                author=(item.author or "")[:240],
                published_at=item.published_at,
                images_json=list(item.images or [])[:10],
                product_name=parsed_fields["product_name"][:250],
                sizes=parsed_fields["sizes"][:250],
                base_price=chosen_base,
            )
            db.add(rec)
            new_records.append(rec)

        db.commit()
        for rec in new_records:
            db.refresh(rec)

        total_items = (
            db.query(models.ParsedItemRecord)
            .filter(models.ParsedItemRecord.source_id == source_id)
            .count()
        )
        src = db.query(models.Source).filter(models.Source.id == source_id).first()
        if src:
            src.last_run_at = datetime.now(timezone.utc)
            src.last_status = "ok"
            src.last_error = None
            src.items_count = total_items
            db.commit()

        # Загружаем активных VK-клиентов с включённым автопостингом
        vk_clients = (
            db.query(models.VkClient)
            .filter(
                models.VkClient.owner_id == owner_id,
                models.VkClient.is_active.is_(True),
                models.VkClient.autopost_enabled.is_(True),
            )
            .all()
        )
        client_snapshots = [
            {
                "id": c.id,
                "name": c.name,
                "access_token": c.access_token,
                "target_owner_id": c.target_owner_id,
                "price_source": c.price_source,
                "markup_percent": c.markup_percent,
                "markup_fixed": c.markup_fixed,
                "round_step": c.round_step,
                "source_ids": list(c.source_ids or []),
            }
            for c in vk_clients
            if not c.source_ids or source_id in c.source_ids
        ]
    finally:
        db.close()

    vk_posted = 0
    vk_failed = 0

    if client_snapshots and new_records:
        for rec in reversed(new_records)[:max_deliver_per_route]:
            extracted = extract_product_fields(rec.title, rec.text)
            for cl in client_snapshots:
                if cl["price_source"] == "wholesale" and extracted.get("wholesale_price") is not None:
                    base_p = extracted["wholesale_price"]
                else:
                    base_p = rec.base_price if rec.base_price is not None else extracted.get("base_price")

                final_p = apply_markup(
                    base_p,
                    markup_percent=cl["markup_percent"],
                    markup_fixed=cl["markup_fixed"],
                    round_step=cl["round_step"],
                )
                msg = format_three_point_post(rec.product_name, rec.sizes, final_p)
                raw_target = str(cl["target_owner_id"] or "").strip()
                target_owner_id = int(raw_target) if raw_target.lstrip("-").isdigit() else None

                status_val = "posted"
                err_text = None
                post_url = ""
                try:
                    res = await publish_vk_wall_post(
                        access_token=cl["access_token"],
                        message=msg,
                        image_urls=list(rec.images_json or []),
                        target_owner_id=target_owner_id,
                    )
                    post_url = res.get("post_url") or "posted"
                    vk_posted += 1
                    await asyncio.sleep(1.5)
                except Exception as exc:
                    status_val = "failed"
                    err_text = str(exc)[:1000]
                    vk_failed += 1
                    logger.warning("VK autopost failed for client %s, item %s: %s", cl["id"], rec.id, exc)

                db = SessionLocal()
                try:
                    db.add(
                        models.VkPublishLog(
                            item_id=rec.id,
                            client_id=cl["id"],
                            client_name=cl["name"],
                            post_url=post_url,
                            status=status_val,
                            error=err_text,
                        )
                    )
                    if status_val == "posted" and post_url:
                        row = db.query(models.ParsedItemRecord).filter(models.ParsedItemRecord.id == rec.id).first()
                        if row and not row.vk_post_url:
                            row.vk_post_url = post_url
                    db.commit()
                finally:
                    db.close()

    return {
        "ok": True,
        "source_id": source_id,
        "fetched": len(fetched_items),
        "new_items": len(new_records),
        "vk_posted": vk_posted,
        "vk_failed": vk_failed,
    }


async def run_all_active_sources() -> list[dict]:
    db = SessionLocal()
    try:
        source_ids = [
            row[0]
            for row in db.query(models.Source.id)
            .filter(models.Source.is_active.is_(True))
            .all()
        ]
    finally:
        db.close()

    results = []
    for sid in source_ids:
        results.append(await run_source(sid))
    return results
