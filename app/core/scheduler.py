import logging
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.core.pipeline import run_source
from app.database import SessionLocal
from app import models

logger = logging.getLogger("omniparser.scheduler")

scheduler = AsyncIOScheduler()


def sync_source_job(source: models.Source) -> None:
    job_id = f"source_{source.id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)

    if source.is_active:
        scheduler.add_job(
            run_source,
            trigger="interval",
            minutes=max(1, int(source.interval_minutes or 10)),
            args=[source.id],
            id=job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        logger.info("Scheduled source #%s (%s) every %s min", source.id, source.name, source.interval_minutes)


def remove_source_job(source_id: int) -> None:
    job_id = f"source_{source_id}"
    if scheduler.get_job(job_id):
        scheduler.remove_job(job_id)


def load_all_jobs() -> None:
    db = SessionLocal()
    try:
        sources = db.query(models.Source).filter(models.Source.is_active.is_(True)).all()
        for src in sources:
            sync_source_job(src)
    finally:
        db.close()
