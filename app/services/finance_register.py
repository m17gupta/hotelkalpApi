"""Tenant-owned Finance register with optional, read-only source projections."""
from datetime import UTC, datetime
from hashlib import sha256
import json

from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError

from app.services.kalp_hotel.finance_ledger import summarize

CONNECTIONS = "finance_connections"
MANUAL_RECORDS = "finance_manual_records"
AUDIT = "audit_events"


def _public(value):
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _public(item) for key, item in value.items() if key not in {"_property_id", "requestFingerprint", "request_key"}}
    if isinstance(value, list):
        return [_public(item) for item in value]
    return str(value) if value.__class__.__name__ == "ObjectId" else value


async def connection_state(database):
    row = await database[CONNECTIONS].find_one({"_id": "hotel"}) or {}
    return {"source": "hotel", "enabled": row.get("enabled") is True,
            "revision": int(row.get("revision", 0)), "mode": "read_only_projection"}


async def configure_hotel(database, *, enabled: bool, expected_revision: int, actor: str):
    current = await connection_state(database)
    if current["revision"] != expected_revision:
        raise HTTPException(409, "Finance connection changed. Reload before saving.")
    now = datetime.now(UTC)
    try:
        result = await database[CONNECTIONS].update_one(
            {"_id": "hotel", "revision": expected_revision},
            {"$set": {"enabled": enabled, "updatedAt": now, "updatedBy": actor}, "$inc": {"revision": 1}},
            upsert=expected_revision == 0,
        )
    except DuplicateKeyError:
        raise HTTPException(409, "Connection changed. Refresh the register.") from None
    if not result.matched_count and result.upserted_id is None:
        raise HTTPException(409, "Finance connection changed. Reload before saving.")
    await database[AUDIT].insert_one({"action": "finance.connection.updated", "source": "hotel",
                                      "enabled": enabled, "actorId": actor, "at": now})
    return await connection_state(database)


async def create_expense(database, payload: dict, actor: str):
    identity = "expense-" + sha256(payload["request_key"].encode()).hexdigest()
    fingerprint = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    existing = await database[MANUAL_RECORDS].find_one({"_id": identity})
    if existing:
        if existing["requestFingerprint"] != fingerprint:
            raise HTTPException(409, "Request key was used for different expense details.")
        return _public(existing)
    now = datetime.now(UTC)
    record = {"_id": identity, "recordType": "expense", "source": {"kind": "manual", "id": identity},
              "status": "recorded", **payload, "requestFingerprint": fingerprint,
              "createdAt": now, "createdBy": actor, "auditRevision": 1}
    try:
        await database[MANUAL_RECORDS].insert_one(record)
    except DuplicateKeyError:
        winner = await database[MANUAL_RECORDS].find_one({"_id": identity})
        if not winner or winner["requestFingerprint"] != fingerprint:
            raise HTTPException(409, "Request key conflict. Review the expense history.") from None
        return _public(winner)
    await database[AUDIT].insert_one({"action": "finance.expense.recorded", "recordId": identity,
                                      "actorId": actor, "at": now})
    return _public(record)


async def _hotel_records(database):
    invoices = await database["hotel_invoices"].find({"status": "issued"}).sort("issuedAt", -1).limit(501).to_list(length=501)
    if len(invoices) > 500:
        raise HTTPException(409, "Hotel Finance projection requires pagination.")
    records = []
    for invoice in invoices:
        invoice_id = str(invoice["_id"])
        events = await database["hotel_finance_events"].find({"invoiceId": invoice_id}).sort("createdAt", 1).limit(1001).to_list(length=1001)
        if len(events) > 1000:
            raise HTTPException(409, "Hotel settlement history requires pagination.")
        summary = summarize(invoice, events)
        records.append({"id": "hotel-invoice:" + invoice_id, "recordType": "invoice",
                        "source": {"kind": "hotel_invoice", "id": invoice_id, "url": "/hotel/invoices/" + invoice_id},
                        "stream": invoice.get("invoiceStream") or "rooms", "number": invoice.get("number"),
                        "issuedSnapshot": True, "issuedAt": _public(invoice.get("issuedAt")),
                        "party": _public((invoice.get("data") or {}).get("invoice", {}).get("client", {})),
                        "summary": summary})
    return records


async def list_register(database, *, hotel=True, expenses=True):
    connection = await connection_state(database) if hotel else None
    records = await expense_history(database) if expenses else []
    if connection and connection["enabled"]:
        records.extend(await _hotel_records(database))
    return {"connection": connection, "records": records,
            "provenance": "Selected sources only", "bars": breakdown(records)}


def breakdown(records):
    groups = {}
    for row in records:
        summary = row.get("summary")
        if summary:
            if summary.get("isTest") or summary.get("mode") not in (None, "recorded"):
                continue
            amounts = {"Net paid": summary["netPaidMinor"], "Outstanding": summary["balanceMinor"],
                       "Refunded": summary["refundedMinor"], "Refund due": summary["refundDueMinor"]}
            currency = summary["currency"]
        else:
            currency = row["currency"]
            amounts = {row["category"]: row["amount_minor"]}
        group = "Settlement" if summary else "Expenses"
        totals = groups.setdefault((currency, group), {})
        if any(abs(value) > 9_007_199_254_740_991 for value in amounts.values()):
            raise HTTPException(409, "Chart amount exceeds safe display precision.")
        for label, amount in amounts.items():
            totals[label] = totals.get(label, 0) + amount
            if abs(totals[label]) > 9_007_199_254_740_991:
                raise HTTPException(409, "Chart total exceeds safe display precision.")
    return [{"currency": code, "group": group, "values": values}
            for (code, group), values in groups.items()]


async def expense_history(database):
    manual = await database[MANUAL_RECORDS].find({}).sort("createdAt", -1).limit(501).to_list(length=501)
    if len(manual) > 500:
        raise HTTPException(409, "Manual Finance records require pagination.")
    return [_public(row) for row in manual]
