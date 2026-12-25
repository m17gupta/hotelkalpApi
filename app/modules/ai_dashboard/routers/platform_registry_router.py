from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.modules.ai_dashboard.core.role_contract import build_role_contract_snapshot
from app.modules.ai_dashboard.services.auth_service import require_platform_admin


ROOT = Path(__file__).resolve().parents[1]
REGISTRY_ROOT = ROOT / "platform" / "registry"
DOCS_ROOT = ROOT / "docs" / "kalpzero_source"
MATRIX_JSON = ROOT / "docs" / "kalpzero_implementation_matrix.json"
MATRIX_MD = ROOT / "docs" / "KALPZERO_IMPLEMENTATION_MATRIX.md"

router = APIRouter(prefix="/api/platform/registry", tags=["Platform Registry"])


def _read_json_file(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"Expected object JSON at {path}")
    return data


def _load_group(group_name: str) -> list[dict[str, Any]]:
    group_path = REGISTRY_ROOT / group_name
    if not group_path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for file_path in sorted(group_path.glob("*.json")):
        try:
            payload = _read_json_file(file_path)
        except Exception as exc:
            rows.append(
                {
                    "id": file_path.stem,
                    "source_file": file_path.as_posix(),
                    "parse_error": str(exc),
                    "raw": None,
                }
            )
            continue
        rows.append(
            {
                "id": str(payload.get("id") or payload.get("key") or file_path.stem),
                "name": str(payload.get("name") or payload.get("label") or file_path.stem),
                "source_file": file_path.as_posix(),
                "raw": payload,
            }
        )
    return rows


def _docs_catalog() -> list[dict[str, Any]]:
    if not DOCS_ROOT.exists():
        return []
    rows: list[dict[str, Any]] = []
    for file_path in sorted(DOCS_ROOT.rglob("*.md")):
        rel = file_path.relative_to(DOCS_ROOT).as_posix()
        domain = rel.split("/", 1)[0] if "/" in rel else "root"
        rows.append(
            {
                "path": rel,
                "domain": domain,
                "size_bytes": file_path.stat().st_size,
            }
        )
    return rows


def _matrix_payload() -> dict[str, Any]:
    if MATRIX_JSON.exists():
        with MATRIX_JSON.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if isinstance(data, dict):
            return data
    return {"total": 0, "items": []}


@router.get("/snapshot")
async def registry_snapshot(
    _admin_context: dict = Depends(require_platform_admin),
):
    modules = _load_group("modules")
    presets = _load_group("presets")
    themes = _load_group("themes")
    docs = _docs_catalog()
    matrix = _matrix_payload()

    return {
        "registry": {
            "modules_count": len(modules),
            "presets_count": len(presets),
            "themes_count": len(themes),
            "modules": modules,
            "presets": presets,
            "themes": themes,
        },
        "docs": {
            "docs_count": len(docs),
            "catalog": docs,
            "matrix": matrix,
            "matrix_markdown_path": MATRIX_MD.as_posix() if MATRIX_MD.exists() else None,
        },
        "role_contract": build_role_contract_snapshot(),
    }


@router.get("/modules")
async def list_modules(_admin_context: dict = Depends(require_platform_admin)):
    return {"count": len(_load_group("modules")), "items": _load_group("modules")}


@router.get("/presets")
async def list_presets(_admin_context: dict = Depends(require_platform_admin)):
    return {"count": len(_load_group("presets")), "items": _load_group("presets")}


@router.get("/themes")
async def list_themes(_admin_context: dict = Depends(require_platform_admin)):
    return {"count": len(_load_group("themes")), "items": _load_group("themes")}


@router.get("/docs")
async def list_docs(_admin_context: dict = Depends(require_platform_admin)):
    docs = _docs_catalog()
    return {"count": len(docs), "items": docs}


@router.get("/matrix")
async def implementation_matrix(_admin_context: dict = Depends(require_platform_admin)):
    matrix = _matrix_payload()
    if not isinstance(matrix, dict):
        raise HTTPException(status_code=500, detail="Invalid matrix payload")
    return matrix
