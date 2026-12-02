"""
FinSight AI — Main FastAPI Application

This is the entry point for the entire backend. It:
1. Creates the FastAPI application instance
2. Registers all API routers (auth, documents, jobs, reports, chat, admin, superadmin)
3. Configures CORS middleware (allows the React frontend to call the API)
4. Adds Prometheus metrics instrumentation
5. Adds rate limiting (slowapi)
6. Runs startup tasks (MinIO bucket creation)
7. Provides a health check endpoint

To run locally:
    uvicorn backend.app.main:app --reload --port 8000

Then visit:
    http://localhost:8000/docs  — Swagger UI (interactive API docs)
    http://localhost:8000/redoc — ReDoc (alternative API docs)
"""

from contextlib import asynccontextmanager
import asyncio
import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from backend.app.api.admin import router as admin_router
from backend.app.api.auth import router as auth_router
from backend.app.api.chat import router as chat_router
from backend.app.api.documents import router as documents_router
from backend.app.api.jobs import router as jobs_router
from backend.app.api.reports import router as reports_router
from backend.app.api.superadmin import router as superadmin_router
from backend.app.config import get_settings
from backend.app.dependencies.rate_limit import limiter


# ── Startup and Shutdown Events ───────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Runs when the application starts up and shuts down.

    Startup:
    - Ensure MinIO bucket exists (creates it if missing)

    Shutdown:
    - Clean up any open connections
    """
    # ── STARTUP ──
    settings = get_settings()
    print(f"Starting FinSight AI in {settings.APP_ENV} mode...")

    # Ensure the document bucket exists (MinIO locally, Amazon S3 on AWS)
    try:
        from backend.app.services.storage_service import ensure_bucket_exists, bucket_name, using_aws_s3
        ensure_bucket_exists()
        print(f"Storage bucket verified: {bucket_name()} ({'Amazon S3' if using_aws_s3() else 'MinIO'}).")
    except Exception as e:
        print(f"Warning: storage bucket check failed: {e}")
        print("Document upload will fail until storage is reachable.")

    print("FinSight AI is ready!")
    print(f"  Swagger UI: http://localhost:8000/docs")
    print(f"  ReDoc:      http://localhost:8000/redoc")

    # Start background task to update queue depth metric every 15 seconds
    async def _queue_depth_updater():
        while True:
            try:
                from backend.app.core.metrics import update_queue_depth
                update_queue_depth()
            except Exception:
                pass
            await asyncio.sleep(15)

    queue_task = asyncio.create_task(_queue_depth_updater())

    yield  # App is now running and serving requests

    # Cancel background task on shutdown
    queue_task.cancel()


    # ── SHUTDOWN ──
    print("Shutting down FinSight AI...")


# ── Create FastAPI App ────────────────────────────────────────────

app = FastAPI(
    title="FinSight AI",
    description=(
        "Financial Document Intelligence & Credit Risk Advisory Platform. "
        "Upload financial PDFs and receive AI-powered credit risk analysis "
        "with ratio extraction, sentiment analysis, breach detection, "
        "ML risk scoring with SHAP explainability, and RAG-powered chat."
    ),
    version="1.0.0",
    lifespan=lifespan,
    # Behind nginx the API lives under /api (prefix stripped by nginx);
    # root_path makes /api/docs load /api/openapi.json correctly.
    root_path=os.getenv("API_ROOT_PATH", ""),
    docs_url="/docs",      # Swagger UI
    redoc_url="/redoc",    # ReDoc
)


# ── Rate Limiting ─────────────────────────────────────────────────
# Attach the limiter to the app so it can access request state.
# The actual rate limits are applied per-endpoint using decorators.

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# ── CORS Middleware ───────────────────────────────────────────────
# This allows the React frontend (running on localhost:5173 during
# development) to make API calls to the FastAPI backend (localhost:8000).
# Without CORS, the browser would block these cross-origin requests.

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",   # Vite dev server (React)
        "http://localhost:3000",   # Alternative React port
        "http://localhost:8000",   # Same origin (dev)
        "http://localhost",        # Nginx Docker (port 80)
        "http://localhost:80",     # Nginx Docker explicit
    ],
    allow_credentials=True,        # Allow cookies (for refresh tokens)
    allow_methods=["*"],           # Allow all HTTP methods
    allow_headers=["*"],           # Allow all headers (including Authorization)
)


# ── Prometheus Metrics ────────────────────────────────────────────
# This automatically instruments ALL endpoints with:
# - Request count per endpoint
# - Request latency histogram per endpoint
# - Response size per endpoint
# Metrics are available at GET /metrics

Instrumentator().instrument(app).expose(app)


# ── Register API Routers ──────────────────────────────────────────
# Each router handles a group of related endpoints.
# The prefix from each router (e.g., "/auth", "/documents") is
# combined with the individual route paths.

app.include_router(auth_router)          # /auth/*
app.include_router(documents_router)     # /documents/*
app.include_router(jobs_router)          # /jobs/*
app.include_router(reports_router)       # /reports/*
app.include_router(chat_router)          # /chat/*
app.include_router(admin_router)         # /admin/*
app.include_router(superadmin_router)    # /superadmin/*


# ── Health Check ──────────────────────────────────────────────────

@app.get("/health", tags=["System"])
async def health_check():
    """
    Simple health check endpoint.

    Used by:
    - Docker health checks to verify the container is running
    - Kubernetes liveness probes
    - Load balancers to check if the server is responding
    - Monitoring systems to detect downtime
    """
    return {
        "status": "healthy",
        "service": "finsight-ai",
        "version": "1.0.0",
    }