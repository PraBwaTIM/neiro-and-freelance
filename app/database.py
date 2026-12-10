from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import settings

connect_args = {"check_same_thread": False} if settings.database_url.startswith("sqlite") else {}

engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    future=True,
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    from app import models  # noqa: F401
    Base.metadata.create_all(bind=engine)

    # Мягкая миграция новых колонок в существующей SQLite-базе
    if settings.database_url.startswith("sqlite"):
        with engine.begin() as conn:
            cols = {row[1] for row in conn.execute(text("PRAGMA table_info(parsed_items)")).fetchall()}
            migrations = {
                "images_json": "TEXT NOT NULL DEFAULT '[]'",
                "product_name": "VARCHAR(255) NOT NULL DEFAULT ''",
                "sizes": "VARCHAR(255) NOT NULL DEFAULT ''",
                "base_price": "INTEGER",
                "vk_post_url": "VARCHAR(500) NOT NULL DEFAULT ''",
            }
            for col_name, col_def in migrations.items():
                if col_name not in cols:
                    conn.execute(text(f"ALTER TABLE parsed_items ADD COLUMN {col_name} {col_def}"))

            vk_cols = {row[1] for row in conn.execute(text("PRAGMA table_info(vk_clients)")).fetchall()}
            vk_migrations = {
                "source_ids": "TEXT NOT NULL DEFAULT '[]'",
                "vk_user_id": "VARCHAR(64) NOT NULL DEFAULT ''",
                "role": "VARCHAR(32) NOT NULL DEFAULT 'user'",
            }
            for col_name, col_def in vk_migrations.items():
                if col_name not in vk_cols:
                    conn.execute(text(f"ALTER TABLE vk_clients ADD COLUMN {col_name} {col_def}"))
            # Назначаем владельца (456928691) суперадмином, если ещё не назначен
            conn.execute(text("UPDATE vk_clients SET role = 'admin' WHERE vk_user_id = '456928691'"))

    # Создаём дефолтного владельца (для личного использования;
    # при коммерциализации сюда добавляются реальные пользователи и тарифы)
    db = SessionLocal()
    try:
        owner = db.query(models.User).filter(models.User.username == "admin").first()
        if not owner:
            owner = models.User(
                username="admin",
                email="admin@local",
                plan="pro",
                max_sources=100,
                is_active=True,
            )
            db.add(owner)
            db.commit()
    finally:
        db.close()
