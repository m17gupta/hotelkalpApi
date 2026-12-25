from datetime import datetime, UTC
from fastapi import APIRouter
from app.core.config import get_settings
from app.db.mongo import get_runtime_motor_database

router = APIRouter(prefix="/health", tags=["kalp-hotel - Health"])


@router.get("")
async def health_check():
    try:
        db = get_runtime_motor_database(get_settings())
        await db.command("ping")
        db_status = "connected"
    except Exception:
        db_status = "disconnected"

    return {
        "status": "ok",
        "timestamp": datetime.now(UTC).isoformat(),
        "database": db_status,
    }
