import logging
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession
from app.utils.deployment_state_machine.deployment_state_machine import DeploymentState, VALID_TRANSITIONS

logger = logging.getLogger(__name__)


class DeploymentStateMachine:
    def __init__(self, db_session, deployment_history_record):
        self.db = db_session
        self.record  = deployment_history_record

    def transition_to(self, target_state: DeploymentState, message: str | None = None) -> None:
        current = DeploymentState(self.record.status)
        
        # Validation Check: Kya current state se target state me jaana allowed hai?
        allowed_targets = VALID_TRANSITIONS.get(current, [])
        if target_state not in allowed_targets:
            raise ValueError(
                f"Invalid transition: Cannot move deployment from '{current}' to '{target_state}'."
            )
        # Update Database Record
        self.record.status = target_state.value
        self.record.last_completed_stage = current.value
        if target_state == DeploymentState.SUCCEEDED:
            self.record.completed_at = datetime.now(timezone.utc)
            
        if message:
            # Append log directly or to metadata
            logs = self.record.runtime_metadata.get("deployment_logs", [])
            logs.append(f"[{datetime.now(timezone.utc).isoformat()}] [{target_state.value}] {message}")
            self.record.runtime_metadata["deployment_logs"] = logs
        # Commit each transition step instantly to make it resilient to server crashes
        self.db.commit()
        logger.info(f"Deployment {self.record.id} transitioned to: {target_state.value}")
        
    def fail(self, error_message: str) -> None:
        """Helper to transition to FAILED state and clean up resource leakage."""
        self.record.status = DeploymentState.FAILED.value
        self.record.last_error = error_message
        self.record.completed_at = datetime.now(timezone.utc)
        self.db.commit()