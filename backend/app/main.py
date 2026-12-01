import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.core.body_limit import BodyLimitMiddleware
from app.core.config import get_settings
from app.core.error_handlers import register_exception_handlers
from app.services.providers.factory import warm_up_providers
from app.services.tracing import get_tracer, shutdown_tracing
from app.workers.ingestion_worker import build_ingestion_worker

# Multipart boundaries and headers around the file.
_MULTIPART_OVERHEAD_BYTES = 64 * 1024


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    # Built here so concurrent first requests can't each start one.
    await asyncio.to_thread(get_tracer, settings)
    await asyncio.to_thread(warm_up_providers, settings)
    worker = build_ingestion_worker(settings) if settings.ingestion_worker_enabled else None
    if worker is not None:
        worker.start()
    try:
        yield
    finally:
        if worker is not None:
            await worker.stop()
        await shutdown_tracing(settings)


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(title=settings.app_name, lifespan=lifespan)

    app.add_middleware(
        BodyLimitMiddleware, max_bytes=settings.upload_max_bytes + _MULTIPART_OVERHEAD_BYTES
    )
    # Added last so it is outermost: browsers can only read a refusal that has CORS headers.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin.rstrip("/") for origin in settings.cors_origins],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    register_exception_handlers(app)
    app.include_router(api_router, prefix=settings.api_v1_prefix)

    return app


app = create_app()
