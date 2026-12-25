"""Platform DNS names unavailable to tenant sites. Customer domains keep their own labels."""
from urllib.parse import urlsplit

from app.core.config import Settings
from app.services.errors import ValidationError


RESERVED_LABELS = frozenset(
    "www api docs admin zero biz intel ops bizlive hub stay mail smtp ftp assets static kalptree localhost zerolive kalp-peekeper mcp sites login logout media auth account accounts dashboard app support help status cdn hotel hotels shop store booking bookings pay payments forms events crm cms".split()
)


def reserved_website_host(settings: Settings, value: str) -> bool:
    raw = value.strip().lower()
    try:
        parsed = urlsplit(raw if "://" in raw else "//" + raw.lstrip("/"))
        host = (parsed.hostname or "").encode("idna").decode("ascii").rstrip(".")
    except (ValueError, UnicodeError):
        return True
    roots = {"kalptree.xyz", settings.website_root_host.lower().strip(".")}
    for root in roots:
        if not root:
            continue
        if host == root:
            return True
        if host.endswith("." + root):
            label = host[:-len(root)-1].rsplit(".", 1)[-1]
            if label in RESERVED_LABELS or label in settings.website_reserved_subdomain_labels:
                return True
    return False


def check_website_hosts(settings: Settings, hosts: list[str]) -> None:
    if any(reserved_website_host(settings, host) for host in hosts):
        raise ValidationError("This address is reserved for the platform. Choose another domain.")
