import logging
from typing import Any, Dict, List
from app.utils.deployment_logs.log_formatter import format_log
logger = logging.getLogger(__name__)



ACTIVE_DEPLOYMENT_LOGS: Dict[str, List[Dict[str, Any]]] = {}

def start_deployment_logging(deployment_id:str) -> None :
    ACTIVE_DEPLOYMENT_LOGS[deployment_id] = []
    logger.info(f"Initialized in-memory log buffer for deployment: {deployment_id}")

def append_log(
    deployment_id:str,
    message:str,
    stage: str = "general",
    level: str = "INFO"
)-> None:
    formatted = format_log(
        deployment_id=deployment_id,
        message=message,
        stage=stage,
        level=level
    )
    if deployment_id in ACTIVE_DEPLOYMENT_LOGS:
        ACTIVE_DEPLOYMENT_LOGS[deployment_id].append(formatted)
        logger.debug(f"Appended log to buffer for deployment {deployment_id}")
    else:
        ACTIVE_DEPLOYMENT_LOGS[deployment_id] = [formatted]

    # Standard Python application logging (for terminal/file logs)
    log_msg = f"[{deployment_id}] [{stage}] [{level}] {message}"
    if level == "ERROR":
        logger.error(log_msg)
    elif level == "WARNING":
        logger.warning(log_msg)
    else:
        logger.info(log_msg)

def get_active_logs(deployment_id: str, start_index: int = 0) -> List[Dict[str, Any]]:
    """Returns new logs from memory since start_index (useful for live streaming/SSE)."""
    logs = ACTIVE_DEPLOYMENT_LOGS.get(deployment_id, [])
    if start_index >= len(logs):
        return []
    return logs[start_index:]

def flush_deployment_logs(deployment_id: str) -> List[Dict[str, Any]]:
    """Retrieves all logs for archival, then clears the memory buffer."""
    logs = ACTIVE_DEPLOYMENT_LOGS.pop(deployment_id, [])
    logger.info(f"Flushed and cleared log buffer for deployment: {deployment_id}")
    return logs