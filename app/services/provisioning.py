from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import secrets
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import (
    AgencyModel,
    PermissionsList,
    ProvisioningWorkflowModel,
    RolePermissionsList,
    RolesList,
    ScopeInvitationModel,
    ScopeMembershipModel,
    ScopeMembershipRoleModel,
    TenantModel,
    UserModel,
)
from app.repositories import platform as platform_repository
from app.schemas.provisioning import ProvisioningIntent
from app.services.capabilities import onboarding_capability_catalog
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.platform import create_tenant
from app.services.telemetry import TelemetryEnvelope, safely_stage_event, stable_event_id
from app.services.vertical_definitions import get_vertical_definition


TERMINAL = {"ready", "failed", "compensation_failed"}
logger = logging.getLogger(__name__)


def _inject_failure(stage: str) -> None:
    """Test seam for deterministic non-production recovery verification."""
    return None


def _canonical(intent: ProvisioningIntent) -> dict[str, Any]:
    return intent.model_dump(
        mode="json",
        by_alias=True,
        exclude={
            "agency": {"password"},
            "owner": {"password"},
        },
    )


def _checksum(value: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _safe_error_detail(exc: Exception) -> str:
    if not isinstance(exc, (ValidationError, ConflictError, NotFoundError)):
        return type(exc).__name__
    detail = str(exc).strip()
    return detail or type(exc).__name__


def _telemetry_reason_code(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        return "validation_error"
    if isinstance(exc, ConflictError):
        return "conflict_error"
    if isinstance(exc, NotFoundError):
        return "dependency_not_found"
    if isinstance(exc, IntegrityError):
        return "database_conflict"
    return "internal_error"


def _evidence(stage: str, status: str, **details: Any) -> dict[str, Any]:
    safe = {key: value for key, value in details.items() if key not in {"token", "email", "password", "database"}}
    return {"stage": stage, "status": status, "at": datetime.now(UTC).isoformat(), **safe}


def deliver_invitation(email: str, token: str, invitation_id: str) -> None:
    """Delivery adapter boundary. Production delivery is intentionally separate."""
    return None


def serialize_workflow(row: ProvisioningWorkflowModel) -> dict[str, Any]:
    readiness = workflow_readiness(row)
    return {
        "provisioningId": row.id,
        "status": row.status,
        "stage": row.stage,
        "contractVersion": row.contract_version,
        "catalogueVersion": row.catalogue_version,
        "correlationId": row.correlation_id,
        "tenantId": row.tenant_id,
        "agencyId": row.agency_id,
        "businessProjection": (row.resources_json or {}).get("tenant"),
        "evidence": row.evidence_json,
        "error": row.error_json,
        "createdAt": row.created_at.isoformat(),
        "updatedAt": row.updated_at.isoformat(),
        "completedAt": row.completed_at.isoformat() if row.completed_at else None,
        "readyScope": "operational_provisioning",
        "publicDeploymentIncluded": False,
        **readiness,
    }


def workflow_readiness(row: ProvisioningWorkflowModel) -> dict[str, Any]:
    db = Session.object_session(row)
    owner_access_status = "pending"
    if row.tenant_id and db is not None:
        invitation = db.scalar(select(ScopeInvitationModel).where(
            ScopeInvitationModel.provisioning_id == row.id,
            ScopeInvitationModel.scope_type == "tenant",
            ScopeInvitationModel.scope_id == row.tenant_id,
        ))
        membership = None
        if invitation and invitation.accepted_by:
            membership = db.scalar(select(ScopeMembershipModel).where(
                ScopeMembershipModel.user_id == invitation.accepted_by,
                ScopeMembershipModel.scope_type == "tenant",
                ScopeMembershipModel.scope_id == row.tenant_id,
            ))
        if invitation and invitation.status in {"revoked", "expired"}:
            owner_access_status = "revoked"
        elif membership and membership.status == "active":
            active_role = db.scalar(select(ScopeMembershipRoleModel).where(
                ScopeMembershipRoleModel.membership_id == membership.id,
                ScopeMembershipRoleModel.status == "active",
            ))
            owner_access_status = "active" if active_role else "failed"
        elif invitation and invitation.status == "accepted":
            owner_access_status = "failed"

    synchronization_status = (
        "complete"
        if any(item.get("stage") == "synchronizing_workspace" and item.get("status") == "completed"
               for item in (row.evidence_json or []))
        else "failed" if row.status in {"failed", "compensation_failed"} else "pending"
    )
    provisioning_ready = row.status == "ready" and synchronization_status == "complete"
    blocking_reasons: list[str] = []
    requires_action: list[str] = []
    if not provisioning_ready:
        blocking_reasons.append("provisioning_incomplete")
        requires_action.append("resume_or_recover_provisioning")
    if owner_access_status != "active":
        blocking_reasons.append(f"owner_access_{owner_access_status}")
        requires_action.append(
            "accept_owner_invitation" if owner_access_status == "pending"
            else "restore_owner_access"
        )
    return {
        "provisioningReady": provisioning_ready,
        "ownerAccessStatus": owner_access_status,
        "synchronizationStatus": synchronization_status,
        "publicationStatus": "not_started",
        "requiresAction": sorted(set(requires_action)),
        "blockingReasons": sorted(set(blocking_reasons)),
    }


def _actor_can_use_agency(db: Session, actor_id: str, agency_id: str, role: str) -> bool:
    if role in {"platform_owner", "platform_admin", "super_admin"}:
        return True
    membership = db.scalar(select(ScopeMembershipModel).where(
        ScopeMembershipModel.user_id == actor_id,
        ScopeMembershipModel.scope_type == "agency",
        ScopeMembershipModel.scope_id == agency_id,
        ScopeMembershipModel.status == "active",
    ))
    return membership is not None


def _validate_vertical_authority(db: Session, intent: ProvisioningIntent) -> list[str] | None:
    authority = intent.business.vertical_authority
    if authority is None:
        return None
    vertical = get_vertical_definition(db, vertical_key=intent.business.vertical_code)
    if vertical.get("lifecycleStatus") != "approved":
        raise ConflictError("The selected Vertical Definition is not approved for authoritative onboarding.")
    if vertical.get("approvedVersion") != authority.definition_version:
        raise ConflictError("The selected Vertical Definition version no longer matches approved authority.")
    if vertical.get("approvedChecksum") != authority.definition_checksum:
        raise ConflictError("The selected Vertical Definition checksum no longer matches approved authority.")
    definition = vertical.get("definition") or {}
    if not definition.get("onboardingEligible"):
        raise ConflictError("The selected Vertical Definition is not eligible for Business onboarding.")
    declared = [
        str(item.get("key"))
        for item in definition.get("elements", [])
        if isinstance(item, dict) and item.get("kind") == "capability" and item.get("key")
    ]
    from app.services.capabilities import capability_codes

    ecommerce_codes = capability_codes(vertical="ecommerce")
    cms_codes = capability_codes(vertical="cms")
    commerce_only_codes = ecommerce_codes.difference(cms_codes)
    # Resolve the Capability catalogue family from the immutable definition's
    # declared elements. This deliberately avoids branching on Vertical names.
    allowed = sorted(
        ecommerce_codes
        if set(declared).intersection(commerce_only_codes)
        else cms_codes
    )
    unsupported = sorted(set(intent.capabilities.requested_codes).difference(allowed))
    if unsupported:
        raise ConflictError(
            "Requested Capabilities are not declared by the pinned Vertical Definition: "
            + ", ".join(unsupported)
        )
    return allowed


def accept_workflow(
    db: Session,
    settings: Settings,
    *,
    actor_id: str,
    actor_email: str | None,
    actor_role: str,
    idempotency_key: str,
    intent: ProvisioningIntent,
) -> ProvisioningWorkflowModel:
    _validate_vertical_authority(db, intent)
    from app.services.platform import assert_onboarding_ready, normalize_vertical_pack

    assert_onboarding_ready(
        settings,
        db=db,
        vertical_pack=normalize_vertical_pack(intent.business.vertical_code),
        infra_mode=intent.business.infra_mode,
        dedicated_profile_id=intent.business.dedicated_profile_id,
    )
    canonical = _canonical(intent)
    scope_key = f"{intent.agency.mode}:{intent.agency.agency_id or intent.agency.requested_slug}:{intent.business.requested_slug}"
    checksum = _checksum(canonical)
    existing = db.scalar(select(ProvisioningWorkflowModel).where(
        ProvisioningWorkflowModel.actor_user_id == actor_id,
        ProvisioningWorkflowModel.scope_key == scope_key,
        ProvisioningWorkflowModel.idempotency_key == idempotency_key,
    ))
    if existing:
        if existing.payload_checksum != checksum:
            raise ConflictError("Idempotency key was already used with a different provisioning intent.")
        return existing

    current_catalogue = onboarding_capability_catalog(
        settings, vertical=intent.business.vertical_code,
    )["schemaVersion"]
    if intent.capabilities.catalogue_version not in {"1.0.0", current_catalogue}:
        raise ConflictError("Capability catalogue version mismatch.")
    if intent.agency.mode == "existing":
        if not intent.agency.agency_id:
            raise ValidationError("Existing agency requires immutable agencyId.")
        agency = db.get(AgencyModel, intent.agency.agency_id)
        if not agency:
            raise NotFoundError("Selected agency was not found.")
        if not _actor_can_use_agency(db, actor_id, agency.id, actor_role):
            raise ValidationError("Actor is not authorized to use the selected agency.")
    elif not (intent.agency.requested_slug and intent.agency.name and intent.agency.owner_email):
        raise ValidationError("New agency requires requestedSlug, name and ownerEmail.")
    elif intent.agency.owner_email.strip().lower() == intent.owner.email.strip().lower():
        raise ValidationError("Business owner email and Agency owner email must be different when creating a new agency.")

    row = ProvisioningWorkflowModel(
        actor_user_id=actor_id,
        actor_email=actor_email,
        scope_key=scope_key,
        idempotency_key=idempotency_key,
        payload_checksum=checksum,
        catalogue_version=intent.capabilities.catalogue_version,
        intent_json=canonical,
        evidence_json=[_evidence("accepted", "completed")],
        resources_json={},
        correlation_id=f"provisioning-{secrets.token_hex(12)}",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    safely_stage_event(db, TelemetryEnvelope(
        event_id=stable_event_id("onboarding_submitted", row.id, "accepted"),
        event_name="onboarding_submitted",
        occurred_at=row.created_at,
        environment=settings.env,
        surface="business_api",
        agency_id=row.agency_id,
        stage_code="accepted",
        properties={
            "vertical_code": intent.business.vertical_code,
            "contract_version": row.contract_version,
            "source_kind": "accepted_intent",
        },
    ))
    return row


def _create_invitation(
    db: Session,
    row: ProvisioningWorkflowModel,
    *,
    email: str,
    scope_type: str,
    scope_id: str,
    role_name: str,
) -> None:
    token = secrets.token_urlsafe(32)
    invitation = ScopeInvitationModel(
        email=email.strip().lower(),
        scope_type=scope_type,
        scope_id=scope_id,
        role_name=role_name,
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        invited_by=row.actor_user_id,
        provisioning_id=row.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    db.add(invitation)
    db.commit()
    db.refresh(invitation)
    try:
        _inject_failure("invitation_delivery")
        deliver_invitation(invitation.email, token, invitation.id)
        invitation.delivery_status = "delivered"
        invitation.delivery_attempted_at = datetime.now(UTC)
        db.commit()
    except Exception:
        invitation.delivery_status = "failed"
        invitation.delivery_attempted_at = datetime.now(UTC)
        db.commit()
        raise


def execute_workflow(
    db: Session,
    settings: Settings,
    row: ProvisioningWorkflowModel,
    intent: ProvisioningIntent | None = None,
) -> ProvisioningWorkflowModel:
    if row.status == "ready":
        return row
    if intent is None:
        intent = ProvisioningIntent.model_validate(row.intent_json)
    resources = dict(row.resources_json or {})
    evidence = list(row.evidence_json or [])
    try:
        row.status = "provisioning"
        if not row.agency_id:
            row.stage = "provisioning_agency"
            if intent.agency.mode == "existing":
                _inject_failure("agency_reuse")
                agency = db.get(AgencyModel, intent.agency.agency_id)
                actor = db.get(UserModel, row.actor_user_id)
                if not actor or not agency or not _actor_can_use_agency(
                    db, row.actor_user_id, agency.id, actor.role
                ):
                    raise ValidationError("Selected agency is no longer available to the provisioning actor.")
                resources["agency"] = {"id": agency.id, "createdByWorkflow": False}
            else:
                _inject_failure("agency_creation")
                if platform_repository.get_agency_by_slug(db, intent.agency.requested_slug):
                    raise ConflictError("Requested agency slug already exists; select it by authorized immutable ID.")
                
                hashed_pw = "!invitation-only!"
                if intent.agency.password:
                    from app.services.auth import hash_password
                    hashed_pw = hash_password(intent.agency.password)

                agency = platform_repository.create_agency(
                    db,
                    slug=intent.agency.requested_slug,
                    name=intent.agency.name,
                    region=intent.agency.region,
                    owner_user_id=intent.agency.owner_email,
                    hashed_password=hashed_pw,
                )
                db.commit()
                resources["agency"] = {"id": agency.id, "createdByWorkflow": True}
            row.agency_id = agency.id
            evidence.append(_evidence(row.stage, "completed", resourceType="agency", createdByWorkflow=resources["agency"]["createdByWorkflow"]))
            row.resources_json = resources
            row.evidence_json = evidence
            db.commit()

        if resources.get("agency", {}).get("createdByWorkflow"):
            if intent.agency.password:
                # 1. Create or retrieve agency UserModel
                existing_user = db.scalar(select(UserModel).where(UserModel.email == intent.agency.owner_email))
                if not existing_user:
                    try:
                        from app.services.auth import create_user
                        from app.schemas.requests import RegisterRequest
                        user = create_user(
                            db,
                            RegisterRequest(
                                email=intent.agency.owner_email,
                                password=intent.agency.password,
                                role="agency",
                                agency_slug=intent.agency.requested_slug,
                                name=intent.agency.name.split("@", 1)[0],
                                agency_id=row.agency_id
                            ),
                        )
                    except Exception as exc:
                        raise ValidationError(f"Failed to create agency owner user: {exc}") from exc
                else:
                    user = existing_user
                    if not user.agency_id:
                        user.agency_id = row.agency_id
                    user.role = "agency"
                    db.add(user)
                    db.commit()

                # 2. Create ScopeInvitationModel directly as accepted
                invitation = db.scalar(select(ScopeInvitationModel).where(
                    ScopeInvitationModel.provisioning_id == row.id,
                    ScopeInvitationModel.scope_type == "agency",
                    ScopeInvitationModel.scope_id == row.agency_id,
                ))
                if not invitation:
                    token = secrets.token_urlsafe(32)
                    invitation = ScopeInvitationModel(
                        email=intent.agency.owner_email.strip().lower(),
                        scope_type="agency",
                        scope_id=row.agency_id,
                        role_name="agency_admin",
                        token_hash=hashlib.sha256(token.encode()).hexdigest(),
                        invited_by=row.actor_user_id,
                        provisioning_id=row.id,
                        expires_at=datetime.now(UTC) + timedelta(days=7),
                        status="accepted",
                        delivery_status="delivered",
                        accepted_by=user.id,
                        accepted_at=datetime.now(UTC),
                    )
                    db.add(invitation)
                    db.commit()

                # 3. Create ScopeMembershipModel and ScopeMembershipRoleModel
                membership = db.scalar(select(ScopeMembershipModel).where(
                    ScopeMembershipModel.user_id == user.id,
                    ScopeMembershipModel.scope_type == "agency",
                    ScopeMembershipModel.scope_id == row.agency_id,
                ))
                if membership:
                    membership.status = "active"
                    membership.revoked_at = None
                else:
                    membership = ScopeMembershipModel(user_id=user.id, scope_type="agency", scope_id=row.agency_id)
                    db.add(membership)
                    db.flush()
                role = db.scalar(select(ScopeMembershipRoleModel).where(
                    ScopeMembershipRoleModel.membership_id == membership.id,
                    ScopeMembershipRoleModel.role_name == "agency_admin",
                ))
                if role:
                    role.status = "active"
                    role.revoked_at = None
                else:
                    db.add(ScopeMembershipRoleModel(
                        membership_id=membership.id, role_name="agency_admin",
                        status="active", assigned_by=row.actor_user_id,
                    ))
                db.commit()

            else:
                agency_invitation = db.scalar(select(ScopeInvitationModel).where(
                    ScopeInvitationModel.provisioning_id == row.id,
                    ScopeInvitationModel.scope_type == "agency",
                    ScopeInvitationModel.scope_id == row.agency_id,
                    ScopeInvitationModel.status == "pending",
                    ScopeInvitationModel.delivery_status == "delivered",
                ))
                if agency_invitation is None:
                    for failed_invitation in db.scalars(select(ScopeInvitationModel).where(
                        ScopeInvitationModel.provisioning_id == row.id,
                        ScopeInvitationModel.scope_type == "agency",
                        ScopeInvitationModel.scope_id == row.agency_id,
                        ScopeInvitationModel.status == "pending",
                        ScopeInvitationModel.delivery_status == "failed",
                    )):
                        failed_invitation.status = "revoked"
                        failed_invitation.revoked_at = datetime.now(UTC)
                    _create_invitation(
                        db,
                        row,
                        email=intent.agency.owner_email,
                        scope_type="agency",
                        scope_id=row.agency_id,
                        role_name="agency_admin",
                    )

        if not row.tenant_id:
            row.stage = "provisioning_tenant"
            _inject_failure("tenant_creation")
            normalized = onboarding_capability_catalog(settings, vertical=intent.business.vertical_code)
            from app.services.capabilities import inspect_capability_codes

            requested, unsupported_capability_codes = inspect_capability_codes(
                intent.capabilities.requested_codes,
                vertical=intent.business.vertical_code,
            )
            authority_capability_codes = _validate_vertical_authority(db, intent)
            if authority_capability_codes is not None:
                authority_allowed = set(authority_capability_codes)
                unsupported_authority_codes = [
                    code for code in requested
                    if code not in authority_allowed
                ]
                requested = [
                    code for code in requested
                    if code in authority_allowed
                ]
                unsupported_capability_codes = [
                    *unsupported_capability_codes,
                    *[
                        code for code in unsupported_authority_codes
                        if code not in unsupported_capability_codes
                    ],
                ]
            tenant = create_tenant(
                db, settings,
                actor_user_id=row.actor_user_id,
                agency_slug=db.get(AgencyModel, row.agency_id).slug,
                slug=intent.business.requested_slug,
                display_name=intent.business.display_name,
                infra_mode=intent.business.infra_mode,
                vertical_pack=intent.business.vertical_code,
                business_type=intent.business.business_type,
                admin_email=intent.owner.email,
                admin_password=intent.owner.password,
                primary_domains=intent.website_intent.requested_domains,
                languages=intent.localization.languages,
                primary_language=intent.localization.primary_language,
                feature_flags=requested,
                dedicated_profile_id=intent.business.dedicated_profile_id,
                businessProfile=intent.business_profile,
                brandAssets=intent.brand_intent,
                business_blueprint=intent.business_blueprint,
                localization={
                    "languages": {"available": [{"code": x, "enabled": True} for x in intent.localization.languages], "default": intent.localization.primary_language},
                    "currencies": {"available": [{"code": x, "enabled": True} for x in intent.localization.currencies], "default": intent.localization.primary_currency},
                },
                enabledModules=[],
                website_seed=intent.website_intent.seed,
                associate_actor_legacy=False,
                requested_tenant_id=resources.get("tenant", {}).get("id"),
                authority_capability_codes=authority_capability_codes,
                # Provisioning allocates the tenant database. Runtime documents
                # and website state are initialized only by the governed
                # deployment stage.
                skip_mongodb_bootstrap=True,
            )
            row.tenant_id = tenant["id"]
            runtime_documents = tenant.get("runtime_documents") or {}
            bootstrap = runtime_documents.get("bootstrap") or {}
            website_workspace = bootstrap.get("website_workspace") or {}
            template_assignment = bootstrap.get("website_template_assignment") or {}
            resources["tenant"] = {
                "id": row.tenant_id,
                "slug": intent.business.requested_slug,
                "createdByWorkflow": True,
                "agencyId": tenant.get("agency_id"),
                "vertical": intent.business.vertical_code,
                "verticalAuthority": (
                    intent.business.vertical_authority.model_dump(mode="json", by_alias=True)
                    if intent.business.vertical_authority else None
                ),
                "capabilityCatalogueVersion": intent.capabilities.catalogue_version,
                "capabilityCodes": tenant.get("feature_flags") or requested,
                "runtimeDatabase": tenant.get("mongo_db_name"),
                "runtimeDatabaseStatus": runtime_documents.get("status") or "allocated",
                "seededDocumentCount": bootstrap.get("seeded_document_count", 0),
                "websiteWorkspaceId": website_workspace.get("id") or website_workspace.get("_id") or website_workspace.get("documentKey"),
                "storefrontTemplate": template_assignment.get("templateKey") or template_assignment.get("template_key") or "ecommerce",
            }
            evidence.append(_evidence(
                row.stage,
                "completed",
                resourceType="tenant",
                catalogueVersion=normalized["schemaVersion"],
                verticalAuthorityPinned=bool(intent.business.vertical_authority),
                ignoredCapabilityCodes=unsupported_capability_codes,
                runtimeDatabaseStatus=resources["tenant"]["runtimeDatabaseStatus"],
                seededDocumentCount=resources["tenant"]["seededDocumentCount"],
                websiteWorkspaceId=resources["tenant"]["websiteWorkspaceId"],
                storefrontTemplate=resources["tenant"]["storefrontTemplate"],
            ))
            row.resources_json = resources
            row.evidence_json = evidence
            db.commit()

        row.stage = "provisioning_owner"
        if intent.owner.password:
            # 1. Create or retrieve owner UserModel
            existing_user = db.scalar(select(UserModel).where(UserModel.email == intent.owner.email))
            if not existing_user:
                try:
                    from app.services.auth import create_user
                    from app.schemas.requests import RegisterRequest
                    user = create_user(
                        db,
                        RegisterRequest(
                            email=intent.owner.email,
                            password=intent.owner.password,
                            role="tenant_admin",
                            tenant_slug=intent.business.requested_slug,
                            name=intent.owner.name or intent.owner.email.split("@", 1)[0],
                            istenantowner=True,
                        ),
                    )
                except Exception as exc:
                    raise ValidationError(f"Failed to create tenant owner user: {exc}") from exc
            else:
                user = existing_user
                # A new business is an additional scoped membership. Preserve
                # this identity's password, primary business and global role.

            # 2. Create ScopeInvitationModel directly as accepted
            invitation = db.scalar(select(ScopeInvitationModel).where(
                ScopeInvitationModel.provisioning_id == row.id,
                ScopeInvitationModel.scope_type == "tenant",
                ScopeInvitationModel.scope_id == row.tenant_id,
            ))
            if not invitation:
                token = secrets.token_urlsafe(32)
                invitation = ScopeInvitationModel(
                    email=intent.owner.email.strip().lower(),
                    scope_type="tenant",
                    scope_id=row.tenant_id,
                    role_name="tenant_admin",
                    token_hash=hashlib.sha256(token.encode()).hexdigest(),
                    invited_by=row.actor_user_id,
                    provisioning_id=row.id,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                    status="accepted",
                    delivery_status="delivered",
                    accepted_by=user.id,
                    accepted_at=datetime.now(UTC),
                )
                db.add(invitation)
                db.commit()

            # 3. Create ScopeMembershipModel and ScopeMembershipRoleModel
            membership = db.scalar(select(ScopeMembershipModel).where(
                ScopeMembershipModel.user_id == user.id,
                ScopeMembershipModel.scope_type == "tenant",
                ScopeMembershipModel.scope_id == row.tenant_id,
            ))
            if membership:
                membership.status = "active"
                membership.revoked_at = None
            else:
                membership = ScopeMembershipModel(user_id=user.id, scope_type="tenant", scope_id=row.tenant_id)
                db.add(membership)
                db.flush()
            role = db.scalar(select(ScopeMembershipRoleModel).where(
                ScopeMembershipRoleModel.membership_id == membership.id,
                ScopeMembershipRoleModel.role_name == "tenant_admin",
            ))
            if role:
                role.status = "active"
                role.revoked_at = None
            else:
                db.add(ScopeMembershipRoleModel(
                    membership_id=membership.id, role_name="tenant_admin",
                    status="active", assigned_by=row.actor_user_id,
                ))
            db.commit()
        else:
            invitation = db.scalar(select(ScopeInvitationModel).where(
                ScopeInvitationModel.provisioning_id == row.id,
                ScopeInvitationModel.scope_type == "tenant",
                ScopeInvitationModel.scope_id == row.tenant_id,
                ScopeInvitationModel.status == "pending",
                ScopeInvitationModel.delivery_status == "delivered",
            ))
            if invitation is None:
                failed_invitations = list(db.scalars(select(ScopeInvitationModel).where(
                    ScopeInvitationModel.provisioning_id == row.id,
                    ScopeInvitationModel.scope_type == "tenant",
                    ScopeInvitationModel.scope_id == row.tenant_id,
                    ScopeInvitationModel.status == "pending",
                    ScopeInvitationModel.delivery_status == "failed",
                )))
                for failed_invitation in failed_invitations:
                    failed_invitation.status = "revoked"
                    failed_invitation.revoked_at = datetime.now(UTC)
                _create_invitation(
                    db,
                    row,
                    email=intent.owner.email,
                    scope_type="tenant",
                    scope_id=row.tenant_id,
                    role_name="tenant_admin",
                )
        evidence.append(_evidence(row.stage, "completed", invitationIssued=True))

        row.stage = "synchronizing_workspace"
        _inject_failure("workspace_synchronization")
        evidence.append(_evidence(row.stage, "completed", source="tenant-bootstrap"))
        row.stage = "ready"
        row.status = "ready"
        row.completed_at = datetime.now(UTC)
        row.evidence_json = evidence + [_evidence("ready", "completed", publicDeploymentIncluded=False)]
        row.error_json = None
        _inject_failure("evidence_persistence")
        db.commit()
        db.refresh(row)

        safely_stage_event(db, TelemetryEnvelope(
            event_id=stable_event_id("business_provisioning_completed", row.id, "ready"),
            event_name="business_provisioning_completed",
            occurred_at=row.completed_at or datetime.now(UTC),
            environment=settings.env,
            surface="business_api",
            business_id=row.tenant_id,
            agency_id=row.agency_id,
            stage_code="ready",
        ))

        # Background onboarding tasks are deferred to the DevOps & Deployment panel.
        pass

        return row
    except Exception as exc:
        failed_stage = row.stage
        error_detail = _safe_error_detail(exc)
        logger.exception(
            "Provisioning workflow failed provisioning_id=%s correlation_id=%s stage=%s error_type=%s error_detail=%s",
            row.id,
            row.correlation_id,
            row.stage,
            type(exc).__name__,
            error_detail,
        )
        row.status = "compensating"
        row.stage = "compensating"
        evidence.append(_evidence("failure", "failed", errorType=type(exc).__name__, errorDetail=error_detail))
        compensation_failed = False
        if resources.get("tenant", {}).get("createdByWorkflow"):
            try:
                _inject_failure("compensation_execution")
                # A tenant whose bootstrap has begun is retained for idempotent
                # repair. The generic cascade is not a safe saga compensator:
                # it can remove unrelated records and leave external evidence.
                resources["tenant"]["state"] = "retained_for_retry"
                resources["tenant"]["retainedAt"] = datetime.now(UTC).isoformat()
                row.resources_json = resources
                evidence.append(_evidence(
                    "compensate_tenant",
                    "completed",
                    action="retained_for_idempotent_retry",
                ))
            except Exception as compensation_error:
                db.rollback()
                compensation_failed = True
                evidence.append(_evidence("compensate_tenant", "failed", errorType=type(compensation_error).__name__))
        if resources.get("agency", {}).get("createdByWorkflow") and not row.tenant_id:
            agency = db.get(AgencyModel, resources["agency"]["id"])
            if agency and not db.scalar(select(TenantModel).where(TenantModel.agency_id == agency.id)):
                row.agency_id = None
                db.flush()
                db.delete(agency)
                evidence.append(_evidence("compensate_agency", "completed"))
        row.status = "compensation_failed" if compensation_failed else "failed"
        row.stage = row.status
        row.error_json = {"code": "provisioning_failed", "type": type(exc).__name__,
                          "detail": error_detail, "failedStage": failed_stage}
        row.evidence_json = evidence
        db.commit()
        db.refresh(row)
        safely_stage_event(db, TelemetryEnvelope(
            event_id=stable_event_id("business_provisioning_failed", row.id, row.status),
            event_name="business_provisioning_failed",
            occurred_at=datetime.now(UTC),
            environment=settings.env,
            surface="business_api",
            business_id=row.tenant_id,
            agency_id=row.agency_id,
            stage_code=failed_stage,
            reason_code=_telemetry_reason_code(exc),
        ))
        return row


def accept_invitation(db: Session, *, user_id: str, user_email: str, token: str) -> ScopeMembershipModel:
    _inject_failure("membership_activation")
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    invitation = db.scalar(select(ScopeInvitationModel).where(ScopeInvitationModel.token_hash == token_hash))
    now = datetime.now(UTC)
    if not invitation or invitation.status != "pending":
        raise ValidationError("Invitation is invalid, revoked or already used.")
    expires_at = invitation.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at < now:
        invitation.status = "expired"
        db.commit()
        raise ValidationError("Invitation has expired.")
    if invitation.email.lower() != user_email.lower():
        raise ValidationError("Invitation belongs to a different verified identity.")
    membership = db.scalar(select(ScopeMembershipModel).where(
        ScopeMembershipModel.user_id == user_id,
        ScopeMembershipModel.scope_type == invitation.scope_type,
        ScopeMembershipModel.scope_id == invitation.scope_id,
    ))
    if membership and membership.status == "active":
        raise ConflictError("An active membership already exists for this identity and scope.")
    if membership:
        membership.status = "active"
        membership.revoked_at = None
    else:
        membership = ScopeMembershipModel(user_id=user_id, scope_type=invitation.scope_type, scope_id=invitation.scope_id)
        db.add(membership)
        db.flush()
    role = db.scalar(select(ScopeMembershipRoleModel).where(
        ScopeMembershipRoleModel.membership_id == membership.id,
        ScopeMembershipRoleModel.role_name == invitation.role_name,
    ))
    if role:
        role.status = "active"
        role.revoked_at = None
    else:
        db.add(ScopeMembershipRoleModel(
            membership_id=membership.id, role_name=invitation.role_name,
            status="active", assigned_by=invitation.invited_by,
        ))
    invitation.status = "accepted"
    invitation.accepted_by = user_id
    invitation.accepted_at = now
    db.commit()
    db.refresh(membership)
    return membership


def membership_capabilities(db: Session, membership_id: str) -> list[str]:
    membership = db.get(ScopeMembershipModel, membership_id)
    if not membership or membership.status != "active":
        return []
    role_names = list(db.scalars(select(ScopeMembershipRoleModel.role_name).where(
        ScopeMembershipRoleModel.membership_id == membership_id,
        ScopeMembershipRoleModel.status == "active",
    )))
    if not role_names:
        return []
    return sorted(set(db.scalars(
        select(PermissionsList.permission_name)
        .join(RolePermissionsList, RolePermissionsList.permission_id == PermissionsList.id)
        .join(RolesList, RolesList.id == RolePermissionsList.role_id)
        .where(RolesList.role_name.in_(role_names), RolePermissionsList.status == "active")
    )))
