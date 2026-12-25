"""CMS service functions."""
from typing import Any
import json
from app.repositories import cmsrepo
from fastapi import HTTPException
from jinja2 import TemplateError
from app.services.document_templates import validate_document_copy
from app.schemas.cms import PageCreate, ContentTypeCreate, ContentEntryCreate, ContentEntryUpdate, ContentTypeUpdate, PageUpdate, HeaderCreate, HeaderUpdate, MenuCreate, MenuUpdate, FooterCreate, FooterUpdate, ProposalCreate, BlogCategoryCreate, BlogCategoryUpdate, TagCreate, TagUpdate, BlogCreate, BlogUpdate

async def create_new_proposal(db_name: str, proposal: ProposalCreate) -> dict[str, Any] | None:
    proposal = _validate_compiled_proposal(proposal)
    return await cmsrepo.create_proposal(db_name, proposal)

async def list_proposals(db_name: str) -> dict[str, Any] | None:
    return await cmsrepo.list_proposal(db_name)

async def update_proposals(db_name: str, proposal_id: str, proposal: ProposalCreate) -> dict[str, Any] | None:
    existing = await cmsrepo.get_proposal_by_id(db_name, proposal_id)
    if existing and (existing.get("meta") or {}).get("engine") == "jinja2":
        revision = existing["meta"].get("revision", 1)
        if (proposal.meta or {}).get("revision") != revision:
            raise HTTPException(status_code=409, detail="This document changed since it was opened. Reload before saving to avoid overwriting another edit.")
        changes = proposal.model_dump(exclude_unset=True)
        proposal = ProposalCreate.model_validate({**existing, **changes, "meta": {**existing["meta"], "revision": revision + 1}})
        proposal = _validate_compiled_proposal(proposal)
        return await cmsrepo.update_compiled_proposal(db_name, proposal_id, proposal, revision)
    proposal = _validate_compiled_proposal(proposal)
    return await cmsrepo.update_proposal(db_name, proposal_id, proposal)


def _validate_compiled_proposal(proposal: ProposalCreate) -> ProposalCreate:
    try:
        return ProposalCreate.model_validate(validate_document_copy(proposal.model_dump(exclude_unset=True)))
    except (TemplateError, ValueError, TypeError, ArithmeticError) as error:
        raise HTTPException(status_code=422, detail=f"Document could not compile: {error}") from error

async def delete_proposals(db_name: str, proposal_id: str) -> bool:
    return await cmsrepo.delete_proposal(db_name, proposal_id)

async def get_proposal_by_id(db_name: str, proposal_id: str) -> dict | None:
    return await cmsrepo.get_proposal_by_id(db_name, proposal_id)

async def parse_proposal_html(db_name: str, proposal_id: str) -> dict | None:
    data = await cmsrepo.get_proposal_by_id(db_name, proposal_id)
    if not data:
        return None
    if (data.get("meta") or {}).get("engine") == "jinja2":
        from app.services.document_templates import compile_document
        return {**data, "html": compile_document(data.get("html") or "", data.get("data") or {})}
    from app.db.mongo import get_runtime_motor_database
    from app.core.config import get_settings
    db = get_runtime_motor_database(get_settings(), database_name=db_name)
    return await cmsrepo.parse_proposal_html(db, data)
