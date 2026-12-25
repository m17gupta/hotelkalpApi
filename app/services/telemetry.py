from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import TelemetryBudgetModel, TelemetryOutboxModel

logger = logging.getLogger(__name__)

EVENT_REGISTRY = frozenset({
    "telemetry_connection_test",
    "onboarding_started", "onboarding_stage_completed", "onboarding_validation_failed",
    "onboarding_submitted", "business_provisioning_completed", "business_provisioning_failed",
    "release_deployed", "release_failed", "engineering_delivery_summary",
    "vertical_catalog_snapshot", "telemetry_health_summary",
    "capability_activated", "capability_deactivated", "capability_first_used",
    "capability_outcome_completed", "release_rolled_back", "telemetry_delivery_health",
})
DEVELOPMENT_ONLY_EVENTS = frozenset({
    "telemetry_connection_test", "vertical_catalog_snapshot", "engineering_delivery_summary",
    "telemetry_health_summary", "onboarding_started", "onboarding_stage_completed",
    "onboarding_validation_failed",
})
PRODUCTION_EVENTS = EVENT_REGISTRY.difference(DEVELOPMENT_ONLY_EVENTS).difference({"release_failed"})
FORBIDDEN_FIELDS = frozenset({
    "email", "phone", "name", "password", "token", "secret", "credential", "prompt",
    "form", "content", "customer", "payment", "card", "address", "ip", "user_agent",
})
PROFILE_DEFAULTS = {
    "off": (frozenset(), 0.0),
    "minimal": (frozenset({"business_provisioning_completed", "business_provisioning_failed", "release_deployed", "release_failed"}), 1.0),
    "balanced": (PRODUCTION_EVENTS, 1.0),
    "diagnostic": (PRODUCTION_EVENTS, 1.0),
}


class _Properties(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _EmptyProperties(_Properties):
    pass


class _OnboardingProperties(_Properties):
    vertical_code: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    contract_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    source_kind: str = Field(pattern=r"^(accepted_intent|business_api)$")


class _CapabilityProperties(_Properties):
    capability_code: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,99}$")
    transition_source: str = Field(pattern=r"^(blueprint_update|operations_approval|domain_event)$")


class _ReleaseProperties(_Properties):
    release_kind: str = Field(pattern=r"^(website|business_api|admin|mobile|platform)$")
    deployment_environment: str = Field(pattern=r"^(development|staging|production)$")


class _DeliveryHealthProperties(_Properties):
    provider_code: str = Field(pattern=r"^(noop|local|posthog)$")
    delivered_count: int = Field(ge=0, le=1_000_000)
    retry_count: int = Field(ge=0, le=1_000_000)
    dead_count: int = Field(ge=0, le=1_000_000)
    queue_depth: int = Field(ge=0, le=1_000_000)


class _ConnectionProperties(_Properties):
    synthetic: bool


class _CatalogProperties(_Properties):
    pilot: bool
    source_kind: str = Field(pattern=r"^code_registry$")
    vertical_code: str = Field(pattern=r"^(cms|commerce)$")
    profile_key: str = Field(pattern=r"^[a-z0-9_-]{1,64}$")
    module_count: int = Field(ge=0, le=500)
    feature_count: int = Field(ge=0, le=500)
    capability_count: int = Field(ge=0, le=500)
    catalog_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class _EngineeringProperties(_Properties):
    pilot: bool
    source_kind: str = Field(pattern=r"^workspace_git_aggregate$")
    window_code: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    repository_count: int = Field(ge=0, le=1000)
    clean_repository_count: int = Field(ge=0, le=1000)
    dirty_repository_count: int = Field(ge=0, le=1000)
    tested_repository_count: int = Field(ge=0, le=1000)
    verified_repository_count: int = Field(ge=0, le=1000)
    summary_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


class _OutboxHealthProperties(_Properties):
    pilot: bool
    source_kind: str = Field(pattern=r"^telemetry_outbox_aggregate$")
    window_code: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    delivered_count: int = Field(ge=0, le=1_000_000)
    pending_count: int = Field(ge=0, le=1_000_000)
    retry_count: int = Field(ge=0, le=1_000_000)
    dead_count: int = Field(ge=0, le=1_000_000)
    summary_checksum: str = Field(pattern=r"^[0-9a-f]{64}$")


PROPERTY_SCHEMAS: dict[str, type[_Properties]] = {
    "telemetry_connection_test": _ConnectionProperties,
    "onboarding_submitted": _OnboardingProperties,
    "business_provisioning_completed": _EmptyProperties,
    "business_provisioning_failed": _EmptyProperties,
    "capability_activated": _CapabilityProperties,
    "capability_deactivated": _CapabilityProperties,
    "capability_first_used": _CapabilityProperties,
    "capability_outcome_completed": _CapabilityProperties,
    "release_deployed": _ReleaseProperties,
    "release_rolled_back": _ReleaseProperties,
    "telemetry_delivery_health": _DeliveryHealthProperties,
    "vertical_catalog_snapshot": _CatalogProperties,
    "engineering_delivery_summary": _EngineeringProperties,
    "telemetry_health_summary": _OutboxHealthProperties,
    "onboarding_started": _EmptyProperties,
    "onboarding_stage_completed": _EmptyProperties,
    "onboarding_validation_failed": _EmptyProperties,
    "release_failed": _EmptyProperties,
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _forbidden_path(value: Any, prefix: str = "") -> str | None:
    if not isinstance(value, dict):
        return None
    for key, nested in value.items():
        normalized = str(key).lower().replace("-", "_")
        path = f"{prefix}.{key}" if prefix else str(key)
        tokens = set(normalized.split("_"))
        if tokens.intersection(FORBIDDEN_FIELDS) or normalized in {"useragent", "ipaddress"}:
            return path
        found = _forbidden_path(nested, path)
        if found:
            return found
    return None


class TelemetryEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: str = Field(min_length=8, max_length=80)
    event_name: str
    schema_version: str = "1.0"
    occurred_at: datetime
    environment: str = Field(min_length=1, max_length=40)
    surface: str = Field(pattern=r"^(admin|mobile|business_api|release|engineering)$")
    business_id: str | None = Field(default=None, max_length=64)
    agency_id: str | None = Field(default=None, max_length=64)
    user_id: str | None = Field(default=None, max_length=64)
    release_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    release_version: str | None = Field(default=None, max_length=64)
    stage_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,64}$")
    reason_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,64}$")
    properties: dict[str, str | int | bool] = Field(default_factory=dict)

    @field_validator("event_name")
    @classmethod
    def registered_event(cls, value: str) -> str:
        if value not in EVENT_REGISTRY:
            raise ValueError("event is not in the telemetry registry")
        return value

    @model_validator(mode="after")
    def reject_forbidden_data(self) -> "TelemetryEnvelope":
        # Envelope field names are fixed and reviewed above; scan only the
        # extensible property bag so `event_name` is not mistaken for PII.
        path = _forbidden_path(self.properties, "properties")
        if path:
            raise ValueError(f"forbidden telemetry field: {path}")
        if len(self.properties) > 24:
            raise ValueError("telemetry properties exceed 24 entries")
        for key, value in self.properties.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key):
                raise ValueError(f"invalid telemetry property key: {key}")
            if isinstance(value, str) and len(value) > 160:
                raise ValueError(f"telemetry property value is too long: {key}")
        if len(json.dumps(self.properties, separators=(",", ":"))) > 2048:
            raise ValueError("telemetry properties exceed 2048 bytes")
        schema = PROPERTY_SCHEMAS[self.event_name]
        TypeAdapter(schema).validate_python(self.properties)
        return self


@dataclass(frozen=True)
class TelemetryPolicy:
    profile: str = "off"
    allowlist: frozenset[str] = field(default_factory=frozenset)
    sample_rate: float = 0.0
    environments: frozenset[str] = field(default_factory=lambda: frozenset({"production"}))
    business_scope: frozenset[str] = field(default_factory=frozenset)
    identifiers: frozenset[str] = field(default_factory=frozenset)
    daily_cap: int = 0
    monthly_cap: int = 0
    diagnostic_expires_at: datetime | None = None
    fallback_profile: str = "minimal"

    @classmethod
    def from_dict(cls, raw: dict[str, Any], *, now: datetime | None = None) -> "TelemetryPolicy":
        profile = str(raw.get("profile", "off"))
        if profile not in {*PROFILE_DEFAULTS, "custom"}:
            raise ValueError("unknown telemetry profile")
        base_allowlist, base_rate = PROFILE_DEFAULTS.get(profile, (frozenset(), 1.0))
        allowlist = frozenset(raw.get("allowlist", base_allowlist))
        unknown = allowlist.difference(EVENT_REGISTRY)
        if unknown:
            raise ValueError(f"unknown telemetry events: {sorted(unknown)}")
        rate = float(raw.get("sample_rate", base_rate))
        if not 0 <= rate <= 1:
            raise ValueError("sample_rate must be between 0 and 1")
        expires = raw.get("diagnostic_expires_at")
        expires_at = datetime.fromisoformat(str(expires).replace("Z", "+00:00")) if expires else None
        if profile == "diagnostic" and expires_at is None:
            raise ValueError("diagnostic profile requires diagnostic_expires_at")
        if expires_at and expires_at.tzinfo is None:
            raise ValueError("diagnostic_expires_at must include a timezone")
        identifiers = frozenset(raw.get("identifiers", []))
        unknown_identifiers = identifiers.difference({"business_id", "agency_id", "user_id"})
        if unknown_identifiers:
            raise ValueError(f"unknown telemetry identifiers: {sorted(unknown_identifiers)}")
        policy = cls(
            profile=profile, allowlist=allowlist, sample_rate=rate,
            environments=frozenset(raw.get("environments", ["production"])),
            business_scope=frozenset(raw.get("business_scope", [])),
            identifiers=identifiers,
            daily_cap=max(0, int(raw.get("daily_cap", 0))),
            monthly_cap=max(0, int(raw.get("monthly_cap", 0))),
            diagnostic_expires_at=expires_at,
            fallback_profile=str(raw.get("fallback_profile", "minimal")),
        )
        if profile == "diagnostic" and (not expires_at or expires_at <= (now or _utc_now())):
            fallback = policy.fallback_profile
            if fallback not in {"off", "minimal", "balanced"}:
                fallback = "minimal"
            fallback_allowlist, fallback_rate = PROFILE_DEFAULTS[fallback]
            return cls(profile=fallback, allowlist=fallback_allowlist, sample_rate=fallback_rate,
                       environments=policy.environments, business_scope=policy.business_scope,
                       identifiers=policy.identifiers, daily_cap=policy.daily_cap,
                       monthly_cap=policy.monthly_cap)
        return policy

    def permits(self, event: TelemetryEnvelope, *, daily_count: int = 0, monthly_count: int = 0) -> bool:
        if event.event_name in DEVELOPMENT_ONLY_EVENTS and self.profile != "custom":
            return False
        if event.event_name in DEVELOPMENT_ONLY_EVENTS and event.environment == "production":
            return False
        if event.event_name not in self.allowlist or event.environment not in self.environments:
            return False
        if self.business_scope and event.business_id not in self.business_scope:
            return False
        if self.daily_cap and daily_count >= self.daily_cap:
            return False
        if self.monthly_cap and monthly_count >= self.monthly_cap:
            return False
        bucket = int(hashlib.sha256(event.event_id.encode()).hexdigest()[:16], 16) / float(0xFFFFFFFFFFFFFFFF)
        return bucket < self.sample_rate


def load_policy(path: str | None = None, *, now: datetime | None = None) -> TelemetryPolicy:
    policy_path = path or os.getenv("KALP_TELEMETRY_POLICY_FILE", "")
    if not policy_path:
        return TelemetryPolicy()
    try:
        return TelemetryPolicy.from_dict(json.loads(Path(policy_path).read_text()), now=now)
    except Exception:
        logger.exception("Telemetry policy unavailable; degrading to off code=telemetry_policy_invalid")
        return TelemetryPolicy()


def stable_event_id(event_name: str, authority_id: str, outcome: str) -> str:
    return hashlib.sha256(f"telemetry:1:{event_name}:{authority_id}:{outcome}".encode()).hexdigest()[:48]


class _BudgetExceeded(Exception):
    pass


def _consume_budget(db: Session, policy: TelemetryPolicy, now: datetime) -> None:
    periods = (("day", now.strftime("%Y-%m-%d"), policy.daily_cap),
               ("month", now.strftime("%Y-%m"), policy.monthly_cap))
    for kind, key, cap in periods:
        if not cap:
            continue
        row = db.scalar(select(TelemetryBudgetModel).where(
            TelemetryBudgetModel.period_kind == kind, TelemetryBudgetModel.period_key == key
        ))
        if row is None:
            try:
                with db.begin_nested():
                    db.add(TelemetryBudgetModel(period_kind=kind, period_key=key, event_count=0))
                    db.flush()
            except IntegrityError:
                pass
        result = db.execute(update(TelemetryBudgetModel).where(
            TelemetryBudgetModel.period_kind == kind,
            TelemetryBudgetModel.period_key == key,
            TelemetryBudgetModel.event_count < cap,
        ).values(event_count=TelemetryBudgetModel.event_count + 1))
        if result.rowcount != 1:
            raise _BudgetExceeded


def stage_event(db: Session, event: TelemetryEnvelope, *, policy: TelemetryPolicy | None = None) -> bool:
    policy = policy or load_policy()
    now = _utc_now()
    if not policy.permits(event):
        return False
    event = event.model_copy(update={
        "business_id": event.business_id if "business_id" in policy.identifiers else None,
        "agency_id": event.agency_id if "agency_id" in policy.identifiers else None,
        "user_id": event.user_id if "user_id" in policy.identifiers else None,
    })
    try:
        with db.begin_nested():
            _consume_budget(db, policy, now)
            db.add(TelemetryOutboxModel(event_id=event.event_id, event_name=event.event_name,
                                        envelope_json=event.model_dump(mode="json")))
            db.flush()
        return True
    except (IntegrityError, _BudgetExceeded):
        return False


def safely_stage_event(db: Session, event: TelemetryEnvelope) -> bool:
    try:
        staged = stage_event(db, event)
        if staged:
            db.commit()
        return staged
    except Exception:
        db.rollback()
        logger.exception("Telemetry staging failed without affecting business operation code=telemetry_stage_failed")
        return False


class TelemetryProvider(Protocol):
    def deliver(self, event: TelemetryEnvelope) -> None: ...


class NoopProvider:
    def deliver(self, event: TelemetryEnvelope) -> None:
        return None


class LocalLogProvider:
    def deliver(self, event: TelemetryEnvelope) -> None:
        logger.info("telemetry_event %s", event.model_dump_json())


class PostHogProvider:
    """Disabled unless explicitly selected and fully configured."""
    def __init__(self, *, host: str, api_key: str, client: httpx.Client | None = None):
        if not host.startswith("https://") or not api_key:
            raise ValueError("PostHog requires an https host and non-empty project key")
        self.host, self.api_key, self.client = host.rstrip("/"), api_key, client or httpx.Client(timeout=5)
        self.last_status_code: int | None = None

    def deliver(self, event: TelemetryEnvelope) -> None:
        payload = event.model_dump(mode="json", exclude_none=True)
        custom_properties = payload.pop("properties", {})
        distinct_id = "kalp_event_" + hashlib.sha256(event.event_id.encode()).hexdigest()[:32]
        groups = {}
        if event.business_id:
            groups["business"] = event.business_id
        if event.agency_id:
            groups["agency"] = event.agency_id
        provider_event_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"kalp-telemetry:{event.event_id}"))
        response = self.client.post(f"{self.host}/capture/", json={
            "api_key": self.api_key, "event": event.event_name,
            "properties": {**payload, **custom_properties, "distinct_id": distinct_id,
                           "$groups": groups, "$process_person_profile": False},
            "timestamp": event.occurred_at.isoformat(), "uuid": provider_event_id,
        })
        self.last_status_code = response.status_code
        response.raise_for_status()


def configured_provider() -> TelemetryProvider:
    name = os.getenv("KALP_TELEMETRY_PROVIDER", "noop").lower()
    if name == "local":
        return LocalLogProvider()
    if name == "posthog":
        return PostHogProvider(host=os.getenv("KALP_POSTHOG_HOST", ""), api_key=os.getenv("KALP_POSTHOG_PROJECT_KEY", ""))
    return NoopProvider()


def dispatch_pending(db: Session, provider: TelemetryProvider | None = None, *, limit: int = 50,
                     now: datetime | None = None, worker_id: str | None = None) -> int:
    provider, now = provider or configured_provider(), now or _utc_now()
    worker_id = worker_id or f"worker-{uuid.uuid4()}"
    lease_until = now + timedelta(minutes=2)
    candidates = list(db.scalars(select(TelemetryOutboxModel.id).where(
        TelemetryOutboxModel.status.in_(("pending", "retry")),
        (TelemetryOutboxModel.next_attempt_at.is_(None) | (TelemetryOutboxModel.next_attempt_at <= now)),
        (TelemetryOutboxModel.lease_expires_at.is_(None) | (TelemetryOutboxModel.lease_expires_at <= now)),
    ).order_by(TelemetryOutboxModel.created_at).limit(limit)))
    claimed: list[str] = []
    for row_id in candidates:
        result = db.execute(update(TelemetryOutboxModel).where(
            TelemetryOutboxModel.id == row_id,
            (TelemetryOutboxModel.lease_expires_at.is_(None) | (TelemetryOutboxModel.lease_expires_at <= now)),
        ).values(lease_owner=worker_id, lease_expires_at=lease_until))
        if result.rowcount == 1:
            claimed.append(row_id)
    db.commit()
    rows = list(db.scalars(select(TelemetryOutboxModel).where(
        TelemetryOutboxModel.id.in_(claimed), TelemetryOutboxModel.lease_owner == worker_id
    ).order_by(TelemetryOutboxModel.created_at))) if claimed else []
    delivered = 0
    for row in rows:
        try:
            provider.deliver(TelemetryEnvelope.model_validate(row.envelope_json))
            row.status, row.delivered_at, row.last_error_code = "delivered", now, None
            delivered += 1
        except Exception as exc:
            row.attempts += 1
            row.status = "dead" if row.attempts >= 8 else "retry"
            row.next_attempt_at = now + timedelta(seconds=min(3600, 2 ** row.attempts * 15))
            row.last_error_code = type(exc).__name__[:80]
        row.lease_owner, row.lease_expires_at = None, None
        db.commit()
    return delivered
