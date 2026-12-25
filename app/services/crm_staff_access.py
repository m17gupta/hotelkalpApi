"""Explicit CRM staff ↔ existing Access linkage. Access remains the authority."""
from datetime import UTC, datetime
from hashlib import sha256
import json
import re
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from sqlalchemy import select
from app.core.config import get_settings
from app.db import mongo
from app.db.models import UserModel, ScopeInvitationModel
from app.repositories import business_crm as records
from app.repositories.platform import create_audit_event
from app.services.business_crm import update_contact, _lock_tenant
from app.services.business_staff_directory import candidate_query, grant, GLOBAL
from app.services.crm_relationships import require_staff_contact, business_scope
from app.services.invitation_management import managed_tenant, invitation_roles, invitation_detail, serialize
from app.services.invitations import invite_or_assign_user


def authority(db, session):
    tenant = business_scope(db, tenant_id=session.tenant_id, db_name=session.tenant_db_name)
    if getattr(session, "role_context_role", None):
        raise HTTPException(403, "Use your own authorized account to manage staff access.")
    managed_tenant(db, session)
    return tenant


def active_user(db, tenant, user_id):
    return db.scalar(candidate_query(tenant).where(UserModel.id == user_id, UserModel.role.not_in(GLOBAL | {"customer", "guest"})))


async def context(db, session, contact_id):
    tenant = authority(db, session)
    contact = await require_staff_contact(db, tenant_id=session.tenant_id, db_name=session.tenant_db_name, contact_id=contact_id)
    database = mongo.get_runtime_motor_database(get_settings(), database_name=session.tenant_db_name)
    raw = await database["business_crm_contacts"].find_one({"_id": {"$in": records._id_candidates(contact_id)}})
    return tenant, contact, database, (raw or {}).get("_staffAccess") or {}


async def view(db, session, contact_id, search=""):
    tenant, contact, database, link = await context(db, session, contact_id)
    state, user_id, role_names, delivery = "no_login_linked", link.get("user_id"), [], None
    if link.get("invitation_id"):
        try:
            invitation = invitation_detail(db, session, link["invitation_id"])
            invitation_state = serialize(invitation)["status"]
            delivery = invitation.delivery_status
            role_names = [invitation.role_name]
            if invitation_state == "accepted" and invitation.accepted_by:
                user_id = invitation.accepted_by
            else:
                state = {"pending": "invitation_pending", "revoked": "access_revoked", "expired": "invitation_expired"}.get(invitation_state, "unavailable")
        except HTTPException:
            state = "unavailable"
    if user_id:
        user = active_user(db, tenant, user_id)
        if user:
            state = "access_active"
            _, role_names = grant(db, user, tenant)
        else:
            state = "access_revoked" if db.get(UserModel, user_id) else "unavailable"
    query = candidate_query(tenant).where(UserModel.role.not_in(GLOBAL | {"customer", "guest"}))
    if search.strip():
        query = query.where(UserModel.name.icontains(search.strip(), autoescape=True) | UserModel.email.icontains(search.strip(), autoescape=True))
    users = db.scalars(query.order_by(UserModel.email).limit(50)).all()
    invitations = db.scalars(select(ScopeInvitationModel).where(ScopeInvitationModel.scope_type == "tenant", ScopeInvitationModel.scope_id == str(tenant.id), ScopeInvitationModel.status == "pending").order_by(ScopeInvitationModel.created_at.desc()).limit(50)).all()
    return {"contractVersion": "business.crm.staff-access.v1", "businessId": str(tenant.id), "contactId": contact_id,
            "state": state, "roles": role_names, "deliveryStatus": delivery, "updatedAt": contact.get("updatedAt"),
            "linkedUserId": user_id, "linkedInvitationId": link.get("invitation_id"),
            "users": [{"id": u.id, "name": u.name or u.email, "email": u.email} for u in users],
            "invitations": [{"id": i.id, "email": i.email, "role": i.role_name} for i in invitations if serialize(i)["status"] == "pending"],
            "assignableRoles": invitation_roles(db, session)["items"], "optionLimit": 50,
            "recipientEmail": contact.get("email"), "recipientName": contact["name"]}


async def link(db, session, contact_id, *, kind, target_id, expected_updated_at):
    tenant, contact, database, existing = await context(db, session, contact_id)
    _lock_tenant(db, str(tenant.id))
    if kind == "user":
        if not active_user(db, tenant, target_id):
            raise HTTPException(409, "Choose an existing authorized user in this business.")
        association = {"user_id": target_id}
    elif kind == "invitation":
        invitation = invitation_detail(db, session, target_id)
        if serialize(invitation)["status"] not in {"pending", "accepted"}:
            raise HTTPException(409, "Choose a pending or accepted invitation in this business.")
        association = {"invitation_id": target_id}
        if invitation.status == "accepted" and invitation.accepted_by:
            association["user_id"] = invitation.accepted_by
    elif kind == "none":
        association = {}
    else:
        raise HTTPException(422, "Choose an account, invitation or no link.")
    # A staff identity cannot silently share an account/invitation with another contact.
    for key, value in association.items():
        duplicate = await database["business_crm_contacts"].find_one({f"_staffAccess.{key}": value, "_id": {"$nin": records._id_candidates(contact_id)}})
        if duplicate:
            raise HTTPException(409, "This access is already linked to another CRM contact. Review that contact first.")
    if association.get("user_id"):
        accepted_ids = list(db.scalars(select(ScopeInvitationModel.id).where(
            ScopeInvitationModel.scope_type == "tenant", ScopeInvitationModel.scope_id == str(tenant.id),
            ScopeInvitationModel.accepted_by == association["user_id"], ScopeInvitationModel.status == "accepted")).all())
        if accepted_ids and await database["business_crm_contacts"].find_one({
            "_staffAccess.invitation_id": {"$in": accepted_ids}, "_id": {"$nin": records._id_candidates(contact_id)}}):
            raise HTTPException(409, "This account's accepted invitation already identifies another CRM contact.")
    if association != existing:
        await update_contact(db, tenant_slug=session.tenant_id, db_name=session.tenant_db_name, actor_user_id=session.user_id,
                             contact_id=contact_id, data={"_staffAccess": association, "expected_updated_at": expected_updated_at})
        create_audit_event(db, tenant_id=str(tenant.id), actor_user_id=session.user_id, action="business.crm.staff.access_linked",
                           subject_type="business_crm_contact", subject_id=contact_id, metadata_json={"kind": kind, "target_id": target_id}, force=True)
        db.commit()
    if association:
        await database["business_crm_access_commands"].update_many({"contact_id": contact_id, "state": "pending"}, {"$set": {"state": "reconciled"}})
    return await view(db, session, contact_id)


async def invite(db, session, contact_id, *, role, email, expected_updated_at, key):
    tenant, contact, database, existing = await context(db, session, contact_id)
    _lock_tenant(db, str(tenant.id))
    if role not in {r["id"] for r in invitation_roles(db, session)["items"]}:
        raise HTTPException(403, "Choose an allowed business role.")
    if not contact.get("email") or email.strip().casefold() != contact["email"].strip().casefold():
        raise HTTPException(409, "Review and save this staff contact's recipient email first.")
    if not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email.strip()):
        raise HTTPException(422, "Save a valid staff email before requesting access.")
    identity = sha256(json.dumps([str(tenant.id), session.user_id, contact_id, key]).encode()).hexdigest()
    fingerprint = sha256(json.dumps([role, email.strip().casefold(), expected_updated_at]).encode()).hexdigest()
    commands = database["business_crm_access_commands"]
    prior = await commands.find_one({"_id": identity})
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409, "This access request key belongs to a different selection.")
        if prior.get("state") in {"confirmed", "reconciled"}:
            return await view(db, session, contact_id)
        raise HTTPException(409, "Access may have changed. Review existing users and invitations; do not issue another invitation until confirmed.")
    if await commands.find_one({"contact_id": contact_id, "state": "pending"}):
        raise HTTPException(409, "An earlier access request needs review. Link the confirmed account or invitation before another grant.")
    def stamp(value):
        if isinstance(value, str):
            try:
                value = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                return None
        return value.replace(tzinfo=UTC) if isinstance(value, datetime) and value.tzinfo is None else value
    if stamp(contact.get("updatedAt")) != stamp(expected_updated_at):
        raise HTTPException(409, "This staff contact changed. Reload before giving access.")
    try:
        await commands.insert_one({"_id": identity, "fingerprint": fingerprint, "state": "pending", "contact_id": contact_id, "createdAt": datetime.now(UTC)})
    except DuplicateKeyError:
        raise HTTPException(409, "This access request is already being processed. Reload its status.")
    # Canonical Access service rechecks scope, role ceilings and recipient. No CRM auth store.
    result = invite_or_assign_user(db, get_settings(), session, email=email, role_name=role, tenant_ids=[str(tenant.id)], name=contact["name"])
    kind = "user" if result.get("userId") else "invitation"
    target = result.get("userId") or result.get("invitationId")
    if not target:
        raise HTTPException(409, "Access needs review before the contact can be linked.")
    response = await link(db, session, contact_id, kind=kind, target_id=target, expected_updated_at=expected_updated_at)
    await commands.update_one({"_id": identity}, {"$set": {"state": "confirmed", "target_id": target, "kind": kind}})
    return response
