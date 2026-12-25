import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.core.config import Settings
from app.services.site_templates import template_lineage

GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "kalp-business-api/0.1"

logger = logging.getLogger(__name__)


class BusinessOnboardingError(RuntimeError):
    pass


class GitHubAPIError(BusinessOnboardingError):
    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(f"GitHub API error {status_code}: {detail}")


def _github_request(
    *,
    method: str,
    url: str,
    token: str,
    payload: dict[str, object] | None = None,
) -> dict[str, object]:
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }
    body = None
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        raise GitHubAPIError(exc.code, detail) from exc
    except URLError as exc:
        raise BusinessOnboardingError(f"GitHub API connection failed: {exc.reason}") from exc


def _sanitize_slug(value: str, *, max_length: int = 63) -> str:
    normalized = re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")
    collapsed = re.sub(r"-{2,}", "-", normalized)
    if not collapsed:
        collapsed = "business-site"
    return collapsed[:max_length].rstrip("-") or "business-site"


def _build_repo_name(settings: Settings, *, tenant_slug: str) -> str:
    prefix = _sanitize_slug(
        getattr(settings, "github_repo_prefix", None) or "kalp-biz",
        max_length=32,
    )
    slug = _sanitize_slug(tenant_slug, max_length=55)
    return _sanitize_slug(f"{prefix}-{slug}", max_length=90)


def _github_repo_create_url(*, token: str, owner: str) -> str:
    owner = owner.strip()
    try:
        _github_request(
            method="GET",
            url=f"{GITHUB_API_BASE}/orgs/{owner}",
            token=token,
        )
        return f"{GITHUB_API_BASE}/orgs/{owner}/repos"
    except GitHubAPIError as exc:
        if exc.status_code != 404:
            raise BusinessOnboardingError(
                f"Unable to validate GitHub organization '{owner}': {exc}"
            ) from exc

    authenticated = _github_request(
        method="GET",
        url=f"{GITHUB_API_BASE}/user",
        token=token,
    )
    authenticated_login = str(authenticated.get("login") or "")
    if authenticated_login.casefold() == owner.casefold():
        return f"{GITHUB_API_BASE}/user/repos"

    try:
        owner_data = _github_request(
            method="GET",
            url=f"{GITHUB_API_BASE}/users/{owner}",
            token=token,
        )
    except GitHubAPIError as exc:
        if exc.status_code == 404:
            raise BusinessOnboardingError(
                f"GitHub repo owner '{owner}' was not found. Set "
                "KALPZERO_GITHUB_REPO_OWNER to the authenticated GitHub username "
                "or to an organization where the token can create repositories."
            ) from exc
        raise

    owner_type = str(owner_data.get("type") or "user").lower()
    if owner_type == "organization":
        raise BusinessOnboardingError(
            f"GitHub repo owner '{owner}' is an organization, but the token could "
            "not access it through the organization API. Check the owner spelling "
            "and ensure the token has permission to create repositories there."
        )

    raise BusinessOnboardingError(
        f"GitHub repo owner '{owner}' is a user account, but the configured token "
        f"belongs to '{authenticated_login or 'an unknown user'}'. GitHub can only "
        "create personal repositories for the authenticated user; set "
        "KALPZERO_GITHUB_REPO_OWNER to that username or to an organization."
    )


def _assert_repo_push_permission(repo_data: dict[str, Any], *, owner: str, repo_name: str) -> None:
    permissions = repo_data.get("permissions")
    if not isinstance(permissions, dict):
        return

    if permissions.get("push") or permissions.get("admin"):
        return

    raise BusinessOnboardingError(
        f"GitHub token can see or create '{owner}/{repo_name}', but it does not "
        "have push access to repository contents. Update KALPZERO_GITHUB_TOKEN "
        "to a token with repository Contents read/write permission for this repo "
        "or use a classic token with the repo scope. For fine-grained tokens, use "
        "All repositories or explicitly include this newly created repository."
    )


def _run_git_command(*args: str, cwd: Path) -> str:
    def redact(value: str) -> str:
        return re.sub(
            r"https://x-access-token:[^@\s]+@github\.com",
            "https://x-access-token:[REDACTED]@github.com",
            value,
        )

    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            check=True,
            capture_output=True,
            text=True,
            timeout=180,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as exc:
        detail = redact(exc.stderr.strip() or exc.stdout.strip())
        raise BusinessOnboardingError(
            f"Git command failed: git {redact(' '.join(args))} - {detail}"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise BusinessOnboardingError(
            f"Git command timed out: git {redact(' '.join(args))}"
        ) from exc


def create_business_repo(
    *,
    settings: Settings,
    repo_name: str,
    description: str,
    private: bool = True,
) -> dict[str, Any]:
    token = settings.github_token
    if not token:
        raise BusinessOnboardingError("KALPZERO_GITHUB_TOKEN is not configured")
    org = settings.github_repo_owner
    if not org:
        raise BusinessOnboardingError("GitHub repo owner is not configured")

    payload: dict[str, object] = {
        "name": repo_name,
        "description": description,
        "private": private,
        "auto_init": False,
    }
    try:
        repo_data = _github_request(
            method="POST",
            url=_github_repo_create_url(token=token, owner=org),
            token=token,
            payload=payload,
        )
    except GitHubAPIError as exc:
        if exc.status_code != 422:
            raise
        existing = _github_request(
            method="GET",
            url=f"{GITHUB_API_BASE}/repos/{org}/{repo_name}",
            token=token,
        )
        logger.info("Reusing existing GitHub repo after create conflict: %s/%s", org, repo_name)
        repo_data = existing

    _assert_repo_push_permission(repo_data, owner=org, repo_name=repo_name)
    return repo_data


def _apply_customizations(
    repo_path: Path,
    *,
    tenant_slug: str,
    business_name: str,
    vertical: str,
    customizations: dict[str, Any] | None,
) -> None:
    env_path = repo_path / ".env"
    if env_path.exists():
        content = env_path.read_text(encoding="utf-8")
        content = re.sub(
            r"^NEXT_PUBLIC_TENANT_ID=.*",
            f"NEXT_PUBLIC_TENANT_ID={tenant_slug}",
            content,
            flags=re.MULTILINE,
        )
        content = re.sub(
            r"^KALP_TENANT_SLUG=.*",
            f"KALP_TENANT_SLUG={tenant_slug}",
            content,
            flags=re.MULTILINE,
        )
        env_path.write_text(content, encoding="utf-8")

    manifest_path = repo_path / "kalp.manifest.json"
    if manifest_path.exists():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["name"] = business_name
        manifest["slug"] = tenant_slug
        if "displayName" in manifest:
            manifest["displayName"] = business_name
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    package_path = repo_path / "package.json"
    if package_path.exists():
        package = json.loads(package_path.read_text(encoding="utf-8"))
        package["name"] = _sanitize_slug(tenant_slug, max_length=40)
        package_path.write_text(json.dumps(package, indent=2), encoding="utf-8")

    if customizations:
        for file_path, updates in customizations.items():
            target = repo_path / file_path.lstrip("/")
            if target.exists():
                current = json.loads(target.read_text(encoding="utf-8"))
                _deep_merge(current, updates)
                target.write_text(json.dumps(current, indent=2), encoding="utf-8")


def _deep_merge(base: Any, override: Any) -> Any:
    if isinstance(base, dict) and isinstance(override, dict):
        for key, value in override.items():
            if key in base and isinstance(base[key], dict) and isinstance(value, dict):
                _deep_merge(base[key], value)
            else:
                base[key] = value
    return base


def scaffold_business_site(
    *,
    settings: Settings,
    tenant_slug: str,
    vertical: str,
    business_name: str,
    customizations: dict[str, Any] | None = None,
    target_repo_name: str | None = None,
) -> dict[str, Any]:
    lineage = template_lineage(settings, vertical=vertical)
    template_owner = lineage["github"]["owner"]
    template_repo = lineage["github"]["repo"]

    if not template_owner or not template_repo:
        raise BusinessOnboardingError(
            f"Template not configured for vertical '{vertical}'. "
            "Set GITHUB_TEMPLATE_OWNER and GITHUB_TEMPLATE_REPO in settings."
        )

    repo_name = target_repo_name or _build_repo_name(settings, tenant_slug=tenant_slug)
    token = settings.github_token
    org = settings.github_repo_owner
    default_branch = (getattr(settings, "github_default_branch", None) or "main").strip() or "main"

    template_clone_url = f"https://x-access-token:{token}@github.com/{template_owner}/{template_repo}.git"

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"kalp-scaffold-{tenant_slug}-"))
    try:
        repo_path = tmp_dir / repo_name
        _run_git_command("clone", template_clone_url, str(repo_path), cwd=tmp_dir)
        _run_git_command("checkout", "-B", default_branch, cwd=repo_path)

        _apply_customizations(
            repo_path,
            tenant_slug=tenant_slug,
            business_name=business_name,
            vertical=vertical,
            customizations=customizations,
        )

        _run_git_command("add", ".", cwd=repo_path)
        _run_git_command(
            "commit", "-m", f"Initial scaffold for {business_name} ({tenant_slug})",
            cwd=repo_path,
        )

        repo_data = create_business_repo(
            settings=settings,
            repo_name=repo_name,
            description=f"Business website for {business_name}",
            private=True,
        )

        remote_url = f"https://x-access-token:{token}@github.com/{org}/{repo_name}.git"
        _run_git_command("remote", "add", "origin", remote_url, cwd=repo_path)
        _run_git_command("push", "-u", "origin", default_branch, cwd=repo_path)

        commit_sha = _run_git_command("rev-parse", "HEAD", cwd=repo_path)

        return {
            "tenant_slug": tenant_slug,
            "business_name": business_name,
            "vertical": vertical,
            "repo_name": repo_name,
            "repo_full_name": f"{org}/{repo_name}",
            "html_url": f"https://github.com/{org}/{repo_name}",
            "default_branch": default_branch,
            "template_used": template_repo,
            "commit_sha": commit_sha,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
