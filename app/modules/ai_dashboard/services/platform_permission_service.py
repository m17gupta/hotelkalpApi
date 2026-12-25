from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.modules.ai_dashboard.core.role_contract import normalize_role_profile

ROOT = Path(__file__).resolve().parents[1]
REGISTRY_ROOT = ROOT / "platform" / "registry"


class PlatformPermissionService:
    def __init__(self, registry_root: Path | None = None):
        self.registry_root = registry_root or REGISTRY_ROOT

    def _load_modules(self) -> list[dict[str, Any]]:
        modules_dir = self.registry_root / "modules"
        if not modules_dir.exists():
            return []

        modules: list[dict[str, Any]] = []
        for file_path in sorted(modules_dir.glob("*.json")):
            try:
                payload = json.loads(file_path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(payload, dict):
                payload["_source_file"] = file_path.as_posix()
                modules.append(payload)
        return modules

    def _permission_spec(self, permission_id: str) -> dict[str, Any] | None:
        for module in self._load_modules():
            for spec in module.get("permissions", []):
                if str(spec.get("id") or "").strip() == permission_id:
                    return {
                        "module_key": str(module.get("key") or "").strip(),
                        "module_id": str(module.get("id") or "").strip(),
                        "permission": spec,
                        "module": module,
                    }
        return None

    @staticmethod
    def _tier_rank(level: str) -> int:
        tiers = {"free": 0, "starter": 0, "pro": 1, "enterprise": 2}
        return tiers.get(str(level or "").strip().lower(), 0)

    def evaluate_access(
        self,
        *,
        actor_role: str,
        tenant_id: str | None,
        permission_id: str,
        enabled_modules: list[str] | None = None,
        required_subscription_min: str | None = None,
        subscription_level: str = "starter",
        required_flag: str | None = None,
        flags: dict[str, bool] | None = None,
        required_module: str | None = None,
    ) -> dict[str, Any]:
        profile = normalize_role_profile(actor_role, tenant_id)
        modules_enabled = {str(m).strip() for m in (enabled_modules or []) if str(m).strip()}
        flags = flags or {}
        reasons: list[str] = []
        allowed = True

        if required_subscription_min:
            if self._tier_rank(subscription_level) < self._tier_rank(required_subscription_min):
                allowed = False
                reasons.append(
                    f"subscription '{subscription_level}' below required '{required_subscription_min}'"
                )

        if required_flag and not bool(flags.get(required_flag)):
            allowed = False
            reasons.append(f"required flag '{required_flag}' is disabled")

        if required_module:
            if modules_enabled and required_module not in modules_enabled:
                allowed = False
                reasons.append(f"module '{required_module}' is not enabled for this tenant")

        spec = self._permission_spec(permission_id)
        if spec:
            module_key = str(spec.get("module_key") or "").strip()
            if modules_enabled and module_key and module_key not in modules_enabled:
                allowed = False
                reasons.append(f"permission module '{module_key}' is not enabled for this tenant")

            default_roles = [
                str(role).strip()
                for role in (spec.get("permission", {}).get("defaultAllowedRoles") or [])
                if str(role).strip()
            ]
            if default_roles and profile not in default_roles:
                allowed = False
                reasons.append(
                    f"role profile '{profile}' is not in default allowed roles for '{permission_id}'"
                )
        else:
            reasons.append(f"permission '{permission_id}' not found in registry; treated as open")

        return {
            "allowed": allowed,
            "permission_id": permission_id,
            "role_profile": profile,
            "reasons": reasons or ["allowed"],
            "matched_permission": spec,
        }

    def resolve_navigation(
        self,
        *,
        actor_role: str,
        tenant_id: str | None,
        enabled_modules: list[str] | None = None,
        subscription_level: str = "starter",
        flags: dict[str, bool] | None = None,
    ) -> dict[str, Any]:
        profile = normalize_role_profile(actor_role, tenant_id)
        modules_enabled = {str(m).strip() for m in (enabled_modules or []) if str(m).strip()}
        flags = flags or {}

        items: list[dict[str, Any]] = []
        modules = self._load_modules()

        for module in modules:
            module_key = str(module.get("key") or "").strip()
            if modules_enabled and module_key and module_key not in modules_enabled:
                continue

            for nav in (module.get("ui", {}).get("navigation") or []):
                required_permission = str(nav.get("requiredPermissionId") or "").strip()
                if required_permission:
                    check = self.evaluate_access(
                        actor_role=profile,
                        tenant_id=tenant_id,
                        permission_id=required_permission,
                        enabled_modules=list(modules_enabled) if modules_enabled else [],
                        subscription_level=subscription_level,
                        flags=flags,
                        required_module=module_key or None,
                    )
                    if not check.get("allowed"):
                        continue
                items.append(
                    {
                        "id": nav.get("id"),
                        "label": nav.get("label"),
                        "path": nav.get("path"),
                        "icon": nav.get("icon"),
                        "parent_id": nav.get("parentId"),
                        "order": nav.get("order", 9999),
                        "module_key": module_key,
                        "required_permission_id": required_permission or None,
                    }
                )

        items.sort(key=lambda x: (int(x.get("order") or 9999), str(x.get("label") or "")))
        return {"count": len(items), "items": items, "role_profile": profile}


_permission_service: PlatformPermissionService | None = None


def get_platform_permission_service() -> PlatformPermissionService:
    global _permission_service
    if _permission_service is None:
        _permission_service = PlatformPermissionService()
    return _permission_service
