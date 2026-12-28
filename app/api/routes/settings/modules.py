from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.services import business_map_pages
from app.core.authz import require_permission
from app.core.security import SessionContext
from app.db.session import get_db_session
from app.repositories import platform as platform_repository
from app.schemas.business_allocations import BusinessAllocationWrite
from app.services import business_allocations as service
from app.services.module_reconciliation import propose, registry_revision
from app.api.routes.catalog_verticals_modules import get_inactive_catalog_keys


router = APIRouter()


class TenantModulesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expectedRevision: int = Field(ge=0)
    expectedRegistryRevision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    modules: dict[str, bool]
    features: dict[str, bool]
    reason: str = Field(default="Updated from Workspace Modules & Features", min_length=1, max_length=240)


def _resolve_vertical_key(primary_vertical: str | None) -> str:
    raw = str(primary_vertical or "cms").strip().lower()
    mapped = service.VERTICAL_ALIASES.get(raw, raw)
    return mapped if mapped in service.VERTICALS else "cms"


def _build_module_groups(primary_vertical: str, cat: dict, packs: list[str] | None = None) -> tuple[list[dict], list[dict]]:
    v_key = _resolve_vertical_key(primary_vertical)
    v_meta = service.VERTICALS.get(v_key, {})
    v_modules = v_meta.get("modules", {}) or {}
    mod_defs = cat.get("moduleDefinitions", {})
    feat_defs = cat.get("featureDefinitions", {})
    deps = cat.get("moduleDependencies", {})
    feat_deps = cat.get("featureDependencies", {})

    def _entry(mod_key: str, feature_keys: list[str]) -> dict:
        m_def = mod_defs.get(mod_key, {})
        return {
            "key": mod_key,
            "label": m_def.get("label") or mod_key.split(".")[-1].replace("_", " ").title(),
            "group": m_def.get("group") or v_meta.get("label") or v_key.title(),
            "controlKind": m_def.get("controlKind") or "module",
            "dependencies": list(deps.get(mod_key, [])),
            "features": [
                {
                    "key": fk,
                    "label": (feat_defs.get(fk, {}) or {}).get("label") or fk.split(".")[-1].replace("_", " ").title(),
                    "dependencies": list(feat_deps.get(fk, [])),
                }
                for fk in feature_keys
            ],
        }

    # Present all already assigned packs; do not infer or assign a secondary pack.
    assigned = packs if packs is not None else [v_key]
    all_modules = {mk: fks for pack in assigned for mk, fks in service.VERTICALS.get(pack, {}).get("modules", {}).items()}
    vertical_items = [_entry(mk, list(fks)) for mk, fks in all_modules.items()]
    shared_items = [_entry(mk, list(fks)) for mk, fks in service.SHARED.items()]
    return vertical_items, shared_items


def _can_edit_modules(session: SessionContext) -> bool:
    # Match the PUT dependency; role labels and platform-only grants do not
    # authorize this selected-business mutation.
    return "publishing.blueprints.manage" in (session.permissions or [])


def _can_assign_map(session: SessionContext) -> bool:
    return bool(
        session.user_id and not getattr(session, "role_context_role", None)
        and session.role in {"platform_owner", "platform_admin", "super_admin"}
        and "platform.tenants.manage" in (session.permissions or [])
    )


@router.get("/modules")
def read_tenant_modules(
    response: Response,
    session: SessionContext = Depends(require_permission("settings.read")),
    db: Session = Depends(get_db_session),
):
    tenant = platform_repository.get_tenant_by_id(db, str(session.tenant_id or ""))
    if tenant is None or str(tenant.slug) != str(session.tenant_slug):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An authenticated selected business is required.",
        )

    response.headers["Cache-Control"] = "private, no-store"
    allocation = service.read(db, str(tenant.id))
    inactive_catalog = get_inactive_catalog_keys(db)
    cat = service.catalog_from_db(db)
    primary_vertical = _resolve_vertical_key(allocation.get("primaryVertical") or tenant.business_type)
    vertical_modules, shared_modules = _build_module_groups(primary_vertical, cat, allocation.get("assignedPacks"))

    def _filter_catalog_active(items: list[dict]) -> list[dict]:
        return [
            {
                **item,
                "features": [
                    feat for feat in (item.get("features") or [])
                    if str(feat.get("key") or "").lower() not in inactive_catalog["features"]
                ],
            }
            for item in items
            if item.get("key") not in inactive_catalog["modules"]
        ]

    vertical_modules = _filter_catalog_active(vertical_modules)
    shared_modules = _filter_catalog_active(shared_modules)
    return {
        "data": {
            **allocation,
            "reconciliation": propose(allocation, cat),
            "primaryVertical": primary_vertical,
            "verticalLabel": service.VERTICALS.get(primary_vertical, {}).get("label", primary_vertical.title()),
            "verticalModules": vertical_modules,
            "sharedModules": shared_modules,
            "moduleDependencies": cat.get("moduleDependencies", {}),
            "featureDependencies": cat.get("featureDependencies", {}),
            "canEdit": _can_edit_modules(session),
            "canAssignMap": _can_assign_map(session),
        },
        "success": True,
    }


@router.put("/modules")
def save_tenant_modules(
    payload: TenantModulesUpdateRequest,
    response: Response,
    session: SessionContext = Depends(require_permission("publishing.blueprints.manage")),
    db: Session = Depends(get_db_session),
):
    tenant = platform_repository.get_tenant_by_id(db, str(session.tenant_id or ""))
    if tenant is None or str(tenant.slug) != str(session.tenant_slug):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="An authenticated selected business is required.",
        )

    response.headers["Cache-Control"] = "private, no-store"
    current = service.read(db, str(tenant.id))
    inactive_catalog = get_inactive_catalog_keys(db)
    # Enforce catalog-level inactive modules/features on the server.
    for mod_key, enabled in (payload.modules or {}).items():
        if enabled and mod_key in inactive_catalog["modules"]:
            raise HTTPException(status_code=422, detail=f"Module '{mod_key}' is inactive in the platform catalog.")
    for feat_key, enabled in (payload.features or {}).items():
        if enabled and feat_key.lower() in inactive_catalog["features"]:
            raise HTTPException(status_code=422, detail=f"Feature '{feat_key}' is inactive in the platform catalog.")
    cat = service.catalog_from_db(db)
    if payload.expectedRegistryRevision is not None:
        if payload.expectedRegistryRevision != registry_revision(cat):
            raise HTTPException(status_code=409, detail="The module catalogue changed. Reload and review the new choices.")
        if set(payload.modules) != set(current["modules"]) or set(payload.features) != set(current["features"]):
            raise HTTPException(status_code=422, detail="Review every current module and feature choice before saving.")
    primary_vertical = _resolve_vertical_key(current.get("primaryVertical") or tenant.business_type)
    packs = list(dict.fromkeys([*(current.get("assignedPacks") or [primary_vertical]), primary_vertical]))

    allowed_modules = {
        key for p in packs for key in service.VERTICALS.get(p, {}).get("modules", {})
    } | set(service.SHARED)
    allowed_features = {
        f for p in packs for values in service.VERTICALS.get(p, {}).get("modules", {}).values() for f in values
    } | {f for values in service.SHARED.values() for f in values}

    modules_clean = {k: bool(payload.modules.get(k, current.get("modules", {}).get(k) is True)) for k in allowed_modules}
    # Cascade: disable dependent modules whose prerequisites are off
    changed = True
    while changed:
        changed = False
        for mod, parents in service.MODULE_DEPENDENCIES.items():
            if mod in modules_clean and modules_clean[mod] and any(not modules_clean.get(p, False) for p in parents):
                modules_clean[mod] = False
                changed = True

    feature_owners = {
        module: features
        for pack in packs
        for module, features in service.VERTICALS.get(pack, {}).get("modules", {}).items()
    } | service.SHARED
    features_clean = {k: bool(payload.features.get(k, current.get("features", {}).get(k) is True)) for k in allowed_features}
    # Cascade: disable child features when parent module is off
    for mod, children in feature_owners.items():
        if not modules_clean.get(mod, False):
            for fk in children:
                if fk in features_clean:
                    features_clean[fk] = False
    # Cascade: disable dependent features when prerequisite feature is off
    feat_changed = True
    while feat_changed:
        feat_changed = False
        for fk, f_parents in service.FEATURE_DEPENDENCIES.items():
            if fk in features_clean and features_clean[fk] and any(not features_clean.get(fp, False) for fp in f_parents):
                features_clean[fk] = False
                feat_changed = True

    if not _can_assign_map(session) and (
        modules_clean["map.workspace"] != (current["modules"].get("map.workspace") is True)
        or any(features_clean[key] != (current["features"].get(key) is True)
               for key in service.SHARED["map.workspace"])
    ):
        raise HTTPException(403, "Business Map allocation requires Platform authority.")

    write_payload = BusinessAllocationWrite(
        expectedRevision=payload.expectedRevision,
        primaryVertical=primary_vertical,
        assignedPacks=packs,
        modules=modules_clean,
        features=features_clean,
        usagePreset=str(current.get("usagePreset") or "normal"),
        quotas=dict(current.get("quotas") or {}),
        tags=list(current.get("tags") or []),
        reason=payload.reason,
    )
    try:
        updated = service.save(db, str(tenant.id), write_payload, str(session.user_id or session.email or "workspace"))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    cat = service.catalog_from_db(db)
    vertical_modules, shared_modules = _build_module_groups(primary_vertical, cat, updated.get("assignedPacks"))
    return {
        "data": {
            **updated,
            "mapPages": business_map_pages.after_allocation(db, session, str(tenant.id), updated),
            "reconciliation": propose(updated, cat),
            "primaryVertical": primary_vertical,
            "verticalLabel": service.VERTICALS.get(primary_vertical, {}).get("label", primary_vertical.title()),
            "verticalModules": vertical_modules,
            "sharedModules": shared_modules,
            "moduleDependencies": cat.get("moduleDependencies", {}),
            "featureDependencies": cat.get("featureDependencies", {}),
            "canEdit": _can_edit_modules(session),
            "canAssignMap": _can_assign_map(session),
        },
        "success": True,
    }
