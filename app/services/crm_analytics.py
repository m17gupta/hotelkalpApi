"""Canonical scoped CRM metrics and matching drilldowns; never estimated series."""
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import HTTPException
from app.repositories import crm_analytics as repository
from app.repositories import business_crm
from app.services import crm_sources

VERSION = "business.crm.analytics.v1"
KINDS = {"contacts": "contact", "enquiries": "real_estate_enquiries", "leads": "real_estate_leads", "visits": "real_estate_site_visits"}

def instant(value):
    if isinstance(value, str):
        try: value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError: return None
    if not isinstance(value, datetime): return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value

def synthetic(row):
    return bool(row.get("sampleData") or any("synthetic" in str(tag).lower() for tag in row.get("tags", []))
                or any("synthetic" in str(row.get(field) or "").lower() for field in ("message", "requirements", "notes")))

def make_view(*, business_id, timezone, start, end, source, group, resources, states, groups, links=None, now=None):
    now = now or datetime.now(UTC)
    zone = ZoneInfo(timezone)
    today = now.astimezone(zone).date()
    lower = datetime.combine(start, time.min, zone).astimezone(UTC)
    upper = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(UTC)
    metrics, records = [], {}
    states = {key: dict(value) for key, value in states.items()}
    missing = {}
    for kind, rows in resources.items():
        field = "scheduled_at" if kind == "visits" else "createdAt"
        missing[kind] = sum(instant(r.get(field)) is None for r in rows or [])
        if missing[kind] and states[kind]["status"] == "available":
            states[kind] = {"status": "unavailable", "reason": f"{missing[kind]} records have missing or invalid {field}; date-scoped counts cannot be complete."}
    def selection(rows, field="createdAt"):
        return [r for r in (rows or []) if (stamp := instant(r.get(field))) and lower <= stamp < upper]
    def refs(rows, resource, field="createdAt"):
        return [{"id": r["id"], "kind": KINDS[resource],
                 "label": r.get("name") or ("Site visit · " + str(r.get("scheduled_at") or r["id"])),
                 "at": instant(r.get(field)).isoformat() if instant(r.get(field)) else None,
                 "status": r.get("stage") or r.get("status"), "synthetic": synthetic(r)} for r in rows]
    def add(identity, label, rows, resource, definition, section="summary", field="createdAt", reason=None, denominator=None):
        state = states[resource]
        if reason: state = {"status": "unavailable", "reason": reason}
        available = state["status"] == "available"
        metrics.append({"id": identity, "label": label, "section": section, "value": len(rows) if available else None,
                        "status": state["status"], "reason": state.get("reason"), "definition": definition,
                        "denominator": denominator if available else None, "drilldown": available})
        if available: records[identity] = refs(rows, resource, field)
    all_contacts = resources.get("contacts") or []
    source_options = sorted({str(r.get("acquisition_source") or "Unspecified") for r in all_contacts}
                            | {str(r.get("source") or "Unspecified") for r in resources.get("enquiries") or []})
    contact_rows = [r for r in all_contacts if (not source or (r.get("acquisition_source") or "Unspecified") == source)
                    and (not group or (r.get("category_id") or "uncategorized") == group)]
    created = selection(contact_rows)
    people = [r for r in created if r.get("entity_type") != "company"]
    companies = [r for r in created if r.get("entity_type") == "company"]
    add("contacts_created", "People added", people, "contacts", "Saved person contacts created within the inclusive date range.")
    add("companies_created", "Companies added", companies, "contacts", "Saved company entities created within the inclusive date range.")
    due = selection([r for r in contact_rows if r.get("entity_type") != "company" and r.get("stage") not in {"won", "lost"}], "next_follow_up_at")
    overdue = [r for r in due if instant(r["next_follow_up_at"]).astimezone(zone).date() < today]
    upcoming = [r for r in due if instant(r["next_follow_up_at"]).astimezone(zone).date() >= today]
    due_basis = "Open person contacts with a saved follow-up date inside the selected range, compared with today in the business timezone; not inferred from source records."
    followup_reason = "Some saved follow-up dates are invalid; the backlog cannot be complete." if any(r.get("next_follow_up_at") and instant(r["next_follow_up_at"]) is None for r in contact_rows) else None
    add("followups_overdue", "Overdue follow-ups", overdue, "contacts", due_basis, field="next_follow_up_at", reason=followup_reason)
    add("followups_upcoming", "Today / upcoming follow-ups", upcoming, "contacts", due_basis, field="next_follow_up_at", reason=followup_reason)
    for g in groups:
        add("group:" + g["id"], g["name"], [r for r in created if (r.get("category_id") or "uncategorized") == g["id"]],
            "contacts", "Saved people and companies created in the range, grouped by their current selected CRM group.", "groups")
    for original in sorted({r.get("acquisition_source") or "Unspecified" for r in created}):
        add("contact_source:" + original, original, [r for r in created if (r.get("acquisition_source") or "Unspecified") == original],
            "contacts", "Original acquisition source of CRM records created in the range; import is not treated as original acquisition.", "contact_sources")
    native_reason = "Explicit CRM-to-source links could not be read completely; group-filtered activity is unavailable." if group and links is None else None
    if group and states["contacts"]["status"] != "available":
        native_reason = "CRM group membership is unavailable; domain activity cannot be filtered completely."
    group_contacts = {r["id"] for r in all_contacts if (r.get("category_id") or "uncategorized") == group}
    def linked(row, kind):
        return not group or any(e["contact_id"] in group_contacts and e["source"] == KINDS[kind] and e["record_id"] == row["id"] for e in links or [])
    enquiries = selection([r for r in resources.get("enquiries") or [] if linked(r, "enquiries") and (not source or (r.get("source") or "Unspecified") == source)])
    leads = selection([r for r in resources.get("leads") or [] if linked(r, "leads") and (not source or (r.get("source") or "Unspecified") == source)])
    add("enquiries", "Property enquiries", enquiries, "enquiries", "Enquiries created in the range, including their current statuses.", reason=native_reason)
    eligible = [r for r in enquiries if r.get("status") not in {"spam", "archived"}]
    lead_index = {r["id"]: r for r in resources.get("leads") or []}
    converted = [r for r in eligible if (lead := lead_index.get(str(r.get("lead_id") or ""))) and str(lead.get("enquiry_id")) == r["id"]]
    conversion_reason = native_reason or (None if states["leads"]["status"] == "available" else "Lead references are unavailable, so enquiry conversion cannot be verified.")
    add("enquiries_to_leads", "Enquiries linked to leads", converted, "enquiries",
        "Numerator: eligible enquiries created in range with reciprocal saved enquiry/lead IDs. Denominator: enquiries created in range excluding spam/archived. Observed as of this refresh; this is not a deal or revenue conversion.",
        reason=conversion_reason, denominator=len(eligible))
    add("leads_open", "Open property leads", [r for r in leads if r.get("stage") not in {"converted", "lost"}],
        "leads", "Leads created in the range whose current stage is neither converted nor lost.", reason=native_reason)
    for stage in ("new", "contacted", "qualified", "site_visit_scheduled", "negotiation", "converted", "lost"):
        add("lead_stage:" + stage, stage.replace("_", " ").title(), [r for r in leads if r.get("stage") == stage],
            "leads", "Current stage of leads created in range. This is a stage distribution, not historical transition/conversion rates.", "lead_stages", reason=native_reason)
    for origin in sorted({r.get("source") or "Unspecified" for r in enquiries}):
        add("enquiry_source:" + origin, origin, [r for r in enquiries if (r.get("source") or "Unspecified") == origin],
            "enquiries", "Saved enquiry source for enquiries created in the range.", "enquiry_sources", reason=native_reason)
    visit_reason = native_reason
    visits = selection([r for r in resources.get("visits") or [] if linked(r, "visits")], "scheduled_at")
    if source:
        if states["leads"]["status"] != "available": visit_reason = "Lead sources are unavailable; visit source filtering cannot be verified."
        else: visits = [r for r in visits if (lead_index.get(str(r.get("lead_id") or "")) or {}).get("source", "Unspecified") == source]
    for state in ("scheduled", "confirmed", "completed", "cancelled", "no_show"):
        add("visit_status:" + state, state.replace("_", " ").title(), [r for r in visits if r.get("status") == state],
            "visits", "Visits with a scheduled date inside the selected range, grouped by their saved current status.", "visits", field="scheduled_at", reason=visit_reason)
    for outcome in ("interested", "follow_up", "not_interested", "offer_made"):
        add("visit_outcome:" + outcome, outcome.replace("_", " ").title(), [r for r in visits if r.get("outcome") == outcome],
            "visits", "Recorded visit outcomes for visits scheduled in the range; no outcome is inferred from visit status.", "visit_outcomes", field="scheduled_at", reason=visit_reason)
    add("visit_outcome:not_recorded", "Outcome not recorded", [r for r in visits if not r.get("outcome")],
        "visits", "Visits scheduled in the range with no saved outcome. Missing outcomes are not counted as unsuccessful.", "visit_outcomes", field="scheduled_at", reason=visit_reason)
    add("staff_workload", "Staff workload", [], "leads", "Requires canonical staff assignment and owning-domain row visibility.",
        reason="Staff assignments are not yet linked to CRM contacts in the property workflow. Workload reporting and staff filtering are unavailable.")
    daily = []
    cursor = start
    while cursor <= end:
        match = lambda rows: sum(instant(r["createdAt"]).astimezone(zone).date() == cursor for r in rows)
        daily.append({"date": cursor.isoformat(), "people": match(people), "companies": match(companies)})
        cursor += timedelta(days=1)
    return {"contractVersion": VERSION, "businessId": business_id, "observedAt": now.isoformat(),
            "range": {"start": start.isoformat(), "end": end.isoformat(), "timezone": timezone, "today": today.isoformat()},
            "filters": {"source": source or "", "group": group or "", "staff": "", "staffStatus": "unavailable"},
            "sourceOptions": source_options, "groups": [{"id": g["id"], "name": g["name"]} for g in groups],
            "metrics": metrics, "growth": daily if states["contacts"]["status"] == "available" else None,
            "coverage": states, "invalidDates": missing, "sampleRecordsIncluded": sum(synthetic(r) for rows in resources.values() for r in rows or []),
            "recordLimit": repository.LIMIT, "_records": records}

async def build(db, session, start=None, end=None, source="", group="", staff=""):
    tenant = crm_sources.scope(db, session)
    controls = crm_sources.read_business_controls(tenant.id, tenant.slug, tenant.mongo_db_name)
    timezone = (controls[2].get("localization") or {}).get("timezone")
    if not timezone:
        raise HTTPException(409, "Business timezone is not configured. An authorized business administrator must set it before date-based CRM analytics are available.")
    try: zone = ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise HTTPException(409, "Business timezone is invalid. Review permitted business localization settings.")
    today = datetime.now(UTC).astimezone(zone).date()
    start, end = start or today - timedelta(days=29), end or today
    if end < start or (end - start).days > 365: raise HTTPException(422, "Choose an inclusive range of 1–366 days.")
    if staff: raise HTTPException(422, "Canonical staff assignment filtering is unavailable. No broader results were returned.")
    states = {"contacts": {"status": "available", "reason": None}}
    resources = {"contacts": await repository.read_rows(tenant.mongo_db_name, "contacts")}
    specs = {"enquiries": crm_sources.SOURCES["real_estate_enquiries"], "leads": crm_sources.SOURCES["real_estate_leads"],
             "visits": ("real_estate", "real_estate.visits.read", None, None, None, "Site visits", "person", "")}
    for kind, spec in specs.items():
        status = crm_sources.access(db, session, tenant, spec, controls)
        if status == "available" and "real_estate.analytics.read" not in (session.permissions or []): status = "permission_required"
        reason = None if status == "available" else ("This metric requires the owning Real Estate module and its read/analytics permissions." if status != "not_applicable" else "Real Estate activity is not applicable to this business.")
        states[kind] = {"status": status, "reason": reason}
        resources[kind] = await repository.read_rows(tenant.mongo_db_name, kind) if status == "available" else None
    for kind, rows in resources.items():
        if rows is None and states[kind]["status"] == "available":
            states[kind] = {"status": "unavailable", "reason": "More than 10,000 records require the owning domain aggregation service. Partial counts are not shown."}
    groups = await business_crm.list_categories(tenant.mongo_db_name, crm_sources.enabled_verticals(tenant.vertical_packs))
    if group and group not in {g["id"] for g in groups}: raise HTTPException(422, "Choose an existing group in this business.")
    links = await repository.read_links(tenant.mongo_db_name) if group else []
    return make_view(business_id=str(tenant.id), timezone=timezone, start=start, end=end, source=source, group=group,
                     resources=resources, states=states, groups=groups, links=links)

async def view(db, session, **filters):
    data = await build(db, session, **filters)
    data.pop("_records")
    return data

async def drilldown(db, session, metric, page=1, **filters):
    data = await build(db, session, **filters)
    rows = data.pop("_records").get(metric)
    if rows is None: raise HTTPException(409, "This metric is unavailable for the current scope and filters.")
    return {"contractVersion": VERSION, "businessId": data["businessId"], "kind": "records", "metric": metric,
            "range": data["range"], "items": rows[(page-1)*25:page*25], "total": len(rows), "page": page, "pageSize": 25,
            "observedAt": data["observedAt"]}
