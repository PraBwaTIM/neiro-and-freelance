import re
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.connectors import CONNECTORS, list_connectors_meta
from app.core.filters import normalize_keywords
from app.core.pipeline import run_all_active_sources, run_source
from app.core.product_parser import (
    apply_markup,
    extract_product_fields,
    format_three_point_post,
)
from app.core.scheduler import remove_source_job, sync_source_job
from app.core.settings_store import (
    get_telegram_bot_token,
    get_tg_format_options,
    get_vk_default_token,
    get_vk_post_config,
    is_telegram_polling_enabled,
    set_runtime_setting,
    set_tg_format_options,
    set_vk_post_config,
)
from app.database import get_db
from app.delivery.telegram import send_telegram_message
from app.delivery.vk_poster import publish_vk_wall_post, verify_vk_token
from app import models, schemas

router = APIRouter(prefix="/api")


# ---------- Обзор / Статистика ----------

@router.get("/stats")
def get_stats(db: Session = Depends(get_db)):
    return {
        "sources_total": db.query(models.Source).count(),
        "sources_active": db.query(models.Source).filter(models.Source.is_active.is_(True)).count(),
        "vk_clients_total": db.query(models.VkClient).count(),
        "vk_clients_active": db.query(models.VkClient).filter(models.VkClient.is_active.is_(True)).count(),
        "items_total": db.query(models.ParsedItemRecord).count(),
        "vk_posted_total": db.query(models.VkPublishLog).filter(models.VkPublishLog.status == "posted").count(),
        "vk_failed_total": db.query(models.VkPublishLog).filter(models.VkPublishLog.status == "failed").count(),
    }


@router.get("/connectors")
def get_connectors():
    return list_connectors_meta()


# ---------- Источники (Sources) ----------

@router.get("/sources", response_model=list[schemas.SourceOut])
def list_sources(db: Session = Depends(get_db)):
    return db.query(models.Source).order_by(models.Source.id.desc()).all()


@router.post("/sources", response_model=schemas.SourceOut)
def create_source(payload: schemas.SourceCreate, db: Session = Depends(get_db)):
    if payload.connector_type not in CONNECTORS:
        raise HTTPException(status_code=400, detail=f"Неизвестный тип источника: {payload.connector_type}")

    # Проверка тарифного лимита (задел под SaaS)
    owner = db.query(models.User).filter(models.User.id == 1).first()
    if owner:
        current_count = db.query(models.Source).filter(models.Source.owner_id == owner.id).count()
        if current_count >= owner.max_sources:
            raise HTTPException(
                status_code=403,
                detail=f"Достигнут лимит источников ({owner.max_sources}) для тарифа {owner.plan}",
            )

    src = models.Source(
        owner_id=1,
        name=payload.name.strip(),
        connector_type=payload.connector_type,
        config=payload.config,
        interval_minutes=payload.interval_minutes,
        is_active=payload.is_active,
    )
    db.add(src)
    db.commit()
    db.refresh(src)
    sync_source_job(src)
    return src


@router.patch("/sources/{source_id}", response_model=schemas.SourceOut)
def update_source(source_id: int, payload: schemas.SourceUpdate, db: Session = Depends(get_db)):
    src = db.query(models.Source).filter(models.Source.id == source_id).first()
    if not src:
        raise HTTPException(status_code=404, detail="Источник не найден")

    if payload.name is not None:
        src.name = payload.name.strip()
    if payload.config is not None:
        src.config = payload.config
    if payload.interval_minutes is not None:
        src.interval_minutes = payload.interval_minutes
    if payload.is_active is not None:
        src.is_active = payload.is_active

    db.commit()
    db.refresh(src)
    sync_source_job(src)
    return src


@router.delete("/sources/{source_id}")
def delete_source(source_id: int, db: Session = Depends(get_db)):
    src = db.query(models.Source).filter(models.Source.id == source_id).first()
    if not src:
        raise HTTPException(status_code=404, detail="Источник не найден")
    remove_source_job(source_id)
    db.delete(src)
    db.commit()
    return {"ok": True}


@router.post("/sources/{source_id}/run")
async def trigger_source(source_id: int):
    result = await run_source(source_id)
    return result


@router.post("/sources/run-all")
async def trigger_all_sources():
    results = await run_all_active_sources()
    return {"ok": True, "results": results}


@router.post("/sources/bulk")
def bulk_create_sources(payload: schemas.BulkSourcesCreate, db: Session = Depends(get_db)):
    """Массовый импорт поставщиков списком (по одной ссылке или 'Название | ссылка' на строку)."""
    existing_domains = set()
    for s in db.query(models.Source).filter(models.Source.connector_type == "vk").all():
        d = str((s.config or {}).get("domain_or_id") or "").strip().lower()
        if d:
            existing_domains.add(d)

    created = []
    skipped = 0
    for line in payload.urls_text.splitlines():
        raw = line.strip()
        if not raw:
            continue
        if "|" in raw:
            name_part, url_part = [x.strip() for x in raw.split("|", 1)]
        else:
            url_part = raw
            cleaned = url_part
            for prefix in ("https://", "http://", "vk.com/", "vk.ru/"):
                cleaned = cleaned.replace(prefix, "")
            name_part = cleaned.split("?")[0].strip("/") or url_part

        norm = url_part.lower()
        if norm in existing_domains:
            skipped += 1
            continue
        existing_domains.add(norm)

        src = models.Source(
            owner_id=1,
            name=name_part[:190],
            connector_type="vk",
            config={"domain_or_id": url_part, "access_token": "", "count": 15},
            interval_minutes=payload.interval_minutes,
            is_active=True,
        )
        db.add(src)
        db.commit()
        db.refresh(src)
        sync_source_job(src)
        created.append(src.id)

    return {"ok": True, "created": len(created), "skipped": skipped}


# ---------- Получатели (Destinations) ----------

def _dest_to_out(d: models.Destination) -> schemas.DestinationOut:
    return schemas.DestinationOut(
        id=d.id,
        name=d.name,
        dest_type=d.dest_type,
        chat_id=d.chat_id,
        thread_id=d.thread_id,
        has_custom_token=bool((d.bot_token or "").strip()),
        is_active=d.is_active,
        created_at=d.created_at,
    )


@router.get("/destinations", response_model=list[schemas.DestinationOut])
def list_destinations(db: Session = Depends(get_db)):
    rows = db.query(models.Destination).order_by(models.Destination.id.desc()).all()
    return [_dest_to_out(d) for d in rows]


@router.post("/destinations", response_model=schemas.DestinationOut)
def create_destination(payload: schemas.DestinationCreate, db: Session = Depends(get_db)):
    dest = models.Destination(
        owner_id=1,
        name=payload.name.strip(),
        dest_type=payload.dest_type,
        chat_id=payload.chat_id.strip(),
        thread_id=payload.thread_id,
        bot_token=(payload.bot_token or "").strip() or None,
        is_active=payload.is_active,
    )
    db.add(dest)
    db.commit()
    db.refresh(dest)
    return _dest_to_out(dest)


@router.patch("/destinations/{dest_id}", response_model=schemas.DestinationOut)
def update_destination(dest_id: int, payload: schemas.DestinationUpdate, db: Session = Depends(get_db)):
    dest = db.query(models.Destination).filter(models.Destination.id == dest_id).first()
    if not dest:
        raise HTTPException(status_code=404, detail="Получатель не найден")

    if payload.name is not None:
        dest.name = payload.name.strip()
    if payload.dest_type is not None:
        dest.dest_type = payload.dest_type
    if payload.chat_id is not None:
        dest.chat_id = payload.chat_id.strip()
    if payload.thread_id is not None:
        dest.thread_id = payload.thread_id
    if payload.bot_token is not None:
        dest.bot_token = payload.bot_token.strip() or None
    if payload.is_active is not None:
        dest.is_active = payload.is_active

    db.commit()
    db.refresh(dest)
    return _dest_to_out(dest)


@router.delete("/destinations/{dest_id}")
def delete_destination(dest_id: int, db: Session = Depends(get_db)):
    dest = db.query(models.Destination).filter(models.Destination.id == dest_id).first()
    if not dest:
        raise HTTPException(status_code=404, detail="Получатель не найден")
    db.delete(dest)
    db.commit()
    return {"ok": True}


@router.post("/destinations/{dest_id}/test")
async def test_destination(dest_id: int, db: Session = Depends(get_db)):
    dest = db.query(models.Destination).filter(models.Destination.id == dest_id).first()
    if not dest:
        raise HTTPException(status_code=404, detail="Получатель не найден")

    token = (dest.bot_token or "").strip() or get_telegram_bot_token()
    try:
        await send_telegram_message(
            bot_token=token,
            chat_id=dest.chat_id,
            html_text="✅ <b>OmniParser:</b> тестовое сообщение успешно доставлено!",
            thread_id=dest.thread_id,
        )
        return {"ok": True}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ---------- Маршруты и фильтры (Routes) ----------

def _route_to_out(r: models.Route) -> schemas.RouteOut:
    return schemas.RouteOut(
        id=r.id,
        name=r.name,
        source_id=r.source_id,
        source_name=r.source.name if r.source else f"#{r.source_id}",
        destination_id=r.destination_id,
        destination_name=r.destination.name if r.destination else "Все активные получатели (рассылка)",
        keywords_include=list(r.keywords_include or []),
        keywords_exclude=list(r.keywords_exclude or []),
        is_active=r.is_active,
        created_at=r.created_at,
    )


@router.get("/routes", response_model=list[schemas.RouteOut])
def list_routes(db: Session = Depends(get_db)):
    rows = db.query(models.Route).order_by(models.Route.id.desc()).all()
    return [_route_to_out(r) for r in rows]


@router.post("/routes", response_model=schemas.RouteOut)
def create_route(payload: schemas.RouteCreate, db: Session = Depends(get_db)):
    src = db.query(models.Source).filter(models.Source.id == payload.source_id).first()
    if not src:
        raise HTTPException(status_code=404, detail="Источник не найден")
    if payload.destination_id is not None:
        dest = db.query(models.Destination).filter(models.Destination.id == payload.destination_id).first()
        if not dest:
            raise HTTPException(status_code=404, detail="Получатель не найден")

    route = models.Route(
        owner_id=1,
        name=payload.name.strip(),
        source_id=payload.source_id,
        destination_id=payload.destination_id,
        keywords_include=normalize_keywords(payload.keywords_include),
        keywords_exclude=normalize_keywords(payload.keywords_exclude),
        is_active=payload.is_active,
    )
    db.add(route)
    db.commit()
    db.refresh(route)
    return _route_to_out(route)


@router.patch("/routes/{route_id}", response_model=schemas.RouteOut)
def update_route(route_id: int, payload: schemas.RouteUpdate, db: Session = Depends(get_db)):
    route = db.query(models.Route).filter(models.Route.id == route_id).first()
    if not route:
        raise HTTPException(status_code=404, detail="Маршрут не найден")

    if payload.name is not None:
        route.name = payload.name.strip()
    if payload.keywords_include is not None:
        route.keywords_include = normalize_keywords(payload.keywords_include)
    if payload.keywords_exclude is not None:
        route.keywords_exclude = normalize_keywords(payload.keywords_exclude)
    if payload.is_active is not None:
        route.is_active = payload.is_active

    db.commit()
    db.refresh(route)
    return _route_to_out(route)


@router.delete("/routes/{route_id}")
def delete_route(route_id: int, db: Session = Depends(get_db)):
    route = db.query(models.Route).filter(models.Route.id == route_id).first()
    if not route:
        raise HTTPException(status_code=404, detail="Маршрут не найден")
    db.delete(route)
    db.commit()
    return {"ok": True}


@router.post("/routes/{route_id}/send-latest")
async def send_latest_for_route(route_id: int, limit: int = 3, db: Session = Depends(get_db)):
    """Отправляет последние N уже собранных записей по маршруту (для быстрой проверки рассылки)."""
    from app.core.filters import matches_keywords
    from app.delivery.telegram import format_item_html

    route = db.query(models.Route).filter(models.Route.id == route_id).first()
    if not route:
        raise HTTPException(status_code=404, detail="Маршрут не найден")

    source_name = route.source.name if route.source else f"#{route.source_id}"
    if route.destination_id is None:
        targets = (
            db.query(models.Destination)
            .filter(models.Destination.owner_id == route.owner_id, models.Destination.is_active.is_(True))
            .all()
        )
    else:
        d = db.query(models.Destination).filter(
            models.Destination.id == route.destination_id,
            models.Destination.is_active.is_(True),
        ).first()
        targets = [d] if d else []

    if not targets:
        raise HTTPException(status_code=400, detail="Нет активных получателей для этого маршрута")

    records = (
        db.query(models.ParsedItemRecord)
        .filter(models.ParsedItemRecord.source_id == route.source_id)
        .order_by(models.ParsedItemRecord.id.desc())
        .limit(50)
        .all()
    )
    matched = [
        r for r in records
        if matches_keywords(r.title, r.text, r.author, route.keywords_include, route.keywords_exclude)
    ][:max(1, min(limit, 10))]

    if not matched:
        return {"ok": True, "sent": 0, "failed": 0, "message": "Подходящих записей не найдено"}

    default_token = get_telegram_bot_token()
    tg_fmt = get_tg_format_options()
    sent, failed = 0, 0
    for rec in reversed(matched):
        html_msg = format_item_html(source_name, rec, tg_fmt)
        for dest in targets:
            token = (dest.bot_token or "").strip() or default_token
            status_val, err_val = "sent", None
            try:
                await send_telegram_message(token, dest.chat_id, html_msg, dest.thread_id)
                sent += 1
            except Exception as exc:
                status_val, err_val = "failed", str(exc)[:1000]
                failed += 1
            db.add(models.DeliveryLog(
                item_id=rec.id,
                route_id=route.id,
                destination_id=dest.id,
                status=status_val,
                error=err_val,
            ))
    db.commit()
    return {"ok": True, "sent": sent, "failed": failed}


# ---------- Лента и логи ----------

def _item_to_out(it: models.ParsedItemRecord, vk_cfg: dict | None = None) -> schemas.ParsedItemOut:
    cfg = vk_cfg if vk_cfg is not None else get_vk_post_config()
    p_name = it.product_name
    sizes = it.sizes
    base_price = it.base_price
    if not p_name or base_price is None or not sizes:
        extracted = extract_product_fields(it.title, it.text)
        p_name = p_name or extracted["product_name"]
        sizes = sizes or extracted["sizes"]
        if base_price is None:
            if cfg.get("price_source") == "wholesale" and extracted.get("wholesale_price") is not None:
                base_price = extracted["wholesale_price"]
            else:
                base_price = extracted.get("base_price")

    final_price = apply_markup(
        base_price,
        markup_percent=cfg.get("markup_percent", 30),
        markup_fixed=cfg.get("markup_fixed", 0),
        round_step=cfg.get("round_step", 10),
    )
    formatted_post = format_three_point_post(p_name, sizes, final_price)
    return schemas.ParsedItemOut(
        id=it.id,
        source_id=it.source_id,
        source_name=it.source.name if it.source else f"#{it.source_id}",
        external_id=it.external_id,
        title=it.title,
        text=it.text,
        url=it.url,
        author=it.author,
        published_at=it.published_at,
        fetched_at=it.fetched_at,
        images=list(it.images_json or []),
        product_name=p_name,
        sizes=sizes,
        base_price=base_price,
        final_price=final_price,
        formatted_post=formatted_post,
        vk_post_url=it.vk_post_url or "",
    )


@router.get("/items", response_model=list[schemas.ParsedItemOut])
def list_items(limit: int = 50, source_id: int | None = None, db: Session = Depends(get_db)):
    q = db.query(models.ParsedItemRecord)
    if source_id:
        q = q.filter(models.ParsedItemRecord.source_id == source_id)
    order_dt = func.coalesce(
        models.ParsedItemRecord.published_at,
        models.ParsedItemRecord.fetched_at,
    )
    rows = q.order_by(order_dt.desc(), models.ParsedItemRecord.id.desc()).limit(min(limit, 200)).all()
    return [_item_to_out(it) for it in rows]


@router.get("/items/paged")
def list_items_paged(
    page: int = 1,
    per_page: int = 15,
    source_id: int | None = None,
    search: str = "",
    db: Session = Depends(get_db),
):
    page = max(1, page)
    per_page = max(1, min(per_page, 100))

    q = db.query(models.ParsedItemRecord)
    if source_id:
        q = q.filter(models.ParsedItemRecord.source_id == source_id)

    s = search.strip()
    if s:
        like_pat = f"%{s}%"
        q = q.filter(
            or_(
                models.ParsedItemRecord.title.ilike(like_pat),
                models.ParsedItemRecord.text.ilike(like_pat),
                models.ParsedItemRecord.author.ilike(like_pat),
            )
        )

    total = q.count()
    pages = max(1, (total + per_page - 1) // per_page)
    if page > pages:
        page = pages

    order_dt = func.coalesce(
        models.ParsedItemRecord.published_at,
        models.ParsedItemRecord.fetched_at,
    )
    rows = (
        q.order_by(order_dt.desc(), models.ParsedItemRecord.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )
    vk_cfg = get_vk_post_config()
    return {
        "items": [_item_to_out(it, vk_cfg) for it in rows],
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
    }


@router.post("/items/{item_id}/publish-vk")
async def publish_item_to_vk(
    item_id: int,
    payload: schemas.VkPublishRequest | None = None,
    db: Session = Depends(get_db),
):
    """Публикует товар с картинками и 3 пунктами на страницу выбранного VK-клиента или всех активных."""
    it = db.query(models.ParsedItemRecord).filter(models.ParsedItemRecord.id == item_id).first()
    if not it:
        raise HTTPException(status_code=404, detail="Запись не найдена")

    extracted = extract_product_fields(it.title, it.text)
    images = payload.images if payload and payload.images is not None else list(it.images_json or [])

    if payload and payload.client_id is not None:
        clients = (
            db.query(models.VkClient)
            .filter(models.VkClient.id == payload.client_id)
            .all()
        )
        if not clients:
            raise HTTPException(status_code=404, detail="VK-клиент не найден")
    else:
        clients = (
            db.query(models.VkClient)
            .filter(models.VkClient.is_active.is_(True))
            .all()
        )

    # Фолбэк на одиночный токен из Настроек, если клиенты ещё не добавлены в список
    if not clients:
        vk_cfg = get_vk_post_config()
        token = (vk_cfg.get("vk_publish_token") or "").strip()
        if not token:
            raise HTTPException(
                status_code=400,
                detail="Добавьте хотя бы одного VK-клиента во вкладке «VK-клиенты»",
            )
        out = _item_to_out(it, vk_cfg)
        message = (payload.message if payload and payload.message else out.formatted_post).strip()
        raw_target = str(vk_cfg.get("vk_target_owner_id") or "").strip()
        target_owner_id = int(raw_target) if raw_target.lstrip("-").isdigit() else None
        try:
            res = await publish_vk_wall_post(token, message, images, target_owner_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        it.vk_post_url = res.get("post_url") or "posted"
        db.add(models.VkPublishLog(
            item_id=it.id,
            client_id=None,
            client_name="Настройки (по умолчанию)",
            post_url=it.vk_post_url,
            status="posted",
        ))
        db.commit()
        return {"ok": True, "posted": 1, "failed": 0, "attachments_count": res.get("attachments_count", 0), "post_url": it.vk_post_url}

    posted, failed = 0, 0
    last_url = ""
    last_err = ""
    last_att = 0

    for cl in clients:
        if payload and payload.message:
            msg = payload.message.strip()
        else:
            if cl.price_source == "wholesale" and extracted.get("wholesale_price") is not None:
                base_p = extracted["wholesale_price"]
            else:
                base_p = it.base_price if it.base_price is not None else extracted.get("base_price")
            final_p = apply_markup(base_p, cl.markup_percent, cl.markup_fixed, cl.round_step)
            msg = format_three_point_post(it.product_name or extracted["product_name"], it.sizes or extracted["sizes"], final_p)

        raw_target = str(cl.target_owner_id or "").strip()
        target_owner_id = int(raw_target) if raw_target.lstrip("-").isdigit() else None

        status_val, err_val, post_url = "posted", None, ""
        try:
            res = await publish_vk_wall_post(cl.access_token, msg, images, target_owner_id)
            post_url = res.get("post_url") or "posted"
            last_url = post_url
            last_att = res.get("attachments_count", 0)
            posted += 1
        except Exception as exc:
            status_val, err_val = "failed", str(exc)[:1000]
            last_err = err_val
            failed += 1

        db.add(models.VkPublishLog(
            item_id=it.id,
            client_id=cl.id,
            client_name=cl.name,
            post_url=post_url,
            status=status_val,
            error=err_val,
        ))
        if status_val == "posted" and not it.vk_post_url:
            it.vk_post_url = post_url

    db.commit()
    if posted == 0 and failed > 0:
        raise HTTPException(status_code=400, detail=last_err or "Ошибка публикации в ВК")
    return {"ok": True, "posted": posted, "failed": failed, "attachments_count": last_att, "post_url": last_url}


@router.post("/items/reparse-all")
async def reparse_all_items(db: Session = Depends(get_db)):
    """Пересчитывает товар, размеры, цену и подтягивает фото из активных VK-источников для старых записей."""
    vk_cfg = get_vk_post_config()
    price_src = vk_cfg.get("price_source", "retail")

    # Подтягиваем свежие фото из VK-источников для уже существующих external_id
    vk_sources = (
        db.query(models.Source)
        .filter(models.Source.connector_type == "vk", models.Source.is_active.is_(True))
        .all()
    )
    defaults = {"vk_default_token": get_vk_default_token()}
    images_by_ext: dict[str, list[str]] = {}
    for src in vk_sources:
        try:
            conn = CONNECTORS["vk"]
            src_cfg = dict(src.config or {})
            src_cfg["count"] = max(int(src_cfg.get("count") or 15), 100)
            fetched = await conn.fetch(src_cfg, defaults)
            for f in fetched:
                if f.images:
                    images_by_ext[f.external_id] = f.images
        except Exception:
            pass

    rows = db.query(models.ParsedItemRecord).all()
    updated = 0
    for it in rows:
        extracted = extract_product_fields(it.title, it.text)
        it.product_name = extracted["product_name"][:250]
        it.sizes = extracted["sizes"][:250]
        if price_src == "wholesale" and extracted.get("wholesale_price") is not None:
            it.base_price = extracted["wholesale_price"]
        else:
            it.base_price = extracted.get("base_price")
        if it.external_id in images_by_ext and not it.images_json:
            it.images_json = images_by_ext[it.external_id]
        updated += 1
    db.commit()
    return {"ok": True, "updated": updated}


# ---------- VK-клиенты (страницы для публикации) ----------

def _extract_vk_token(raw: str) -> str:
    val = (raw or "").strip()
    m = re.search(r"access_token=([^&\s#]+)", val)
    if m:
        return m.group(1).strip()
    return val


def _vk_client_to_out(c: models.VkClient) -> schemas.VkClientOut:
    tok = c.access_token or ""
    masked = (tok[:8] + "…" + tok[-5:]) if len(tok) > 15 else "***"
    return schemas.VkClientOut(
        id=c.id,
        name=c.name,
        token_masked=masked,
        target_owner_id=c.target_owner_id or "",
        price_source=c.price_source,
        markup_percent=c.markup_percent,
        markup_fixed=c.markup_fixed,
        round_step=c.round_step,
        is_active=c.is_active,
        autopost_enabled=c.autopost_enabled,
        source_ids=list(c.source_ids or []),
        vk_user_id=c.vk_user_id or "",
        role=c.role or "user",
        created_at=c.created_at,
    )


@router.get("/vk-clients", response_model=list[schemas.VkClientOut])
def list_vk_clients(db: Session = Depends(get_db)):
    rows = db.query(models.VkClient).order_by(models.VkClient.id.desc()).all()
    return [_vk_client_to_out(c) for c in rows]


@router.post("/vk-clients", response_model=schemas.VkClientOut)
def create_vk_client(payload: schemas.VkClientCreate, db: Session = Depends(get_db)):
    token = _extract_vk_token(payload.access_token)
    cl = models.VkClient(
        owner_id=1,
        name=payload.name.strip(),
        access_token=token,
        target_owner_id=payload.target_owner_id.strip(),
        price_source=payload.price_source,
        markup_percent=payload.markup_percent,
        markup_fixed=payload.markup_fixed,
        round_step=payload.round_step,
        is_active=payload.is_active,
        autopost_enabled=payload.autopost_enabled,
        source_ids=list(payload.source_ids or []),
    )
    db.add(cl)
    db.commit()
    db.refresh(cl)
    return _vk_client_to_out(cl)


@router.patch("/vk-clients/{client_id}", response_model=schemas.VkClientOut)
def update_vk_client(client_id: int, payload: schemas.VkClientUpdate, db: Session = Depends(get_db)):
    cl = db.query(models.VkClient).filter(models.VkClient.id == client_id).first()
    if not cl:
        raise HTTPException(status_code=404, detail="VK-клиент не найден")
    if payload.name is not None:
        cl.name = payload.name.strip()
    if payload.access_token is not None and payload.access_token.strip():
        cl.access_token = _extract_vk_token(payload.access_token)
    if payload.target_owner_id is not None:
        cl.target_owner_id = payload.target_owner_id.strip()
    if payload.price_source is not None:
        cl.price_source = payload.price_source
    if payload.markup_percent is not None:
        cl.markup_percent = payload.markup_percent
    if payload.markup_fixed is not None:
        cl.markup_fixed = payload.markup_fixed
    if payload.round_step is not None:
        cl.round_step = payload.round_step
    if payload.is_active is not None:
        cl.is_active = payload.is_active
    if payload.autopost_enabled is not None:
        cl.autopost_enabled = payload.autopost_enabled
    if payload.source_ids is not None:
        cl.source_ids = list(payload.source_ids)
    if payload.role in {"admin", "user"}:
        cl.role = payload.role
    db.commit()
    db.refresh(cl)
    return _vk_client_to_out(cl)


@router.delete("/vk-clients/{client_id}")
def delete_vk_client(client_id: int, db: Session = Depends(get_db)):
    cl = db.query(models.VkClient).filter(models.VkClient.id == client_id).first()
    if not cl:
        raise HTTPException(status_code=404, detail="VK-клиент не найден")
    db.delete(cl)
    db.commit()
    return {"ok": True}


@router.post("/vk-clients/{client_id}/verify")
async def verify_vk_client(client_id: int, db: Session = Depends(get_db)):
    cl = db.query(models.VkClient).filter(models.VkClient.id == client_id).first()
    if not cl:
        raise HTTPException(status_code=404, detail="VK-клиент не найден")
    try:
        return await verify_vk_token(cl.access_token)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/logs", response_model=list[schemas.VkPublishLogOut])
def list_logs(limit: int = 50, db: Session = Depends(get_db)):
    rows = (
        db.query(models.VkPublishLog)
        .order_by(models.VkPublishLog.id.desc())
        .limit(min(limit, 200))
        .all()
    )
    return [
        schemas.VkPublishLogOut(
            id=log.id,
            item_id=log.item_id,
            item_title=(log.item.product_name or log.item.title) if log.item else "",
            client_id=log.client_id,
            client_name=log.client_name or "—",
            post_url=log.post_url or "",
            status=log.status,
            error=log.error,
            published_at=log.published_at,
        )
        for log in rows
    ]


# ---------- Настройки ----------

@router.get("/settings")
def get_settings():
    tg = get_telegram_bot_token()
    vk = get_vk_default_token()
    vk_post = get_vk_post_config()
    pub_tok = str(vk_post.get("vk_publish_token") or "")
    vk_post_safe = {
        k: v for k, v in vk_post.items() if k != "vk_publish_token"
    }
    vk_post_safe["vk_publish_token_set"] = bool(pub_tok)
    vk_post_safe["vk_publish_token_masked"] = (
        (pub_tok[:6] + "…" + pub_tok[-4:]) if len(pub_tok) > 12 else ("***" if pub_tok else "")
    )
    return {
        "telegram_bot_token_set": bool(tg),
        "telegram_bot_token_masked": (tg[:6] + "…" + tg[-4:]) if len(tg) > 12 else ("***" if tg else ""),
        "vk_default_token_set": bool(vk),
        "vk_default_token_masked": (vk[:6] + "…" + vk[-4:]) if len(vk) > 12 else ("***" if vk else ""),
        "telegram_polling_enabled": is_telegram_polling_enabled(),
        "tg_format": get_tg_format_options(),
        "vk_post_config": vk_post_safe,
    }


@router.put("/settings")
def update_settings(payload: schemas.SettingsUpdate):
    if payload.telegram_bot_token is not None:
        set_runtime_setting("telegram_bot_token", payload.telegram_bot_token.strip())
    if payload.vk_default_token is not None:
        set_runtime_setting("vk_default_token", payload.vk_default_token.strip())
    if payload.telegram_polling_enabled is not None:
        set_runtime_setting(
            "telegram_polling_enabled",
            "true" if payload.telegram_polling_enabled else "false",
        )
    if payload.tg_format is not None:
        set_tg_format_options(payload.tg_format)
    if payload.vk_post_config is not None:
        set_vk_post_config(payload.vk_post_config)
    return get_settings()


# ---------- Публичная регистрация клиентов через ВК (/connect) ----------

public_router = APIRouter(prefix="/api/public")


@public_router.get("/config")
def public_get_config():
    cfg = get_vk_post_config()
    cid = str(cfg.get("vk_oauth_client_id") or "6287487").strip()
    return {"vk_oauth_client_id": cid}


@public_router.get("/sources")
def public_list_sources(db: Session = Depends(get_db)):
    rows = (
        db.query(models.Source)
        .filter(models.Source.is_active.is_(True))
        .order_by(models.Source.id.asc())
        .all()
    )
    return [{"id": s.id, "name": s.name, "connector_type": s.connector_type} for s in rows]


@public_router.post("/connect-vk")
async def public_connect_vk(payload: schemas.VkClientCreate, db: Session = Depends(get_db)):
    """Регистрация или обновление клиента через ВК (можно вставлять токен или всю ссылку целиком)."""
    token = _extract_vk_token(payload.access_token)
    if not token:
        raise HTTPException(status_code=400, detail="Вставьте токен или ссылку после авторизации ВК")

    try:
        info = await verify_vk_token(token)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Неверный токен ВК: {exc}")

    vk_uid = str(info.get("user_id") or "")
    auto_name = info.get("full_name") or payload.name.strip() or f"VK {vk_uid}"

    existing = None
    if vk_uid:
        existing = db.query(models.VkClient).filter(models.VkClient.vk_user_id == vk_uid).first()

    if existing:
        existing.name = payload.name.strip() or auto_name
        existing.access_token = token
        existing.target_owner_id = payload.target_owner_id.strip()
        existing.price_source = payload.price_source
        existing.markup_percent = payload.markup_percent
        existing.markup_fixed = payload.markup_fixed
        existing.round_step = payload.round_step
        existing.source_ids = list(payload.source_ids or [])
        existing.is_active = True
        existing.autopost_enabled = payload.autopost_enabled
        db.commit()
        db.refresh(existing)
        return {"ok": True, "updated": True, "client": _vk_client_to_out(existing), "vk_profile": info}

    cl = models.VkClient(
        owner_id=1,
        name=payload.name.strip() or auto_name,
        access_token=token,
        target_owner_id=payload.target_owner_id.strip(),
        price_source=payload.price_source,
        markup_percent=payload.markup_percent,
        markup_fixed=payload.markup_fixed,
        round_step=payload.round_step,
        source_ids=list(payload.source_ids or []),
        vk_user_id=vk_uid,
        is_active=True,
        autopost_enabled=payload.autopost_enabled,
    )
    db.add(cl)
    db.commit()
    db.refresh(cl)
    return {"ok": True, "updated": False, "client": _vk_client_to_out(cl), "vk_profile": info}


# ---------- Личный кабинет обычного пользователя (/api/user/*) ----------

from app.api.vk_oauth import require_authenticated  # noqa: E402

user_router = APIRouter(prefix="/api/user")


@user_router.get("/sources")
def user_list_sources(
    ctx: dict = Depends(require_authenticated),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(models.Source)
        .filter(models.Source.is_active.is_(True))
        .order_by(models.Source.id.asc())
        .all()
    )
    return [{"id": s.id, "name": s.name} for s in rows]


@user_router.get("/items")
def user_list_items(
    page: int = 1,
    per_page: int = 15,
    source_id: int | None = None,
    search: str = "",
    ctx: dict = Depends(require_authenticated),
    db: Session = Depends(get_db),
):
    page = max(1, page)
    per_page = max(1, min(per_page, 100))
    cl = ctx["client"]

    q = db.query(models.ParsedItemRecord)

    # Ограничиваем выбранными поставщиками пользователя (если выбраны)
    allowed_sids = list(cl.source_ids or []) if cl else []
    if allowed_sids:
        q = q.filter(models.ParsedItemRecord.source_id.in_(allowed_sids))
    if source_id:
        q = q.filter(models.ParsedItemRecord.source_id == source_id)

    s = search.strip()
    if s:
        like_pat = f"%{s}%"
        q = q.filter(
            or_(
                models.ParsedItemRecord.title.ilike(like_pat),
                models.ParsedItemRecord.text.ilike(like_pat),
            )
        )

    total = q.count()
    pages = max(1, (total + per_page - 1) // per_page)
    if page > pages:
        page = pages

    order_dt = func.coalesce(
        models.ParsedItemRecord.published_at,
        models.ParsedItemRecord.fetched_at,
    )
    rows = (
        q.order_by(order_dt.desc(), models.ParsedItemRecord.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    if cl:
        user_cfg = {
            "price_source": cl.price_source,
            "markup_percent": cl.markup_percent,
            "markup_fixed": cl.markup_fixed,
            "round_step": cl.round_step,
        }
        # Какие товары уже публиковал именно этот пользователь
        posted_map = {
            row[0]: row[1]
            for row in db.query(models.VkPublishLog.item_id, models.VkPublishLog.post_url)
            .filter(models.VkPublishLog.client_id == cl.id, models.VkPublishLog.status == "posted")
            .all()
        }
    else:
        user_cfg = get_vk_post_config()
        posted_map = {}

    items_out = []
    for it in rows:
        out = _item_to_out(it, user_cfg)
        if cl:
            out.vk_post_url = posted_map.get(it.id, "")
        items_out.append(out)

    return {
        "items": items_out,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
    }


@user_router.post("/items/{item_id}/publish-vk")
async def user_publish_item_to_vk(
    item_id: int,
    ctx: dict = Depends(require_authenticated),
    db: Session = Depends(get_db),
):
    """Публикует товар строго на страницу текущего авторизованного пользователя."""
    cl = ctx["client"]
    if not cl:
        raise HTTPException(status_code=400, detail="Сначала войдите через ВКонтакте")

    it = db.query(models.ParsedItemRecord).filter(models.ParsedItemRecord.id == item_id).first()
    if not it:
        raise HTTPException(status_code=404, detail="Товар не найден")

    extracted = extract_product_fields(it.title, it.text)
    if cl.price_source == "wholesale" and extracted.get("wholesale_price") is not None:
        base_p = extracted["wholesale_price"]
    else:
        base_p = it.base_price if it.base_price is not None else extracted.get("base_price")

    final_p = apply_markup(base_p, cl.markup_percent, cl.markup_fixed, cl.round_step)
    msg = format_three_point_post(it.product_name or extracted["product_name"], it.sizes or extracted["sizes"], final_p)
    images = list(it.images_json or [])

    raw_target = str(cl.target_owner_id or "").strip()
    target_owner_id = int(raw_target) if raw_target.lstrip("-").isdigit() else None

    status_val, err_val, post_url = "posted", None, ""
    att_cnt = 0
    try:
        res = await publish_vk_wall_post(cl.access_token, msg, images, target_owner_id)
        post_url = res.get("post_url") or "posted"
        att_cnt = res.get("attachments_count", 0)
    except Exception as exc:
        status_val, err_val = "failed", str(exc)[:1000]

    db.add(models.VkPublishLog(
        item_id=it.id,
        client_id=cl.id,
        client_name=cl.name,
        post_url=post_url,
        status=status_val,
        error=err_val,
    ))
    db.commit()

    if status_val == "failed":
        raise HTTPException(status_code=400, detail=err_val)
    return {"ok": True, "posted": 1, "failed": 0, "attachments_count": att_cnt, "post_url": post_url}


@user_router.get("/logs", response_model=list[schemas.VkPublishLogOut])
def user_list_logs(
    limit: int = 50,
    ctx: dict = Depends(require_authenticated),
    db: Session = Depends(get_db),
):
    cl = ctx["client"]
    if not cl:
        return []
    rows = (
        db.query(models.VkPublishLog)
        .filter(models.VkPublishLog.client_id == cl.id)
        .order_by(models.VkPublishLog.id.desc())
        .limit(min(limit, 200))
        .all()
    )
    return [
        schemas.VkPublishLogOut(
            id=log.id,
            item_id=log.item_id,
            item_title=(log.item.product_name or log.item.title) if log.item else "",
            client_id=log.client_id,
            client_name=log.client_name or "—",
            post_url=log.post_url or "",
            status=log.status,
            error=log.error,
            published_at=log.published_at,
        )
        for log in rows
    ]
