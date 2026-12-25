from datetime import datetime, UTC
from typing import Any

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.core.platform_fixture_guard import (
    assert_allowed_agency_seed,
    assert_allowed_tenant_seed,
)
from app.db.models import (
    AgencyModel,
    AuditEventModel,
    OutboxEventModel,
    TenantModel,
    TenantWebsiteDomainModel,
    TenantWebsiteDeploymentModel,
    UserModel,
    KnowledgeSpaceModel,
    TenantWebsiteModel,
    TenantWebsiteDeploymentHistoryModel,
    TenantWebsiteDomainHistoryModel,
)
from app.schemas.requests import PermanentDeleteRequest
from app.db.base import generate_uuid
from app.services.errors import ConflictError, ValidationError


def list_agencies(db: Session) -> list[AgencyModel]:
    return list(db.scalars(select(AgencyModel).order_by(AgencyModel.created_at.desc())))


def get_agency_by_slug(db: Session, slug: str) -> AgencyModel | None:
    return db.scalar(select(AgencyModel).where(AgencyModel.slug == slug))


def get_agency_by_id(db: Session, id: str) -> AgencyModel | None:
    return db.get(AgencyModel, id)


def create_agency(
    db: Session,
    *,
    slug: str,
    name: str,
    region: str,
    owner_user_id: str,
    hashed_password: str,
) -> AgencyModel:
    assert_allowed_agency_seed(
        slug=slug,
        name=name,
        owner_user_id=owner_user_id,
    )
    agency = AgencyModel(
        slug=slug,
        name=name,
        region=region,
        owner_user_id=owner_user_id,
        hashed_password=hashed_password,
    )
    db.add(agency)
    db.flush()
    return agency


def list_tenants(db: Session, *, agency_id: str | None = None) -> list[TenantModel]:
    query = select(TenantModel).order_by(TenantModel.created_at.desc())
    if agency_id:
        query = query.where(TenantModel.agency_id == agency_id)
    return list(db.scalars(query))


def get_tenant_by_slug(db: Session, slug: str) -> TenantModel | None:
    return db.scalar(select(TenantModel).where(TenantModel.slug == slug))


def get_tenant_by_id(db: Session, id: str) -> TenantModel | None:
    return db.scalar(select(TenantModel).where(TenantModel.id == id))

def get_tenant_by_db_name(db: Session, db_name: str) -> TenantModel | None:
    return db.scalar(select(TenantModel).where(TenantModel.mongo_db_name == db_name))


def get_tenant_website_deployment(db: Session, *, tenant_id: str) -> TenantWebsiteDeploymentHistoryModel | None:
    website = get_tenant_website(db, tenant_id=tenant_id)
    if website and website.active_deployment_id:
        active_dep = db.get(TenantWebsiteDeploymentHistoryModel, website.active_deployment_id)
        if active_dep:
            return active_dep
    return db.scalar(
        select(TenantWebsiteDeploymentHistoryModel)
        .where(TenantWebsiteDeploymentHistoryModel.tenant_id == tenant_id)
        .order_by(TenantWebsiteDeploymentHistoryModel.started_at.desc())
    )

def update_tenant(db:Session, tenant:TenantModel, payload:dict[str, Any]):
    # These fields bind existing runtime data and public identifiers. A generic
    # row update cannot move them or reconcile their dependent records.
    if "slug" in payload and payload["slug"] != tenant.slug:
        raise ConflictError("Business slug changes require a coordinated rename workflow.")
    if "mongo_db_name" in payload and payload["mongo_db_name"] != tenant.mongo_db_name:
        raise ConflictError("The registered runtime database cannot be changed through business settings.")
    for key, value in payload.items():
        if hasattr(tenant, key):
            setattr(tenant, key, value)


    return tenant


def get_or_create_tenant_website_deployment(
    db: Session,
    *,
    tenant_id: str,
    provider: str = "github_vercel",
) -> TenantWebsiteDeploymentHistoryModel:
    website = get_or_create_tenant_website(db, tenant_id=tenant_id)
    deployment = get_tenant_website_deployment(db, tenant_id=tenant_id)
    if deployment is not None:
        return deployment

    deployment = TenantWebsiteDeploymentHistoryModel(
        id=generate_uuid(),
        website_id=str(website.id),
        tenant_id=tenant_id,
        status="queued",
    )
    db.add(deployment)
    db.flush()
    return deployment


def list_website_deployments(db: Session) -> list[TenantWebsiteDeploymentHistoryModel]:
    return list(db.scalars(select(TenantWebsiteDeploymentHistoryModel)))


def list_tenant_website_domains(db: Session, *, tenant_id: str) -> list[TenantWebsiteDomainHistoryModel]:
    return list(
        db.scalars(
            select(TenantWebsiteDomainHistoryModel)
            .where(TenantWebsiteDomainHistoryModel.tenant_id == tenant_id)
            .order_by(TenantWebsiteDomainHistoryModel.is_primary.desc(), TenantWebsiteDomainHistoryModel.host.asc())
        )
    )


def get_tenant_website_domain_by_host(db: Session, *, host: str) -> TenantWebsiteDomainHistoryModel | None:
    return db.scalar(select(TenantWebsiteDomainHistoryModel).where(TenantWebsiteDomainHistoryModel.host == host))


def update_tenant_website_domain(
    db: Session,
    domain: TenantWebsiteDomainHistoryModel,
    **fields,
) -> TenantWebsiteDomainHistoryModel:
    for key, value in fields.items():
        setattr(domain, key, value)

    db.add(domain)
    db.flush()
    return domain


def upsert_tenant_website_domain(
    db: Session,
    *,
    tenant_id: str,
    host: str,
    domain_kind: str,
    ssl_status: str = "pending",
    is_primary: bool = False,
    active: bool = True,
    metadata_json: dict[str, object] | None = None,
    website_id: str | None = None,
) -> TenantWebsiteDomainHistoryModel:
    if not website_id:
        website = get_tenant_website(db, tenant_id=tenant_id)
        if website:
            website_id = str(website.id)
        else:
            website = get_or_create_tenant_website(db, tenant_id=tenant_id)
            website_id = str(website.id)

    domain = get_tenant_website_domain_by_host(db, host=host)
    if domain is None:
        domain = TenantWebsiteDomainHistoryModel(
            website_id=website_id,
            tenant_id=tenant_id,
            host=host,
            domain_kind=domain_kind,
            ssl_status=ssl_status,
            is_primary=is_primary,
            active=active,
            metadata_json=metadata_json or {},
        )
    else:
        domain.website_id = website_id
        domain.tenant_id = tenant_id
        domain.domain_kind = domain_kind
        domain.ssl_status = ssl_status
        domain.is_primary = is_primary
        domain.active = active
        domain.metadata_json = metadata_json or {}

    db.add(domain)
    db.flush()
    return domain


def update_tenant_website_deployment(
    db: Session,
    deployment,
    **fields,
) -> Any:
    from app.db.models import TenantWebsiteDeploymentHistoryModel
    is_history = isinstance(deployment, TenantWebsiteDeploymentHistoryModel)
    
    if is_history:
        for key, value in fields.items():
            if key in {"status", "last_error"}:
                setattr(deployment, key, value)
            elif key == "metadata_json":
                deployment.runtime_metadata = {
                    **(deployment.runtime_metadata or {}),
                    **(value or {})
                }
            elif key == "build_logs":
                deployment.runtime_metadata = {
                    **(deployment.runtime_metadata or {}),
                    "deployment_logs": value
                }
            else:
                deployment.runtime_metadata = {
                    **(deployment.runtime_metadata or {}),
                    key: value
                }
        if fields.get("status") in {"ready", "failed", "success", "succeeded"}:
            deployment.completed_at = datetime.now(UTC)
    else:
        for key, value in fields.items():
            if hasattr(deployment, key):
                setattr(deployment, key, value)
            elif key == "metadata_json":
                deployment.metadata_json = value

    db.add(deployment)
    db.flush()
    return deployment


def get_tenant_website(db: Session, *, tenant_id: str) -> TenantWebsiteModel | None:
    return db.scalar(select(TenantWebsiteModel).where(TenantWebsiteModel.tenant_id == tenant_id))


def get_or_create_tenant_website(
    db: Session,
    *,
    tenant_id: str,
    repo_owner: str = "",
    repo_name: str = "",
    repo_url: str = "",
    default_branch: str = "main",
) -> TenantWebsiteModel:
    website = get_tenant_website(db, tenant_id=tenant_id)
    if website is not None:
        return website

    website = TenantWebsiteModel(
        tenant_id=tenant_id,
        repo_owner=repo_owner,
        repo_name=repo_name,
        repo_url=repo_url,
        default_branch=default_branch,
    )
    db.add(website)
    db.flush()
    return website


def create_website_deployment_history(
    db: Session,
    *,
    website_id: str,
    tenant_id: str,
    commit_sha: str | None = None,
    commit_message: str | None = None,
    status: str = "queued",
) -> TenantWebsiteDeploymentHistoryModel:
    deployment = TenantWebsiteDeploymentHistoryModel(
        id=generate_uuid(),
        website_id=website_id,
        tenant_id=tenant_id,
        commit_sha=commit_sha,
        commit_message=commit_message,
        status=status,
    )
    db.add(deployment)
    db.flush()
    return deployment


def get_or_create_website_deployment_history(
    db: Session,
    *,
    website_id: str,
    tenant_id: str,
    deployment_id: str | None = None,
    commit_sha: str | None = None,
    commit_message: str | None = None,
    status: str = "queued",
) -> TenantWebsiteDeploymentHistoryModel:
    if deployment_id:
        existing = db.get(TenantWebsiteDeploymentHistoryModel, deployment_id)
        if existing:
            return existing

    return create_website_deployment_history(
        db,
        website_id=website_id,
        tenant_id=tenant_id,
        commit_sha=commit_sha,
        commit_message=commit_message,
        status=status,
    )


def get_website_deployment_history(db: Session, *, deployment_id: str) -> TenantWebsiteDeploymentHistoryModel | None:
    return db.get(TenantWebsiteDeploymentHistoryModel, deployment_id)


def update_website_deployment_history(
    db: Session,
    deployment: TenantWebsiteDeploymentHistoryModel,
    **fields,
) -> TenantWebsiteDeploymentHistoryModel:
    for key, value in fields.items():
        setattr(deployment, key, value)
    db.add(deployment)
    db.flush()
    return deployment



def create_tenant(
    db: Session,
    *,
    agency_id: str,
    slug: str,
    display_name: str,
    infra_mode: str,
    vertical_pack: str,
    business_type: str | None = None,
    feature_flags: list[str],
    dedicated_profile_id: str | None,
    mongo_db_name: str | None = None,
    admin_email: str | None = None,
    tenant_id: str | None = None,
) -> TenantModel:
    assert_allowed_tenant_seed(
        slug=slug,
        display_name=display_name,
        business_type=business_type,
        feature_flags=feature_flags,
        admin_email=admin_email,
    )
    tenant = TenantModel(
        id=tenant_id or generate_uuid(),
        agency_id=agency_id,
        slug=slug,
        display_name=display_name,
        infra_mode=infra_mode,
        vertical_packs=vertical_pack,
        business_type=business_type,
        feature_flags=feature_flags,
        dedicated_profile_id=dedicated_profile_id,
        mongo_db_name=mongo_db_name,
        admin_email=admin_email,
    )
    db.add(tenant)
    db.flush()
    knowledge_key = f"business.{tenant.slug}"
    if db.scalar(select(KnowledgeSpaceModel).where(KnowledgeSpaceModel.key == knowledge_key)) is None:
        db.add(
            KnowledgeSpaceModel(
                key=knowledge_key,
                name=f"{tenant.display_name} Knowledge",
                category="businesses",
                visibility="business",
                tenant_id=tenant.id,
                agency_id=tenant.agency_id,
                verticals=[tenant.vertical_packs] if tenant.vertical_packs else [],
                description="Private technical, operational, Blueprint, website, and maintenance knowledge for this business.",
            )
        )
        db.flush()
    return tenant


def create_audit_event(
    db: Session,
    *,
    tenant_id: str | None,
    actor_user_id: str,
    action: str,
    subject_type: str,
    subject_id: str,
    metadata_json: dict[str, object] | None = None,
    tenant_name: str | None = None,
    actor_email: str | None = None,
    description: str | None = None,
    request_path: str | None = None,
    request_method: str | None = None,
    status_code: int | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    force: bool = False,
) -> AuditEventModel:
    try:
        from app.core.config import get_settings
        if not force and not get_settings().enable_audit_events:
            import uuid
            return AuditEventModel(
                id=str(uuid.uuid4()),
                tenant_id=tenant_id,
                tenant_name=tenant_name,
                actor_user_id=actor_user_id,
                actor_email=actor_email,
                action=action,
                description=description,
                subject_type=subject_type,
                subject_id=subject_id,
                request_path=request_path,
                request_method=request_method,
                status_code=status_code,
                ip_address=ip_address,
                user_agent=user_agent,
                metadata_json=metadata_json or {},
            )
    except Exception:
        pass

    if tenant_id and not tenant_name:
        tenant = db.get(TenantModel, tenant_id)
        if tenant:
            tenant_name = tenant.display_name
            
    if actor_user_id and actor_user_id != "anonymous" and not actor_email:
        user = db.get(UserModel, actor_user_id)
        if user:
            actor_email = user.email

    event = AuditEventModel(
        tenant_id=tenant_id,
        tenant_name=tenant_name,
        actor_user_id=actor_user_id,
        actor_email=actor_email,
        action=action,
        description=description,
        subject_type=subject_type,
        subject_id=subject_id,
        request_path=request_path,
        request_method=request_method,
        status_code=status_code,
        ip_address=ip_address,
        user_agent=user_agent,
        metadata_json=metadata_json or {},
    )
    db.add(event)
    db.flush()
    return event


def list_audit_events(
    db: Session, *, tenant_id: str | None, include_all_tenants: bool = False,
    search: str | None = None, action: str | None = None, actor: str | None = None,
    subject_type: str | None = None, subject_id: str | None = None,
    status: str | None = None, correlation_id: str | None = None,
    created_from=None, created_to=None, limit: int = 50, offset: int = 0,
) -> tuple[list[AuditEventModel], int]:
    query = select(AuditEventModel).order_by(AuditEventModel.created_at.desc())
    if not include_all_tenants and tenant_id is None:
        query = query.where(AuditEventModel.tenant_id.is_(None))
    elif not include_all_tenants:
        query = query.where(AuditEventModel.tenant_id == tenant_id)
    if search:
        pattern = f"%{search}%"
        query = query.where(or_(AuditEventModel.action.ilike(pattern), AuditEventModel.actor_user_id.ilike(pattern), AuditEventModel.actor_email.ilike(pattern), AuditEventModel.subject_type.ilike(pattern), AuditEventModel.subject_id.ilike(pattern), AuditEventModel.description.ilike(pattern)))
    if action:
        query = query.where(AuditEventModel.action.ilike(f"%{action}%"))
    if actor:
        query = query.where(or_(AuditEventModel.actor_user_id.ilike(f"%{actor}%"), AuditEventModel.actor_email.ilike(f"%{actor}%")))
    if subject_type:
        query = query.where(AuditEventModel.subject_type == subject_type)
    if subject_id:
        query = query.where(AuditEventModel.subject_id.ilike(f"%{subject_id}%"))
    if status == "success":
        query = query.where(or_(AuditEventModel.status_code.is_(None), AuditEventModel.status_code < 400))
    elif status == "failure":
        query = query.where(AuditEventModel.status_code >= 400)
    if correlation_id:
        query = query.where(or_(AuditEventModel.metadata_json["correlation_id"].as_string() == correlation_id,
                                AuditEventModel.metadata_json["request_id"].as_string() == correlation_id))
    if created_from:
        query = query.where(AuditEventModel.created_at >= created_from)
    if created_to:
        query = query.where(AuditEventModel.created_at <= created_to)
    total = int(db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)
    return list(db.scalars(query.offset(offset).limit(limit))), total


def enqueue_outbox_event(
    db: Session,
    *,
    tenant_id: str | None,
    aggregate_id: str,
    event_name: str,
    payload_json: dict[str, object],
) -> OutboxEventModel:
    event = OutboxEventModel(
        tenant_id=tenant_id,
        aggregate_id=aggregate_id,
        event_name=event_name,
        payload_json=payload_json,
    )
    
    db.add(event)
    db.flush()
    return event


def list_outbox_events(
    db: Session, *, tenant_id: str | None, include_all_tenants: bool = False,
    search: str | None = None, event_name: str | None = None,
    aggregate_id: str | None = None, status: str | None = None,
    correlation_id: str | None = None, created_from=None, created_to=None,
    limit: int = 50, offset: int = 0,
) -> tuple[list[OutboxEventModel], int]:
    query = select(OutboxEventModel).order_by(OutboxEventModel.created_at.desc())
    if not include_all_tenants and tenant_id is None:
        query = query.where(OutboxEventModel.tenant_id.is_(None))
    elif not include_all_tenants:
        query = query.where(OutboxEventModel.tenant_id == tenant_id)
    if search:
        pattern = f"%{search}%"
        query = query.where(or_(OutboxEventModel.event_name.ilike(pattern), OutboxEventModel.aggregate_id.ilike(pattern), OutboxEventModel.status.ilike(pattern)))
    if event_name:
        query = query.where(OutboxEventModel.event_name.ilike(f"%{event_name}%"))
    if aggregate_id:
        query = query.where(OutboxEventModel.aggregate_id.ilike(f"%{aggregate_id}%"))
    if status:
        query = query.where(OutboxEventModel.status == status)
    if correlation_id:
        query = query.where(OutboxEventModel.payload_json["correlation_id"].as_string() == correlation_id)
    if created_from:
        query = query.where(OutboxEventModel.created_at >= created_from)
    if created_to:
        query = query.where(OutboxEventModel.created_at <= created_to)
    total = int(db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0)
    return list(db.scalars(query.offset(offset).limit(limit))), total


def _delete_tenant_dependents(db: Session, tenant_ids: list[str]) -> None:
    from app.db.models import (
        AdaptationArtifactModel,
        AdaptationCapabilityGapModel,
        AdaptationProjectModel,
        AdaptationTaskModel,
        BusinessOtpChallengeModel,
        CanvasDraftModel,
        CanvasRunModel,
        HealthObservationModel,
        KnowledgeDocumentModel,
        KnowledgeSourceModel,
        KnowledgeSpaceModel,
        OperationalResourceModel,
        RolePermissionsList,
        RolesList,
        ScopeMembershipModel,
        ScopeMembershipRoleModel,
        SyncRunAttemptModel,
        SyncRunModel,
        UserModel,
        UserRoleAssignmentModel,
    )
    from sqlalchemy import MetaData, Table, delete

    if not tenant_ids:
        return

    users = db.scalars(
        select(UserModel).where(UserModel.tenant_id.in_(tenant_ids))
    ).all()
    user_ids = [user.id for user in users]
    if user_ids:
        db.execute(
            delete(BusinessOtpChallengeModel).where(
                BusinessOtpChallengeModel.user_id.in_(user_ids)
            )
        )
        membership_ids = list(
            db.scalars(
                select(ScopeMembershipModel.id).where(
                    ScopeMembershipModel.user_id.in_(user_ids)
                )
            )
        )
        if membership_ids:
            db.execute(
                delete(ScopeMembershipRoleModel).where(
                    ScopeMembershipRoleModel.membership_id.in_(membership_ids)
                )
            )
            db.execute(
                delete(ScopeMembershipModel).where(
                    ScopeMembershipModel.id.in_(membership_ids)
                )
            )
        db.execute(
            delete(UserRoleAssignmentModel).where(
                UserRoleAssignmentModel.user_id.in_(user_ids)
            )
        )

    # Some email workflow tables are present in the live schema but are not
    # mapped in Base metadata. They still carry tenant_id and FKs into
    # users/outbox_events, so they must be removed before the generic tenant
    # sweep reaches those parent tables.
    reflected_metadata = MetaData()
    email_delete_order = [
        "email_delivery_receipts",
        "email_replay_requests",
        "email_dispatch_attempts",
        "email_dispatches",
        "email_automation_observations",
        "email_automation_revisions",
        "email_automation_rules",
        "email_connection_verifications",
        "email_connection_credentials",
        "email_connections",
        "email_audience_members",
        "email_suppressions",
    ]
    for table_name in email_delete_order:
        try:
            table = Table(table_name, reflected_metadata, autoload_with=db.get_bind())
        except Exception:
            continue
        if "tenant_id" not in table.c:
            continue
        db.execute(table.delete().where(table.c.tenant_id.in_(tenant_ids)))

    roles = db.scalars(
        select(RolesList).where(RolesList.tenant_id.in_(tenant_ids))
    ).all()
    role_ids = [role.id for role in roles]
    if role_ids:
        db.execute(
            delete(RolePermissionsList).where(
                RolePermissionsList.role_id.in_(role_ids)
            )
        )
        db.execute(
            delete(UserRoleAssignmentModel).where(
                UserRoleAssignmentModel.role_id.in_(role_ids)
            )
        )

    space_ids = list(
        db.scalars(
            select(KnowledgeSpaceModel.id).where(
                KnowledgeSpaceModel.tenant_id.in_(tenant_ids)
            )
        )
    )
    if space_ids:
        db.execute(
            delete(KnowledgeDocumentModel).where(
                KnowledgeDocumentModel.space_id.in_(space_ids)
            )
        )
        db.execute(
            delete(KnowledgeSourceModel).where(
                KnowledgeSourceModel.space_id.in_(space_ids)
            )
        )

    resource_ids = list(
        db.scalars(
            select(OperationalResourceModel.id).where(
                OperationalResourceModel.tenant_id.in_(tenant_ids)
            )
        )
    )
    if resource_ids:
        db.execute(
            delete(HealthObservationModel).where(
                HealthObservationModel.resource_id.in_(resource_ids)
            )
        )

    sync_run_ids = list(
        db.scalars(
            select(SyncRunModel.id).where(SyncRunModel.tenant_id.in_(tenant_ids))
        )
    )
    if sync_run_ids:
        db.execute(
            delete(SyncRunAttemptModel).where(
                SyncRunAttemptModel.run_id.in_(sync_run_ids)
            )
        )

    adaptation_project_ids = list(
        db.scalars(
            select(AdaptationProjectModel.id).where(
                AdaptationProjectModel.tenant_id.in_(tenant_ids)
            )
        )
    )
    if adaptation_project_ids:
        canvas_draft_ids = list(
            db.scalars(
                select(CanvasDraftModel.id).where(
                    CanvasDraftModel.project_id.in_(adaptation_project_ids)
                )
            )
        )
        adaptation_gap_ids = list(
            db.scalars(
                select(AdaptationCapabilityGapModel.id).where(
                    AdaptationCapabilityGapModel.project_id.in_(
                        adaptation_project_ids
                    )
                )
            )
        )

        if canvas_draft_ids:
            db.execute(
                delete(CanvasRunModel).where(
                    CanvasRunModel.draft_id.in_(canvas_draft_ids)
                )
            )
        db.execute(
            delete(CanvasRunModel).where(
                CanvasRunModel.project_id.in_(adaptation_project_ids)
            )
        )
        if adaptation_gap_ids:
            db.execute(
                delete(AdaptationTaskModel).where(
                    AdaptationTaskModel.gap_id.in_(adaptation_gap_ids)
                )
            )
        db.execute(
            delete(AdaptationTaskModel).where(
                AdaptationTaskModel.project_id.in_(adaptation_project_ids)
            )
        )
        db.execute(
            delete(AdaptationArtifactModel).where(
                AdaptationArtifactModel.project_id.in_(adaptation_project_ids)
            )
        )
        db.execute(
            delete(CanvasDraftModel).where(
                CanvasDraftModel.project_id.in_(adaptation_project_ids)
            )
        )
        db.execute(
            delete(AdaptationCapabilityGapModel).where(
                AdaptationCapabilityGapModel.project_id.in_(adaptation_project_ids)
            )
        )

    db.execute(delete(UserModel).where(UserModel.tenant_id.in_(tenant_ids)))


def delete_tenant_cascade(db: Session, tenant_id: str) -> None:
    from app.db.base import Base
    from app.db.models import TenantModel
    from sqlalchemy import delete, inspect

    _delete_tenant_dependents(db, [tenant_id])

    # Generic deletion for all other tables referencing tenant_id
    existing_tables = set(inspect(db.get_bind()).get_table_names())
    for table in reversed(Base.metadata.sorted_tables):
        if (
            table.name in existing_tables
            and "tenant_id" in table.columns
            and table.name not in ("users", "tenants")
        ):
            db.execute(table.delete().where(table.c.tenant_id == tenant_id))

    # 3. Delete tenant
    db.execute(delete(TenantModel).where(TenantModel.id == tenant_id))
    db.flush()



def delete_tenant_many_cascade(db: Session, tenant_ids: list[str]) -> None:
    from app.db.base import Base
    from app.db.models import TenantModel
    from sqlalchemy import delete, inspect

    _delete_tenant_dependents(db, tenant_ids)

    # Generic deletion for all other tables referencing tenant_id
    existing_tables = set(inspect(db.get_bind()).get_table_names())
    for table in reversed(Base.metadata.sorted_tables):
        if (
            table.name in existing_tables
            and "tenant_id" in table.columns
            and table.name not in ("users", "tenants")
        ):
            db.execute(table.delete().where(table.c.tenant_id.in_(tenant_ids)))

    # 3. Delete tenant
    db.execute(delete(TenantModel).where(TenantModel.id.in_(tenant_ids)))
    db.flush()


def transfer_tenant_many_cascade(db: Session, tenant_ids: list[PermanentDeleteRequest], target_agent_id: str | None = None) -> None:
    from app.db.base import Base
    from app.db.models import (
        UserModel,
        RolesList,
        RolePermissionsList,
        UserRoleAssignmentModel,
        TenantModel
    )
    from sqlalchemy import update

    # 1. Fetch users for the tenant
    for tenant in tenant_ids:
        agency_id = tenant.transferAgencyId or target_agent_id
        if not agency_id:
            raise ValueError(f"Target agency ID not specified for tenant transfer (tenant ID: {tenant.id})")
            
        # Update Tenant
        db.execute(
            update(TenantModel)
            .where(TenantModel.id == tenant.id)
            .values(agency_id=agency_id)
        )
        
        # Update Users of the Tenant
        db.execute(
            update(UserModel)
            .where(UserModel.tenant_id == tenant.id)
            .values(agency_id=agency_id)
        )
        
        # Update Roles of the Tenant
        db.execute(
            update(RolesList)
            .where(RolesList.tenant_id == tenant.id)
            .values(agency_id=agency_id)
        )
        db.flush()
    

def delete_agency_many_cascade(db: Session, agency_id:str) -> None:
    from app.db.base import Base
    from app.db.models import (
        UserModel,
        RolesList,
        RolePermissionsList,
        UserRoleAssignmentModel,
        ScopeMembershipModel,
        ScopeMembershipRoleModel,
        AgencyModel
    )
    from sqlalchemy import delete, select, text

    # 1. Fetch users for the agency
    users = db.scalars(select(UserModel).where(UserModel.agency_id == agency_id)).all()
    user_ids = [u.id for u in users]

    if user_ids:
        # Delete scope membership roles -> scope memberships -> user role assignments
        membership_ids = [
            m.id for m in db.scalars(
                select(ScopeMembershipModel).where(ScopeMembershipModel.user_id.in_(user_ids))
            ).all()
        ]
        if membership_ids:
            db.execute(delete(ScopeMembershipRoleModel).where(ScopeMembershipRoleModel.membership_id.in_(membership_ids)))
        db.execute(delete(ScopeMembershipModel).where(ScopeMembershipModel.user_id.in_(user_ids)))
        db.execute(delete(UserRoleAssignmentModel).where(UserRoleAssignmentModel.user_id.in_(user_ids)))

    # Fetch roles for the agency
    roles = db.scalars(select(RolesList).where(RolesList.agency_id == agency_id)).all()
    role_ids = [r.id for r in roles]

    # Delete Role Permissions and Assignments for these roles
    if role_ids:
        db.execute(delete(RolePermissionsList).where(RolePermissionsList.role_id.in_(role_ids)))
        db.execute(delete(UserRoleAssignmentModel).where(UserRoleAssignmentModel.role_id.in_(role_ids)))

    # 2. Delete users
    db.execute(delete(UserModel).where(UserModel.agency_id == agency_id))

    # Generic deletion: delete all tables with agency_id, handling FK children
    # that don't themselves have agency_id (e.g. knowledge_documents → knowledge_spaces).
    if db.bind.dialect.name == "sqlite":
        existing_tables = set(db.scalars(text("SELECT name FROM sqlite_master WHERE type='table'")).all())
    else:
        existing_tables = set(db.scalars(text("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")).all())

    skip = {'users', 'agencies'}
    agency_tables = [
        t for t in Base.metadata.sorted_tables
        if t.name in existing_tables and 'agency_id' in t.columns and t.name not in skip
    ]

    def _delete_children(parent_table, parent_pk_sub, visited=None):
        """Recursively delete child rows that FK-reference parent_table's PK.

        parent_pk_sub is a sub-select returning the parent PK values in scope.
        """
        if visited is None:
            visited = set()
        if parent_table.name in visited:
            return
        visited.add(parent_table.name)

        parent_pk = list(parent_table.primary_key.columns)[0]
        for child_table in Base.metadata.sorted_tables:
            if child_table.name not in existing_tables or child_table is parent_table or child_table.name in skip:
                continue
            for fk in child_table.foreign_keys:
                if fk.column is parent_pk:
                    child_col = fk.parent  # the FK column in the child table
                    # Build a sub-select for grandchildren: child PKs scoped to parent
                    child_pk = list(child_table.primary_key.columns)[0]
                    child_pk_sub = select(child_pk).where(child_col.in_(parent_pk_sub))
                    # Recurse: delete grandchildren first
                    _delete_children(child_table, child_pk_sub, visited)
                    # Then delete child rows
                    db.execute(child_table.delete().where(child_col.in_(parent_pk_sub)))

    for table in reversed(agency_tables):
        pk = list(table.primary_key.columns)[0]
        scope = select(pk).where(table.c.agency_id == agency_id)
        _delete_children(table, scope)
        db.execute(table.delete().where(table.c.agency_id == agency_id))

    # 3. Delete agency
    db.execute(delete(AgencyModel).where(AgencyModel.id == agency_id))
    db.flush()
