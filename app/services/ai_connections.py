"""Single business AI selection boundary, shared by all new generation callers.

No provider/network fallback. No implicit commercial-account creation. Credential
ownership does not grant a feature or execution permission. Default changes never
modify the immutable routing/billing snapshot of a job.
"""
from datetime import UTC, datetime, timedelta
import hashlib
import json
from uuid import uuid4
from cryptography.fernet import InvalidToken
from fastapi import HTTPException
from sqlalchemy import delete, select, update, func
from sqlalchemy.exc import IntegrityError
from app.core.credential_crypto import credential_cipher
from app.db.models import (AIConnectionModel, AIDefaultModel, AIJobModel, AIOutputModel,
    ScopeMembershipModel, TenantModel, UserModel)
from app.repositories.platform import create_audit_event
from app.services import agent_policy, commercial
from app.services.ai_google import ProviderFailure
from app.services.ai_providers import CATALOGS, PROVIDERS, adapter_for
from app.services.capability_policy import tenant_capability_policy
from app.services.errors import ValidationError as PolicyValidationError

MANAGED = "kalptree-managed-google"
KALP_AI = "kalp-managed-openai"
MANAGED_PROVIDERS = {MANAGED: "google", KALP_AI: "openai"}
CAPABILITIES = ("text", "image", "video")
VERIFY_MAX_AGE = timedelta(days=7)


def now():
    return datetime.now(UTC)


def aware(value):
    return value.replace(tzinfo=UTC) if value and value.tzinfo is None else value


def permission(session, name):
    if name not in (session.permissions or []):
        raise HTTPException(403, "Your role does not allow this AI operation.")


def scope(db, session):
    tenant = db.get(TenantModel, session.tenant_id) if session.tenant_id else None
    if not session.user_id or not tenant or not tenant.mongo_db_name or tenant.mongo_db_name != session.tenant_db_name:
        raise HTTPException(403, "Select an authorized business.")
    return tenant


def load_runtime_flags(settings, tenant):
    """Read Intelligence's existing canonical records using its precedence.

    Only exact booleans authorize execution. Missing/unreachable configuration
    fails closed. This layer never writes or invents a second BYOK switch.
    """
    from app.db.mongo import get_runtime_mongo_database
    from pymongo.errors import PyMongoError
    try:
        master = get_runtime_mongo_database(settings, database_name=settings.ai_intelligence_master_db)
        business = get_runtime_mongo_database(settings, database_name=tenant.mongo_db_name)
        row = master["onboarded_businesses"].find_one({"tenant_id": tenant.mongo_db_name}, {"settings.ai_runtime": 1}) or {}
        info = business["business_info"].find_one({}, {"settings.ai_runtime": 1, "ai_runtime": 1}) or {}
        settings_blob = row.get("settings") or info.get("settings") or {}
        flags = settings_blob.get("ai_runtime") or info.get("ai_runtime") or {}
        return {"byok_connector_enabled": flags.get("byok_connector_enabled") is True,
                "managed_connector_enabled": flags.get("managed_connector_enabled") is True,
                "source": "intelligence.onboarded_businesses/settings.ai_runtime", "available": True}
    except PyMongoError:
        return {"byok_connector_enabled": False, "managed_connector_enabled": False, "source": "unavailable", "available": False}


class AIConnections:
    def __init__(self, db, session, settings, *, adapter=None, runtime_loader=load_runtime_flags):
        self.db, self.session, self.settings = db, session, settings
        self.tenant = scope(db, session)
        self.tenant_id, self.actor = str(self.tenant.id), str(session.user_id)
        self.adapter = adapter  # Explicit test port; production always routes by pinned provider.
        self.runtime_loader = runtime_loader

    def provider_adapter(self, provider):
        return self.adapter or adapter_for(provider)

    def managed_key(self, provider):
        return getattr(self.settings, f"ai_managed_{provider}_key", None)

    def audit(self, action, subject, metadata=None):
        create_audit_event(self.db, tenant_id=self.tenant_id, actor_user_id=self.actor,
            action="ai." + action, subject_type="ai_connection" if action.startswith("connection") else "ai_job",
            subject_id=subject, metadata_json=metadata or {}, force=True)

    def policy(self):
        features, account = tenant_capability_policy(self.db, self.tenant)
        inherited = agent_policy.effective(self.db, "business", self.tenant_id)
        flags = self.runtime_loader(self.settings, self.tenant)
        enabled = "tenant-ai-governance" in features["codes"] and inherited["enabled"]
        return {"enabled": enabled, "byokEnabled": enabled and "ai.connections.byok" in features["codes"] and flags["byok_connector_enabled"],
                "connectionSetupAllowed": "ai.connections.byok" in features["grantedCodes"] and flags["byok_connector_enabled"] and inherited["enabled"],
                "managedEnabled": enabled and flags["managed_connector_enabled"],
                "capabilities": [c for c in CAPABILITIES if enabled and f"ai.{c}.generate" in features["codes"]],
                "runtimeAvailable": flags["available"], "source": flags["source"], "agent": inherited}

    def enforce_connection_setup(self):
        if not self.policy()["connectionSetupAllowed"]:
            raise HTTPException(403, "Own-provider connections are not allowed by the business package or inherited policy.")

    def enforce(self, capability=None, billing=None, *, prompt=""):
        policy = self.policy()
        if not policy["enabled"]:
            raise HTTPException(403, "AI is not enabled by this business package and inherited policy.")
        if capability and capability not in policy["capabilities"]:
            raise HTTPException(403, "This AI capability is not enabled for the business.")
        if billing and not policy["byokEnabled" if billing == "provider" else "managedEnabled"]:
            raise HTTPException(403, "This billing source is disabled by business AI policy.")
        if capability:
            # Generic generation is not a validated Agent skill. Never trust a
            # caller-supplied skill ID to bypass an inherited skill restriction.
            agent_policy.enforce(self.db, self.session, input_chars=len(prompt))
        return policy

    def visible(self, row):
        return row.owner_id == self.actor or (row.ownership == "business" and self.actor in row.authorized_users and self.actor in self.member_ids())

    def connection(self, key, *, owner=False, lock=False):
        query = select(AIConnectionModel).where(AIConnectionModel.id == key, AIConnectionModel.tenant_id == self.tenant_id)
        row = self.db.scalar(query.with_for_update() if lock else query)
        if row is None or not self.visible(row):
            raise HTTPException(404, "AI connection was not found in your authorized scope.")
        if owner and row.owner_id != self.actor:
            raise HTTPException(403, "Only the connection owner can edit, verify or disconnect this credential.")
        return row

    def binding(self, row):
        return {"tenant": row.tenant_id, "connection": row.id, "owner": row.owner_id,
                "ownership": row.ownership, "provider": row.provider, "revision": row.credential_revision}

    def encrypt(self, row, secret):
        try:
            return credential_cipher(self.settings).encrypt(json.dumps({**self.binding(row), "secret": secret}).encode()).decode()
        except ValueError:
            raise HTTPException(503, "Secure credential storage is unavailable.") from None

    def decrypt(self, row):
        try:
            body = json.loads(credential_cipher(self.settings).decrypt(row.credential_envelope.encode()))
            if any(body.get(k) != v for k, v in self.binding(row).items()):
                raise ValueError("binding")
            return body["secret"]
        except (InvalidToken, ValueError, KeyError, AttributeError, TypeError):
            raise HTTPException(503, "Stored credentials are unavailable. Securely reconnect this account.") from None

    def member_ids(self):
        return set(self.db.scalars(select(ScopeMembershipModel.user_id).where(
            ScopeMembershipModel.scope_type == "business", ScopeMembershipModel.scope_id == self.tenant_id,
            ScopeMembershipModel.status == "active")))

    def sharing(self, ownership, users):
        if ownership == "personal" and users:
            raise HTTPException(422, "Personal connections cannot be shared. Create an explicitly shared business connection.")
        if ownership == "business":
            permission(self.session, "ai.defaults.manage")
        users = sorted(set(users) - {self.actor})
        if set(users) - self.member_ids():
            raise HTTPException(422, "Only active members of this business can be authorized.")
        return users

    def view_connection(self, row):
        expired = row.verified_at and aware(row.verified_at) + VERIFY_MAX_AGE <= now()
        return {"id": row.id, "displayName": row.display_name, "provider": row.provider,
                "projectLabel": row.project_label, "projectLabelVerified": False,
                "ownership": row.ownership, "ownerId": row.owner_id, "authorizedUserIds": row.authorized_users,
                "canManage": row.owner_id == self.actor and "ai.connections.manage" in (self.session.permissions or []),
                "state": "verification_expired" if row.state == "verified" and expired else row.state,
                "models": row.models, "verifiedAt": row.verified_at, "verificationMessage": row.verification_message,
                "verificationScope": "model_catalog_only", "generationAvailability": "not_tested",
                "version": row.version, "credentialConfigured": bool(row.credential_envelope), "billingSource": "provider",
                "providerAccount": {"status": "unavailable", "balance": None, "quota": None, "cost": None, "syncedAt": None,
                    "reason": "This adapter does not have an authorized account billing API. Usage from other apps is unknown."}}

    def managed(self, connection_id=KALP_AI):
        provider = MANAGED_PROVIDERS[connection_id]
        configured = bool(self.managed_key(provider))
        models = [{**m, "creditsPerRequest": self.settings.ai_managed_rates[key]} for key, m in CATALOGS[provider].items()
                  if configured and type(self.settings.ai_managed_rates.get(key)) is int and self.settings.ai_managed_rates[key] > 0]
        return {"id": connection_id, "displayName": "Kalp AI" if provider == "openai" else "Kalptree AI (Google legacy)", "provider": provider, "billingSource": "kalptree",
                "state": "configured" if models else "unavailable", "models": models, "ownership": "platform",
                "pricingUnit": "standard_generation_request", "verifiedAt": None,
                "message": "Uses your existing business credit wallet. Each job requires an explicit credit ceiling." if models else "Managed credentials and reviewed credit rates are not configured."}

    def overview(self):
        permission(self.session, "ai.connections.read")
        rows = self.db.scalars(select(AIConnectionModel).where(AIConnectionModel.tenant_id == self.tenant_id).order_by(AIConnectionModel.created_at))
        defaults = self.db.scalars(select(AIDefaultModel).where(AIDefaultModel.tenant_id == self.tenant_id, AIDefaultModel.scope_key.in_(["business", self.actor])))
        # Do not leak details of a business default unavailable to this actor.
        connections = [self.view_connection(r) for r in rows if self.visible(r)]
        visible_ids = {r["id"] for r in connections} | set(MANAGED_PROVIDERS)
        default_views = [{"capability": r.capability, "scope": "business" if r.scope_key == "business" else "personal",
            "version": r.version, "selection": {k: v for k, v in r.selection.items() if k != "credentialRevision"} if r.selection["connectionId"] in visible_ids else None,
            "availableToYou": r.selection["connectionId"] in visible_ids} for r in defaults]
        snapshot = commercial.account_snapshot(self.db, owner_type="business", owner_id=self.tenant_id) if "commercial.accounts.read" in (self.session.permissions or []) or "ai.defaults.manage" in (self.session.permissions or []) else None
        wallet = snapshot["wallet"] if snapshot else None
        policy = self.policy()
        managed = [self.managed(key) for key in MANAGED_PROVIDERS]
        from app.services.ai_availability import project
        users = []
        if "ai.defaults.manage" in (self.session.permissions or []):
            for user in self.db.scalars(select(UserModel).where(UserModel.id.in_(self.member_ids()))):
                users.append({"id": user.id, "label": user.name or user.email})
        return {"contractVersion": 1, "businessId": self.tenant_id, "syncedAt": now(), "connections": connections, "defaults": default_views,
                "policy": policy, "managed": self.managed(), "managedConnections": managed,
                "availability": project(self, policy, connections, managed),
                "providers": PROVIDERS, "authorizedMemberChoices": users,
                "wallet": {"id": wallet.id, "available": wallet.available_balance, "reserved": wallet.reserved_balance, "unit": wallet.unit, "syncedAt": now()} if wallet else None,
                "unsupported": [{"capability": "video", "reason": "Video/reels adapter is not implemented."}],
                "usageScope": "Kalptree jobs only", "platformFee": {"credits": 0, "reason": "No separate BYOK platform fee is configured."}}

    def create(self, payload):
        permission(self.session, "ai.connections.manage")
        self.enforce_connection_setup()
        users = self.sharing(payload.ownership, payload.authorizedUserIds)
        row = AIConnectionModel(id=str(uuid4()), tenant_id=self.tenant_id, owner_id=self.actor,
            ownership=payload.ownership, authorized_users=users, display_name=payload.displayName,
            project_label=payload.projectLabel, provider=payload.provider, credential_revision=1, version=1, models=[])
        row.credential_envelope = self.encrypt(row, payload.apiKey.get_secret_value())
        self.db.add(row)
        self.audit("connection.created", row.id, {"ownership": row.ownership, "authorizedUserIds": users})
        self.db.commit()
        return self.view_connection(row)

    def edit(self, key, payload):
        permission(self.session, "ai.connections.manage")
        row = self.connection(key, owner=True, lock=True)
        if row.version != payload.expectedVersion or row.state == "disconnected":
            raise HTTPException(409, "Connection changed or disconnected. Reload before editing.")
        row.authorized_users = self.sharing(row.ownership, payload.authorizedUserIds)
        row.display_name, row.project_label = payload.displayName, payload.projectLabel
        if payload.apiKey:
            self.enforce_connection_setup()
            row.credential_revision += 1
            row.credential_envelope = self.encrypt(row, payload.apiKey.get_secret_value())
            row.state, row.models, row.verified_at = "unverified", [], None
            row.verification_message = "Credential changed. Verify models again."
        row.version += 1
        self.audit("connection.updated", row.id, {"version": row.version, "authorizedUserIds": row.authorized_users})
        self.db.commit()
        return self.view_connection(row)

    def verify(self, key, version):
        permission(self.session, "ai.connections.manage")
        self.enforce_connection_setup()
        row = self.connection(key, owner=True)
        if row.version != version or row.state == "disconnected":
            raise HTTPException(409, "Connection changed. Reload before verifying.")
        secret = self.decrypt(row)
        adapter = self.provider_adapter(row.provider)
        self.db.rollback()  # No open database transaction during provider I/O.
        try:
            models = adapter.verify(secret)
            values = {"state": "verified", "models": models, "verified_at": now(),
                "verification_message": "Model access checked. Billing, quota and generation have not been tested."}
        except ProviderFailure as error:
            values = {"state": "verification_failed", "models": [], "verification_message": error.code}
        finally:
            secret = None
        result = self.db.execute(update(AIConnectionModel).where(AIConnectionModel.id == key,
            AIConnectionModel.tenant_id == self.tenant_id, AIConnectionModel.version == version,
            AIConnectionModel.state != "disconnected").values(**values, version=version + 1))
        if result.rowcount != 1:
            self.db.rollback()
            raise HTTPException(409, "Connection changed during verification. Stale verification was discarded.")
        self.audit("connection.verified", key, {"outcome": values["state"]})
        self.db.commit()
        self.db.expire_all()
        return self.view_connection(self.connection(key))

    def disconnect(self, key, version):
        permission(self.session, "ai.connections.manage")
        row = self.connection(key, owner=True, lock=True)
        if row.version != version:
            raise HTTPException(409, "Connection changed. Reload before disconnecting.")
        row.state, row.credential_envelope, row.models = "disconnected", None, []
        row.version += 1
        for default in self.db.scalars(select(AIDefaultModel).where(AIDefaultModel.tenant_id == self.tenant_id)):
            if default.selection["connectionId"] == key:
                self.db.delete(default)
        # Running requests may already be with the provider; retain their outcome/outputs.
        for job in self.db.scalars(select(AIJobModel).where(AIJobModel.tenant_id == self.tenant_id, AIJobModel.status == "queued").with_for_update()):
            if job.selection["connectionId"] == key:
                job.status, job.error_code, job.finished_at = "cancelled", "connection_disconnected", now()
                self.release(job, "connection_disconnected")
        self.audit("connection.disconnected", key)
        self.db.commit()
        return {"disconnected": True, "outputsPreserved": True, "providerKeyRevoked": False,
                "message": "Removed from Kalptree. Revoke the key at your provider to stop other apps using it."}

    def selection(self, key, model, capability, billing, quality="standard"):
        if capability == "video":
            raise HTTPException(422, "No video/reels adapter is available.")
        if key in MANAGED_PROVIDERS:
            if billing != "kalptree":
                raise HTTPException(409, "Confirm Kalptree wallet billing for this selection.")
            provider = MANAGED_PROVIDERS[key]
            entry = next((m for m in self.managed(key)["models"] if m["id"] == model and capability in m["capabilities"]), None)
            if not entry:
                raise HTTPException(503, "This managed model and credit rate are not configured.")
            key_value = self.managed_key(provider).get_secret_value()
            return {"connectionId": key, "provider": provider, "model": model, "capability": capability,
                "quality": quality, "billingSource": billing, "credentialRevision": hashlib.sha256(key_value.encode()).hexdigest(),
                "credits": entry["creditsPerRequest"], "pricingUnit": "standard_generation_request"}
        if billing != "provider":
            raise HTTPException(409, "Confirm provider billing for this connection. No wallet fallback is allowed.")
        row = self.connection(key, lock=True)
        if row.state != "verified" or not row.verified_at or aware(row.verified_at) + VERIFY_MAX_AGE <= now():
            raise HTTPException(409, "Verify this connection before selecting it.")
        catalog = CATALOGS.get(row.provider, {})
        if not any(m["id"] == model and capability in m["capabilities"] for m in row.models) or model not in catalog or capability not in catalog[model]["capabilities"]:
            raise HTTPException(422, "This connection has no verified supported model for that capability.")
        return {"connectionId": row.id, "provider": row.provider, "model": model, "capability": capability,
                "quality": quality, "billingSource": billing, "credentialRevision": row.credential_revision,
                "credits": 0, "pricingUnit": "provider_billed", "ownership": row.ownership}

    def set_default(self, capability, payload):
        permission(self.session, "ai.connections.manage" if payload.scope == "personal" else "ai.defaults.manage")
        self.enforce(billing=payload.billingSource)
        if capability not in self.policy()["capabilities"]:
            raise HTTPException(403, "This capability is not enabled for the business.")
        selected = self.selection(payload.connectionId, payload.model, capability, payload.billingSource, payload.quality)
        if payload.scope == "business" and selected.get("ownership") == "personal":
            raise HTTPException(422, "A personal connection cannot become a business default.")
        scope_key = "business" if payload.scope == "business" else self.actor
        row = self.db.scalar(select(AIDefaultModel).where(AIDefaultModel.tenant_id == self.tenant_id,
            AIDefaultModel.scope_key == scope_key, AIDefaultModel.capability == capability).with_for_update())
        if (row.version if row else 0) != payload.expectedVersion:
            raise HTTPException(409, "Default changed. Reload before saving.")
        if row:
            row.selection, row.version, row.updated_by = selected, row.version + 1, self.actor
        else:
            row = AIDefaultModel(tenant_id=self.tenant_id, scope_key=scope_key, capability=capability, selection=selected, version=1, updated_by=self.actor)
            self.db.add(row)
        self.audit("default.updated", scope_key, {"capability": capability, "connectionId": payload.connectionId, "billingSource": payload.billingSource})
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            raise HTTPException(409, "Default changed. Reload before saving.") from None
        return {"capability": capability, "scope": payload.scope, "version": row.version, "selection": {k: v for k, v in selected.items() if k != "credentialRevision"}}

    def job(self, key, *, lock=False):
        query = select(AIJobModel).where(AIJobModel.id == key, AIJobModel.tenant_id == self.tenant_id, AIJobModel.actor_id == self.actor)
        row = self.db.scalar(query.with_for_update() if lock else query)
        if not row:
            raise HTTPException(404, "AI job was not found in your authorized scope.")
        return row

    def job_view(self, job):
        outputs = self.db.scalars(select(AIOutputModel).where(AIOutputModel.job_id == job.id, AIOutputModel.tenant_id == self.tenant_id))
        status = job.status
        if status == "running" and job.started_at and aware(job.started_at) < now() - timedelta(minutes=3):
            status = "outcome_unknown"
        selection = {k: v for k, v in job.selection.items() if k not in {"credentialRevision", "skillId", "contentDraft"}}
        return {"id": job.id, "purpose": job.purpose, "capability": job.capability, "selection": selection,
            "status": status, "errorCode": job.error_code, "createdAt": job.created_at, "finishedAt": job.finished_at,
            "usage": {**job.usage, "scope": "kalptree_job", "providerAccountCost": None, "costStatus": "unavailable"},
            "reservationId": job.reservation_id, "providerRequestId": job.provider_request_id,
            "retryAllowed": False, "outputs": [{"id": out.id, "mimeType": out.mime_type, "bytes": len(out.content), "sha256": out.sha256,
                "downloadPath": f"/ai/jobs/{job.id}/outputs/{out.id}"} for out in outputs]}

    def create_job(self, payload, idempotency_key, *, server_context=None):
        permission(self.session, "ai.jobs.generate")
        if payload.purpose in {"cms.content.draft.v1", "website.section.proposal.v1"} and server_context is None:
            raise HTTPException(422, "Use the governed draft workflow for this purpose.")
        if payload.purpose == 'hotel.events.research' and (payload.capability != 'text' or payload.billingSource != 'provider'):
            raise HTTPException(422, 'Event web research requires an explicitly selected Google API connection. Search charges are billed by the provider; managed credit pricing is not configured for search.')
        if not idempotency_key or len(idempotency_key) > 120 or not all(c.isalnum() or c in "-_: ." for c in idempotency_key):
            raise HTTPException(422, "A valid Idempotency-Key is required.")
        fingerprint = payload.model_dump()
        if server_context is not None:
            fingerprint["contentDraft"] = server_context
        digest = hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest()
        prior = self.db.scalar(select(AIJobModel).where(AIJobModel.tenant_id == self.tenant_id,
            AIJobModel.actor_id == self.actor, AIJobModel.idempotency_key == idempotency_key))
        if prior:
            if prior.request_hash != digest:
                raise HTTPException(409, "Idempotency key belongs to a different job request.")
            return self.job_view(prior)
        self.enforce(payload.capability, payload.billingSource, prompt=payload.prompt)
        key, model = payload.connectionId, payload.model
        if key is None:
            defaults = list(self.db.scalars(select(AIDefaultModel).where(AIDefaultModel.tenant_id == self.tenant_id,
                AIDefaultModel.capability == payload.capability, AIDefaultModel.scope_key.in_(["business", self.actor]))))
            default = next((r for r in defaults if r.scope_key == self.actor), next(iter(defaults), None))
            if not default:
                raise HTTPException(409, "Choose a connection and model for this job.")
            key = default.selection["connectionId"]
            model = model or default.selection["model"]
        selected = self.selection(key, model, payload.capability, payload.billingSource, payload.quality)
        if server_context is not None:
            selected["contentDraft"] = server_context
        if payload.purpose == 'hotel.events.research' and selected['provider'] != 'google':
            raise HTTPException(422, 'Event web research requires a verified Google connection with search support.')
        if payload.maxCredits < selected["credits"]:
            raise HTTPException(409, "Review and explicitly approve the configured credit price before creating this job.")
        job = AIJobModel(id=str(uuid4()), tenant_id=self.tenant_id, actor_id=self.actor, idempotency_key=idempotency_key,
            request_hash=digest, purpose=payload.purpose, capability=payload.capability, selection=selected,
            prompt=payload.prompt, status="queued", usage={"requests": 0, "kalptreeCredits": 0, "platformFeeCredits": 0})
        self.db.add(job)
        try:
            self.db.flush()  # Unique key wins before any reservation or provider work.
            if selected["billingSource"] == "kalptree":
                snapshot = commercial.account_snapshot(self.db, owner_type="business", owner_id=self.tenant_id)
                if not snapshot or snapshot["account"].status != "active" or not snapshot["wallet"]:
                    raise HTTPException(409, "An active business commercial account and credit wallet are required.")
                reservation = commercial.reserve_credits(self.db, wallet_id=snapshot["wallet"].id, amount=selected["credits"],
                    capability_code=f"ai.{payload.capability}.generate", reference_type="ai_job", reference_id=job.id,
                    idempotency_key=f"ai:{job.id}:reserve", requested_by=self.actor,
                    metadata={"provider": selected["provider"], "model": selected["model"], "purpose": payload.purpose}, commit=False)
                job.reservation_id = reservation.id
            self.audit("job.created", job.id, {"selection": {k: v for k, v in selected.items() if k not in {"credentialRevision", "contentDraft"}}, "purpose": payload.purpose})
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            return self.create_job(payload, idempotency_key, server_context=server_context)
        except (ValueError, LookupError) as error:
            self.db.rollback()
            raise HTTPException(409, str(error)) from None
        except Exception:
            self.db.rollback()
            raise
        return self.job_view(job)

    def release(self, job, reason):
        if job.reservation_id:
            commercial.release_reservation(self.db, reservation_id=job.reservation_id, idempotency_key=f"ai:{job.id}:release", actor_user_id=self.actor, reason=reason, commit=False)

    def settle(self, job):
        if job.reservation_id:
            commercial.settle_reservation(self.db, reservation_id=job.reservation_id, actual_amount=job.selection["credits"],
                idempotency_key=f"ai:{job.id}:settle", actor_user_id=self.actor, metadata={"jobId": job.id}, commit=False)
        job.usage = {**job.usage, "kalptreeCredits": job.selection["credits"]}
        job.status = "succeeded" if job.usage.get("hasRequiredOutput") else "no_output"
        self.db.commit()

    def execute(self, key):
        permission(self.session, "ai.jobs.generate")
        job = self.job(key)
        # Consistent lock order with disconnect: connection, then job. This also
        # ensures a disconnect cannot race the final queued->running transition.
        if job.status == "queued" and job.selection["connectionId"] not in MANAGED_PROVIDERS:
            self.db.scalar(select(AIConnectionModel).where(AIConnectionModel.id == job.selection["connectionId"], AIConnectionModel.tenant_id == self.tenant_id).with_for_update())
        self.db.refresh(job, with_for_update=True)
        if job.status == "settlement_pending":
            self.settle(job)
            return self.job_view(job)
        if job.status != "queued":
            return self.job_view(job)
        selected = job.selection
        try:
            self.enforce(job.capability, selected["billingSource"], prompt=job.prompt)
            if job.purpose == "cms.content.draft.v1":
                from app.services.ai_content_drafts import require_execution
                require_execution(self, job)
            if job.purpose == "website.section.proposal.v1":
                from app.services.ai_section_proposals import require_execution
                require_execution(self, job)
            if selected["connectionId"] in MANAGED_PROVIDERS:
                managed_key = self.managed_key(selected["provider"])
                secret = managed_key.get_secret_value() if managed_key else ""
                if not secret or hashlib.sha256(secret.encode()).hexdigest() != selected["credentialRevision"]:
                    raise HTTPException(409, "Managed connection changed. Create a new reviewed job.")
            else:
                row = self.connection(selected["connectionId"], lock=True)
                if row.state == "disconnected" or row.credential_revision != selected["credentialRevision"]:
                    raise HTTPException(409, "Connection changed. Create a new reviewed job.")
                # Recheck current access/model evidence; do not substitute a default.
                self.selection(row.id, selected["model"], job.capability, "provider")
                secret = self.decrypt(row)
        except (HTTPException, PolicyValidationError):
            job.status, job.error_code, job.finished_at = "cancelled", "execution_access_changed", now()
            self.release(job, job.error_code)
            self.audit("job.cancelled", job.id, {"reason": job.error_code})
            self.db.commit()
            return self.job_view(job)
        # CAS is the final duplicate-submission barrier, including SQLite fixtures.
        changed = self.db.execute(update(AIJobModel).where(AIJobModel.id == key, AIJobModel.status == "queued").values(status="running", started_at=now()))
        self.db.commit()
        if changed.rowcount != 1:
            return self.job_view(self.job(key))
        try:
            adapter = self.provider_adapter(selected["provider"])
            result = (adapter.research_events(secret, selected['model'], job.prompt) if job.purpose == 'hotel.events.research'
                      else adapter.generate(secret, selected["model"], job.capability, job.prompt))
        except ProviderFailure as error:
            job = self.job(key, lock=True)
            job.status = "outcome_unknown" if error.uncertain else "failed"
            job.error_code, job.finished_at = error.code, now()
            job.usage = {**job.usage, "requests": 1, "unitsStatus": "unknown"}
            if not error.uncertain:
                self.release(job, error.code)
            self.audit("job.provider_result", key, {"status": job.status, "code": error.code})
            self.db.commit()
            return self.job_view(job)
        except Exception:
            # An unexpected transport/parse failure after submission is not retry-safe.
            job = self.job(key, lock=True)
            job.status, job.error_code = "outcome_unknown", "provider_outcome_unknown"
            self.db.commit()
            return self.job_view(job)
        finally:
            secret = None
        job = self.job(key, lock=True)
        for mime, data in result.outputs:
            self.db.add(AIOutputModel(tenant_id=self.tenant_id, job_id=job.id, mime_type=mime, content=data, sha256=hashlib.sha256(data).hexdigest()))
        has_required = any(mime.startswith("image/") if job.capability == "image" else mime == "text/plain" for mime, _ in result.outputs)
        job.usage = {**job.usage, **result.usage, "requests": 1, "unitsStatus": "provider_reported",
                     "providerModelVersion": result.model_version, "hasRequiredOutput": has_required}
        job.provider_request_id, job.finished_at, job.status = result.request_id, now(), "settlement_pending"
        self.audit("job.outputs_saved", job.id, {"outputCount": len(result.outputs), "providerRequestId": result.request_id})
        self.db.commit()  # Preserve outputs before settling; recovery never regenerates.
        self.settle(job)
        return self.job_view(job)

    def usage(self):
        permission(self.session, "ai.usage.read")
        jobs = self.db.scalars(select(AIJobModel).where(AIJobModel.tenant_id == self.tenant_id, AIJobModel.actor_id == self.actor).order_by(AIJobModel.created_at.desc()).limit(100))
        return {"scope": "Your last 100 Kalptree jobs in this business", "providerAccountTotals": None,
                "syncedAt": now(), "items": [self.job_view(job) for job in jobs]}

    def analytics(self, days=30, business=False):
        permission(self.session, "ai.usage.read")
        if business:
            permission(self.session, "ai.defaults.manage")
        end = now()
        start = end - timedelta(days=days)
        conditions = [AIJobModel.tenant_id == self.tenant_id, AIJobModel.created_at >= start, AIJobModel.created_at <= end]
        if not business:
            conditions.append(AIJobModel.actor_id == self.actor)
        provider = AIJobModel.selection["provider"].as_string()
        model = AIJobModel.selection["model"].as_string()
        billing = AIJobModel.selection["billingSource"].as_string()
        sums = [func.coalesce(func.sum(AIJobModel.usage[key].as_integer()), 0) for key in
                ("requests", "inputTokens", "outputTokens", "outputImages", "kalptreeCredits")]
        totals = self.db.execute(select(func.count(), *sums).select_from(AIJobModel).where(*conditions)).one()
        dimensions = [provider, model, billing, AIJobModel.capability, AIJobModel.purpose, AIJobModel.status]
        groups = self.db.execute(select(*dimensions, func.count(), *sums).where(*conditions).group_by(*dimensions).order_by(func.count().desc(), *dimensions).limit(201)).all()
        def metrics(values):
            return dict(zip(("jobs", "requests", "inputTokens", "outputTokens", "images", "creditsUsed"), values))
        return {"contractVersion": 1, "businessId": self.tenant_id, "scope": "business" if business else "personal", "from": start, "to": end, "syncedAt": end,
                "totals": metrics(totals), "groups": [{**dict(zip(("provider", "model", "billingSource", "capability", "purpose", "status"), row[:6])), **metrics(row[6:])} for row in groups[:200]],
                "groupsTruncated": len(groups) > 200, "providerAccountCost": None,
                "costStatus": "unavailable", "note": "Kalptree jobs only. Provider-invoiced charges and use outside Kalptree are not included. Tokens are reported units, not monetary cost."}
