"""DermaScan FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.core.config import get_settings
from app.routers import auth, history, items, ml, users
from app.services import history_service

settings = get_settings()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Ensure history upload directory exists when the API boots."""
    try:
        history_service.ensure_upload_root()
    except history_service.HistoryStorageError:
        # Boot anyway; POST /history will return a clear 500 until disk is fixed.
        pass
    yield


app = FastAPI(
    lifespan=lifespan,
    title=settings.app_name,
    description=(
        "DermaScan backend API for facial skin-condition analysis. "
        "Public: POST /auth/login, POST /auth/register, POST /auth/verify-email, "
        "POST /auth/resend-verification, POST /auth/google, GET /health. "
        "Protected routes require Authorization: Bearer <access_token> "
        "(Authorize in Swagger). /users/me reads and updates the caller's profile. "
        "POST /ml/predict runs the configured acne severity model (default: Classical PCVK V3 + Clear-Skin Gate) on 1-3 face photos and returns a severity level (0-4). "
        "POST /history saves a completed scan (photos + interview) and queues LLM recommendations. "
        "Items is a placeholder."
    ),
    openapi_tags=[
        {
            "name": "auth",
            "description": (
                "Public login/register/verify-email/Google. Password sign-up sends an "
                "OTP; JWT is issued after verify-email (or Google)."
            ),
        },
        {
            "name": "users",
            "description": "Protected. Current user profile (GET/PATCH /users/me) and router status.",
        },
        {
            "name": "history",
            "description": (
                "Protected. Persist and list face-scan history with local photo storage "
                "and async LLM-generated skincare recommendations."
            ),
        },
        {
            "name": "items",
            "description": "Protected. Placeholder status endpoint only.",
        },
        {
            "name": "ml",
            "description": (
                "Protected. Acne severity prediction with Classical PCVK V3 + Clear-Skin Gate "
                "(classes IGA0-IGA4 mapped to severity levels 0-4; legacy TFLite models remain supported via ML_MODEL_PATH)."
            ),
        },
        {"name": "system", "description": "Public service health (no auth)."},
    ],
    debug=settings.debug,
)

app.include_router(auth.router)
app.include_router(users.router)
app.include_router(history.router)
app.include_router(items.router)
app.include_router(ml.router)


@app.get("/health", tags=["system"])
def health() -> dict[str, str]:
    """Lightweight health check independent of external services."""
    return {
        "status": "ok",
        "service": "dermascan-backend",
    }
