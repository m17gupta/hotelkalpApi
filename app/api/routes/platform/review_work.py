"""Platform review snapshots and immutable evidence-check attempts."""
from datetime import UTC, datetime
from hashlib import sha256
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.routes.platform.engineering_governance import require_engineering_governance_actor
from app.core.security import SessionContext
from app.core.authz import require_permission
from app.db.models import OperationalJobModel as Job
from app.db.models import OperationalResourceModel, HealthObservationModel
from app.db.session import get_db_session
from app.services.engineering_governance import build_engineering_governance

router = APIRouter(prefix="/review-work")
CHECK = "platform.review.check-evidence"


def guard(actor: SessionContext = Depends(require_engineering_governance_actor)):
    if (actor.role != "super_admin" or actor.tenant_id not in (None, "platform_control")
            or actor.tenant_slug not in (None, "platform_control")):
        raise HTTPException(403, "An unscoped Super Admin session is required.")
    return str(actor.user_id)


class Selection(BaseModel):
    request_id: UUID
    findings: list[str] = Field(min_length=1, max_length=20)


def checked(row, capability):
    if not row or row.capability != capability or row.scope_type != "platform" or row.tenant_id:
        raise HTTPException(404, "Review item was not found.")
    return row


def save_unique(db, row):
    db.add(row)
    key = row.job_key
    try:
        db.commit()
        return row
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Job).where(Job.job_key == key))
        if not existing:
            raise
        return existing


def finding_id(gap):
    return sha256(gap["gap"].encode()).hexdigest()[:24]


@router.get("")
def overview(actor=Depends(guard), db: Session = Depends(get_db_session)):
    report = build_engineering_governance(db)
    rows = db.scalars(select(Job).where(Job.category == "governance-review", Job.scope_type == "platform", Job.tenant_id.is_(None)).order_by(Job.created_at, Job.id)).all()
    def linked_status(record):
        if record.capability != "review.coding":
            return {}
        job = db.get(Job, record.result_json["codingJob"])
        if not job or job.tenant_id != record.result_json.get("targetTenant") or job.scope_type != record.result_json.get("targetScope"):
            return {"codingStatus":"unavailable"}
        evidence = job.result_json.get("lastEvidence") or {}
        return {"codingStatus":job.status, "candidate":evidence.get("candidatePatchChecksum"),
                "publication":"Awaiting commit and push" if evidence.get("commitCreated") is False else "Unverified",
                "deployment":"Unverified"}
    return {"choices": [{"id": finding_id(g), **g} for g in report["gaps"]],
            "records": [{"id": r.id, "kind": r.capability, "status": r.status, "actor": r.requested_by, **r.result_json, **linked_status(r)} for r in rows]}


@router.post("")
def create(payload: Selection, actor=Depends(guard), db: Session = Depends(get_db_session)):
    ids = sorted(set(payload.findings))
    key = f"review:{actor}:{payload.request_id}"
    existing = db.scalar(select(Job).where(Job.job_key == key))
    if not existing:
        report = build_engineering_governance(db)
        gaps = [{"id": finding_id(g), **g} for g in report["gaps"] if finding_id(g) in ids]
        if len(gaps) != len(ids):
            raise HTTPException(409, "Findings changed. Refresh the review.")
        existing = save_unique(db, Job(job_key=key, category="governance-review", capability="review.selection", status="saved", requested_by=actor,
            result_json={"ids": ids, "findings": gaps, "observedAt": report["generatedAt"], "version": report["contractVersion"],
                         "sources": [s for s in report["sources"] if any(g["evidence"].split("#")[0] == s["uri"] for g in gaps)]}))
    if existing.result_json["ids"] != ids:
        raise HTTPException(409, "That request was already used for a different selection.")
    return {"id": existing.id}


@router.post("/{review}/{finding}/attempt")
def dispatch(review: str, finding: str, previous: str = "first", actor=Depends(guard), db: Session = Depends(get_db_session)):
    snapshot = checked(db.get(Job, review), "review.selection")
    gap = next((g for g in snapshot.result_json["findings"] if g["id"] == finding), None)
    if not gap:
        raise HTTPException(404, "Finding was not selected.")
    if previous != "first":
        prior = checked(db.get(Job, previous), CHECK)
        if prior.result_json.get("review") != review or prior.result_json.get("finding") != finding or prior.status not in {"succeeded","failed"}:
            raise HTTPException(409, "Follow up on a finished attempt for this finding.")
    row = save_unique(db, Job(job_key=f"review-check:{review}:{finding}:{previous}", category="governance-review", capability=CHECK,
        requested_by=actor, status="queued", result_json={"review":review,"finding":finding,"previous":previous,"source":gap["evidence"]}))
    return {"id":row.id}


@router.post("/attempts/{attempt}/accept")
def accept(attempt: str, actor=Depends(guard), db: Session = Depends(get_db_session)):
    job = checked(db.get(Job, attempt), CHECK)
    if job.status != "succeeded":
        raise HTTPException(409, "Only a finished evidence check can be accepted.")
    row = save_unique(db, Job(job_key=f"review-accept:{attempt}", category="governance-review", capability="review.acceptance", requested_by=actor,
        status="accepted", result_json={"attempt":attempt}))
    return {"id":row.id}

class CodingLink(BaseModel):
    job_id: UUID
    tenant_id: UUID | None = None


@router.post("/{review}/{finding}/coding")
def link_coding(review: str, finding: str, payload: CodingLink, actor=Depends(guard), reader=Depends(require_permission("ops.jobs.read")), db: Session = Depends(get_db_session)):
    snapshot = checked(db.get(Job, review), "review.selection")
    if finding not in snapshot.result_json["ids"]:
        raise HTTPException(404, "Finding was not selected.")
    job = db.get(Job, str(payload.job_id))
    tenant = str(payload.tenant_id) if payload.tenant_id else None
    if not job or job.scope_type != ("tenant" if tenant else "platform") or job.tenant_id != tenant or job.capability not in {"adaptation.remediation.apply","adaptation.remediation.propose"}:
        raise HTTPException(404, "Supported platform coding job was not found.")
    row = save_unique(db, Job(job_key=f"review-code:{review}:{finding}:{job.id}", category="governance-review",
        capability="review.coding", requested_by=actor, status="linked",
        result_json={"review":review,"finding":finding,"codingJob":job.id,"targetTenant":tenant,"targetScope":job.scope_type}))
    return {"id":row.id}

class Publication(BaseModel):
    sha: str = Field(pattern=r"^[a-f0-9]{40}$")
    branch: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_/-]{0,99}$")
    request_id: UUID


@router.post("/coding/{link}/publication")
def check_publication(link: str, payload: Publication, actor=Depends(guard), db: Session = Depends(get_db_session)):
    record = checked(db.get(Job, link), "review.coding")
    job = db.get(Job, record.result_json["codingJob"])
    if not job or job.capability != "adaptation.remediation.apply" or job.tenant_id != record.result_json["targetTenant"] or job.scope_type != record.result_json["targetScope"]:
        raise HTTPException(409, "A matching apply job is required.")
    if job.status != "succeeded":
        raise HTTPException(409, "Wait for the candidate checks to finish.")
    repo = (job.result_json.get("request") or {}).get("repositoryKey")
    if repo not in {"kalp-platform-console","kalp-admin","kalp-business-api","kalp-operations"}:
        raise HTTPException(422, "No approved Git remote for this coding job.")
    spec = {"link":link, "repository":repo, "sha":payload.sha,"branch":payload.branch}
    row = save_unique(db, Job(job_key=f"publication:{link}:{payload.request_id}", category="governance-review",
        capability="platform.review.check-publication", requested_by=actor, status="queued", result_json=spec))
    if any(row.result_json.get(k) != v for k,v in spec.items()):
        raise HTTPException(409, "This request already checks a different commit.")
    return {"id":row.id}

@router.get("/queue-status")
def queue_status(actor=Depends(guard), db: Session = Depends(get_db_session)):
    rows = db.execute(select(Job.status, func.count(Job.id), func.max(Job.updated_at))
        .where(Job.capability == CHECK, Job.category == "governance-review", Job.scope_type == "platform", Job.tenant_id.is_(None))
        .group_by(Job.status).order_by(Job.status)).all()
    counts = {status: count for status, count, _ in rows}
    observation = db.scalar(select(HealthObservationModel).join(OperationalResourceModel)
        .where(OperationalResourceModel.resource_key == CHECK, OperationalResourceModel.scope_type == "platform",
               OperationalResourceModel.tenant_id.is_(None), HealthObservationModel.producer == "review-evidence-worker")
        .order_by(HealthObservationModel.observed_at.desc()).limit(1))
    activity = "No worker report yet"
    seen = None
    if observation:
        seen = observation.observed_at.replace(tzinfo=UTC)
        details = {c["key"]: c.get("detail") for c in observation.checks_json}
        activity = details.get("activity") or "Activity unknown"
        if observation.valid_until.replace(tzinfo=UTC) <= datetime.now(UTC):
            activity = "Last report expired; current activity unknown"
    return {"activity": activity, "seen":seen, "waiting": counts.get("queued",0),
            "processing":sum(counts.get(s,0) for s in ("claimed","running","verifying")),
            "revision":sha256(str(rows).encode()).hexdigest()}
