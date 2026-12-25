from __future__ import annotations

from typing import Any
from hashlib import sha256
import json
from datetime import datetime, UTC

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.repositories import business_crm as crm_repository
from app.repositories import platform as platform_repository
from app.services.errors import ConflictError, NotFoundError
from app.services.platform import get_tenant_or_raise
from app.db.models import TenantModel, AuditEventModel


def _lock_tenant(db: Session, tenant_id: str) -> None:
    """Serialize quota-bearing CRM writes for one business in the SQL control plane."""
    db.scalar(select(TenantModel.id).where(TenantModel.id == tenant_id).with_for_update())


async def list_contacts(
    db: Session,
    *,
    tenant_slug: str,
    db_name: str,
    stage: str | None = None,
    search: str | None = None,
) -> list[dict[str, Any]]:
    get_tenant_or_raise(db, tenant_slug=tenant_slug)
    return await crm_repository.list_contacts(db_name, stage=stage, search=search)

async def list_categories(db:Session,*,tenant_slug:str,db_name:str)->list[dict[str,Any]]:
    from app.services.capabilities import enabled_verticals
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)
    return await crm_repository.list_categories(db_name, enabled_verticals(tenant.vertical_packs))
async def _require_category(db_name:str,category_id:str)->None:
    if not await crm_repository.category_exists(db_name,category_id):raise NotFoundError(f"Business CRM category '{category_id}' was not found.")

async def _require_company(db_name: str, data: dict, current: dict | None = None) -> None:
    """A deliberate relationship, never inferred from names or organization text."""
    company_id = data.get("company_id")
    if not company_id:
        return
    if (current or data).get("entity_type", "person") != "person":
        raise ConflictError("Only a person can be associated with a company.")
    company = await crm_repository.get_contact(db_name, contact_id=company_id)
    if not company or company.get("entity_type") != "company" or company.get("sampleData") or company.get("status") == "draft":
        raise ConflictError("Choose a saved company in this business, or create a new company first.")

def _validate_relationships(data: dict, current: dict | None = None) -> None:
    if "relationship_types" not in data:
        return
    values = data["relationship_types"]
    if not isinstance(values, list) or any(value not in {"customer", "prospect", "partner", "supplier", "staff"} for value in values):
        raise ConflictError("Choose supported CRM relationships, or an empty selection to clear them.")
    if "staff" in values and (current or data).get("entity_type", "person") != "person":
        raise ConflictError("Employee / Staff is a person relationship, not a company type.")
    data["relationship_types"] = sorted(set(values))
async def create_category(db:Session,*,tenant_slug:str,db_name:str,actor_user_id:str,name:str)->dict[str,Any]:
    tenant=get_tenant_or_raise(db,tenant_slug=tenant_slug)
    _lock_tenant(db, str(tenant.id))
    try:category=await crm_repository.create_category(db_name,tenant_slug=tenant.slug,name=name)
    except ValueError as exc:raise ConflictError(str(exc)) from exc
    platform_repository.create_audit_event(db,tenant_id=str(tenant.id),actor_user_id=actor_user_id,action="business.crm.category.created",force=True,subject_type="business_crm_category",subject_id=category["id"],metadata_json={"name":category["name"]});db.commit();return category


def _record_change(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    contact: dict[str, Any],
    action: str,
    durable: bool = False,
) -> None:
    if durable and action == "business.crm.contact.created":
        prior = db.scalar(select(AuditEventModel.id).where(AuditEventModel.tenant_id == tenant_id, AuditEventModel.subject_id == str(contact["id"]), AuditEventModel.action == action))
        if prior:
            return
    platform_repository.create_audit_event(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        action=action,
        subject_type="business_crm_contact",
        subject_id=str(contact["id"]),
        force=durable,
        metadata_json={
            "stage": contact.get("stage"),
            "source": contact.get("source"),
            "sampleData": bool(contact.get("sampleData")),
        },
    )
    platform_repository.enqueue_outbox_event(
        db,
        tenant_id=tenant_id,
        aggregate_id=str(contact["id"]),
        event_name="business.crm.contact.updated",
        payload_json={
            "contact_id": str(contact["id"]),
            "stage": contact.get("stage"),
            "source": contact.get("source"),
        },
    )
    db.commit()


async def create_contact(
    db: Session,
    *,
    tenant_slug: str,
    db_name: str,
    actor_user_id: str,
    data: dict[str, Any],
    request_key: str | None = None,
) -> dict[str, Any]:
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)
    _lock_tenant(db, str(tenant.id))
    command = None
    data = dict(data)
    _validate_relationships(data)
    if request_key:
        identity = "crm_" + sha256(json.dumps([str(tenant.id), actor_user_id, request_key]).encode()).hexdigest()
        fingerprint = sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()
        prior = await crm_repository.create_receipt(db_name, identity)
        if prior:
            if prior.get("_createFingerprint") != fingerprint:
                raise ConflictError("This save reference already belongs to different contact details.")
            contact = crm_repository._serialize(prior)
            _record_change(db, tenant_id=str(tenant.id), actor_user_id=actor_user_id, contact=contact, action="business.crm.contact.created", durable=True)
            return contact
        if await crm_repository.find_duplicate(db_name, data):
            raise ConflictError("A CRM record already uses this email, phone or company name. Search and edit the existing record.")
        command = {"_id": identity, "_createFingerprint": fingerprint}
    await _require_category(db_name,data.get("category_id") or "uncategorized")
    await _require_company(db_name, data)
    from app.services.crm_policy import effective_policy
    policy=effective_policy(db,str(tenant.id));used=await crm_repository.count_contacts(db_name)
    if policy.limit is not None and used>=policy.limit:raise ConflictError("CRM contact limit reached. Existing contacts remain available; increase the plan limit before adding another contact.")
    contact = await crm_repository.create_contact(
        db_name,
        tenant_slug=tenant.slug,
        data={**data, **(command or {})},
    )
    _record_change(
        db,
        tenant_id=str(tenant.id),
        actor_user_id=actor_user_id,
        contact=contact,
        action="business.crm.contact.created",
        durable=bool(request_key),
    )
    return contact


async def update_contact(
    db: Session,
    *,
    tenant_slug: str,
    db_name: str,
    actor_user_id: str,
    contact_id: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    tenant = get_tenant_or_raise(db, tenant_slug=tenant_slug)
    data = dict(data)
    expected = data.pop("expected_updated_at", None)
    if data.get("category_id"):await _require_category(db_name,data["category_id"])
    current = await crm_repository.get_contact(db_name, contact_id=contact_id)
    if current is None:
        raise NotFoundError(f"Business CRM contact '{contact_id}' was not found.")
    if current.get("sampleData") or current.get("status") == "draft":
        raise ConflictError("Labelled sample CRM contacts are read-only evidence.")
    await _require_company(db_name, data, current)
    _validate_relationships(data, current)
    stamp = current.get("updatedAt")
    if expected is not None:
        def normalized(value):
            if isinstance(value, str):
                try: value = datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError: return None
            return value.replace(tzinfo=UTC) if isinstance(value, datetime) and value.tzinfo is None else value
        if stamp is None or normalized(expected) != normalized(stamp):
            raise ConflictError("This CRM record changed. Reload it before saving.")
    contact = await crm_repository.update_contact(db_name, contact_id=contact_id, data=data, expected_stamp=stamp if expected is not None else None)
    if contact is None:
        raise ConflictError("This CRM record changed. Reload it before saving.")
    _record_change(
        db,
        tenant_id=str(tenant.id),
        actor_user_id=actor_user_id,
        contact=contact,
        action="business.crm.contact.updated",
    )
    return contact

async def import_contacts(db: Session, *, tenant_slug: str, db_name: str, actor_user_id: str,
                          idempotency_key: str, rows: list[dict[str, Any]], duplicate_mode: str = "skip") -> dict:
    from app.services.crm_relationships import business_scope
    from app.services.crm_transfer import prepare, CONTROL_FIELDS, VERSION
    from app.services.crm_policy import effective_policy
    tenant = business_scope(db, tenant_id=tenant_slug, db_name=db_name)
    _lock_tenant(db, str(tenant.id))
    checksum = sha256(json.dumps([rows, duplicate_mode], sort_keys=True, default=str).encode()).hexdigest()
    receipt = await crm_repository.import_receipt(db_name, idempotency_key)
    if receipt:
        if "version" not in receipt:
            legacy_fields = ("name", "email", "phone", "organization", "category_id", "acquisition_source")
            legacy = [{key: row.get(key) for key in legacy_fields} for row in rows]
            legacy_checksum = sha256(json.dumps(legacy, sort_keys=True, default=str).encode()).hexdigest()
            additions = {"entity_type": "person", "stage": "new", "relationship_types": [], "tags": []}
            compatible = all(not value or value == additions.get(key) for row in rows for key, value in row.items() if key not in legacy_fields)
            if duplicate_mode == "skip" and compatible and receipt.get("checksum") == legacy_checksum:
                return {**receipt["result"], "replayed": True}
            raise ConflictError("This import key belongs to different reviewed rows.")
        if receipt.get("checksum") != checksum or receipt.get("actor_id") != actor_user_id:
            raise ConflictError("This import key belongs to a different actor or reviewed selection.")
        if receipt.get("status") == "complete":
            return {**receipt["result"], "replayed": True}
    policy = effective_policy(db, str(tenant.id))
    if not policy.bulk_import:
        raise ConflictError("Bulk CRM import is not included in this business plan.")
    if not receipt:
        entries = await prepare(db_name, str(tenant.id), rows)
        invalid = [entry for entry in entries if entry["status"] == "error"]
        if invalid:
            first = invalid[0]
            raise ConflictError(f"Row {first['row']}: {' '.join(first['errors'])} Review the import again.")
        if duplicate_mode == "stop" and any(entry["status"] == "duplicate" for entry in entries):
            raise ConflictError("Duplicates found. No rows were imported. Choose skip duplicates explicitly or revise the file.")
        identities = {entry["row"]: "crm_import_" + sha256(json.dumps([str(tenant.id), actor_user_id, idempotency_key, entry["row"]]).encode()).hexdigest() for entry in entries}
        company_keys = {entry["data"].get("record_key"): identities[entry["row"]] for entry in entries if entry["entity_type"] == "company" and entry["status"] == "ready"}
        plan = []
        for entry in entries:
            if entry["status"] == "duplicate":
                plan.append({"row": entry["row"], "status": "duplicate", "contact_id": entry.get("existing", {}).get("id"), "duplicate_row": entry.get("duplicateRow")})
                continue
            data = {key: value for key, value in entry["data"].items() if key not in CONTROL_FIELDS}
            if entry["data"].get("company_ref"):
                data["company_id"] = company_keys[entry["data"]["company_ref"]]
            plan.append({"row": entry["row"], "status": "imported", "contact_id": identities[entry["row"]], "data": data})
        receipt = {"_id": idempotency_key, "version": VERSION, "checksum": checksum, "actor_id": actor_user_id,
                   "status": "pending", "plan": plan, "createdAt": datetime.now(UTC)}
    pending = [item for item in receipt["plan"] if item["status"] == "imported" and not await crm_repository.create_receipt(db_name, item["contact_id"])]
    company_ids = {item["contact_id"] for item in receipt["plan"] if item.get("data", {}).get("entity_type") == "company"}
    for item in pending:
        if item["data"].get("company_id") not in company_ids:
            await _require_company(db_name, item["data"])
    used = await crm_repository.count_contacts(db_name)
    if policy.limit is not None and used + len(pending) > policy.limit:
        raise ConflictError(f"CRM contact limit allows {max(0, policy.limit-used)} additional records; this import needs {len(pending)}.")
    if not await crm_repository.import_receipt(db_name, idempotency_key):
        await crm_repository.save_import_plan(db_name, receipt)
    try:
        result = await crm_repository.import_contacts(db_name, tenant_slug=tenant.slug, receipt=receipt)
    except ValueError as exc:
        from fastapi import HTTPException
        raise HTTPException(503, "Import requires reconciliation; some rows may have saved. Keep the original import key. " + str(exc)) from exc
    prior_audit = db.scalar(select(AuditEventModel.id).where(AuditEventModel.tenant_id == str(tenant.id), AuditEventModel.subject_id == idempotency_key, AuditEventModel.action == "business.crm.contacts.imported"))
    if not prior_audit:
        platform_repository.create_audit_event(db, tenant_id=str(tenant.id), actor_user_id=actor_user_id,
            action="business.crm.contacts.imported", subject_type="business_crm_import", subject_id=idempotency_key,
            metadata_json={"imported": result["imported"], "duplicates": result["duplicates"]}, force=True)
    db.commit()
    await crm_repository.complete_import(db_name, idempotency_key, result)
    return result
