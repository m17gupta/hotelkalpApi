from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.authz import require_permission
from app.core.config import Settings, get_settings
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.services.deployment_pipeline import WebsiteProvisioningError
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.website_samples import (
    _sample_log_key,
    create_website_sample,
    deploy_website_sample,
    get_website_sample,
    list_website_samples,
)
from app.utils.deployment_logs.log_buffer import get_active_logs


router = APIRouter(prefix="/website-samples", tags=["Website Samples"])


class SaveWebsiteSampleRequest(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    slug: str | None = Field(default=None, min_length=3, max_length=48)
    deploy: bool = True
    domain: str | None = Field(default=None, max_length=255)


class DeployWebsiteSampleRequest(BaseModel):
    domain: str | None = Field(default=None, max_length=255)


def _raise_http_error(exc: Exception) -> None:
    if isinstance(exc, NotFoundError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ConflictError):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    if isinstance(exc, (ValidationError, WebsiteProvisioningError, ValueError)):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc


def bg_deploy_website_sample(
    settings: Settings,
    sample_slug: str,
    actor_user_id: str,
    domain: str | None,
) -> None:
    """Background worker: creates its own DB session (request session is already closed)."""
    import logging

    from app.db.session import get_session_factory

    bg_logger = logging.getLogger(__name__)
    session_factory = get_session_factory(settings.database_url)
    db = session_factory()
    try:
        deploy_website_sample(
            db,
            settings,
            sample_slug=sample_slug,
            actor_user_id=actor_user_id,
            domain=domain,
        )
    except Exception:
        bg_logger.exception("Background sample deployment failed for '%s'", sample_slug)
    finally:
        db.close()


@router.get("")
def website_samples_list(
    _: SessionContext = Depends(require_permission("platform.tenants.manage")),
    settings: Settings = Depends(get_settings),
):
    return {"samples": list_website_samples(settings)}


@router.post("/from-tenant/{tenant_identifier}", status_code=status.HTTP_201_CREATED)
def website_sample_create(
    tenant_identifier: str,
    payload: SaveWebsiteSampleRequest,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    try:
        return {
            "sample": create_website_sample(
                db,
                settings,
                source_tenant_identifier=tenant_identifier,
                actor_user_id=session.user_id or "platform",
                name=payload.name,
                slug=payload.slug,
                deploy=payload.deploy,
                domain=payload.domain,
            )
        }
    except Exception as exc:
        _raise_http_error(exc)


@router.post("/{sample_slug}/deploy", status_code=status.HTTP_202_ACCEPTED)
def website_sample_deploy(
    sample_slug: str,
    background_tasks: BackgroundTasks,
    payload: DeployWebsiteSampleRequest | None = None,
    session: SessionContext = Depends(require_permission("platform.tenants.manage")),
    db: Session = Depends(get_db_session),
    settings: Settings = Depends(get_settings),
):
    """Queues a sample deployment in the background and returns 202 Accepted immediately.

    Poll GET /{sample_slug} to track status (building → ready / failed).
    Stream build logs via GET /{sample_slug}/logs?start=<n>.
    """
    # Validate the sample exists before accepting the request.
    try:
        current_manifest = get_website_sample(settings, sample_slug=sample_slug)
    except NotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        _raise_http_error(exc)

    background_tasks.add_task(
        bg_deploy_website_sample,
        settings=settings,
        sample_slug=sample_slug,
        actor_user_id=session.user_id or "platform",
        domain=payload.domain if payload else None,
    )
    return {
        "sample": current_manifest,
        "queued": True,
        "message": (
            f"Deployment of '{sample_slug}' has been queued. "
            f"Poll GET /platform/website-samples/{sample_slug} for status updates."
        ),
    }


@router.get("/{sample_slug}/logs")
def website_sample_logs(
    sample_slug: str,
    start: int = Query(default=0, ge=0, description="Return only log entries at or after this index (for incremental polling)."),
    _: SessionContext = Depends(require_permission("platform.tenants.manage")),
):
    """Returns in-memory build log entries for the given sample.

    Use the `start` query parameter to implement incremental polling:
    record the length of the last response and pass it as `start` on the
    next request to receive only new entries.
    """
    log_key = _sample_log_key(sample_slug)
    entries = get_active_logs(log_key, start_index=start)
    return {
        "sampleSlug": sample_slug,
        "logKey": log_key,
        "start": start,
        "count": len(entries),
        "logs": entries,
    }


@router.get("/{sample_slug}")
def website_sample_get(
    sample_slug: str,
    _: SessionContext = Depends(require_permission("platform.tenants.manage")),
    settings: Settings = Depends(get_settings),
):
    try:
        return {"sample": get_website_sample(settings, sample_slug=sample_slug)}
    except Exception as exc:
        _raise_http_error(exc)
