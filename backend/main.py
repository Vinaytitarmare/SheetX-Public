from dotenv import load_dotenv
load_dotenv()

import logging
import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from api.auth import auth_router
from api.routes import router as api_router
from api.chat import chat_router
from api.security import get_client_ip, get_db, rate_limiter

logger = logging.getLogger("sheetx.main")

app = FastAPI(title="SheetX API")

# Configure CORS using explicit allowlist (required for HttpOnly auth cookies)
allowed_origins_env = os.getenv("ALLOWED_ORIGINS", "")
origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
    "http://localhost:5175",
    "http://127.0.0.1:5175",
]

if allowed_origins_env:
    extra_origins = [
        o.strip().rstrip("/")
        for o in allowed_origins_env.split(",")
        if o.strip() and o.strip() != "*"
    ]
    for origin in extra_origins:
        if origin not in origins:
            origins.append(origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


app.include_router(auth_router, prefix="/api")
app.include_router(api_router, prefix="/api")
app.include_router(chat_router, prefix="/api")

@app.get("/")
def read_root():
    return {"message": "Welcome to SheetX API"}


@app.get("/health")
def health_check(request: Request):
    """Lightweight health check that verifies both backend and Supabase DB connectivity (for cron keep-alive)."""
    rate_limiter.check("health", f"ip:{get_client_ip(request)}", max_requests=30, window_seconds=60)
    try:
        get_db().table("sheets_metadata").select("id").limit(1).execute()
        return {"status": "ok", "backend": "up", "database": "up"}
    except Exception as exc:
        logger.warning("Health check DB ping failed: %s", exc)
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "backend": "up", "database": "down"},
        )
