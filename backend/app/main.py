from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from app.admin.router import router as admin_router
from app.ai.router import router as ai_router
from app.api_tokens.router import router as api_tokens_router
from app.app_settings.router import router as app_settings_router
from app.auth.router import router as auth_router
from app.backup.router import router as backup_router
from app.core.config import settings
from app.frontend_static import mount_frontend_static
from app.google_calendar.router import router as google_calendar_router
from app.google_calendar.worker import start_google_sync_worker
from app.health.router import router as health_router
from app.mcp.oauth_router import router as mcp_oauth_router
from app.mcp.router import router as mcp_router
from app.task_lists.router import router as task_lists_router
from app.tasks.notifications import start_notification_worker
from app.tasks.router import router as tasks_router


def create_app(
    *,
    start_worker: bool = True,
    frontend_dist_dir: str | Path | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        workers: list[tuple] = []
        if start_worker:
            workers.append(start_notification_worker())
            if settings.enable_google_sync_worker:
                workers.append(start_google_sync_worker())
        yield
        for stop_event, _ in workers:
            stop_event.set()
        for _, worker_thread in workers:
            worker_thread.join(timeout=5)

    app = FastAPI(title="Calendar API", version="0.1.0", lifespan=lifespan)

    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_frontend_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(admin_router)
    app.include_router(ai_router)
    app.include_router(api_tokens_router)
    app.include_router(app_settings_router)
    app.include_router(auth_router)
    app.include_router(backup_router)
    app.include_router(google_calendar_router)
    app.include_router(health_router)
    if settings.mcp_enabled:
        app.include_router(mcp_oauth_router)
        app.include_router(mcp_router)
    app.include_router(task_lists_router)
    app.include_router(tasks_router)

    resolved_dist_dir = (
        frontend_dist_dir if frontend_dist_dir is not None else settings.frontend_dist_dir
    )
    if resolved_dist_dir:
        mount_frontend_static(app, resolved_dist_dir)

    return app


app = create_app()
