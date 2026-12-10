import logging
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

from app.api.routes import public_router, router as api_router, user_router
from app.api.vk_oauth import auth_router, get_auth_context, require_admin, require_authenticated
from app.config import settings
from app.core.scheduler import load_all_jobs, scheduler
from app.database import init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)

WEB_DIR = Path(__file__).parent / "web"
security = HTTPBasic(auto_error=False)


def verify_optional_auth(credentials: HTTPBasicCredentials | None = Depends(security)):
    """Если в .env задан ADMIN_PASSWORD — защищает панель и API базовой авторизацией."""
    if not settings.admin_password:
        return True
    if not credentials or not secrets.compare_digest(credentials.password, settings.admin_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Требуется авторизация",
            headers={"WWW-Authenticate": "Basic"},
        )
    return True


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    load_all_jobs()
    scheduler.start()
    try:
        yield
    finally:
        scheduler.shutdown(wait=False)


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    lifespan=lifespan,
)

app.include_router(api_router, dependencies=[Depends(verify_optional_auth), Depends(require_admin)])
app.include_router(user_router, dependencies=[Depends(require_authenticated)])
app.include_router(public_router)
app.include_router(auth_router)


@app.get("/", include_in_schema=False)
def serve_dashboard(
    authorized: bool = Depends(verify_optional_auth),
    ctx: dict = Depends(get_auth_context),
):
    if not ctx["authenticated"]:
        return RedirectResponse(url="/connect")
    return FileResponse(WEB_DIR / "index.html")


@app.get("/connect", include_in_schema=False)
def serve_client_connect():
    return FileResponse(WEB_DIR / "connect.html")
