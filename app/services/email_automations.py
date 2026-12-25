from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.db.models import (
    EmailAutomationObservationModel, EmailAutomationRevisionModel,
    EmailAutomationRuleModel, OutboxEventModel, UserModel,
)
from app.repositories.platform import create_audit_event
from app.services.email_event_catalog import EMAIL_EVENT_CATALOG
from app.services.template_library import resolve_approved_email_revision
from app.services.email_audiences import AUDIENCE_GROUPS
from app.services.email_audiences import resolve_group
from app.services.email_delivery import queue_dispatch
from app.services.email_dispatches import recipient_hash, stage_event_dispatch


RULE_KEY = re.compile(r"^[a-z][a-z0-9.-]{2,119}$")
OPERATORS = {"equals", "in", "exists"}
CONTEXT_FIELDS = {
    "form.submitted": {"formId", "submissionId"},
    "commerce.order.created": {"orderNumber", "status", "total_minor"},
    "user.created": {"user_id", "username"},
    "work.item.assigned": {"workItemId", "workType", "projectId", "priority"},
    "work.approval.requested": {"workItemId", "workType", "approvalType", "projectId", "stage", "risk", "releaseId"},
    "work.approval.decided": {"workItemId", "workType", "approvalType", "projectId", "stage", "decision", "releaseId"},
    "website.release.deployed": {"workItemId", "workType", "releaseId", "status"},
    "website.release.failed": {"workItemId", "workType", "releaseId", "status"},
    "website.release.rolled_back": {"workItemId", "workType", "releaseId", "status"},
}
CANARY_AUTOMATION_EVENTS = {
    "work.item.assigned", "work.approval.requested", "work.approval.decided",
    "website.release.deployed", "website.release.failed", "website.release.rolled_back",
}


def _serialize_rule(row: EmailAutomationRuleModel, observation_count: int = 0) -> dict:
    return {"id": row.id, "tenantId": row.tenant_id, "ruleKey": row.rule_key,
            "name": row.name, "eventName": row.event_name, "state": row.state,
            "currentRevisionId": row.current_revision_id,
            "observationCount": observation_count, "createdAt": row.created_at}


def list_rules(db: Session, *, tenant_id: str) -> list[dict]:
    try:
        rows = db.scalars(select(EmailAutomationRuleModel).where(
            EmailAutomationRuleModel.tenant_id == tenant_id,
        ).order_by(EmailAutomationRuleModel.created_at.desc())).all()
        counts = dict(db.execute(select(
            EmailAutomationObservationModel.rule_id, func.count(EmailAutomationObservationModel.id)
        ).where(EmailAutomationObservationModel.tenant_id == tenant_id).group_by(
            EmailAutomationObservationModel.rule_id
        )).all())
    except (OperationalError, ProgrammingError):
        db.rollback()
        return []
    return [_serialize_rule(row, int(counts.get(row.id, 0))) for row in rows]


def create_rule(db: Session, *, tenant_id: str, rule_key: str, name: str,
                event_name: str, actor_id: str, actor_email: str | None) -> dict:
    definition = EMAIL_EVENT_CATALOG.get(event_name)
    if not definition or definition["availability"] != "implemented":
        raise ValueError("Rule event must be an implemented Business API outbox event")
    if not RULE_KEY.fullmatch(rule_key):
        raise ValueError("Rule key is invalid")
    if len(name.strip()) < 3:
        raise ValueError("Rule name is invalid")
    if db.scalar(select(EmailAutomationRuleModel.id).where(
        EmailAutomationRuleModel.tenant_id == tenant_id,
        EmailAutomationRuleModel.rule_key == rule_key,
    )):
        raise ValueError("Rule key already exists for this Business")
    row = EmailAutomationRuleModel(
        tenant_id=tenant_id, rule_key=rule_key, name=name.strip(), event_name=event_name,
        state="draft", created_by=actor_id,
    )
    db.add(row)
    db.flush()
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.automation.created", subject_type="email_automation_rule", subject_id=row.id,
        metadata_json={"ruleKey": rule_key, "eventName": event_name, "state": "draft"},
    )
    db.commit()
    return _serialize_rule(row)


def _validate_conditions(event_name: str, conditions: dict) -> list[dict]:
    clauses = conditions.get("all", [])
    if not isinstance(clauses, list) or len(clauses) > 10 or set(conditions) - {"all"}:
        raise ValueError("Conditions must contain at most ten all-clauses")
    allowed_fields = EMAIL_EVENT_CATALOG[event_name]["conditionFields"]
    normalized = []
    for clause in clauses:
        if not isinstance(clause, dict) or set(clause) - {"field", "operator", "value"}:
            raise ValueError("Condition clause is invalid")
        field = clause.get("field")
        operator = clause.get("operator")
        if field not in allowed_fields or operator not in OPERATORS:
            raise ValueError("Condition field or operator is not allowed for this event")
        value = clause.get("value")
        if operator == "in" and (not isinstance(value, list) or len(value) > 20):
            raise ValueError("The in operator requires at most twenty values")
        if len(json.dumps(value, default=str)) > 1000:
            raise ValueError("Condition value is too large")
        normalized.append({"field": field, "operator": operator, "value": value})
    return normalized


def create_revision(
    db: Session, *, template_database, tenant_id: str, rule_id: str,
    template_id: str, template_revision_id: str, connection_policy: str,
    audience_policy: dict, conditions: dict, change_summary: str, actor_id: str,
) -> dict:
    rule = db.scalar(select(EmailAutomationRuleModel).where(
        EmailAutomationRuleModel.id == rule_id, EmailAutomationRuleModel.tenant_id == tenant_id,
    ))
    if rule is None or rule.state == "retired":
        raise LookupError("Email automation rule was not found")
    definition = EMAIL_EVENT_CATALOG[rule.event_name]
    audience_kind = audience_policy.get("kind")
    expected_fields = {"kind"}
    if audience_kind == "explicit_internal" or (
        audience_kind == "business_member" and rule.event_name != "work.item.assigned"
    ):
        expected_fields.add("group")
    if (set(audience_policy) != expected_fields
            or audience_kind not in definition["audiences"]
            or ("group" in expected_fields and audience_policy.get("group") not in AUDIENCE_GROUPS)):
        raise ValueError("Audience kind is not allowed for this event")
    if len(change_summary.strip()) < 8:
        raise ValueError("Revision change summary is required")
    template = resolve_approved_email_revision(
        template_database, tenant_id=tenant_id, template_id=template_id,
        revision_id=template_revision_id,
    )
    if connection_policy == "business_then_fixed_default":
        fixed_key = definition["platformFallbackTemplate"]
        if (fixed_key != template["key"]
                or template_id != f"fixed:{fixed_key}"
                or template_revision_id != f"fixed:{fixed_key}:v1"):
            raise ValueError("Platform fallback is not approved for this event/template pair")
    elif connection_policy != "business_only":
        raise ValueError("Connection policy is invalid")
    clauses = _validate_conditions(rule.event_name, conditions)
    latest = db.scalar(select(func.max(EmailAutomationRevisionModel.version)).where(
        EmailAutomationRevisionModel.rule_id == rule.id,
    )) or 0
    canonical = {
        "ruleId": rule.id, "version": latest + 1, "mode": "observe_only",
        "templateRevisionId": template_revision_id, "templateChecksum": template["checksum"],
        "connectionPolicy": connection_policy, "audiencePolicy": audience_policy,
        "conditions": {"all": clauses},
    }
    checksum = "sha256:" + hashlib.sha256(json.dumps(
        canonical, sort_keys=True, separators=(",", ":"), default=str
    ).encode()).hexdigest()
    row = EmailAutomationRevisionModel(
        tenant_id=tenant_id, rule_id=rule.id, version=latest + 1, status="draft",
        mode="observe_only", template_id=template_id, template_revision_id=template_revision_id,
        template_checksum=template["checksum"], connection_policy=connection_policy,
        audience_policy_json=audience_policy, conditions_json={"all": clauses},
        checksum=checksum, change_summary=change_summary.strip(), created_by=actor_id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "ruleId": row.rule_id, "version": row.version,
            "status": row.status, "mode": row.mode, "checksum": row.checksum}


def approve_observe_revision(db: Session, *, tenant_id: str, rule_id: str,
                             revision_id: str, actor_id: str, actor_email: str | None,
                             reason: str) -> dict:
    rule = db.scalar(select(EmailAutomationRuleModel).where(
        EmailAutomationRuleModel.id == rule_id, EmailAutomationRuleModel.tenant_id == tenant_id,
    ))
    revision = db.scalar(select(EmailAutomationRevisionModel).where(
        EmailAutomationRevisionModel.id == revision_id,
        EmailAutomationRevisionModel.rule_id == rule_id,
        EmailAutomationRevisionModel.tenant_id == tenant_id,
    ))
    if rule is None or revision is None or revision.status != "draft" or revision.mode != "observe_only":
        raise ValueError("Draft observe-only revision was not found")
    previous = db.scalar(select(EmailAutomationRevisionModel).where(
        EmailAutomationRevisionModel.id == rule.current_revision_id,
        EmailAutomationRevisionModel.tenant_id == tenant_id,
    )) if rule.current_revision_id else None
    if previous:
        previous.status = "superseded"
    revision.status = "approved"
    revision.approved_by = actor_id
    revision.approved_at = datetime.now(UTC)
    rule.current_revision_id = revision.id
    rule.state = "observe"
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.automation.observe_approved", subject_type="email_automation_rule", subject_id=rule.id,
        metadata_json={"revisionId": revision.id, "version": revision.version,
                       "checksum": revision.checksum, "reason": reason,
                       "mode": "observe_only", "dispatchCreated": False},
    )
    db.commit()
    return _serialize_rule(rule)


def promote_canary_revision(
    db: Session, *, settings, tenant_id: str, rule_id: str, revision_id: str,
    actor_id: str, actor_email: str | None, reason: str,
) -> dict:
    if not (settings.email_dispatch_queue_enabled and settings.email_delivery_worker_enabled
            and tenant_id in settings.email_delivery_tenants):
        raise ValueError("Business is not eligible for governed email canary delivery")
    rule = db.scalar(select(EmailAutomationRuleModel).where(
        EmailAutomationRuleModel.id == rule_id, EmailAutomationRuleModel.tenant_id == tenant_id,
    ))
    source = db.scalar(select(EmailAutomationRevisionModel).where(
        EmailAutomationRevisionModel.id == revision_id,
        EmailAutomationRevisionModel.rule_id == rule_id,
        EmailAutomationRevisionModel.tenant_id == tenant_id,
        EmailAutomationRevisionModel.status == "approved",
        EmailAutomationRevisionModel.mode == "observe_only",
    ))
    if rule is None or source is None or rule.current_revision_id != source.id or rule.state != "observe":
        raise ValueError("Current approved observe-only revision was not found")
    if rule.event_name not in CANARY_AUTOMATION_EVENTS:
        raise ValueError("This event remains on its dedicated governed migration path")
    if source.created_by == actor_id:
        raise ValueError("Canary promotion requires a different authorized user than the revision author")
    latest = db.scalar(select(func.max(EmailAutomationRevisionModel.version)).where(
        EmailAutomationRevisionModel.rule_id == rule.id,
    )) or source.version
    canonical = {
        "ruleId": rule.id, "version": latest + 1, "mode": "canary_send",
        "templateRevisionId": source.template_revision_id,
        "templateChecksum": source.template_checksum,
        "connectionPolicy": source.connection_policy,
        "audiencePolicy": source.audience_policy_json,
        "conditions": source.conditions_json,
    }
    checksum = "sha256:" + hashlib.sha256(json.dumps(
        canonical, sort_keys=True, separators=(",", ":"), default=str,
    ).encode()).hexdigest()
    source.status = "superseded"
    promoted = EmailAutomationRevisionModel(
        tenant_id=tenant_id, rule_id=rule.id, version=latest + 1, status="approved",
        mode="canary_send", template_id=source.template_id,
        template_revision_id=source.template_revision_id,
        template_checksum=source.template_checksum, connection_policy=source.connection_policy,
        audience_policy_json=source.audience_policy_json,
        conditions_json=source.conditions_json, checksum=checksum,
        change_summary=f"Canary promotion: {reason.strip()}", created_by=source.created_by,
        approved_by=actor_id, approved_at=datetime.now(UTC),
    )
    db.add(promoted); db.flush()
    rule.current_revision_id = promoted.id
    rule.state = "canary"
    create_audit_event(
        db, tenant_id=tenant_id, actor_user_id=actor_id, actor_email=actor_email,
        action="email.automation.canary_promoted", subject_type="email_automation_rule",
        subject_id=rule.id, metadata_json={
            "sourceRevisionId": source.id, "revisionId": promoted.id,
            "version": promoted.version, "checksum": promoted.checksum,
            "reason": reason, "mode": "canary_send", "messageSent": False,
        },
    )
    db.commit()
    return _serialize_rule(rule)


def _value_at(payload: dict, path: str):
    value = payload
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None, False
        value = value[part]
    return value, True


def _canary_recipients(db: Session, *, tenant_id: str, event: OutboxEventModel, policy: dict) -> list[str]:
    kind = policy.get("kind")
    payload = event.payload_json or {}
    if kind in {"explicit_internal", "business_member"} and policy.get("group"):
        return resolve_group(db, tenant_id=tenant_id, audience_key=policy["group"])
    if kind == "business_member" and event.event_name == "work.item.assigned":
        user_id = str(payload.get("assigneeUserId") or "")
        email = db.scalar(select(UserModel.email).where(UserModel.id == user_id, UserModel.tenant_id == tenant_id))
        return [email] if email else []
    if kind == "customer":
        email = payload.get("userEmail") or payload.get("customerEmail")
        return [str(email)] if email else []
    if kind == "event_actor":
        user_id = str(payload.get("user_id") or payload.get("actorUserId") or "")
        email = db.scalar(select(UserModel.email).where(UserModel.id == user_id, UserModel.tenant_id == tenant_id))
        return [email] if email else []
    return []


def _canary_context(event: OutboxEventModel) -> dict:
    payload = event.payload_json or {}
    context = {key: payload[key] for key in CONTEXT_FIELDS.get(event.event_name, set()) if key in payload}
    if event.event_name in {"work.item.assigned", "work.approval.requested"}:
        context["itemName"] = str(payload.get("workItemId") or "Work item")
    return context


def observe_event(
    db: Session, *, tenant_id: str, source_event_id: str,
    settings=None, template_database=None,
) -> list[dict]:
    event = db.scalar(select(OutboxEventModel).where(
        OutboxEventModel.id == source_event_id, OutboxEventModel.tenant_id == tenant_id,
    ))
    if event is None:
        raise LookupError("Tenant-scoped source event was not found")
    rules = db.scalars(select(EmailAutomationRuleModel).where(
        EmailAutomationRuleModel.tenant_id == tenant_id,
        EmailAutomationRuleModel.event_name == event.event_name,
        EmailAutomationRuleModel.state.in_(["observe", "canary"]),
    )).all()
    results = []
    for rule in rules:
        expected_mode = "canary_send" if rule.state == "canary" else "observe_only"
        revision = db.scalar(select(EmailAutomationRevisionModel).where(
            EmailAutomationRevisionModel.id == rule.current_revision_id,
            EmailAutomationRevisionModel.tenant_id == tenant_id,
            EmailAutomationRevisionModel.status == "approved",
            EmailAutomationRevisionModel.mode == expected_mode,
        ))
        if revision is None:
            continue
        existing = db.scalar(select(EmailAutomationObservationModel).where(
            EmailAutomationObservationModel.revision_id == revision.id,
            EmailAutomationObservationModel.source_event_id == event.id,
        ))
        if existing:
            results.append({"ruleId": rule.id, "outcome": existing.outcome, "deduplicated": True})
            continue
        passed = True
        for clause in (revision.conditions_json or {}).get("all", []):
            value, exists = _value_at(event.payload_json or {}, clause["field"])
            operator = clause["operator"]
            if operator == "exists": matched = exists == bool(clause.get("value", True))
            elif operator == "equals": matched = exists and value == clause.get("value")
            else: matched = exists and value in clause.get("value", [])
            passed = passed and matched
        outcome = "matched" if passed else "skipped"
        dispatch_count = 0
        reason_code = "conditions_matched" if passed else "conditions_not_matched"
        if passed and expected_mode == "canary_send":
            can_stage = bool(
                settings and template_database is not None
                and settings.email_dispatch_queue_enabled
                and settings.email_delivery_worker_enabled
                and tenant_id in settings.email_delivery_tenants
            )
            recipients = _canary_recipients(
                db, tenant_id=tenant_id, event=event, policy=revision.audience_policy_json or {},
            ) if can_stage else []
            if not can_stage:
                outcome = "blocked"; reason_code = "canary_gate_disabled"
            elif not recipients:
                outcome = "blocked"; reason_code = "audience_empty"
            else:
                for recipient in sorted(set(recipients)):
                    value_hash = recipient_hash(settings, tenant_id, recipient)
                    staged = stage_event_dispatch(
                        db, settings=settings, template_database=template_database,
                        tenant_id=tenant_id, source_event_id=event.id, event_name=event.event_name,
                        idempotency_key=f"automation:{revision.id}:{event.id}:{value_hash[7:23]}",
                        template_id=revision.template_id,
                        template_revision_id=revision.template_revision_id,
                        connection_policy=revision.connection_policy,
                        audience_policy=revision.audience_policy_json,
                        recipients=[recipient], context=_canary_context(event),
                        actor_id="email-automation-router",
                    )
                    if staged.dispatch["status"] == "staged":
                        queue_dispatch(
                            db, settings=settings, tenant_id=tenant_id,
                            dispatch_id=staged.dispatch["id"], actor_id="email-automation-router",
                            actor_email=None, reason="Approved allowlisted automation canary.",
                        )
                        dispatch_count += 1
                reason_code = "dispatches_staged" if dispatch_count else "audience_suppressed"
                outcome = "matched" if dispatch_count else "blocked"
        observation = EmailAutomationObservationModel(
            tenant_id=tenant_id, rule_id=rule.id, revision_id=revision.id,
            source_event_id=event.id, outcome=outcome,
            reason_code=reason_code,
            evidence_json={"eventName": event.event_name,
                           "conditionCount": len((revision.conditions_json or {}).get("all", [])),
                           "mode": expected_mode, "dispatchCreated": dispatch_count > 0,
                           "dispatchCount": dispatch_count, "messageSent": False},
        )
        db.add(observation)
        results.append({"ruleId": rule.id, "outcome": outcome, "deduplicated": False})
    db.commit()
    return results
