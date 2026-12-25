"""Optional, explicitly recorded visit purpose; never inferred from other data."""
from typing import Literal

VisitPurpose = Literal['business', 'leisure', 'family_visit', 'event', 'conference', 'transit', 'other']
VISIT_PURPOSE_NAMES = {
    'business': 'Business', 'leisure': 'Leisure', 'family_visit': 'Family visit',
    'event': 'Event', 'conference': 'Conference', 'transit': 'Transit', 'other': 'Other',
}
