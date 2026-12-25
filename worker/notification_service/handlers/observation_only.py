import logging

from ..common.events import BaseEvent
from ..common.router import router


logger = logging.getLogger(__name__)


async def handle_observation_only(event: BaseEvent) -> None:
    """Acknowledge governed event contracts without creating or sending email."""
    logger.info("Observed governed event contract: ID=%s Type=%s", event.event_id, event.event_type)


for _event_name in (
    "work.item.assigned",
    "work.approval.requested",
    "work.approval.decided",
    "website.release.deployed",
    "website.release.failed",
    "website.release.rolled_back",
):
    router.register(_event_name, handle_observation_only)
