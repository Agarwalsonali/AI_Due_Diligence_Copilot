from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.config import settings
from app.core.logging import configure_logging, get_logger, RequestIDMiddleware
from app.core.rate_limit import limiter
from app.core.upload_limits import UploadSizeLimitMiddleware
from app.database.database import get_db, init_db
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

logger = get_logger("main")

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Configure logging
    configure_logging()
    
    # Initialize DB
    await init_db()
    
    # Fail startup on vector configuration errors; collection dimension
    # mismatches are intentionally non-destructive and require an explicit reindex.
    from app.rag.vector_store import get_vector_store
    get_vector_store()

    yield

app = FastAPI(
    title="AI Due Diligence Copilot API",
    description="Backend API for AI Due Diligence Copilot",
    version="1.0.0",
    lifespan=lifespan,
    redirect_slashes=True,
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# Inner middleware first, CORS last (so it wraps everything)
app.add_middleware(RequestIDMiddleware)
app.add_middleware(
    UploadSizeLimitMiddleware,
    max_request_bytes=settings.MAX_FILE_SIZE_MB * 1024 * 1024 + 128 * 1024,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in settings.CORS_ORIGINS.split(",")],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

# Register routers
from app.api.auth import router as auth_router
from app.api.companies import router as companies_router
from app.api.documents import router as documents_router
from app.api.chat import router as chat_router
from app.api.analysis import router as analysis_router
from app.api.reports import router as reports_router

app.include_router(auth_router)
app.include_router(companies_router)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(analysis_router)
app.include_router(reports_router)

@app.get("/health", tags=["Health"])
@app.get("/api/health", tags=["Health"])
async def health_check(db: AsyncSession = Depends(get_db)):
    await db.execute(text("SELECT 1"))
    return {"status": "ok", "message": "Service is running"}

@app.get("/.well-known/appspecific/com.chrome.devtools.json", include_in_schema=False)
async def chrome_devtools_well_known():
    """Chrome/DevTools probes this path for workspace discovery.

    Answer with an empty (valid) payload instead of 404 so the probe
    doesn't show up as an error in logs/preview.
    """
    return {"applications": {}}
