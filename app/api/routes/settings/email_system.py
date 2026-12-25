from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.mongo import get_runtime_mongo_database
from app.db.session import get_db_session
from app.repositories import platform as platform_repository
from worker.notification_service.common.connection_resolver import default_email_readiness
from worker.notification_service.common.fixed_templates import FIXED_DEFAULT_TEMPLATES
from app.services import email_connections as connection_service
from app.services import email_dispatches as dispatch_service
from app.services import email_delivery as delivery_service
from app.services import email_automations as automation_service
from app.services.email_event_catalog import public_event_catalog
from app.services import email_replay as replay_service
from app.services import email_audiences as audience_service

router = APIRouter()


class EmailConnectionCreate(BaseModel):
    display_name: str = Field(min_length=2, max_length=120)
    host: str = Field(min_length=3, max_length=255)
    port: int
    encryption: Literal["STARTTLS", "SSL"] = "STARTTLS"
    username: str | None = Field(default=None, max_length=255)
    from_email: str = Field(min_length=3, max_length=255)
    from_name: str | None = Field(default=None, max_length=255)

    @field_validator("from_email")
    @classmethod
    def valid_from_email(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized.count("@") != 1 or "." not in normalized.rsplit("@", 1)[1]:
            raise ValueError("Use a valid From email address")
        return normalized


class EmailCredentialReplace(BaseModel):
    secret: str = Field(min_length=1, max_length=4096)


class SenderVerificationWrite(BaseModel):
    spf: Literal["passed", "failed"]
    dkim: Literal["passed", "failed"]
    dmarc: Literal["passed", "failed"]
    providerSender: Literal["passed", "failed"]
    reason: str = Field(min_length=8, max_length=500)


class ConnectionTransitionWrite(BaseModel):
    action: Literal["activate", "suspend", "revoke"]
    reason: str = Field(min_length=8, max_length=500)


class ConnectivityCheckWrite(BaseModel):
    reason: str = Field(min_length=8, max_length=500)


class AutomationRuleCreate(BaseModel):
    rule_key: str = Field(min_length=3, max_length=120)
    name: str = Field(min_length=3, max_length=160)
    event_name: str = Field(min_length=3, max_length=120)


class AutomationRevisionCreate(BaseModel):
    template_id: str = Field(min_length=3, max_length=80)
    template_revision_id: str = Field(min_length=3, max_length=80)
    connection_policy: Literal["business_only", "business_then_fixed_default"]
    audience_policy: dict
    conditions: dict = Field(default_factory=lambda: {"all": []})
    change_summary: str = Field(min_length=8, max_length=500)


class AutomationApprovalWrite(BaseModel):
    reason: str = Field(min_length=8, max_length=500)


class AutomationObserveWrite(BaseModel):
    source_event_id: str = Field(min_length=3, max_length=80)


class ReplayRequestWrite(BaseModel):
    dispatch_id: str = Field(min_length=3, max_length=80)
    replay_key: str = Field(min_length=8, max_length=160)
    reason: str = Field(min_length=12, max_length=500)


class ReplayDecisionWrite(BaseModel):
    action: Literal["approve", "reject"]
    reason: str = Field(min_length=12, max_length=500)


class AudienceMembershipWrite(BaseModel):
    active: bool
    reason: str = Field(min_length=8, max_length=500)


class BlueprintEmailImportWrite(BaseModel):
    reason: str = Field(min_length=12, max_length=500)


def _tenant_id(session: SessionContext) -> str:
    if not session.tenant_id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Select a Business before managing email connections.")
    return session.tenant_id


def _translate_error(exc: Exception) -> None:
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise exc


def _tenant_database_name(db: Session, session: SessionContext) -> str | None:
    tenant_value = session.tenant_id or ""
    tenant = (
        platform_repository.get_tenant_by_slug(db, tenant_value)
        or platform_repository.get_tenant_by_id(db, tenant_value)
    )
    return (tenant.mongo_db_name if tenant else None) or session.tenant_db_name


@router.get("/email-system")
def email_system_status(
    session: SessionContext = Depends(require_permission("email.connections.read")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    tenant_smtp: dict = {}
    database_name = _tenant_database_name(db, session)
    if database_name:
        blueprint = get_runtime_mongo_database(
            settings, database_name=database_name
        )["business_blueprints_v2"].find_one(
            {}, {"integrations.email": 1, "smtpDetails": 1}
        )
        tenant_smtp = (
            ((blueprint or {}).get("integrations") or {}).get("email")
            or (blueprint or {}).get("smtpDetails")
            or {}
        )

    business_configured = bool(
        tenant_smtp.get("host")
        and tenant_smtp.get("port")
        and (tenant_smtp.get("fromEmail") or tenant_smtp.get("from_email"))
    )
    governed_connections = (
        connection_service.list_connections(db, session.tenant_id)
        if session.tenant_id else []
    )
    governed_primary = connection_service.select_primary_connection(governed_connections)
    default_status = default_email_readiness(settings)
    readiness = connection_service.pilot_readiness(
        db, settings=settings, tenant_id=_tenant_id(session)
    )
    return {
        "success": True,
        "data": {
            "businessConnection": {
                "configured": bool(governed_primary) or business_configured,
                "governed": bool(governed_primary),
                "state": governed_primary.get("state") if governed_primary else "legacy_compatibility" if business_configured else "unconfigured",
                "fromEmail": governed_primary.get("fromEmail") if governed_primary else tenant_smtp.get("fromEmail") or tenant_smtp.get("from_email"),
                "fromName": governed_primary.get("fromName") if governed_primary else tenant_smtp.get("fromName") or tenant_smtp.get("from_name"),
                "secretConfigured": governed_primary.get("credentialConfigured") if governed_primary else bool(tenant_smtp.get("password")),
                "priority": 1,
            },
            "defaultConnection": {**default_status, "priority": 2},
            "resolutionPolicy": "business_then_approved_platform_default",
            "fixedTemplates": [
                {"key": key, "subject": value["subject"], "heading": value["heading"]}
                for key, value in sorted(FIXED_DEFAULT_TEMPLATES.items())
                if key in settings.default_email_template_keys
            ],
            "rolloutGates": {
                "connectionActivation": settings.email_connection_activation_enabled,
                "dispatchQueue": settings.email_dispatch_queue_enabled,
                "deliveryWorker": settings.email_delivery_worker_enabled,
                "tenantEligible": _tenant_id(session) in settings.email_delivery_tenants,
                "legacyDirectSend": settings.email_legacy_direct_send_enabled,
                "mode": "delivery_enabled"
                if settings.email_delivery_worker_enabled
                and _tenant_id(session) in settings.email_delivery_tenants
                else "observe_only",
            },
            "volumePolicy": {
                "tenantDailyLimit": settings.email_daily_tenant_limit,
                "recipientHourlyLimit": settings.email_hourly_recipient_limit,
            },
            "pilotReadiness": readiness,
        },
    }


@router.get("/email-connections")
def email_connections(
    session: SessionContext = Depends(require_permission("email.connections.read")),
    db: Session = Depends(get_db_session),
):
    return {"success": True, "data": connection_service.list_connections(db, _tenant_id(session))}


@router.post("/email-connections:import-blueprint", status_code=status.HTTP_201_CREATED)
def import_blueprint_email_connection(
    payload: BlueprintEmailImportWrite,
    session: SessionContext = Depends(require_permission("email.connections.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    tenant_id = _tenant_id(session)
    if connection_service.list_connections(db, tenant_id):
        raise HTTPException(status_code=409, detail="A governed Business email connection already exists")
    database_name = _tenant_database_name(db, session)
    if not database_name:
        raise HTTPException(status_code=404, detail="Business Blueprint storage was not found")
    blueprint = get_runtime_mongo_database(settings, database_name=database_name)["business_blueprints_v2"].find_one(
        {}, {"integrations.email": 1, "smtpDetails": 1}
    )
    legacy = (
        ((blueprint or {}).get("integrations") or {}).get("email")
        or (blueprint or {}).get("smtpDetails")
        or {}
    )
    if not legacy.get("host") or not legacy.get("port") or not (legacy.get("fromEmail") or legacy.get("from_email")):
        raise HTTPException(status_code=409, detail="Blueprint SMTP configuration is incomplete")
    secret = ""
    if legacy.get("password"):
        from app.services.platform import decrypt_legacy_encrypted_value
        try:
            secret = decrypt_legacy_encrypted_value(str(legacy["password"]))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    try:
        connection = connection_service.create_connection(
            db, tenant_id=tenant_id, actor_id=str(session.user_id), actor_email=session.email,
            payload=EmailConnectionCreate(
                display_name="Imported Business SMTP", host=str(legacy["host"]), port=int(legacy["port"]),
                encryption="SSL" if str(legacy.get("encryption") or "").upper() == "SSL" else "STARTTLS",
                username=legacy.get("username"), from_email=legacy.get("fromEmail") or legacy.get("from_email"),
                from_name=legacy.get("fromName") or legacy.get("from_name"),
            ),
        )
        if secret:
            connection = connection_service.replace_credential(
                db, settings=settings, tenant_id=tenant_id, connection_id=connection["id"],
                actor_id=str(session.user_id), actor_email=session.email, secret=secret,
            )
        check = connection_service.record_configuration_check(
            db, tenant_id=tenant_id, connection_id=connection["id"],
            actor_id=str(session.user_id), actor_email=session.email,
        )
        platform_repository.create_audit_event(
            db, tenant_id=tenant_id, actor_user_id=str(session.user_id), actor_email=session.email,
            action="email.connection.legacy_imported", subject_type="email_connection",
            subject_id=connection["id"], metadata_json={
                "reason": payload.reason, "legacySourcePreserved": True,
                "credentialReencrypted": bool(secret), "networkContacted": False,
                "activated": False,
            },
        )
        db.commit()
    except Exception as exc:
        _translate_error(exc)
    return {"success": True, "data": {"connection": check["connection"],
            "configurationCheck": check["evidence"], "legacySourcePreserved": True,
            "activated": False, "networkContacted": False, "reason": payload.reason}}


@router.get("/email-dispatches")
def email_dispatches(
    session: SessionContext = Depends(require_permission("email.dispatches.read")),
    db: Session = Depends(get_db_session),
):
    return {"success": True, "data": dispatch_service.list_dispatches(db, tenant_id=_tenant_id(session))}


@router.get("/email-delivery-evidence")
def email_delivery_evidence(
    session: SessionContext = Depends(require_permission("email.dispatches.read")),
    db: Session = Depends(get_db_session),
):
    return {"success": True, "data": delivery_service.delivery_evidence(db, tenant_id=_tenant_id(session))}


@router.get("/email-audiences")
def email_audiences(
    session: SessionContext = Depends(require_permission("email.audiences.read")),
    db: Session = Depends(get_db_session),
):
    return {"success": True, "data": audience_service.list_audiences(db, tenant_id=_tenant_id(session))}


@router.put("/email-audiences/{audience_key}/members/{user_id}")
def set_email_audience_member(
    audience_key: str, user_id: str, payload: AudienceMembershipWrite,
    session: SessionContext = Depends(require_permission("email.audiences.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        data = audience_service.set_membership(
            db, tenant_id=_tenant_id(session), audience_key=audience_key,
            user_id=user_id, active=payload.active, actor_id=str(session.user_id),
            actor_email=session.email, reason=payload.reason,
        )
    except Exception as exc:
        _translate_error(exc)
    return {"success": True, "data": data}


@router.get("/email-event-catalog")
def email_event_catalog(
    session: SessionContext = Depends(require_permission("email.automations.read")),
):
    return {"success": True, "data": public_event_catalog()}


@router.get("/email-automations")
def email_automations(
    session: SessionContext = Depends(require_permission("email.automations.read")),
    db: Session = Depends(get_db_session),
):
    return {"success": True, "data": automation_service.list_rules(db, tenant_id=_tenant_id(session))}


@router.post("/email-automations", status_code=status.HTTP_201_CREATED)
def create_email_automation(
    payload: AutomationRuleCreate,
    session: SessionContext = Depends(require_permission("email.automations.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        value = automation_service.create_rule(
            db, tenant_id=_tenant_id(session), rule_key=payload.rule_key, name=payload.name,
            event_name=payload.event_name, actor_id=session.user_id or "unknown", actor_email=session.email,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-automations/{rule_id}/revisions", status_code=status.HTTP_201_CREATED)
def create_email_automation_revision(
    rule_id: str,
    payload: AutomationRevisionCreate,
    session: SessionContext = Depends(require_permission("email.automations.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        value = automation_service.create_revision(
            db, template_database=get_runtime_mongo_database(settings), tenant_id=_tenant_id(session),
            rule_id=rule_id, template_id=payload.template_id,
            template_revision_id=payload.template_revision_id,
            connection_policy=payload.connection_policy, audience_policy=payload.audience_policy,
            conditions=payload.conditions, change_summary=payload.change_summary,
            actor_id=session.user_id or "unknown",
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-automations/{rule_id}/revisions/{revision_id}:approve-observe")
def approve_email_automation_observation(
    rule_id: str,
    revision_id: str,
    payload: AutomationApprovalWrite,
    session: SessionContext = Depends(require_permission("email.automations.approve")),
    db: Session = Depends(get_db_session),
):
    try:
        value = automation_service.approve_observe_revision(
            db, tenant_id=_tenant_id(session), rule_id=rule_id, revision_id=revision_id,
            actor_id=session.user_id or "unknown", actor_email=session.email, reason=payload.reason,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-automations/{rule_id}/revisions/{revision_id}:promote-canary")
def promote_email_automation_canary(
    rule_id: str, revision_id: str, payload: AutomationApprovalWrite,
    session: SessionContext = Depends(require_permission("email.automations.activate")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        value = automation_service.promote_canary_revision(
            db, settings=settings, tenant_id=_tenant_id(session), rule_id=rule_id,
            revision_id=revision_id, actor_id=session.user_id or "unknown",
            actor_email=session.email, reason=payload.reason,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-automations:observe-event")
def observe_email_automation_event(
    payload: AutomationObserveWrite,
    session: SessionContext = Depends(require_permission("email.automations.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return {"success": True, "data": automation_service.observe_event(
            db, tenant_id=_tenant_id(session), source_event_id=payload.source_event_id,
            settings=settings, template_database=get_runtime_mongo_database(settings),
        )}
    except Exception as exc:
        _translate_error(exc)


@router.get("/email-replay-requests")
def email_replay_requests(
    session: SessionContext = Depends(require_permission("email.replay.read")),
    db: Session = Depends(get_db_session),
):
    return {"success": True, "data": replay_service.list_replay_requests(db, tenant_id=_tenant_id(session))}


@router.post("/email-replay-requests", status_code=status.HTTP_201_CREATED)
def request_email_replay(
    payload: ReplayRequestWrite,
    session: SessionContext = Depends(require_permission("email.replay.request")),
    db: Session = Depends(get_db_session),
):
    try:
        value = replay_service.request_replay(
            db, tenant_id=_tenant_id(session), dispatch_id=payload.dispatch_id,
            replay_key=payload.replay_key, reason=payload.reason,
            actor_id=session.user_id or "unknown", actor_email=session.email,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-replay-requests/{request_id}:decide")
def decide_email_replay(
    request_id: str,
    payload: ReplayDecisionWrite,
    session: SessionContext = Depends(require_permission("email.replay.approve")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        if payload.action == "approve":
            value = replay_service.approve_replay(
                db, settings=settings, template_database=get_runtime_mongo_database(settings),
                tenant_id=_tenant_id(session), request_id=request_id,
                actor_id=session.user_id or "unknown", actor_email=session.email,
                reason=payload.reason,
            )
        else:
            value = replay_service.reject_replay(
                db, tenant_id=_tenant_id(session), request_id=request_id,
                actor_id=session.user_id or "unknown", actor_email=session.email,
                reason=payload.reason,
            )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-connections", status_code=status.HTTP_201_CREATED)
def create_email_connection(
    payload: EmailConnectionCreate,
    session: SessionContext = Depends(require_permission("email.connections.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        value = connection_service.create_connection(
            db, tenant_id=_tenant_id(session), actor_id=session.user_id or "unknown",
            actor_email=session.email, payload=payload,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.put("/email-connections/{connection_id}")
def update_email_connection(
    connection_id: str,
    payload: EmailConnectionCreate,
    session: SessionContext = Depends(require_permission("email.connections.manage")),
    db: Session = Depends(get_db_session),
):
    try:
        value = connection_service.update_connection(
            db, tenant_id=_tenant_id(session), connection_id=connection_id,
            actor_id=session.user_id or "unknown", actor_email=session.email, payload=payload,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.put("/email-connections/{connection_id}/credential")
def replace_email_credential(
    connection_id: str,
    payload: EmailCredentialReplace,
    session: SessionContext = Depends(require_permission("email.connections.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        value = connection_service.replace_credential(
            db, settings=settings, tenant_id=_tenant_id(session), connection_id=connection_id,
            actor_id=session.user_id or "unknown", actor_email=session.email, secret=payload.secret,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-connections/{connection_id}:check")
def check_email_connection(
    connection_id: str,
    session: SessionContext = Depends(require_permission("email.connections.verify")),
    db: Session = Depends(get_db_session),
):
    try:
        value = connection_service.record_configuration_check(
            db, tenant_id=_tenant_id(session), connection_id=connection_id,
            actor_id=session.user_id or "unknown", actor_email=session.email,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-connections/{connection_id}:verify-sender")
def verify_email_sender(
    connection_id: str,
    payload: SenderVerificationWrite,
    session: SessionContext = Depends(require_permission("email.connections.verify")),
    db: Session = Depends(get_db_session),
):
    try:
        evidence = payload.model_dump(exclude={"reason"})
        value = connection_service.record_sender_verification(
            db, tenant_id=_tenant_id(session), connection_id=connection_id,
            actor_id=session.user_id or "unknown", actor_email=session.email,
            evidence=evidence, reason=payload.reason,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-connections/{connection_id}:check-connectivity")
def check_email_connectivity(
    connection_id: str,
    payload: ConnectivityCheckWrite,
    session: SessionContext = Depends(require_permission("email.connections.verify")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        value = connection_service.check_smtp_connectivity(
            db, settings=settings, tenant_id=_tenant_id(session), connection_id=connection_id,
            actor_id=session.user_id or "unknown", actor_email=session.email, reason=payload.reason,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)


@router.post("/email-connections/{connection_id}:transition")
def transition_email_connection(
    connection_id: str,
    payload: ConnectionTransitionWrite,
    session: SessionContext = Depends(require_permission("email.connections.activate")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        value = connection_service.transition_connection(
            db, tenant_id=_tenant_id(session), connection_id=connection_id,
            actor_id=session.user_id or "unknown", actor_email=session.email,
            action=payload.action, reason=payload.reason, settings=settings,
        )
        return {"success": True, "data": value}
    except Exception as exc:
        _translate_error(exc)
