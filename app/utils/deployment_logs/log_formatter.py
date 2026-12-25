# app/utils/deployment_logs/log_formatter.py

from datetime import datetime, timezone
from typing import Any

def format_log(deployment_id:str,message: str, stage: str = "general", level: str = "INFO") -> dict[str, Any]:
    return {
        "deployment_id": deployment_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "stage": stage,
        "level": level,
        "message": message
    }
