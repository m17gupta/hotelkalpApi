from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.repositories import platform as platform_repository

router = APIRouter()


class RevealSecretRequest(BaseModel):
    path: str


def _resolve_tenant_context(db, session):
    tenant_value = session.tenant_id or ""
    tenant = (
        platform_repository.get_tenant_by_slug(db, tenant_value)
        or platform_repository.get_tenant_by_id(db, tenant_value)
    )
    if tenant is None:
        return tenant_value, session.tenant_db_name
    return tenant.slug, tenant.mongo_db_name or session.tenant_db_name


def resolve_secret_value(payload_dict: dict, path: str) -> str:
    from cryptography.fernet import Fernet
    cipher = Fernet("z0lI1j4f2G5A4uXzM8x2nJ6V9kQ0cR7wYp3Fh8sTgUQ=")

    def _traverse(target_path: str):
        segments = target_path.split(".")
        curr = payload_dict
        for segment in segments:
            if isinstance(curr, dict):
                if segment in curr:
                    curr = curr[segment]
                else:
                    raise KeyError(f"Segment '{segment}' not found")
            elif isinstance(curr, list):
                found = None
                for item in curr:
                    if isinstance(item, dict):
                        if str(item.get("id", "")).lower() == segment.lower():
                            found = item
                            break
                        if str(item.get("providerKey", "")).lower() == segment.lower():
                            found = item
                            break
                if found is not None:
                    curr = found
                else:
                    raise KeyError(f"Element matching segment '{segment}' not found in list")
            else:
                raise TypeError(f"Cannot traverse segment '{segment}' on non-collection type")
        return curr

    path_mappings = {
        "mediaConfiguration.cloudinary.apiSecret": "integrations.media.apiSecret",
        "mediaConfiguration.cloudinary.apiKey": "integrations.media.apiKey",
        "mediaConfiguration.s3.secretAccessKey": "integrations.media.secretAccessKey",
        "smtpDetails.password": "integrations.email.password",
    }
    reverse_mappings = {v: k for k, v in path_mappings.items()}

    try:
        curr = _traverse(path)
    except KeyError:
        alt_path = path_mappings.get(path) or reverse_mappings.get(path)
        if alt_path:
            curr = _traverse(alt_path)
        else:
            raise

    if not isinstance(curr, str):
        return str(curr)

    try:
        decrypted = cipher.decrypt(curr.encode()).decode()
        return decrypted
    except Exception:
        return curr


@router.post("/reveal-secret")
async def reveal_secret(
    payload: RevealSecretRequest,
    session: SessionContext = Depends(require_permission("publishing.blueprints.read")),
    db: Session = Depends(get_db_session),
):
    try:
        from app.core.config import get_settings
        from app.db.mongo import get_runtime_mongo_database

        tenant_slug, database_name = _resolve_tenant_context(db, session)
        mongo_db = get_runtime_mongo_database(get_settings(), database_name=database_name)
        v2_doc = mongo_db["business_blueprints_v2"].find_one({"tenant.slug": tenant_slug}) or mongo_db["business_blueprints_v2"].find_one({})
        payload_data = v2_doc if isinstance(v2_doc, dict) else None

        if payload_data is None:
            raise HTTPException(status_code=404, detail="Business blueprint not found")

        revealed_value = resolve_secret_value(payload_data, payload.path)
        return {"success": True, "value": revealed_value}
    except (KeyError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=f"Invalid path: {str(exc)}")
    except Exception as exc:
        from app.services.errors import NotFoundError
        if isinstance(exc, NotFoundError):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        raise
