"""Bounded preview/export and preparation for the existing CRM import engine."""
import csv
import io
import re
from datetime import datetime
from fastapi import HTTPException
from app.repositories import business_crm as records, platform as platform_repository
from app.services.crm_policy import effective_policy
from app.services.crm_relationships import business_scope
from app.services.errors import ConflictError, NotFoundError

VERSION = "business.crm.transfer.v1"
FIELDS = ("business_id", "record_key", "entity_type", "name", "email", "phone",
          "organization", "job_title", "category_id", "company_id", "company_ref",
          "acquisition_source", "relationship_types", "stage", "tags", "notes", "next_follow_up_at")
CONTROL_FIELDS = {"business_id", "record_key", "company_ref"}


def identity_keys(row):
    if row.get("entity_type") == "company":
        return {"company:" + row["name"].strip().casefold()}
    values = set()
    if row.get("email"):
        values.add("email:" + row["email"].strip().casefold())
    if row.get("phone"):
        values.add("phone:" + re.sub(r"\D", "", row["phone"]))
    return values


async def prepare(db_name, business_id, rows):
    from app.services.business_crm import _require_category, _require_company, _validate_relationships
    prepared, seen, keys = [], {}, {}
    for index, source in enumerate(rows):
        row = dict(source)
        row["name"] = row["name"].strip()
        row["entity_type"] = row.get("entity_type") or "person"
        row["category_id"] = row.get("category_id") or "uncategorized"
        entry = {"row": index + 1, "name": row["name"], "entity_type": row["entity_type"],
                 "status": "ready", "errors": [], "data": row}
        errors = entry["errors"]
        if len(row["name"]) < 2:
            errors.append("Enter a name of at least two characters.")
        if row.get("business_id") and row["business_id"] != business_id:
            errors.append("This export belongs to another business. Business references cannot be moved implicitly.")
        if row["entity_type"] == "person" and not (row.get("email") or row.get("phone")):
            errors.append("A person needs an email or phone.")
        if row.get("email") and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", row["email"]):
            errors.append("Check the email address.")
        if row.get("phone") and not re.sub(r"\D", "", row["phone"]):
            errors.append("Phone must contain digits.")
        if any(len(tag) > 64 for tag in row.get("tags", [])):
            errors.append("Each tag must be at most 64 characters.")
        try:
            await _require_category(db_name, row["category_id"])
            _validate_relationships(row)
        except (ConflictError, NotFoundError) as exc:
            errors.append(str(exc))
        key = row.get("record_key")
        if key:
            if key in keys:
                errors.append("Record key is repeated in this file.")
                prepared[keys[key]]["errors"].append("Record key is repeated in this file.")
            else:
                keys[key] = index
        if not errors:
            duplicate = await records.find_duplicate(db_name, row)
            duplicate_row = next((seen[k] for k in identity_keys(row) if k in seen), None)
            if duplicate:
                entry.update(status="duplicate", existing={"id": str(duplicate["_id"]),
                    "name": duplicate["name"], "entity_type": duplicate.get("entity_type", "person")})
            elif duplicate_row is not None:
                entry.update(status="duplicate", duplicateRow=duplicate_row + 1)
            else:
                for k in identity_keys(row):
                    seen[k] = index
        prepared.append(entry)
    # Only an explicit existing ID or a new company in this reviewed file may link.
    for entry in prepared:
        row, errors = entry["data"], entry["errors"]
        if entry["status"] == "duplicate":
            continue  # Skipped records are never updated, including relationships.
        if row.get("company_ref") and row.get("company_id"):
            errors.append("Choose company_id or company_ref, not both.")
        if row.get("company_ref"):
            target_index = keys.get(row["company_ref"])
            target = prepared[target_index] if target_index is not None else None
            if row["entity_type"] != "person" or not target or target["entity_type"] != "company":
                errors.append("company_ref must refer to a company record_key in this file.")
            elif target["errors"] or target["status"] != "ready":
                errors.append("Referenced company will not be created. Review the duplicate and choose its exact saved company_id explicitly, or correct the file.")
        try:
            await _require_company(db_name, row)
        except (ConflictError, NotFoundError) as exc:
            errors.append(str(exc))
    for entry in prepared:
        if entry["errors"]:
            entry["status"] = "error"
    return prepared


async def preview(db, session, rows, duplicate_mode="skip"):
    tenant = business_scope(db, tenant_id=session.tenant_id, db_name=session.tenant_db_name)
    entries = await prepare(session.tenant_db_name, str(tenant.id), rows)
    policy = effective_policy(db, str(tenant.id))
    used = await records.count_contacts(session.tenant_db_name)
    new = sum(e["status"] == "ready" for e in entries)
    duplicates = sum(e["status"] == "duplicate" for e in entries)
    invalid = sum(e["status"] == "error" for e in entries)
    remaining = None if policy.limit is None else max(0, policy.limit - used)
    return {"contractVersion": VERSION, "businessId": str(tenant.id), "kind": "preview",
            "rows": [{k: v for k, v in e.items() if k != "data"} for e in entries],
            "newRecords": new, "duplicates": duplicates, "invalid": invalid,
            "remaining": remaining, "entitled": policy.bulk_import, "duplicateMode": duplicate_mode,
            "canImport": policy.bulk_import and not invalid and (duplicate_mode != "stop" or not duplicates)
                and (remaining is None or new <= remaining)}


def spreadsheet_cell(value):
    text = str(value or "")
    if re.match(r"^[\s\x00-\x1f]*[=+\-@]", text) or text[:1] in {"'", "\t", "\r", "\n"}:
        return "'" + text
    return text


async def export(db, session, ids):
    tenant = business_scope(db, tenant_id=session.tenant_id, db_name=session.tenant_db_name)
    if len(set(ids)) != len(ids) or any(len(value) > 128 for value in ids):
        raise HTTPException(422, "Choose up to 500 distinct saved CRM records.")
    found = await records.selected_contacts(session.tenant_db_name, ids)
    if len(found) != len(ids):
        raise HTTPException(409, "Some selected records are unavailable in this business. Refresh the list before exporting.")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(FIELDS)
    for identity in ids:
        row = found[identity]
        company = row.get("company_id")
        values = {field: row.get(field) for field in FIELDS}
        values.update(business_id=str(tenant.id), record_key=identity, entity_type=row.get("entity_type", "person"),
                      company_ref=company if company in found else "", company_id="" if company in found else company,
                      category_id=row.get("category_id") or "uncategorized")
        for field in ("tags", "relationship_types"):
            values[field] = "|".join(row.get(field) or [])
        if isinstance(values.get("next_follow_up_at"), datetime):
            values["next_follow_up_at"] = values["next_follow_up_at"].isoformat()
        writer.writerow([spreadsheet_cell(values[field]) for field in FIELDS])
    content = "\ufeff" + output.getvalue()
    if len(content.encode("utf-8")) > 300000:
        raise HTTPException(422, "This export exceeds 300 KB. Narrow the current filters and export smaller selections.")
    platform_repository.create_audit_event(db, tenant_id=str(tenant.id), actor_user_id=session.user_id,
        action="business.crm.contacts.exported", subject_type="business_crm_export", subject_id=str(tenant.id),
        metadata_json={"count": len(ids), "format": "csv", "version": VERSION}, force=True)
    db.commit()
    return {"contractVersion": VERSION, "businessId": str(tenant.id), "kind": "export", "count": len(ids),
            "filename": "crm-contacts-companies.csv", "csv": content}
