"""Minimal publishing status for an already-authorized business list, in one query."""
from sqlalchemy import and_, select
from sqlalchemy.exc import SQLAlchemyError
from app.db.models import TenantWebsiteModel, TenantWebsiteDeploymentHistoryModel


def add_publication_status(db, workspaces):
    result = [dict(item, publicationStatus="unknown") for item in workspaces]
    if not result:
        return result
    website, deployment = TenantWebsiteModel, TenantWebsiteDeploymentHistoryModel
    try:
        # A savepoint keeps older installs without publishing tables usable.
        with db.begin_nested():
            rows = db.execute(select(website.tenant_id, website.status, deployment.status.label("deployment_status"))
                .outerjoin(deployment, and_(deployment.id == website.active_deployment_id, deployment.website_id == website.id, deployment.tenant_id == website.tenant_id))
                .where(website.tenant_id.in_([item["id"] for item in result]))).all()
    except SQLAlchemyError:
        return result
    states = {}
    for row in rows:
        if row.status == "active" and row.deployment_status in {"ready", "success", "succeeded"}:
            states[str(row.tenant_id)] = "live"
        elif row.status in {"inactive", "suspended", "disabled", "archived"}:
            states[str(row.tenant_id)] = "not_live"
        else:
            states[str(row.tenant_id)] = "unknown"
    for item in result:
        item["publicationStatus"] = states.get(item["id"], "unknown")
    return result
