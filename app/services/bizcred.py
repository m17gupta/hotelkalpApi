import base64
import hashlib
from typing import Any

from cryptography.fernet import Fernet

from app.core.config import get_settings as get_app_settings
from app.models.bizcred import BizCredBusiness
from app.repositories import bizcred as bizcred_repo
from app.services.errors import NotFoundError


def _get_fernet() -> Fernet:
    settings = get_app_settings()
    key_bytes = settings.encryption_key.encode()
    key = base64.urlsafe_b64encode(hashlib.sha256(key_bytes).digest())
    return Fernet(key)


def _encrypt_value(plaintext: str) -> str:
    return _get_fernet().encrypt(plaintext.encode()).decode()


def _decrypt_value(ciphertext: str) -> str:
    return _get_fernet().decrypt(ciphertext.encode()).decode()


def _serialize_business(business: BizCredBusiness) -> dict[str, Any]:
    return business.model_dump(by_alias=True, exclude_none=False)


def _serialize_business_public(business: BizCredBusiness) -> dict[str, Any]:
    data = _serialize_business(business)
    data["id"] = str(business.id)
    return data


async def list_businesses(
    db_name: str,
    *,
    q: str | None = None,
    group: str | None = None,
) -> list[dict[str, Any]]:
    businesses = await bizcred_repo.list_businesses(db_name, q=q, group=group)
    return [_serialize_business_public(b) for b in businesses]


async def get_business(db_name: str, *, business_id: str) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    return _serialize_business_public(business)


async def create_business(db_name: str, *, data: dict[str, Any]) -> dict[str, Any]:
    if not data.get("id"):
        import re, uuid
        base = re.sub(r"[^a-z0-9]+", "-", data["name"].strip().lower()).strip("-")
        data["id"] = base[:64] or str(uuid.uuid4())[:8]
    existing = await bizcred_repo.get_business(db_name, business_id=data["id"])
    if existing:
        raise NotFoundError(f"Business '{data['id']}' already exists.")
    
    if "records" in data and isinstance(data["records"], list):
        for record in data["records"]:
            if record.get("secret") and "value" in record and record["value"]:
                try:
                    _decrypt_value(record["value"])
                except Exception:
                    record["value"] = _encrypt_value(record["value"])

    business = await bizcred_repo.create_business(db_name, data=data)
    return _serialize_business_public(business)


async def update_business(
    db_name: str,
    *,
    business_id: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    
    if "records" in data and isinstance(data["records"], list):
        for record in data["records"]:
            if record.get("secret") and "value" in record and record["value"]:
                try:
                    _decrypt_value(record["value"])
                except Exception:
                    record["value"] = _encrypt_value(record["value"])

    result = await bizcred_repo.update_business(db_name, business_id=business_id, data=data)
    return _serialize_business_public(result)


async def delete_businesses(db_name: str, *, ids: list[str]) -> int:
    return await bizcred_repo.delete_businesses(db_name, ids=ids)


async def create_record(
    db_name: str,
    *,
    data: dict[str, Any],
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=data["businessId"])
    if not business:
        raise NotFoundError(f"Business '{data['businessId']}' not found.")
    import uuid
    record_id = str(uuid.uuid4())
    record = {
        "id": record_id,
        "group": data["group"],
        "label": data["label"],
        "key": data["key"],
        "value": _encrypt_value(data["value"]) if data.get("secret") else data["value"],
        "url": data.get("url", ""),
        "loginType": data.get("loginType", ""),
        "secret": data.get("secret", False),
        "linkedProjects": data.get("linkedProjects", []),
        "notes": data.get("notes", ""),
        "provider": data.get("provider"),
        "details": data.get("details"),
    }
    updated = await bizcred_repo.add_record(db_name, business_id=data["businessId"], record=record)
    return _serialize_business_public(updated)


async def get_records(
    db_name: str,
    *,
    business_id: str,
    group: str | None = None,
) -> list[dict[str, Any]]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    records = []
    for r in business.records:
        if group and r.group != group:
            continue
        rec = r.model_dump()
        if rec.get("secret") and rec.get("value"):
            try:
                rec["value"] = _decrypt_value(rec["value"])
            except Exception:
                pass
        records.append(rec)
    return records


async def decrypt_record(
    db_name: str,
    *,
    record_id: str,
) -> dict[str, Any]:
    business_id = None
    businesses = await bizcred_repo.list_businesses(db_name)
    for b in businesses:
        for r in b.records:
            if r.id == record_id:
                business_id = b.id
                break
        if business_id:
            break
    if not business_id:
        raise NotFoundError(f"Record '{record_id}' not found.")
    record_doc = await bizcred_repo.find_record(db_name, business_id=business_id, record_id=record_id)
    if not record_doc:
        raise NotFoundError(f"Record '{record_id}' not found.")
    value = record_doc.get("value", "")
    if record_doc.get("secret"):
        try:
            value = _decrypt_value(value)
        except Exception:
            pass
    return {"id": record_id, "value": value, "businessId": business_id}


def _mask_value(value: str) -> str:
    if not value:
        return "****"
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}****{value[-4:]}"


async def decrypt_record_masked(
    db_name: str,
    *,
    record_id: str,
) -> dict[str, Any]:
    res = await decrypt_record(db_name, record_id=record_id)
    res["value"] = _mask_value(res["value"])
    return res


async def decrypt_record_with_password(
    db_name: str,
    *,
    record_id: str,
    password: str,
) -> dict[str, Any]:
    res = await decrypt_record(db_name, record_id=record_id)
    plaintext = res["value"]

    import os
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from cryptography.hazmat.primitives import hashes

    salt = os.urandom(16)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=100000,
    )
    key = base64.urlsafe_b64encode(kdf.derive(password.encode()))

    f = Fernet(key)
    ciphertext = f.encrypt(plaintext.encode()).decode()

    return {
        "id": record_id,
        "ciphertext": ciphertext,
        "salt": base64.b64encode(salt).decode(),
        "iterations": 100000,
        "businessId": res["businessId"],
    }


async def update_record(
    db_name: str,
    *,
    business_id: str,
    record_id: str,
    data: dict[str, Any],
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    if "value" in data and data.get("secret", False):
        data["value"] = _encrypt_value(data["value"])
    updated = await bizcred_repo.update_record(
        db_name, business_id=business_id, record_id=record_id, data=data
    )
    return _serialize_business_public(updated)


async def delete_record(
    db_name: str,
    *,
    business_id: str,
    record_id: str,
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    record_exists = any(r.id == record_id for r in business.records)
    if not record_exists:
        raise NotFoundError(f"Record '{record_id}' not found in business '{business_id}'.")
    updated = await bizcred_repo.delete_record(
        db_name, business_id=business_id, record_id=record_id
    )
    return _serialize_business_public(updated)


async def add_contact(
    db_name: str,
    *,
    business_id: str,
    contact: dict[str, Any],
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    updated = await bizcred_repo.add_contact(db_name, business_id=business_id, contact=contact)
    return _serialize_business_public(updated)


async def delete_contact(
    db_name: str,
    *,
    business_id: str,
    email: str,
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    updated = await bizcred_repo.delete_contact(db_name, business_id=business_id, email=email)
    return _serialize_business_public(updated)


async def get_settings(db_name: str, *, business_id: str) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    settings = business.settings
    if settings is None:
        from app.models.bizcred import BizCredSettings
        settings = BizCredSettings()
    return settings.model_dump()


async def update_settings(
    db_name: str,
    *,
    business_id: str,
    settings: dict[str, Any],
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    updated = await bizcred_repo.update_settings(db_name, business_id=business_id, settings=settings)
    return updated.settings.model_dump() if updated.settings else {}


async def update_favorite(
    db_name: str,
    *,
    business_id: str,
    favorite: bool,
) -> dict[str, bool]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    await bizcred_repo.update_favorite(db_name, business_id=business_id, favorite=favorite)
    return {"favorite": favorite}


async def update_notes(
    db_name: str,
    *,
    business_id: str,
    notes: list[str],
) -> dict[str, list[str]]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    await bizcred_repo.update_notes(db_name, business_id=business_id, notes=notes)
    return {"notes": notes}


async def add_activity(
    db_name: str,
    *,
    business_id: str,
    message: str,
) -> dict[str, Any]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    updated = await bizcred_repo.add_activity(db_name, business_id=business_id, message=message)
    activity_log = [a.model_dump() for a in (updated.activityLog or [])]
    return activity_log[-1] if activity_log else {}


async def get_activity(
    db_name: str,
    *,
    business_id: str,
) -> list[dict[str, Any]]:
    business = await bizcred_repo.get_business(db_name, business_id=business_id)
    if not business:
        raise NotFoundError(f"Business '{business_id}' not found.")
    return [a.model_dump() for a in (business.activityLog or [])]


async def get_store(db_name: str) -> dict[str, Any]:
    businesses = await bizcred_repo.list_businesses(db_name)
    return {"businesses": [_serialize_business_public(b) for b in businesses]}


async def put_store(
    db_name: str,
    *,
    data: list[dict[str, Any]],
) -> dict[str, Any]:
    for biz_data in data:
        biz_id = biz_data.get("id") or biz_data.get("_id")
        if not biz_id:
            continue
        existing = await bizcred_repo.get_business(db_name, business_id=biz_id)
        if existing:
            await bizcred_repo.update_business(db_name, business_id=biz_id, data=biz_data)
        else:
            biz_data["id"] = biz_id
            await bizcred_repo.create_business(db_name, data=biz_data)
    return await get_store(db_name)
