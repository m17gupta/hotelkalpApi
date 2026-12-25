"""Documentation-only grouping; runtime routes and authorization stay unchanged."""
from html import escape

from fastapi.routing import APIRoute

DOC_GROUPS = {
    "commerce": ("Commerce", "Catalog, inventory, orders and payments"),
    "travel": ("Travel", "Packages, departures and travel bookings"),
    "hotel": ("Hotel", "Properties, rooms and reservations"),
    "auth": ("Authentication", "Login, registration and identity"),
    "cms": ("CMS", "Content, menus, forms and publishing"),
    "platform": ("Platform & shared APIs", "Businesses, operations and shared services"),
    "all": ("All APIs", "Complete canonical API reference"),
}

# Longest prefix first: only known compatibility mounts are normalized.
ALIASES = (
    ("/api/cms", "/cms"),
    ("/kalp-hotel/api", "/hotel"),
    ("/api/v1/meta", "/meta"),
    ("/api/social", "/social"),
    ("/api/whatsapp", "/whatsapp"),
    ("/api/meta", "/meta"),
    ("/api/dump", "/dump"),
)


def canonical_path(path: str) -> str:
    for alias, target in ALIASES:
        if path == alias or path.startswith(alias + "/"):
            return target + path[len(alias):]
    return path


def route_group(route: APIRoute) -> str:
    path = getattr(route, "path", "")
    if path.startswith(("/hotel", "/kalp-hotel")):
        return "hotel"
    if path.startswith(("/travel", "/kalp-travel")):
        return "travel"
    if path.startswith("/commerce"):
        return "commerce"
    if path.startswith("/auth"):
        return "auth"

    endpoint = getattr(route, "endpoint", None)
    module_name = getattr(endpoint, "__module__", "") or ""
    module = module_name.split("routes.")[-1].split(".")[0] if "routes." in module_name else module_name.removeprefix("app.api.routes.").split(".")[0]
    if module == "commerce_cart":
        return "commerce"
    if module in {"commerce", "travel", "kalp_travel", "kalp_hotel", "auth"}:
        return {"kalp_travel": "travel", "kalp_hotel": "hotel"}.get(module, module)
    if module in {"cms", "menus", "forms", "form_data", "publishing"}:
        return "commerce" if path.startswith("/commerce/") else "cms"
    return "platform"


try:
    from fastapi.routing import iter_route_contexts
except ImportError:
    iter_route_contexts = None


def get_flattened_routes(routes):
    if iter_route_contexts is not None:
        try:
            return list(iter_route_contexts(routes))
        except Exception:
            pass
    flattened = []
    for route in routes:
        if hasattr(route, "effective_route_contexts"):
            try:
                flattened.extend(route.effective_route_contexts())
                continue
            except Exception:
                pass
        if hasattr(route, "original_router") and hasattr(route.original_router, "routes"):
            flattened.extend(get_flattened_routes(route.original_router.routes))
            continue
        flattened.append(route)
    return flattened


def documentation_routes(routes, group: str = "all") -> list[APIRoute]:
    selected = []
    for route in get_flattened_routes(routes):
        if not getattr(route, "include_in_schema", False):
            continue
        if not hasattr(route, "path"):
            continue
        if canonical_path(route.path) != route.path:
            continue
        if group == "all" or route_group(route) == group:
            selected.append(route)
    return selected


def docs_index(title: str, prefix: str) -> str:
    links = "".join(
        f'<a class="entry" href="{escape(prefix)}/docs/{key}"><span class="number">{index:02d}</span>'
        f'<span><strong>{escape(label)}</strong><small>{escape(description)}</small></span><span aria-hidden="true">↗</span></a>'
        for index, (key, (label, description)) in enumerate(DOC_GROUPS.items(), 1)
    )
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)} — API reference</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f5f3ed;color:#18332d;font-family:Georgia,serif}}
main{{max-width:880px;margin:8vh auto;padding:24px}}.eyebrow,.number,small,footer{{font-family:monospace}}
.eyebrow{{letter-spacing:.18em;text-transform:uppercase;color:#51645e}}h1{{font-size:clamp(36px,6vw,64px);font-weight:normal;margin:24px 0 12px}}
p{{font-size:18px;line-height:1.6}}nav{{margin-top:40px;border-top:2px solid #18332d}}
.entry{{display:flex;gap:24px;align-items:center;padding:22px 10px;border-bottom:1px solid #c5cdc4;color:inherit;text-decoration:none}}
.entry:hover,.entry:focus-visible{{background:#e2e9dd;outline:2px solid #18332d;outline-offset:2px}}
.number{{color:#64776d}}.entry>span:nth-child(2){{flex:1}}strong{{display:block;font-size:24px;font-weight:normal}}
small{{display:block;margin-top:8px;line-height:1.5;color:#51645e}}footer{{margin-top:32px;font-size:13px}}
</style></head><body><main><div class="eyebrow">{escape(title)} / Developer reference</div>
<h1>Choose your API.</h1><p>Open a vertical to browse its endpoints, inspect requests and try operations.</p>
<nav aria-label="API documentation">{links}</nav><footer>Each reference includes its own Authorize button.</footer>
</main></body></html>'''
