"""Control-plane restrictions. Descendants can narrow, never override a ceiling."""
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from app.db.models import AgentPolicyModel, AgencyModel, TenantModel
from app.repositories.platform import create_audit_event
from app.services.errors import ConflictError, NotFoundError, ValidationError

PLATFORM = {"platform_owner", "platform_admin", "super_admin"}
AGENCY = {"agency", "agency_admin", "agency_owner"}
DEFAULT = {"enabled": True, "allowedSkills": None, "maxInputChars": 16000, "delegateAgencyControl": False}


def _row(db, kind, key):
    return db.get(AgentPolicyModel, f"{kind}:{key}")


def _policy(db, kind, key):
    row = _row(db, kind, key)
    return {**DEFAULT, **(row.policy_json if row else {})}


def _target(db, kind, key):
    if kind == "platform":
        if key != "root":
            raise NotFoundError("Platform policy not found.")
        return None
    target = db.get(AgencyModel if kind == "agency" else TenantModel, key)
    if target is None:
        raise NotFoundError("Policy target not found.")
    return target


def _access(db, session, kind, key, write=False):
    if not session.user_id:
        raise HTTPException(401, "Authentication required.")
    target = _target(db, kind, key)
    if session.role in PLATFORM:
        return target
    if kind == "platform" and not write:
        return target
    own_agency = session.agency_id
    if session.role not in AGENCY:
        business = db.get(TenantModel, session.tenant_id)
        own_agency = business.agency_id if business else None
    if session.role in AGENCY:
        in_scope = (kind == "agency" and str(key) == str(own_agency)) or (kind == "business" and str(target.agency_id) == str(own_agency))
    else:
        in_scope = (kind == "agency" and str(key) == str(own_agency)) or (kind == "business" and str(key) == str(session.tenant_id))
    if not in_scope:
        raise HTTPException(403, "Policy target is outside your scope.")
    if write and (session.role not in AGENCY or not _policy(db, "platform", "root")["delegateAgencyControl"]):
        raise HTTPException(403, "Platform admin has not delegated Agent policy management to this role.")
    return target


def effective(db, kind, key):
    target = _target(db, kind, key)
    layers = [("platform", "root")]
    if kind == "agency":
        layers.append((kind, key))
    if kind == "business":
        layers.extend([("agency", str(target.agency_id)), (kind, key)])
    result = dict(DEFAULT)
    evidence = []
    for scope, scope_id in layers:
        row = _row(db, scope, scope_id)
        policy = _policy(db, scope, scope_id)
        result["enabled"] = result["enabled"] and policy["enabled"]
        result["maxInputChars"] = min(result["maxInputChars"], policy["maxInputChars"])
        if policy["allowedSkills"] is not None:
            result["allowedSkills"] = sorted(set(policy["allowedSkills"]) if result["allowedSkills"] is None else set(result["allowedSkills"]) & set(policy["allowedSkills"]))
        evidence.append({"scope": scope, "scopeId": scope_id, "version": row.version if row else 0})
    result["delegateAgencyControl"] = _policy(db, "platform", "root")["delegateAgencyControl"]
    return {**result, "layers": evidence}


def view(db, session, kind, key):
    target = _access(db, session, kind, key)
    from app.services.agent import _SKILLS
    row = _row(db, kind, key)
    can_manage = session.role in PLATFORM or (session.role in AGENCY and kind != "platform" and _policy(db, "platform", "root")["delegateAgencyControl"])
    return {"skills": [{"id": key, "title": value[1]["title"]} for key, value in _SKILLS.items()], "scope": kind, "scopeId": key, "name": getattr(target, "display_name", None) or getattr(target, "name", None) or "Platform", "version": row.version if row else 0, "policy": _policy(db, kind, key), "effective": effective(db, kind, key), "canManage": can_manage}


def save(db, session, kind, key, payload):
    _access(db, session, kind, key, write=True)
    from app.services.agent import _SKILLS
    if payload.allowedSkills is not None and set(payload.allowedSkills) - _SKILLS.keys():
        raise ValidationError("Policy contains unknown skills.")
    if kind != "platform" and payload.delegateAgencyControl:
        raise ValidationError("Only the platform policy can delegate Agency control.")
    if not payload.reason.strip():
        raise ValidationError("A policy change reason is required.")
    policy = payload.model_dump(exclude={"expectedVersion", "reason"})
    if policy["allowedSkills"] is not None:
        policy["allowedSkills"] = sorted(set(policy["allowedSkills"]))
    actor = str(session.user_id)
    try:
        if payload.expectedVersion == 0:
            db.add(AgentPolicyModel(id=f"{kind}:{key}", scope_type=kind, scope_id=key, policy_json=policy, version=1, updated_by=actor))
            db.flush()
        else:
            result = db.execute(update(AgentPolicyModel).where(AgentPolicyModel.id == f"{kind}:{key}", AgentPolicyModel.version == payload.expectedVersion).values(policy_json=policy, version=payload.expectedVersion+1, updated_by=actor))
            if result.rowcount != 1:
                raise ConflictError("Policy changed. Reload it before saving.")
        create_audit_event(db, tenant_id=key if kind == "business" else None, actor_user_id=actor, action="companion.policy.updated", subject_type=f"agent_policy_{kind}", subject_id=key, metadata_json={"version": payload.expectedVersion+1, "policy": policy, "reason": payload.reason.strip()})
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ConflictError("Policy changed. Reload it before saving.") from exc
    except Exception:
        db.rollback()
        raise
    db.expire_all()
    return view(db, session, kind, key)


def enforce(db, session, skill_id=None, input_chars=0):
    policy = effective(db, "business", session.tenant_id)
    if not policy["enabled"]:
        raise HTTPException(403, "Agent is paused by an inherited policy.")
    allowed = policy["allowedSkills"]
    if allowed is not None and skill_id not in allowed:
        raise HTTPException(403, "Select and complete a skill allowed by the Agent policy.")
    if input_chars > policy["maxInputChars"]:
        raise ValidationError(f"Input exceeds the effective {policy['maxInputChars']} character limit.")
    return policy


def targets(db, session, kind, search, limit, offset):
    if not session.user_id:
        raise HTTPException(401, "Authentication required.")
    model = AgencyModel if kind == "agency" else TenantModel
    query = select(model)
    if session.role not in PLATFORM:
        if session.role in AGENCY:
            query = query.where((AgencyModel.id == session.agency_id) if kind == "agency" else (TenantModel.agency_id == session.agency_id))
        elif kind == "business":
            query = query.where(TenantModel.id == session.tenant_id)
        else:
            tenant = db.get(TenantModel, session.tenant_id)
            query = query.where(AgencyModel.id == (tenant.agency_id if tenant else ""))
    query = query.where(model.slug.contains(search, autoescape=True)).order_by(model.slug).offset(offset).limit(limit+1)
    rows = list(db.scalars(query))
    return {"items": [{"id": row.id, "slug": row.slug, "name": getattr(row, "display_name", None) or row.name} for row in rows[:limit]], "nextOffset": offset+limit if len(rows)>limit else None}
