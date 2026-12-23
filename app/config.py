"""Application configuration loaded from environment variables."""
from __future__ import annotations

import os
import secrets


def _normalize_database_url(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://") :]
    return url


DATABASE_URL: str = _normalize_database_url(
    os.getenv("DATABASE_URL", "sqlite:///./scopelock.db")
)

# In production set SECRET_KEY in env so sessions persist across restarts.
SECRET_KEY: str = os.getenv("SECRET_KEY") or secrets.token_urlsafe(32)

# Optional canonical base URL (e.g. https://scopelock.onrender.com).
# When unset, URLs are derived from the incoming HTTP request.
BASE_URL: str = os.getenv("BASE_URL", "").rstrip("/")

PORT: int = int(os.getenv("PORT", "8000"))

SESSION_COOKIE_NAME: str = "scopelock_session"
SESSION_MAX_AGE_SECONDS: int = 60 * 60 * 24 * 14  # 14 days
COOKIE_SECURE: bool = os.getenv("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")

DEMO_EMAIL: str = "demo@scopelock.app"
DEMO_PASSWORD: str = "Demo@12345"

PUBLIC_RATE_LIMIT_MAX: int = int(os.getenv("PUBLIC_RATE_LIMIT_MAX", "10"))
PUBLIC_RATE_LIMIT_WINDOW: int = int(os.getenv("PUBLIC_RATE_LIMIT_WINDOW", "60"))
