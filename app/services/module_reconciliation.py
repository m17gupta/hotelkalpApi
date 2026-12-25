"""Read-only proposals for missing allocation choices; only existing PUT saves."""
import hashlib
import json


def registry_revision(catalog: dict) -> str:
    policy = {key: catalog[key] for key in (
        "contractVersion", "verticals", "sharedModules", "moduleDependencies", "featureDependencies"
    )}
    return hashlib.sha256(json.dumps(policy, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def propose(allocation: dict, catalog: dict) -> dict:
    modules, features = dict(allocation["modules"]), dict(allocation["features"])
    verticals = {item["key"]: item for item in catalog["verticals"]}
    packs = allocation.get("assignedPacks") or []
    blocked = any(pack not in verticals for pack in packs)
    required_modules, required_features = set(), set()
    owners = dict(catalog["sharedModules"])
    for pack in packs:
        definition = verticals.get(pack, {})
        owners.update(definition.get("modules", {}))
        essentials = definition.get("essentials", {})
        required_modules.update(essentials.get("modules", []))
        required_features.update(essentials.get("features", []))
    # Add only registered essentials of already assigned packs. Dependencies
    # explicitly off are never overwritten, and optional packs are never added.
    pending = {key for key in required_modules if modules.get(key) is None and key in modules}
    pending.update(key for key, children in owners.items() if key in modules and modules[key] is None
                   and any(features.get(child) is True for child in children))
    while pending:
        ready = {key for key in pending if all(modules.get(parent) is True
                 for parent in catalog["moduleDependencies"].get(key, []))}
        if not ready:
            break
        for key in ready:
            modules[key] = True
        pending -= ready
    feature_owners = {feature: module for module, children in owners.items() for feature in children}
    pending = {key for key in required_features if features.get(key) is None and key in features}
    while pending:
        ready = {key for key in pending if modules.get(feature_owners.get(key)) is True
                 and all(features.get(parent) is True for parent in catalog["featureDependencies"].get(key, []))}
        if not ready:
            break
        for key in ready:
            features[key] = True
        pending -= ready
    for key, owner in feature_owners.items():
        if key in features and features[key] is None and modules.get(owner) is False:
            features[key] = False
    return {
        "contractVersion": "module-reconciliation/v1",
        "registryRevision": registry_revision(catalog),
        "modules": modules, "features": features,
        "blocked": blocked,
        "notes": [str(item.get("reason") or "Review the existing conflicting choice.")
                  for item in allocation.get("migrationConflicts", [])],
    }
