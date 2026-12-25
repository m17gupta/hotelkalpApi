import re
from collections.abc import Sequence

from app.core.config import get_settings
from app.services.errors import ValidationError


_KNOWN_SYNTHETIC_AGENCY_NAMES = {
    "audience agency",
    "dispatch agency",
    "email test agency",
    "event agency",
    "rule agency",
}
_KNOWN_SYNTHETIC_TENANT_NAMES = {
    "audience business",
    "dispatch business",
    "email test business",
    "event business",
    "other business",
    "rule business",
}
_PLACEHOLDER_OWNER_USER_IDS = {"owner"}
_RANDOM_FIXTURE_SLUG_RE = re.compile(r"^(agency|tenant|other)-[0-9a-f]{8}$")


def normalize_guard_value(value: str | None) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def fixture_guard_enabled() -> bool:
    settings = get_settings()
    return settings.env not in {"test", "testing"} and not settings.allow_synthetic_platform_fixtures


def looks_like_random_fixture_slug(slug: str) -> bool:
    return bool(_RANDOM_FIXTURE_SLUG_RE.fullmatch(normalize_guard_value(slug)))


def assert_allowed_agency_seed(*, slug: str, name: str, owner_user_id: str) -> None:
    if not fixture_guard_enabled():
        return
    if (
        normalize_guard_value(name) in _KNOWN_SYNTHETIC_AGENCY_NAMES
        and normalize_guard_value(owner_user_id) in _PLACEHOLDER_OWNER_USER_IDS
        and looks_like_random_fixture_slug(slug)
    ):
        raise ValidationError(
            "Synthetic fixture agency creation is blocked in this environment. "
            "Use an isolated test profile or set "
            "KALPZERO_ALLOW_SYNTHETIC_PLATFORM_FIXTURES=1 if this seed is intentional."
        )


def assert_allowed_tenant_seed(
    *,
    slug: str,
    display_name: str,
    business_type: str | None,
    feature_flags: Sequence[str] | None,
    admin_email: str | None,
) -> None:
    if not fixture_guard_enabled():
        return
    normalized_flags = [normalize_guard_value(flag) for flag in feature_flags or []]
    if (
        normalize_guard_value(display_name) in _KNOWN_SYNTHETIC_TENANT_NAMES
        and looks_like_random_fixture_slug(slug)
        and not normalize_guard_value(business_type)
        and not normalize_guard_value(admin_email)
        and not any(normalized_flags)
    ):
        raise ValidationError(
            "Synthetic fixture tenant creation is blocked in this environment. "
            "Use an isolated test profile or set "
            "KALPZERO_ALLOW_SYNTHETIC_PLATFORM_FIXTURES=1 if this seed is intentional."
        )
