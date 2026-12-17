from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    account,
    audit_api,
    auth,
    clickhouse,
    employees,
    environments,
    health,
    kafka_api,
    mfa,
    migrations_api,
    monitoring_api,
    postgres,
    redis_api,
    retention_api,
    settings_api,
    setup_api,
    sql_api,
    transfers_api,
)
from app.core.config import Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.metrics import MetricsMiddleware
from app.core.metrics import router as metrics_router
from app.core.middleware import (
    BodySizeLimitMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    docs = settings.env == "dev"
    app = FastAPI(
        title="DataCore API",
        version="0.1.0",
        docs_url="/api/docs" if docs else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if docs else None,
    )
    app.state.settings = settings

    api = APIRouter(prefix="/api")
    api.include_router(health.router)
    api.include_router(auth.router)
    api.include_router(setup_api.router)
    api.include_router(mfa.router)
    api.include_router(account.router)
    api.include_router(employees.router)
    api.include_router(environments.router)
    api.include_router(postgres.router)
    api.include_router(clickhouse.router)
    api.include_router(redis_api.router)
    api.include_router(kafka_api.router)
    api.include_router(sql_api.router)
    api.include_router(transfers_api.router)
    api.include_router(migrations_api.router)
    api.include_router(retention_api.router)
    api.include_router(monitoring_api.router)
    api.include_router(audit_api.router)
    api.include_router(settings_api.router)
    app.include_router(api)
    app.include_router(metrics_router)
    install_error_handlers(app)

    # Added in reverse: the last one added runs first.
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["content-type", "x-csrf-token", "x-request-id"],
        )
    app.add_middleware(BodySizeLimitMiddleware, max_bytes=settings.max_request_bytes)
    app.add_middleware(SecurityHeadersMiddleware, hsts=settings.hsts_enabled)
    app.add_middleware(MetricsMiddleware)
    app.add_middleware(RequestIdMiddleware)
    return app


def app() -> FastAPI:  # uvicorn --factory app.main:app
    return create_app()
