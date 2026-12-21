import math
import os
from contextlib import asynccontextmanager
import redis
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from src.backend.agents.analyzer import (
    ContractAnalysisEngine,
    ContractNotFoundError,
    PolicyNotFoundError,
    ThreadAlreadyFinalizedError,
)
from src.backend.agents.checkpointer import (
    CheckpointCorruptedError,
    CheckpointStoreError,
    create_postgres_checkpointer,
)
from src.backend.app.config import settings
from src.backend.app.routes.contracts import router as contracts_router
from src.backend.app.routes.metrics import router as metrics_router
from src.backend.app.routes.policies import router as policies_router
from src.backend.app.services.circuit_breaker import CircuitOpenError
from src.backend.app.services.storage import check_r2_health
from src.backend.app.utils.db import close_db_pool, get_db_connection, init_db_pool, release_db_connection
from src.backend.app.utils.logging import logger
from src.backend.app.utils.metrics import http_requests_total


def _check_postgres() -> bool:
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute("SELECT 1;")
            cur.fetchone()
        return True
    except Exception:
        return False
    finally:
        if conn is not None:
            release_db_connection(conn)


def _check_redis() -> bool:
    try:
        client = redis.Redis(
            host=settings.redis_host,
            port=settings.redis_port,
            password=settings.redis_password or None,
            socket_connect_timeout=2,
            socket_timeout=2,
        )
        return bool(client.ping())
    except Exception:
        return False


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Starting Docusage API application...")
    checkpointer = None
    app.state.analysis_engine = None
    if os.getenv("DOCUSAGE_ENV") != "test":
        init_db_pool()
        try:
            checkpointer = create_postgres_checkpointer()
            app.state.analysis_engine = ContractAnalysisEngine(checkpointer=checkpointer)
        except CheckpointStoreError as exc:
            logger.error("Failed to initialize persistent analysis checkpointer: %s", exc)
    yield
    logger.info("Shutting down Docusage API and releasing database connections...")
    if checkpointer is not None and hasattr(checkpointer, "close"):
        checkpointer.close()
    close_db_pool()

app = FastAPI(
    title="Docusage API",
    description="Intelligent Contract Analysis & Policy Compliance Engine",
    version="0.1.0",
    lifespan=lifespan
)


@app.exception_handler(CircuitOpenError)
async def circuit_open_error_handler(_request: Request, exc: CircuitOpenError):
    retry_after = max(1, math.ceil(exc.retry_after_seconds))
    return JSONResponse(
        status_code=503,
        content={
            "detail": str(exc),
            "error_code": exc.error_code,
            "dependency": exc.dependency,
            "retry_after_seconds": exc.retry_after_seconds,
        },
        headers={"Retry-After": str(retry_after)},
    )


@app.exception_handler(CheckpointStoreError)
async def checkpoint_store_error_handler(_request: Request, exc: CheckpointStoreError):
    return JSONResponse(
        status_code=503,
        content={"detail": str(exc)},
        headers={"Retry-After": "5"},
    )


@app.exception_handler(CheckpointCorruptedError)
async def checkpoint_corrupted_error_handler(_request: Request, exc: CheckpointCorruptedError):
    return JSONResponse(
        status_code=500,
        content={"detail": "Checkpoint data is corrupted"},
    )


@app.exception_handler(ThreadAlreadyFinalizedError)
async def thread_already_finalized_handler(_request: Request, exc: ThreadAlreadyFinalizedError):
    return JSONResponse(
        status_code=409,
        content={"detail": str(exc)},
    )


@app.exception_handler(ContractNotFoundError)
async def contract_not_found_handler(_request: Request, exc: ContractNotFoundError):
    return JSONResponse(
        status_code=404,
        content={"detail": str(exc)},
    )


@app.exception_handler(PolicyNotFoundError)
async def policy_not_found_handler(_request: Request, exc: PolicyNotFoundError):
    return JSONResponse(
        status_code=404,
        content={"detail": str(exc)},
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(
        "Unhandled exception on %s %s", request.method, request.url.path, exc_info=exc
    )
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error"},
    )

class PrometheusMetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        try:
            response = await call_next(request)
        except Exception as exc:
            response = await unhandled_exception_handler(request, exc)
        try:
            route = request.scope.get("route")
            endpoint = route.path if route and hasattr(route, "path") else "unmatched"
            http_requests_total.labels(
                method=request.method,
                endpoint=endpoint,
                status=str(response.status_code)
            ).inc()
        except Exception:
            pass
        return response

app.add_middleware(PrometheusMetricsMiddleware)

cors_origins_env = os.getenv("CORS_ORIGINS")
cors_origins = [o.strip() for o in cors_origins_env.split(",") if o.strip()] if cors_origins_env else [
    "http://localhost:3000",
    "http://127.0.0.1:3000"
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from src.backend.app.routes.settings import router as settings_router
from src.backend.app.routes.auth import router as auth_router
from src.backend.app.routes.admin import router as admin_router
from src.backend.app.routes.orgs import router as orgs_router

app.include_router(auth_router, prefix="/auth", tags=["auth"])
app.include_router(admin_router, prefix="/admin", tags=["admin"])
app.include_router(orgs_router, tags=["orgs"])
app.include_router(contracts_router, prefix="/contracts", tags=["contracts"])
app.include_router(metrics_router)
app.include_router(policies_router, prefix="/policies", tags=["policies"])
app.include_router(settings_router, prefix="/settings", tags=["settings"])

@app.get("/health", tags=["system"])
async def health_check():
    return {"status": "healthy", "service": "docusage"}

@app.get("/health/ready", tags=["system"])
async def readiness_check():
    pg_ok = _check_postgres()
    redis_ok = _check_redis()
    checks = {
        "postgres": "ok" if pg_ok else "error",
        "redis": "ok" if redis_ok else "error",
    }
    storage_required = (
        settings.environment.strip().lower() == "production"
        and settings.storage_backend.strip().lower() == "r2"
        and not settings.r2_fallback_enabled
    )
    storage_ok = True
    if storage_required:
        storage_ok = check_r2_health()
        checks["storage"] = "ok" if storage_ok else "error"
    if not (pg_ok and redis_ok and storage_ok):
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "checks": checks},
        )
    return {"status": "ready", "checks": checks}

@app.get("/", tags=["system"])
async def root():
    return {"message": "Welcome to Docusage API", "docs_url": "/docs"}
