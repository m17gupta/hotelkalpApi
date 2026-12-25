import logging
import re
from datetime import UTC, datetime
from urllib.parse import urlparse
from sqlalchemy.orm import Session

from typing import Any
from app.core.config import Settings
from app.services.website_hosts import check_website_hosts, reserved_website_host
from app.repositories import platform as platform_repository
from app.services.errors import ValidationError
from app.services.site_templates import template_lineage
from app.utlis.repo import _wait_for_repo_ready
from app.utils.deployment_state_machine.deployment_state_machine import DeploymentState
from app.utils.deployment_state_machine.deployment_state_machine_manager import DeploymentStateMachine

logger = logging.getLogger(__name__)

USER_AGENT = "kalp-business-api/0.1"
GITHUB_API_VERSION = "2022-11-28"
VERCEL_PROVIDERS = {"vercel", "github_vercel"}
VERCEL_CONFIGURATION_KEYS = {"KALPZERO_VERCEL_TOKEN", "KALPZERO_VERCEL_TEAM_ID"}
TENANT_VERCEL_ACCESS_TOKENS: dict[str, str] = {}
TENANT_GITHUB_ACCESS_TOKENS: dict[str, str] = {}
VERCEL_READY_STATES_ACTIVE = {"READY"}
VERCEL_READY_STATES_FAILED = {"ERROR", "FAILED", "CANCELED", "CANCELLED"}


def normalize_optional_string(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def is_vercel_provider(provider: str | None) -> bool:
    return (provider or "").strip().lower() in VERCEL_PROVIDERS


def store_tenant_vercel_access_token(*, tenant_id: str, token: str) -> None:
    normalized_token = normalize_optional_string(token)
    if not normalized_token or len(normalized_token) < 20:
        raise ValidationError("Enter a valid Vercel access token.")
    TENANT_VERCEL_ACCESS_TOKENS[str(tenant_id)] = normalized_token


def clear_tenant_vercel_access_token(*, tenant_id: str) -> None:
    TENANT_VERCEL_ACCESS_TOKENS.pop(str(tenant_id), None)


def get_tenant_vercel_access_token(*, tenant_id: str) -> str | None:
    return normalize_optional_string(TENANT_VERCEL_ACCESS_TOKENS.get(str(tenant_id)))


def store_tenant_github_access_token(*, tenant_id: str, token: str) -> None:
    normalized_token = normalize_optional_string(token)
    if not normalized_token or len(normalized_token) < 20:
        raise ValidationError("Enter a valid GitHub access token.")
    TENANT_GITHUB_ACCESS_TOKENS[str(tenant_id)] = normalized_token


def clear_tenant_github_access_token(*, tenant_id: str) -> None:
    TENANT_GITHUB_ACCESS_TOKENS.pop(str(tenant_id), None)


def get_tenant_github_access_token(*, tenant_id: str) -> str | None:
    return normalize_optional_string(TENANT_GITHUB_ACCESS_TOKENS.get(str(tenant_id)))


def _sanitize_slug(value: str, *, max_length: int = 63) -> str:
    normalized = re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")
    collapsed = re.sub(r"-{2,}", "-", normalized)
    if not collapsed:
        collapsed = "business-site"
    return collapsed[:max_length].rstrip("-") or "business-site"


def build_repository_name(settings: Settings, *, tenant_slug: str) -> str:
    prefix = _sanitize_slug(
        getattr(settings, "github_repo_prefix", None) or "kalp-biz",
        max_length=32,
    )
    slug = _sanitize_slug(tenant_slug, max_length=55)
    return _sanitize_slug(f"{prefix}-{slug}", max_length=90)


def _extract_vercel_error_message(response: Any) -> str | None:
    try:
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    error_payload = payload.get("error")
    if isinstance(error_payload, dict):
        return normalize_optional_string(
            error_payload.get("message") or error_payload.get("code")
        )
    return normalize_optional_string(payload.get("message"))


def _normalize_vercel_url(value: Any) -> str | None:
    text = normalize_optional_string(value)
    if not text:
        return None
    if text.startswith(("http://", "https://")):
        return text
    if text.startswith("//"):
        return f"https:{text}"
    return f"https://{text}"


def _extract_vercel_repository_details(project_payload: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    link = project_payload.get("link")
    if not isinstance(link, dict):
        link = {}
    repository_name = normalize_optional_string(
        link.get("repo")
        or link.get("repoName")
        or link.get("name")
    )
    repository_owner = normalize_optional_string(
        link.get("org")
        or link.get("owner")
        or link.get("namespace")
    )
    repository_full_name = normalize_optional_string(
        link.get("repoFullName")
        or link.get("fullName")
        or (
            f"{repository_owner}/{repository_name}"
            if repository_owner and repository_name
            else repository_name
        )
    )
    return repository_name, repository_owner, repository_full_name


def _extract_vercel_project_urls(project_payload: dict[str, Any]) -> tuple[str | None, str | None]:
    preview_url = None
    production_url = None

    project_name = normalize_optional_string(project_payload.get("name"))
    if project_name:
        production_url = f"https://{project_name}.vercel.app"

    latest_deployments = project_payload.get("latestDeployments")
    if isinstance(latest_deployments, list):
        for deployment in latest_deployments:
            if not isinstance(deployment, dict):
                continue
            deployment_url = _normalize_vercel_url(deployment.get("url"))
            target = normalize_optional_string(deployment.get("target"))
            aliases = deployment.get("alias")
            alias_url = None
            if isinstance(aliases, list):
                for candidate in aliases:
                    alias_url = _normalize_vercel_url(candidate)
                    if alias_url:
                        break
            if preview_url is None:
                preview_url = deployment_url
            if target == "production" and alias_url:
                production_url = alias_url
            elif target == "production" and not production_url:
                production_url = deployment_url
            elif not production_url and alias_url and alias_url.endswith(".vercel.app"):
                production_url = alias_url

    return preview_url, production_url


def _normalize_vercel_ready_state(value: Any) -> str | None:
    normalized = normalize_optional_string(value)
    return normalized.upper() if normalized else None


def _map_vercel_ready_state_to_local_status(
    ready_state: str | None,
    *,
    deployment_url: str | None = None,
    production_url: str | None = None,
) -> str:
    normalized_ready_state = _normalize_vercel_ready_state(ready_state)
    if normalized_ready_state in VERCEL_READY_STATES_ACTIVE:
        return "active"
    if normalized_ready_state in VERCEL_READY_STATES_FAILED:
        return "failed"
    if normalized_ready_state:
        return "provisioning"
    if production_url or deployment_url:
        return "active"
    return "queued"


def _select_latest_vercel_deployment_payload(project_payload: dict[str, Any]) -> dict[str, Any] | None:
    latest_deployments = project_payload.get("latestDeployments")
    if not isinstance(latest_deployments, list):
        return None

    first_candidate = None
    for deployment_payload in latest_deployments:
        if not isinstance(deployment_payload, dict):
            continue
        if first_candidate is None:
            first_candidate = deployment_payload
        target = normalize_optional_string(deployment_payload.get("target"))
        if target == "production":
            return deployment_payload
    return first_candidate


def _build_vercel_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }


def _build_github_headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": GITHUB_API_VERSION,
        "User-Agent": USER_AGENT,
    }


def _extract_github_error_message(response: Any) -> str | None:
    try:
        payload = response.json()
    except Exception:
        return None
    if isinstance(payload, dict):
        return normalize_optional_string(
            payload.get("message") or payload.get("error")
        )
    return None


def _repository_from_github_payload(repository_payload: dict[str, Any]) -> dict[str, Any] | None:
    repository_id = repository_payload.get("id")
    full_name = normalize_optional_string(repository_payload.get("full_name"))
    html_url = normalize_optional_string(repository_payload.get("html_url"))
    name = normalize_optional_string(repository_payload.get("name"))
    owner = repository_payload.get("owner")
    owner_login = normalize_optional_string(owner.get("login")) if isinstance(owner, dict) else None
    if repository_id is None or not full_name or not html_url or not name:
        return None
    permissions = repository_payload.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
    return {
        "id": str(repository_id),
        "name": name,
        "full_name": full_name,
        "html_url": html_url,
        "clone_url": normalize_optional_string(repository_payload.get("clone_url")),
        "default_branch": normalize_optional_string(repository_payload.get("default_branch")),
        "private": bool(repository_payload.get("private")),
        "visibility": normalize_optional_string(repository_payload.get("visibility")),
        "owner_login": owner_login,
        "updated_at": normalize_optional_string(repository_payload.get("updated_at")),
        "can_admin": bool(permissions.get("admin")),
        "can_push": bool(permissions.get("push")),
        "can_pull": bool(permissions.get("pull")),
    }


def _extract_vercel_deployment_summary(deployment_payload: dict[str, Any]) -> dict[str, Any]:
    preview_url = _normalize_vercel_url(deployment_payload.get("url"))
    aliases = deployment_payload.get("alias")
    production_url = None
    if isinstance(aliases, list):
        for alias in aliases:
            normalized_alias = _normalize_vercel_url(alias)
            if normalized_alias:
                production_url = normalized_alias
                break
    project_name = normalize_optional_string(deployment_payload.get("name"))
    if production_url is None and project_name:
        production_url = f"https://{project_name}.vercel.app"
    target = normalize_optional_string(deployment_payload.get("target"))
    if production_url is None and target == "production":
        production_url = preview_url
    ready_state = normalize_optional_string(
        deployment_payload.get("readyState") or deployment_payload.get("state")
    )
    return {
        "id": normalize_optional_string(deployment_payload.get("id")),
        "url": preview_url,
        "preview_url": preview_url,
        "production_url": production_url,
        "target": target,
        "ready_state": ready_state,
        "status": _map_vercel_ready_state_to_local_status(
            ready_state,
            deployment_url=preview_url,
            production_url=production_url,
        ),
    }


def _discover_github_repositories_for_token(token: str) -> dict[str, Any]:
    import httpx

    headers = _build_github_headers(token)
    user_response = httpx.get(
        "https://api.github.com/user",
        headers=headers,
        timeout=8.0,
        follow_redirects=True,
    )
    if user_response.status_code >= 400:
        raise ValidationError(
            f"GitHub token could not be verified (HTTP {user_response.status_code})."
        )

    user_payload = user_response.json() if user_response.content else {}
    account = {
        "login": normalize_optional_string(user_payload.get("login")) if isinstance(user_payload, dict) else None,
        "name": normalize_optional_string(user_payload.get("name")) if isinstance(user_payload, dict) else None,
    }

    repositories: list[dict[str, Any]] = []
    page = 1
    while page <= 10:
        response = httpx.get(
            "https://api.github.com/user/repos",
            headers=headers,
            params={
                "per_page": 100,
                "page": page,
                "sort": "updated",
                "affiliation": "owner,collaborator,organization_member",
            },
            timeout=10.0,
            follow_redirects=True,
        )
        if response.status_code >= 400:
            message = _extract_github_error_message(response)
            if message:
                raise ValidationError(f"GitHub repositories could not be listed. {message}")
            raise ValidationError(
                f"GitHub repositories could not be listed (HTTP {response.status_code})."
            )
        payload = response.json()
        if not isinstance(payload, list):
            break
        for repository_payload in payload:
            if not isinstance(repository_payload, dict):
                continue
            repository = _repository_from_github_payload(repository_payload)
            if repository is not None:
                repositories.append(repository)
        if len(payload) < 100:
            break
        page += 1

    repositories.sort(
        key=lambda repository: str(repository.get("full_name") or "").lower()
    )
    return {
        "account": account,
        "repositories": repositories,
    }


def _lookup_github_repository_details(
    *,
    tenant_id: str,
    repository_slug_path: str,
) -> dict[str, Any]:
    import httpx

    default_details = {
        "id": None,
        "default_branch": "main",
        "default_branch_sha": None,
        "full_name": repository_slug_path,
    }
    github_token = get_tenant_github_access_token(tenant_id=tenant_id)
    if not github_token:
        return default_details

    response = httpx.get(
        f"https://api.github.com/repos/{repository_slug_path}",
        headers=_build_github_headers(github_token),
        timeout=8.0,
        follow_redirects=True,
    )
    if response.status_code >= 400:
        return default_details
    payload = response.json()
    if not isinstance(payload, dict):
        return default_details
    repository_id = payload.get("id")
    default_branch = normalize_optional_string(payload.get("default_branch")) or "main"
    full_name = normalize_optional_string(payload.get("full_name")) or repository_slug_path
    branch_response = httpx.get(
        f"https://api.github.com/repos/{repository_slug_path}/branches/{default_branch}",
        headers=_build_github_headers(github_token),
        timeout=8.0,
        follow_redirects=True,
    )
    default_branch_sha = None
    if branch_response.status_code < 400:
        branch_payload = branch_response.json()
        if isinstance(branch_payload, dict):
            commit_payload = branch_payload.get("commit")
            if isinstance(commit_payload, dict):
                default_branch_sha = normalize_optional_string(commit_payload.get("sha"))
    return {
        "id": str(repository_id) if repository_id is not None else None,
        "default_branch": default_branch,
        "default_branch_sha": default_branch_sha,
        "full_name": full_name,
    }


def _parse_vercel_git_repository(repository_url: str) -> tuple[str, str, str]:
    normalized_repository_url = normalize_optional_string(repository_url)
    if not normalized_repository_url:
        raise ValidationError("Enter a Git repository URL before creating the Vercel project.")

    host = ""
    path = ""
    if normalized_repository_url.startswith("git@"):
        git_host, separator, git_path = normalized_repository_url.partition(":")
        if not separator or not git_path:
            raise ValidationError(
                "Enter a complete Git repository URL in the format owner/repository."
            )
        host = git_host.removeprefix("git@").strip().lower()
        path = git_path
    else:
        candidate_url = normalized_repository_url
        if not candidate_url.startswith(("http://", "https://")):
            candidate_url = f"https://{candidate_url}"
        parsed_repository = urlparse(candidate_url)
        host = (parsed_repository.netloc or "").strip().lower()
        path = parsed_repository.path or ""

    repository_type = {
        "github.com": "github",
        "www.github.com": "github",
        "gitlab.com": "gitlab",
        "www.gitlab.com": "gitlab",
        "bitbucket.org": "bitbucket",
        "www.bitbucket.org": "bitbucket",
    }.get(host)
    if repository_type is None:
        raise ValidationError(
            "Enter a GitHub, GitLab, or Bitbucket repository URL that Vercel can import."
        )

    segments = [segment for segment in path.split("/") if segment]
    if len(segments) < 2:
        raise ValidationError(
            "Enter a complete Git repository URL in the format owner/repository."
        )

    repository_slug_segments = [segments[0], segments[1].removesuffix(".git")]
    repository_slug_path = "/".join(segment for segment in repository_slug_segments if segment)
    _, _, repository_name = repository_slug_path.rpartition("/")
    if not repository_slug_path or not repository_name:
        raise ValidationError(
            "Enter a complete Git repository URL in the format owner/repository."
        )

    normalized_repository_reference = f"https://{host}/{repository_slug_path}"
    return repository_type, normalized_repository_reference, repository_slug_path


def _resolve_vercel_project_name(
    *,
    name: str | None,
    repository_slug_path: str,
) -> str:
    normalized_name = normalize_optional_string(name)
    if normalized_name:
        return normalized_name
    _, _, repository_name = repository_slug_path.rpartition("/")
    derived_name = normalize_optional_string(repository_name)
    if derived_name:
        return derived_name
    raise ValidationError("Enter a Vercel project name before creating the project.")


def _build_vercel_git_connection_error_message(
    *,
    repository_type: str,
    repository_slug_path: str,
    raw_message: str,
) -> str:
    provider_label = {
        "github": "GitHub",
        "gitlab": "GitLab",
        "bitbucket": "Bitbucket",
    }.get(repository_type, "Git provider")
    lowered_message = raw_message.lower()
    if "login connection" in lowered_message:
        return (
            f"Vercel needs a {provider_label} login connection before it can import this repository. "
            f"In Vercel, open your avatar menu, then Settings, then Authentication, connect {provider_label}, and retry. "
            f"Vercel's project import flow does not accept a separate {provider_label} token in this API."
        )
    if "couldn't be found" in lowered_message or "could not be found" in lowered_message:
        return (
            f"Vercel could not resolve the repository `{repository_slug_path}`. "
            f"Make sure the connected Vercel {provider_label} account has access to that repository, "
            f"then retry after confirming the repository owner and name."
        )
    return f"Vercel could not create the project. {raw_message}"


def _project_from_vercel_payload(
    project_payload: dict[str, Any],
    *,
    scope: str,
    team_id: str | None = None,
) -> dict[str, Any] | None:
    project_id = normalize_optional_string(project_payload.get("id"))
    project_name = normalize_optional_string(project_payload.get("name"))
    if not project_id or not project_name:
        return None
    repository_name, repository_owner, repository_full_name = _extract_vercel_repository_details(
        project_payload
    )
    
    link = project_payload.get("link")
    repo_id = None
    if isinstance(link, dict):
        repo_id = normalize_optional_string(link.get("repoId"))

    preview_url, production_url = _extract_vercel_project_urls(project_payload)
    latest_deployment = _select_latest_vercel_deployment_payload(project_payload)
    latest_deployment_summary = (
        _extract_vercel_deployment_summary(latest_deployment)
        if isinstance(latest_deployment, dict)
        else None
    )
    return {
        "id": project_id,
        "name": project_name,
        "framework": normalize_optional_string(project_payload.get("framework")),
        "preview_url": preview_url,
        "production_url": production_url,
        "deployment_id": latest_deployment_summary.get("id") if latest_deployment_summary else None,
        "deployment_status": (
            latest_deployment_summary.get("ready_state")
            if latest_deployment_summary
            else None
        ),
        "repository_name": repository_name,
        "repository_owner": repository_owner,
        "repository_full_name": repository_full_name,
        "repo_id": repo_id,
        "scope": scope,
        "team_id": normalize_optional_string(team_id),
        "updated_at": normalize_optional_string(project_payload.get("updatedAt")),
        "created_at": normalize_optional_string(project_payload.get("createdAt")),
    }


def _discover_vercel_projects_for_token(token: str) -> dict[str, Any]:
    import httpx

    headers = _build_vercel_headers(token)
    user_response = httpx.get(
        "https://api.vercel.com/v2/user",
        headers=headers,
        timeout=8.0,
        follow_redirects=True,
    )
    if user_response.status_code >= 400:
        raise ValidationError(
            f"Vercel token could not be verified (HTTP {user_response.status_code})."
        )

    teams: list[dict[str, str]] = []
    try:
        teams_response = httpx.get(
            "https://api.vercel.com/v2/teams",
            headers=headers,
            timeout=8.0,
            follow_redirects=True,
        )
        if teams_response.status_code < 400:
            teams_payload = teams_response.json()
            raw_teams = teams_payload.get("teams") if isinstance(teams_payload, dict) else []
            for team_payload in raw_teams if isinstance(raw_teams, list) else []:
                if not isinstance(team_payload, dict):
                    continue
                team_id = normalize_optional_string(team_payload.get("id"))
                if not team_id:
                    continue
                teams.append(
                    {
                        "id": team_id,
                        "name": normalize_optional_string(team_payload.get("name"))
                        or normalize_optional_string(team_payload.get("slug"))
                        or team_id,
                    }
                )
    except Exception:
        teams = []

    projects_by_id: dict[str, dict[str, Any]] = {}
    scopes: list[tuple[str, str | None]] = [("Personal", None)]
    scopes.extend((team["name"], team["id"]) for team in teams)
    failures: list[str] = []

    for scope_name, team_id in scopes:
        params: dict[str, str | int] = {"limit": 100}
        if team_id:
            params["teamId"] = team_id
        try:
            response = httpx.get(
                "https://api.vercel.com/v9/projects",
                headers=headers,
                params=params,
                timeout=10.0,
                follow_redirects=True,
            )
        except Exception as exc:
            failures.append(f"{scope_name}: {type(exc).__name__}")
            continue
        if response.status_code >= 400:
            failures.append(f"{scope_name}: HTTP {response.status_code}")
            continue
        payload = response.json()
        raw_projects = payload.get("projects") if isinstance(payload, dict) else []
        for project_payload in raw_projects if isinstance(raw_projects, list) else []:
            if not isinstance(project_payload, dict):
                continue
            project = _project_from_vercel_payload(project_payload, scope=scope_name, team_id=team_id)
            if project is None:
                continue
            projects_by_id.setdefault(str(project["id"]), project)

    projects = sorted(
        projects_by_id.values(),
        key=lambda project: (
            str(project.get("repository_full_name") or "").lower(),
            str(project.get("name") or "").lower(),
        ),
    )
    return {
        "projects": projects,
        "scopes": [scope_name for scope_name, _ in scopes],
        "scope_options": [
            {"name": scope_name, "team_id": team_id}
            for scope_name, team_id in scopes
        ],
        "failures": failures,
    }


def _resolve_active_tenant_vercel_connection(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
) -> dict[str, Any]:
    from app.services.platform_configuration import settings_with_active_configuration

    tenant_token = get_tenant_vercel_access_token(tenant_id=tenant_id)
    if tenant_token:
        return {
            "token": tenant_token,
            "team_id": None,
            "connection_source": "tenant_memory",
            "connection_sources": [],
        }

    resolved_settings, sources = settings_with_active_configuration(
        db,
        settings,
        VERCEL_CONFIGURATION_KEYS,
    )
    fallback_token = normalize_optional_string(
        getattr(resolved_settings, "vercel_token", None)
    )
    fallback_team_id = normalize_optional_string(
        getattr(resolved_settings, "vercel_team_id", None)
    )
    if fallback_token:
        return {
            "token": fallback_token,
            "team_id": fallback_team_id,
            "connection_source": "platform_configuration",
            "connection_sources": sources,
        }

    return {
        "token": None,
        "team_id": fallback_team_id,
        "connection_source": "missing",
        "connection_sources": sources,
    }


def _should_retry_vercel_repository_lookup(raw_message: str | None) -> bool:
    normalized_message = normalize_optional_string(raw_message)
    if not normalized_message:
        return False
    lowered_message = normalized_message.lower()
    return "couldn't be found" in lowered_message or "could not be found" in lowered_message


def _fetch_latest_vercel_deployment_for_project(
    *,
    token: str,
    team_id: str | None,
    project_id: str,
) -> dict[str, Any] | None:
    import httpx

    params = {
        "limit": 10,
        "projectId": project_id,
    }
    if team_id:
        params["teamId"] = team_id

    try:
        response = httpx.get(
            "https://api.vercel.com/v6/deployments",
            headers=_build_vercel_headers(token),
            params=params,
            timeout=12.0,
            follow_redirects=True,
        )
        if response.status_code >= 400:
            logger.warning(
                "Vercel deployment lookup failed for project %s (HTTP %s): %s",
                project_id,
                response.status_code,
                _extract_vercel_error_message(response),
            )
            return None

        payload = response.json() if response.content else {}
        deployments = payload.get("deployments") or []
        if not deployments:
            return None

        # 1. Absolute latest deployment (could be building, failed, preview, etc.)
        latest = deployments[0]
        summary = _extract_vercel_deployment_summary(latest)

        # 2. Find the latest successful production deployment in the list to populate production_url
        prod_deployment = next(
            (
                d for d in deployments
                if d.get("target") == "production" and (d.get("readyState") or d.get("state")) == "READY"
            ),
            None
        )
        if prod_deployment:
            prod_summary = _extract_vercel_deployment_summary(prod_deployment)
            summary["production_url"] = prod_summary.get("production_url")

        return summary
    except Exception as exc:
        logger.warning("Exception during Vercel deployment lookup: %s", exc)
        return None


def _build_vercel_deployment_message(
    *,
    local_status: str,
    ready_state: str | None,
    explicit_message: str | None = None,
) -> str | None:
    if explicit_message:
        return explicit_message
    if local_status == "failed":
        return "Vercel could not start or complete the production deployment."
    if local_status == "provisioning":
        if ready_state:
            return f"Vercel is processing the linked project ({ready_state.lower()})."
        return "Vercel is processing the linked project."
    if local_status == "queued":
        return "The linked Vercel project is attached, but no production deployment has started yet."
    return None


def _fetch_vercel_build_logs(
    *,
    token: str,
    team_id: str | None,
    deployment_id: str,
) -> list[str]:
    import httpx
    import json

    params = {}
    if team_id:
        params["teamId"] = team_id

    try:
        response = httpx.get(
            f"https://api.vercel.com/v3/deployments/{deployment_id}/events",
            headers=_build_vercel_headers(token),
            params=params,
            timeout=10.0,
        )
        if response.status_code >= 400:
            return []

        logs = []
        for line in response.text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("["):
                line = line[1:]
            if line.endswith("]"):
                line = line[:-1]
            if line.endswith(","):
                line = line[:-1]
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
                if isinstance(event, dict):
                    payload = event.get("payload")
                    if isinstance(payload, dict):
                        text = payload.get("text")
                        if text:
                            logs.append(text.rstrip("\n"))
                    else:
                        text = event.get("text")
                        if text:
                            logs.append(text.rstrip("\n"))
            except Exception:
                pass
        return logs
    except Exception as exc:
        logger.warning("Failed to fetch Vercel build logs for deployment %s: %s", deployment_id, exc)
        return []


def _persist_tenant_vercel_deployment_record(
    db: Session,
    *,
    tenant_id: str,
    project: dict[str, Any] | None,
    deployment_result: dict[str, Any] | None,
    repository_url: str | None,
    repository_type: str | None,
    repository_slug_path: str | None,
    root_directory: str | None,
    team_id: str | None,
    environment_variables: dict[str, str] | None = None,
    deployment_record = None,
):
    website = platform_repository.get_or_create_tenant_website(db, tenant_id=tenant_id)
    if deployment_record is not None:
        pass
    else:
        active_deployment = None
        if website.active_deployment_id:
            from app.db.models import TenantWebsiteDeploymentHistoryModel
            active_deployment = db.get(TenantWebsiteDeploymentHistoryModel, website.active_deployment_id)
        active_metadata = (active_deployment.runtime_metadata if active_deployment and hasattr(active_deployment, "runtime_metadata") else {}) or {}
        active_provider = normalize_optional_string(active_metadata.get("provider") or getattr(active_deployment, "provider", None))
        if active_deployment is not None and is_vercel_provider(active_provider):
            deployment_record = active_deployment
        else:
            deployment_record = platform_repository.create_website_deployment_history(
                db,
                website_id=str(website.id),
                tenant_id=tenant_id,
                status="queued",
            )

    is_history = hasattr(deployment_record, "runtime_metadata")
    metadata = dict((deployment_record.runtime_metadata if is_history else deployment_record.metadata_json) or {})
    project_id = normalize_optional_string(
        (project or {}).get("id") or metadata.get("vercel_project_id")
    )
    project_name = normalize_optional_string(
        (project or {}).get("name") or metadata.get("vercel_project_name")
    )
    preview_url = normalize_optional_string(
        (deployment_result or {}).get("preview_url")
        or (project or {}).get("preview_url")
        or (deployment_record.runtime_metadata.get("deployment_url") if is_history else deployment_record.deployment_url)
    )
    deployment_preview_url = normalize_optional_string((deployment_result or {}).get("preview_url"))
    deployment_production_url = normalize_optional_string((deployment_result or {}).get("production_url"))
    project_production_url = normalize_optional_string((project or {}).get("production_url"))
    canonical_vercel_production_url = f"https://{project_name}.vercel.app" if project_name else None
    production_url = normalize_optional_string(
        canonical_vercel_production_url
        or project_production_url
        or (
            deployment_production_url
            if deployment_production_url and deployment_production_url != deployment_preview_url
            else None
        )
        or (deployment_record.runtime_metadata.get("production_url") if is_history else deployment_record.production_url)
    )
    ready_state = normalize_optional_string(
        (deployment_result or {}).get("ready_state")
        or (project or {}).get("deployment_status")
        or metadata.get("vercel_deployment_status")
    )

    if deployment_result and deployment_result.get("triggered") is False:
        local_status = "failed"
    else:
        local_status = _map_vercel_ready_state_to_local_status(
            ready_state,
            deployment_url=preview_url,
            production_url=production_url,
        )

    explicit_message = normalize_optional_string(
        (deployment_result or {}).get("message")
    )
    message = _build_vercel_deployment_message(
        local_status=local_status,
        ready_state=ready_state,
        explicit_message=explicit_message,
    )

    deployment_id = normalize_optional_string(
        (deployment_result or {}).get("id")
    ) or (metadata.get("vercel_deployment_id") if is_history else deployment_record.deployment_id)

    # Fetch build logs from Vercel if deployment_id is known
    build_logs = []
    if deployment_id:
        from app.core.config import get_settings
        settings = get_settings()
        resolved_connection = _resolve_active_tenant_vercel_connection(
            db, settings, tenant_id=tenant_id
        )
        active_token = normalize_optional_string(resolved_connection.get("token"))
        if active_token:
            build_logs = _fetch_vercel_build_logs(
                token=active_token,
                team_id=team_id,
                deployment_id=deployment_id,
            )

    last_error = message if local_status == "failed" else None
    if local_status == "failed" and build_logs:
        error_lines = [
            line.strip()
            for line in build_logs
            if "error" in line.lower() or "failed" in line.lower() or "invalid" in line.lower() or "missing" in line.lower()
        ]
        if error_lines:
            last_error = " | ".join(error_lines[-3:])
            message = last_error

    metadata["vercel_project_id"] = project_id
    metadata["vercel_project_name"] = project_name
    metadata["deployment_id"] = deployment_id
    metadata["deployment_url"] = preview_url
    metadata["production_url"] = production_url
    metadata["vercel_project_scope"] = normalize_optional_string((project or {}).get("scope"))
    metadata["vercel_team_id"] = normalize_optional_string(team_id) or None
    metadata["vercel_repository_type"] = normalize_optional_string(repository_type)
    metadata["vercel_repository_full_name"] = normalize_optional_string(repository_slug_path)
    metadata["vercel_repository_url"] = normalize_optional_string(repository_url)
    metadata["vercel_repository_id"] = normalize_optional_string(
        (project or {}).get("repo_id") or metadata.get("vercel_repository_id")
    )
    metadata["vercel_root_directory"] = normalize_optional_string(root_directory)
    metadata["vercel_deployment_status"] = ready_state
    metadata["vercel_deployment_ref"] = normalize_optional_string((deployment_result or {}).get("ref"))
    metadata["vercel_deployment_sha"] = normalize_optional_string((deployment_result or {}).get("sha"))
    if environment_variables is not None:
        metadata["vercel_environment_variables"] = environment_variables
    if message:
        metadata["message"] = message
    else:
        metadata.pop("message", None)
    metadata.pop("current_stage", None)
    metadata.pop("last_completed_stage", None)

    return platform_repository.update_tenant_website_deployment(
        db,
        deployment_record,
        provider="github_vercel",
        status=local_status,
        repo_name=None,
        repo_url=None,
        repo_id=normalize_optional_string(
            (project or {}).get("repository_full_name")
            or metadata.get("vercel_repository_full_name")
        ),
        deployment_id=deployment_id,
        deployment_url=preview_url,
        production_url=production_url,
        last_error=last_error,
        metadata_json=metadata,
        build_logs=build_logs,
    )


def sync_tenant_vercel_deployment_record(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
    deployment,
):
    is_history = hasattr(deployment, "runtime_metadata")
    provider = getattr(deployment, "provider", None) or (deployment.runtime_metadata.get("provider") if is_history else None)
    if deployment is None or not is_vercel_provider(provider):
        return deployment

    metadata = (deployment.runtime_metadata if is_history else deployment.metadata_json) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    project_id = normalize_optional_string(metadata.get("vercel_project_id"))
    project_name = normalize_optional_string(metadata.get("vercel_project_name"))
    if not project_id and not project_name:
        return deployment

    resolved_connection = _resolve_active_tenant_vercel_connection(
        db,
        settings,
        tenant_id=tenant_id,
    )
    active_token = normalize_optional_string(resolved_connection.get("token"))
    if not active_token:
        return deployment

    team_id = normalize_optional_string(
        metadata.get("vercel_team_id") or resolved_connection.get("team_id")
    )
    project = None
    try:
        inventory = _discover_vercel_projects_for_token(active_token)
        project = next(
            (
                item
                for item in inventory["projects"]
                if (
                    project_id
                    and normalize_optional_string(item.get("id")) == project_id
                )
                or (
                    not project_id
                    and project_name
                    and normalize_optional_string(item.get("name")) == project_name
                )
            ),
            None,
        )
    except ValidationError as exc:
        logger.warning(
            "Skipping Vercel deployment refresh for tenant %s: %s",
            tenant_id,
            exc,
        )
        return deployment

    latest_deployment = None
    if project_id:
        latest_deployment = _fetch_latest_vercel_deployment_for_project(
            token=active_token,
            team_id=team_id,
            project_id=project_id,
        )

    if latest_deployment is None and getattr(deployment, "status", None) == "queued" and project:
        try:
            repository_type = normalize_optional_string(metadata.get("vercel_repository_type")) or "github"
            repository_slug_path = (
                normalize_optional_string(metadata.get("vercel_repository_full_name"))
                or project.get("repository_full_name")
            )
            repository_url = normalize_optional_string(metadata.get("vercel_repository_url"))
            if not repository_url and project.get("repository_full_name"):
                repository_url = f"https://github.com/{project['repository_full_name']}"
            
            repo_id = normalize_optional_string(metadata.get("vercel_repository_id") or project.get("repo_id"))
            
            if repository_slug_path:
                latest_deployment = _trigger_initial_vercel_git_deployment(
                    db,
                    settings,
                    tenant_id=tenant_id,
                    token=active_token,
                    team_id=team_id,
                    project_id=project_id,
                    project_name=project.get("name") or project_name,
                    repository_type=repository_type,
                    repository_slug_path=repository_slug_path,
                    repo_id=repo_id,
                )
        except Exception as exc:
            logger.error("Failed to automatically trigger Vercel deployment: %s", exc, exc_info=True)

    has_observable_vercel_state = bool(
        latest_deployment
        or (project and (project.get("preview_url") or project.get("production_url") or project.get("deployment_status")))
    )
    if not has_observable_vercel_state:
        return deployment

    deployment = _persist_tenant_vercel_deployment_record(
        db,
        tenant_id=tenant_id,
        project=project,
        deployment_result=latest_deployment,
        repository_url=normalize_optional_string(metadata.get("vercel_repository_url")),
        repository_type=normalize_optional_string(metadata.get("vercel_repository_type")),
        repository_slug_path=normalize_optional_string(metadata.get("vercel_repository_full_name")),
        root_directory=normalize_optional_string(metadata.get("vercel_root_directory")),
        team_id=team_id,
    )
    db.commit()
    return deployment


def _trigger_initial_vercel_git_deployment(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
    token: str,
    team_id: str | None,
    project_id: str,
    project_name: str,
    repository_type: str,
    repository_slug_path: str,
    repo_id: str | None = None,
    environment_variables: dict[str, str] | None = None,
) -> dict[str, Any]:
    import httpx

    # 1. Prepare environment variables (using custom variables provided by user)
    env_vars = environment_variables
    if env_vars is None:
        from app.db.models import TenantWebsiteDeploymentModel
        deployment = db.query(TenantWebsiteDeploymentModel).filter(TenantWebsiteDeploymentModel.tenant_id == tenant_id).first()
        metadata = deployment.metadata_json if (deployment and isinstance(deployment.metadata_json, dict)) else {}
        env_vars = metadata.get("vercel_environment_variables", {})

    # 2. Sync environment variables to Vercel project before deploying
    for env_key, env_val in (env_vars or {}).items():
        if env_val is None:
            continue
        env_payload = {
            "key": env_key,
            "value": str(env_val),
            "type": "plain",
            "target": ["production", "preview", "development"],
        }
        env_params = {}
        if team_id:
            env_params["teamId"] = team_id
        try:
            env_resp = httpx.post(
                f"https://api.vercel.com/v10/projects/{project_id}/env?upsert=true",
                headers=_build_vercel_headers(token),
                params=env_params,
                json=env_payload,
                timeout=10.0,
            )
            if env_resp.status_code >= 400:
                logger.warning(
                    "Failed to set Vercel env var %s for project %s (HTTP %s): %s",
                    env_key,
                    project_id,
                    env_resp.status_code,
                    env_resp.text,
                )
        except Exception as exc:
            logger.warning(
                "Exception when setting Vercel env var %s for project %s: %s",
                env_key,
                project_id,
                exc,
            )

    repository_details = _lookup_github_repository_details(
        tenant_id=tenant_id,
        repository_slug_path=repository_slug_path,
    )
    default_branch = normalize_optional_string(
        repository_details.get("default_branch")
    ) or "main"
    repository_id = repo_id or normalize_optional_string(repository_details.get("id"))
    repository_full_name = normalize_optional_string(
        repository_details.get("full_name")
    ) or repository_slug_path
    default_branch_sha = normalize_optional_string(
        repository_details.get("default_branch_sha")
    )

    candidate_git_sources: list[dict[str, Any]] = []
    if repository_id:
        repo_id_val: Any = repository_id
        if isinstance(repository_id, str) and repository_id.isdigit():
            repo_id_val = int(repository_id)
        git_source_by_id: dict[str, Any] = {
            "type": repository_type,
            "repoId": repo_id_val,
            "ref": default_branch,
        }
        if default_branch_sha:
            git_source_by_id["sha"] = default_branch_sha
        candidate_git_sources.append(
            git_source_by_id
        )
    else:
        git_source_by_name: dict[str, Any] = {
            "type": repository_type,
            "repo": repository_full_name,
            "ref": default_branch,
        }
        if default_branch_sha:
            git_source_by_name["sha"] = default_branch_sha
        candidate_git_sources.append(git_source_by_name)

    candidate_payloads: list[dict[str, Any]] = []
    for git_source in candidate_git_sources:
        candidate_payloads.append(
            {
                "name": project_name,
                "project": project_id,
                "target": "production",
                "gitSource": git_source,
            }
        )
        candidate_payloads.append(
            {
                "name": project_name,
                "target": "production",
                "gitSource": git_source,
            }
        )

    params: dict[str, Any] = {
        "forceNew": 1,
        "skipAutoDetectionConfirmation": 1,
    }
    if team_id:
        params["teamId"] = team_id

    final_error_message = None
    for payload in candidate_payloads:
        response = httpx.post(
            "https://api.vercel.com/v13/deployments",
            headers=_build_vercel_headers(token),
            params=params,
            json=payload,
            timeout=20.0,
            follow_redirects=True,
        )
        if response.status_code < 400:
            deployment_payload = response.json()
            if not isinstance(deployment_payload, dict):
                deployment_payload = {}
            response_project_id = normalize_optional_string(
                deployment_payload.get("projectId")
                or deployment_payload.get("project")
            )
            if response_project_id and response_project_id != project_id:
                final_error_message = (
                    f"Vercel created a deployment for project `{response_project_id}` "
                    f"instead of `{project_id}`."
                )
                continue
            summary = _extract_vercel_deployment_summary(deployment_payload)
            deployment_preview_url = normalize_optional_string(summary.get("preview_url") or summary.get("url"))
            deployment_production_url = normalize_optional_string(summary.get("production_url"))
            project_domain_url = f"https://{project_name}.vercel.app"
            if not deployment_production_url or deployment_production_url == deployment_preview_url:
                summary["production_url"] = project_domain_url
            summary["triggered"] = True
            summary["repository_full_name"] = repository_full_name
            summary["ref"] = default_branch
            summary["sha"] = default_branch_sha
            return summary

        final_error_message = _extract_vercel_error_message(response)
        logger.warning(
            "Vercel deployment trigger failed for project %s (HTTP %s): %s | payload=%s",
            project_id,
            response.status_code,
            final_error_message,
            {
                "name": payload.get("name"),
                "project": payload.get("project"),
                "target": payload.get("target"),
                "gitSource": payload.get("gitSource"),
            },
        )

    return {
        "triggered": False,
        "message": final_error_message
        or "The initial deployment could not be started automatically.",
        "repository_full_name": repository_full_name,
        "ref": default_branch,
        "sha": default_branch_sha,
    }


def connect_tenant_vercel_account(
    *,
    tenant_id: str,
    token: str,
) -> dict[str, Any]:
    normalized_token = normalize_optional_string(token)
    if not normalized_token or len(normalized_token) < 20:
        raise ValidationError("Enter a valid Vercel access token.")
    inventory = _discover_vercel_projects_for_token(normalized_token)
    store_tenant_vercel_access_token(tenant_id=tenant_id, token=normalized_token)
    return {
        "connected": True,
        "connection_source": "tenant_memory",
        "message": (
            "Vercel token saved temporarily for this business. "
            "You can now refresh projects, create a new project, and select one below."
        ),
        "projects": inventory["projects"],
        "scopes": inventory["scopes"],
        "scope_options": inventory["scope_options"],
        "failures": inventory["failures"],
    }


def connect_tenant_github_account(
    *,
    tenant_id: str,
    token: str,
) -> dict[str, Any]:
    normalized_token = normalize_optional_string(token)
    if not normalized_token or len(normalized_token) < 20:
        raise ValidationError("Enter a valid GitHub access token.")
    inventory = _discover_github_repositories_for_token(normalized_token)
    store_tenant_github_access_token(tenant_id=tenant_id, token=normalized_token)
    return {
        "connected": True,
        "connection_source": "tenant_memory",
        "message": (
            "GitHub token saved temporarily for this business. "
            "You can now refresh repositories and select one below."
        ),
        "account": inventory["account"],
        "repositories": inventory["repositories"],
    }


def list_connected_vercel_projects(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
) -> dict[str, Any]:
    resolved_connection = _resolve_active_tenant_vercel_connection(
        db,
        settings,
        tenant_id=tenant_id,
    )
    active_token = normalize_optional_string(resolved_connection.get("token"))
    connection_source = str(resolved_connection.get("connection_source") or "missing")
    connection_sources = resolved_connection.get("connection_sources") or []

    if active_token:
        try:
            inventory = _discover_vercel_projects_for_token(active_token)
        except ValidationError:
            if connection_source == "tenant_memory":
                clear_tenant_vercel_access_token(tenant_id=tenant_id)
                return {
                    "connected": False,
                    "scope": "connected_account",
                    "connection_source": "tenant_memory",
                    "message": (
                        "The saved Vercel token is no longer valid. "
                        "Paste a fresh token to reconnect this business."
                    ),
                    "projects": [],
                    "scopes": [],
                    "scope_options": [],
                    "failures": [],
                }
            return {
                "connected": False,
                "scope": "connected_account",
                "connection_source": "platform_configuration",
                "message": (
                    "A platform Vercel credential exists, but it could not be used right now. "
                    "Paste a tenant token to connect this business directly."
                ),
                "projects": [],
                "scopes": [],
                "scope_options": [],
                "failures": [],
                "connection_sources": connection_sources,
            }

        if connection_source == "tenant_memory":
            return {
                "connected": True,
                "scope": "connected_account",
                "connection_source": "tenant_memory",
                "message": (
                    "Vercel token is stored temporarily for this business. "
                    "Refresh projects, create a new project, or select one below."
                ),
                "projects": inventory["projects"],
                "scopes": inventory["scopes"],
                "scope_options": inventory["scope_options"],
                "failures": inventory["failures"],
            }
        return {
            "connected": True,
            "scope": "connected_account",
            "connection_source": connection_source,
            "message": (
                "Projects are currently loading from the platform Vercel credential. "
                "You can still paste a tenant token here to override it temporarily."
                if connection_source == "platform_configuration"
                else (
                    "Vercel token is stored temporarily for this business. "
                    "Refresh projects, create a new project, or select one below."
                )
            ),
            "projects": inventory["projects"],
            "scopes": inventory["scopes"],
            "scope_options": inventory["scope_options"],
            "failures": inventory["failures"],
            "connection_sources": connection_sources,
        }

    return {
        "connected": False,
        "scope": "connected_account",
        "connection_source": "missing",
        "message": (
            "Paste a Vercel access token here to connect this business. "
            "It will be stored temporarily in backend memory and used to refresh projects."
        ),
        "projects": [],
        "scopes": [],
        "scope_options": [],
        "failures": [],
        "connection_sources": connection_sources,
    }


def list_connected_github_repositories(
    *,
    tenant_id: str,
) -> dict[str, Any]:
    github_token = get_tenant_github_access_token(tenant_id=tenant_id)
    if github_token:
        try:
            inventory = _discover_github_repositories_for_token(github_token)
        except ValidationError:
            clear_tenant_github_access_token(tenant_id=tenant_id)
            return {
                "connected": False,
                "connection_source": "tenant_memory",
                "message": (
                    "The saved GitHub token is no longer valid. "
                    "Paste a fresh token to reconnect this business."
                ),
                "account": {"login": None, "name": None},
                "repositories": [],
            }
        return {
            "connected": True,
            "connection_source": "tenant_memory",
            "message": (
                "GitHub token is stored temporarily for this business. "
                "Refresh repositories or select one below."
            ),
            "account": inventory["account"],
            "repositories": inventory["repositories"],
        }

    return {
        "connected": False,
        "connection_source": "missing",
        "message": (
            "Paste a GitHub access token here to list repositories for this business. "
            "It will be stored temporarily in backend memory and used only for repository selection."
        ),
        "account": {"login": None, "name": None},
        "repositories": [],
    }


def _repository_owner_name_from_slug(repository_slug_path: str | None) -> tuple[str, str]:
    normalized = normalize_optional_string(repository_slug_path)
    if not normalized or "/" not in normalized:
        return "", ""
    owner, _, name = normalized.partition("/")
    return owner, name


def _activate_tenant_vercel_website_record(
    db: Session,
    *,
    tenant_id: str,
    deployment_id: str | None,
    repository_slug_path: str | None,
    repository_url: str | None,
    default_branch: str | None = None,
    deployment_url: str | None = None,
    production_url: str | None = None,
) -> None:
    repo_owner, repo_name = _repository_owner_name_from_slug(repository_slug_path)
    website = platform_repository.get_or_create_tenant_website(
        db,
        tenant_id=tenant_id,
        repo_owner=repo_owner,
        repo_name=repo_name,
        repo_url=normalize_optional_string(repository_url) or "",
        default_branch=normalize_optional_string(default_branch) or "main",
    )
    if repo_owner:
        website.repo_owner = repo_owner
    if repo_name:
        website.repo_name = repo_name
    if repository_url:
        website.repo_url = repository_url
    if default_branch:
        website.default_branch = default_branch
    website.status = "active"
    website.local_runtime_path = "vercel"
    website.local_repo_path = None
    if deployment_id:
        website.active_deployment_id = deployment_id

    metadata = dict(website.metadata_json or {})
    repositories = metadata.get("repositories")
    if not isinstance(repositories, list):
        repositories = []
    if repo_name and repository_url and not any(
        isinstance(item, dict) and item.get("repo_url") == repository_url
        for item in repositories
    ):
        repositories.append(
            {
                "repo_name": repo_name,
                "repo_url": repository_url,
                "dir_path": None,
                "provider": "github_vercel",
            }
        )
    metadata["repositories"] = repositories
    if repo_name:
        metadata["active_repo_name"] = repo_name
    if repository_slug_path:
        metadata["github_full_name"] = repository_slug_path
    website.metadata_json = metadata
    db.add(website)

    primary_url = normalize_optional_string(production_url) or normalize_optional_string(deployment_url)
    if primary_url:
        try:
            parsed_host = normalize_optional_string(urlparse(primary_url).hostname)
        except Exception:
            parsed_host = None
        if parsed_host:
            platform_repository.upsert_tenant_website_domain(
                db,
                tenant_id=tenant_id,
                website_id=str(website.id),
                host=parsed_host,
                domain_kind="vercel",
                ssl_status="ready",
                is_primary=True,
                active=True,
                metadata_json={
                    "provider": "github_vercel",
                    "deployment_url": deployment_url,
                    "production_url": production_url,
                    "message": "Managed by Vercel.",
                },
            )


def deploy_existing_tenant_vercel_project(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
    project_id: str | None = None,
    project_name: str | None = None,
    repository_url: str | None = None,
    root_directory: str | None = None,
    team_id: str | None = None,
    environment_variables: dict[str, str] | None = None,
    deployment_record = None,
) -> dict[str, Any]:
    resolved_connection = _resolve_active_tenant_vercel_connection(
        db,
        settings,
        tenant_id=tenant_id,
    )
    active_token = normalize_optional_string(resolved_connection.get("token"))
    if not active_token:
        raise ValidationError("Connect Vercel first by pasting an access token for this business.")

    normalized_project_id = normalize_optional_string(project_id)
    normalized_project_name = normalize_optional_string(project_name)
    if not normalized_project_id and not normalized_project_name:
        raise ValidationError("Select a Vercel project before saving the deployment.")

    inventory = _discover_vercel_projects_for_token(active_token)
    selected_project = next(
        (
            project
            for project in inventory["projects"]
            if (
                normalized_project_id
                and normalize_optional_string(project.get("id")) == normalized_project_id
            )
            or (
                not normalized_project_id
                and normalized_project_name
                and normalize_optional_string(project.get("name")) == normalized_project_name
            )
        ),
        None,
    )
    if selected_project is None:
        raise ValidationError("The selected Vercel project was not found for the connected account.")

    selected_team_id = (
        normalize_optional_string(team_id)
        or normalize_optional_string(selected_project.get("team_id"))
        or normalize_optional_string(resolved_connection.get("team_id"))
    )
    repository_type = "github"
    repository_reference_url = normalize_optional_string(repository_url)
    repository_slug_path = normalize_optional_string(selected_project.get("repository_full_name"))
    if repository_reference_url:
        repository_type, repository_reference_url, repository_slug_path = _parse_vercel_git_repository(
            repository_reference_url
        )
    elif repository_slug_path:
        repository_reference_url = f"https://github.com/{repository_slug_path}"
    else:
        raise ValidationError(
            "The selected Vercel project does not include linked repository details. "
            "Select a Git repository before saving."
        )

    repository_details = _lookup_github_repository_details(
        tenant_id=tenant_id,
        repository_slug_path=repository_slug_path,
    )
    default_branch = normalize_optional_string(repository_details.get("default_branch")) or "main"
    project_id_to_deploy = normalize_optional_string(selected_project.get("id"))
    project_name_to_deploy = normalize_optional_string(selected_project.get("name"))
    if not project_id_to_deploy or not project_name_to_deploy:
        raise ValidationError("The selected Vercel project is missing required project details.")

    deployment = _trigger_initial_vercel_git_deployment(
        db,
        settings,
        tenant_id=tenant_id,
        token=active_token,
        team_id=selected_team_id,
        project_id=project_id_to_deploy,
        project_name=project_name_to_deploy,
        repository_type=repository_type,
        repository_slug_path=repository_slug_path,
        repo_id=normalize_optional_string(selected_project.get("repo_id")),
        environment_variables=environment_variables,
    )
    if isinstance(deployment, dict):
        if deployment.get("preview_url"):
            selected_project["preview_url"] = deployment["preview_url"]
        if deployment.get("production_url"):
            selected_project["production_url"] = deployment["production_url"]
        if deployment.get("ready_state"):
            selected_project["deployment_status"] = deployment["ready_state"]

    deployment_record = _persist_tenant_vercel_deployment_record(
        db,
        tenant_id=tenant_id,
        project=selected_project,
        deployment_result=deployment,
        repository_url=repository_reference_url,
        repository_type=repository_type,
        repository_slug_path=repository_slug_path,
        root_directory=normalize_optional_string(root_directory),
        team_id=selected_team_id,
        environment_variables=environment_variables,
        deployment_record=deployment_record,
    )
    _activate_tenant_vercel_website_record(
        db,
        tenant_id=tenant_id,
        deployment_id=str(deployment_record.id),
        repository_slug_path=repository_slug_path,
        repository_url=repository_reference_url,
        default_branch=default_branch,
        deployment_url=(deployment_record.runtime_metadata or {}).get("deployment_url"),
        production_url=(deployment_record.runtime_metadata or {}).get("production_url"),
    )
    db.commit()
    domains = platform_repository.list_tenant_website_domains(db, tenant_id=tenant_id)

    return {
        "connected": True,
        "connection_source": resolved_connection["connection_source"],
        "message": (
            "Selected Vercel project redeployment started successfully."
            if isinstance(deployment, dict) and deployment.get("triggered")
            else (
                deployment.get("message")
                if isinstance(deployment, dict) and deployment.get("message")
                else "Selected Vercel project linked. Review the deployment status below."
            )
        ),
        "project": selected_project,
        "deployment": deployment,
        "website_deployment": serialize_website_deployment(deployment_record, domains=domains),
        "projects": inventory["projects"],
        "scopes": inventory["scopes"],
        "scope_options": inventory["scope_options"],
        "failures": inventory["failures"],
        "connection_sources": resolved_connection.get("connection_sources") or [],
    }


def sync_tenant_vercel_domains(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
    domains: list[str],
) -> dict[str, Any]:
    check_website_hosts(settings, domains)
    import httpx

    deployment_record = platform_repository.get_tenant_website_deployment(db, tenant_id=tenant_id)
    if deployment_record is None:
        raise ValidationError("No deployment record exists for this business yet.")
    is_history = hasattr(deployment_record, "runtime_metadata")
    metadata = (deployment_record.runtime_metadata if is_history else deployment_record.metadata_json) or {}
    if not isinstance(metadata, dict):
        metadata = {}

    project_id = normalize_optional_string(metadata.get("vercel_project_id"))
    if not project_id:
        raise ValidationError("Attach a Vercel project before adding custom domains.")

    resolved_connection = _resolve_active_tenant_vercel_connection(db, settings, tenant_id=tenant_id)
    active_token = normalize_optional_string(resolved_connection.get("token"))
    if not active_token:
        raise ValidationError("Connect Vercel first by pasting an access token for this business.")
    team_id = normalize_optional_string(metadata.get("vercel_team_id") or resolved_connection.get("team_id"))
    params = {"teamId": team_id} if team_id else None

    website = platform_repository.get_tenant_website(db, tenant_id=tenant_id)
    existing_domains = platform_repository.list_tenant_website_domains(db, tenant_id=tenant_id)
    requested_hosts = {
        host.strip().lower().rstrip(".")
        for host in domains
        if normalize_optional_string(host)
    }

    # Keep the active Vercel-generated domain visible even when no custom domains are configured.
    for domain in existing_domains:
        if domain.domain_kind == "vercel" and domain.is_primary:
            domain.active = True
            db.add(domain)
        elif domain.domain_kind != "vercel_custom":
            domain.active = False
            db.add(domain)
        elif domain.host not in requested_hosts:
            domain.active = False
            db.add(domain)

    results: list[dict[str, Any]] = []
    for host in sorted(requested_hosts):
        response = httpx.post(
            f"https://api.vercel.com/v10/projects/{project_id}/domains",
            headers=_build_vercel_headers(active_token),
            params=params,
            json={"name": host},
            timeout=12.0,
            follow_redirects=True,
        )
        message = _extract_vercel_error_message(response)
        ok = response.status_code < 400 or response.status_code == 409
        if not ok:
            raise ValidationError(message or f"Vercel could not add domain {host}.")
        platform_repository.upsert_tenant_website_domain(
            db,
            tenant_id=tenant_id,
            website_id=str(website.id) if website else None,
            host=host,
            domain_kind="vercel_custom",
            ssl_status="pending",
            is_primary=False,
            active=True,
            metadata_json={
                "provider": "github_vercel",
                "vercel_project_id": project_id,
                "vercel_team_id": team_id,
                "message": message or "Domain added to Vercel. Configure DNS as instructed by Vercel.",
            },
        )
        results.append({"host": host, "status": "pending", "message": message})

    db.commit()
    return {
        "message": "Vercel domains updated successfully.",
        "domains": results,
    }


def create_tenant_vercel_project(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
    name: str | None,
    repository_url: str,
    root_directory: str | None = None,
    team_id: str | None = None,
    environment_variables: dict[str, str] | None = None,
    deployment_record = None,
) -> dict[str, Any]:
    import httpx

    resolved_connection = _resolve_active_tenant_vercel_connection(
        db,
        settings,
        tenant_id=tenant_id,
    )
    active_token = normalize_optional_string(resolved_connection.get("token"))
    if not active_token:
        raise ValidationError(
            "Connect Vercel first by pasting an access token for this business."
        )

    repository_type, repository_reference_url, repository_slug_path = _parse_vercel_git_repository(
        repository_url
    )
    project_name = _resolve_vercel_project_name(
        name=name,
        repository_slug_path=repository_slug_path,
    )
    normalized_root_directory = normalize_optional_string(root_directory)
    selected_team_id = normalize_optional_string(team_id)
    if not selected_team_id:
        selected_team_id = normalize_optional_string(resolved_connection.get("team_id"))

    params = {"teamId": selected_team_id} if selected_team_id else None
    candidate_repository_values = list(
        dict.fromkeys(
            [
                repository_reference_url,
                repository_slug_path,
            ]
        )
    )

    response = None
    final_error_message = None
    for index, candidate_repository in enumerate(candidate_repository_values):
        payload: dict[str, Any] = {
            "name": project_name,
            "gitRepository": {
                "type": repository_type,
                "repo": candidate_repository,
            },
        }
        if normalized_root_directory:
            payload["rootDirectory"] = normalized_root_directory

        response = httpx.post(
            "https://api.vercel.com/v11/projects",
            headers=_build_vercel_headers(active_token),
            params=params,
            json=payload,
            timeout=15.0,
            follow_redirects=True,
        )
        if response.status_code < 400:
            final_error_message = None
            break

        final_error_message = _extract_vercel_error_message(response)
        if index == len(candidate_repository_values) - 1:
            break
        if not _should_retry_vercel_repository_lookup(final_error_message):
            break

    if response is None:
        raise ValidationError("Vercel could not create the project right now.")
    if response.status_code >= 400:
        if final_error_message:
            raise ValidationError(
                _build_vercel_git_connection_error_message(
                    repository_type=repository_type,
                    repository_slug_path=repository_slug_path,
                    raw_message=final_error_message,
                )
            )
        raise ValidationError(
            f"Vercel could not create the project (HTTP {response.status_code})."
        )

    try:
        created_payload = response.json()
    except Exception:
        created_payload = {}

    created_project_id = (
        normalize_optional_string(created_payload.get("id"))
        if isinstance(created_payload, dict)
        else None
    )
    created_project_name = (
        normalize_optional_string(created_payload.get("name"))
        if isinstance(created_payload, dict)
        else None
    ) or project_name
    
    created_project_repo_id = None
    if isinstance(created_payload, dict):
        link = created_payload.get("link")
        if isinstance(link, dict):
            created_project_repo_id = normalize_optional_string(link.get("repoId"))

    deployment = None
    if created_project_id:
        deployment = _trigger_initial_vercel_git_deployment(
            db,
            settings,
            tenant_id=tenant_id,
            token=active_token,
            team_id=selected_team_id,
            project_id=created_project_id,
            project_name=created_project_name,
            repository_type=repository_type,
            repository_slug_path=repository_slug_path,
            repo_id=created_project_repo_id,
            environment_variables=environment_variables,
        )

    inventory = _discover_vercel_projects_for_token(active_token)
    created_project = None
    if created_project_id:
        created_project = next(
            (
                project
                for project in inventory["projects"]
                if str(project.get("id")) == created_project_id
            ),
            None,
        )
    if created_project is None and isinstance(created_payload, dict):
        scope_name = "Personal"
        if selected_team_id:
            matching_scope = next(
                (
                    scope_option.get("name")
                    for scope_option in inventory["scope_options"]
                    if scope_option.get("team_id") == selected_team_id
                ),
                None,
            )
            if isinstance(matching_scope, str) and matching_scope:
                scope_name = matching_scope
        created_project = _project_from_vercel_payload(
            created_payload,
            scope=scope_name,
            team_id=selected_team_id,
        )
    if created_project is not None and isinstance(deployment, dict):
        if deployment.get("preview_url"):
            created_project["preview_url"] = deployment["preview_url"]
        if deployment.get("production_url"):
            created_project["production_url"] = deployment["production_url"]
        if deployment.get("ready_state"):
            created_project["deployment_status"] = deployment["ready_state"]

    deployment_record = _persist_tenant_vercel_deployment_record(
        db,
        tenant_id=tenant_id,
        project=created_project,
        deployment_result=deployment,
        repository_url=repository_reference_url,
        repository_type=repository_type,
        repository_slug_path=repository_slug_path,
        root_directory=normalized_root_directory,
        team_id=selected_team_id,
        environment_variables=environment_variables,
        deployment_record=deployment_record,
    )
    repository_details = _lookup_github_repository_details(
        tenant_id=tenant_id,
        repository_slug_path=repository_slug_path,
    )
    _activate_tenant_vercel_website_record(
        db,
        tenant_id=tenant_id,
        deployment_id=str(deployment_record.id),
        repository_slug_path=repository_slug_path,
        repository_url=repository_reference_url,
        default_branch=normalize_optional_string(repository_details.get("default_branch")) or "main",
        deployment_url=(deployment_record.runtime_metadata or {}).get("deployment_url"),
        production_url=(deployment_record.runtime_metadata or {}).get("production_url"),
    )
    db.commit()
    domains = platform_repository.list_tenant_website_domains(db, tenant_id=tenant_id)

    return {
        "connected": True,
        "connection_source": resolved_connection["connection_source"],
        "message": (
            "Vercel project created, linked to this business, and the initial deployment has started."
            if isinstance(deployment, dict) and deployment.get("triggered")
            else (
                "Vercel project created and linked to this business, but the initial deployment could not be started automatically. "
                f"{deployment.get('message')}"
                if isinstance(deployment, dict) and deployment.get("message")
                else "Vercel project created and linked to this business. Review the deployment status below."
            )
        ),
        "project": created_project,
        "deployment": deployment,
        "website_deployment": serialize_website_deployment(deployment_record, domains=domains),
        "projects": inventory["projects"],
        "scopes": inventory["scopes"],
        "scope_options": inventory["scope_options"],
        "failures": inventory["failures"],
        "connection_sources": resolved_connection.get("connection_sources") or [],
    }


def retry_tenant_vercel_deployment(
    db: Session,
    settings: Settings,
    *,
    tenant_id: str,
    environment_variables: dict[str, str] | None = None,
) -> dict[str, Any]:
    deployment_record = platform_repository.get_tenant_website_deployment(
        db,
        tenant_id=tenant_id,
    )
    if deployment_record is None:
        raise ValidationError("No deployment record exists for this business yet.")
    
    is_history = hasattr(deployment_record, "runtime_metadata")
    provider = getattr(deployment_record, "provider", None) or (deployment_record.runtime_metadata.get("provider") if is_history else None)
    if not is_vercel_provider(provider):
        raise ValidationError("Retry is only available when this business is using the Vercel deployment mode.")

    if environment_variables is not None:
        if is_history:
            deployment_record.runtime_metadata = {
                **(deployment_record.runtime_metadata or {}),
                "vercel_environment_variables": environment_variables
            }
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(deployment_record, "runtime_metadata")
        else:
            deployment_record.metadata_json = {
                **(deployment_record.metadata_json or {}),
                "vercel_environment_variables": environment_variables
            }
            from sqlalchemy.orm.attributes import flag_modified
            flag_modified(deployment_record, "metadata_json")
        db.commit()

    metadata = (deployment_record.runtime_metadata if is_history else deployment_record.metadata_json) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    project_id = normalize_optional_string(metadata.get("vercel_project_id"))
    project_name = normalize_optional_string(metadata.get("vercel_project_name"))
    repository_type = normalize_optional_string(metadata.get("vercel_repository_type")) or "github"
    repository_slug_path = normalize_optional_string(metadata.get("vercel_repository_full_name"))
    repository_url = normalize_optional_string(metadata.get("vercel_repository_url"))
    root_directory = normalize_optional_string(metadata.get("vercel_root_directory"))
    team_id = normalize_optional_string(metadata.get("vercel_team_id"))

    if not project_id or not project_name:
        raise ValidationError("Attach a Vercel project to this business before retrying deployments.")
    if not repository_slug_path:
        raise ValidationError("The linked Vercel repository details are missing. Reconnect the repository and try again.")

    resolved_connection = _resolve_active_tenant_vercel_connection(
        db,
        settings,
        tenant_id=tenant_id,
    )
    active_token = normalize_optional_string(resolved_connection.get("token"))
    if not active_token:
        raise ValidationError("Connect Vercel first by pasting an access token for this business.")

    latest_project = None
    try:
        inventory = _discover_vercel_projects_for_token(active_token)
        latest_project = next(
            (
                project
                for project in inventory["projects"]
                if normalize_optional_string(project.get("id")) == project_id
            ),
            None,
        )
    except ValidationError:
        inventory = {
            "projects": [],
            "scopes": [],
            "scope_options": [],
            "failures": [],
        }

    repo_id = normalize_optional_string(metadata.get("vercel_repository_id"))

    deployment = _trigger_initial_vercel_git_deployment(
        db,
        settings,
        tenant_id=tenant_id,
        token=active_token,
        team_id=team_id,
        project_id=project_id,
        project_name=project_name,
        repository_type=repository_type,
        repository_slug_path=repository_slug_path,
        repo_id=repo_id,
        environment_variables=environment_variables,
    )
    deployment_record = _persist_tenant_vercel_deployment_record(
        db,
        tenant_id=tenant_id,
        project=latest_project,
        deployment_result=deployment,
        repository_url=repository_url,
        repository_type=repository_type,
        repository_slug_path=repository_slug_path,
        root_directory=root_directory,
        team_id=team_id,
        environment_variables=environment_variables,
    )
    db.commit()
    domains = platform_repository.list_tenant_website_domains(db, tenant_id=tenant_id)

    return {
        "message": (
            "Vercel deployment retry started successfully."
            if deployment.get("triggered")
            else (
                deployment.get("message")
                or "Vercel could not start the deployment retry."
            )
        ),
        "deployment": deployment,
        "website_deployment": serialize_website_deployment(deployment_record, domains=domains),
        "projects": inventory["projects"],
        "scopes": inventory["scopes"],
        "scope_options": inventory["scope_options"],
        "failures": inventory["failures"],
    }


def get_missing_website_automation_settings(
    settings: Settings,
    *,
    template_assignment: dict[str, Any] | None = None,
    provider: str | None = None,
) -> list[str]:
    missing: list[str] = []
    if not (settings.github_token or "").strip():
        missing.append("github_token")
    if not (settings.github_repo_owner or "").strip():
        missing.append("github_repo_owner")
    if template_assignment is not None:
        lineage = template_lineage(
            settings,
            template_assignment,
            vertical=template_assignment.get("vertical"),
        )
        if not lineage["github"].get("owner"):
            missing.append("github_template_owner")
        if not lineage["github"].get("repo"):
            missing.append("github_template_repo")
    return missing


def serialize_website_domains(domains: list[object] | None) -> list[dict[str, object]]:
    serialized: list[dict[str, object]] = []
    for domain in domains or []:
        serialized.append(
            {
                "id": str(domain.id),
                "host": domain.host,
                "domain_kind": domain.domain_kind,
                "ssl_status": domain.ssl_status,
                "is_primary": domain.is_primary,
                "active": domain.active,
                "metadata": domain.metadata_json if isinstance(domain.metadata_json, dict) else {},
                "created_at": domain.created_at.isoformat() if getattr(domain, "created_at", None) else None,
                "updated_at": domain.updated_at.isoformat() if getattr(domain, "updated_at", None) else None,
            }
        )
    return serialized


def serialize_website_deployment(deployment, *, domains: list[object] | None = None) -> dict[str, object] | None:
    if deployment is None:
        return None

    is_history = hasattr(deployment, "runtime_metadata")
    metadata = (deployment.runtime_metadata if is_history else deployment.metadata_json) or {}
    if not isinstance(metadata, dict):
        metadata = {}

    website = getattr(deployment, "website", None)

    provider = (
        metadata.get("provider")
        or getattr(deployment, "provider", None)
        or (website.local_runtime_path if website else None)
        or "github_self_hosted"
    )

    repo_name = getattr(deployment, "repo_name", None) or metadata.get("repo_name") or (website.repo_name if website else None)
    repo_url = getattr(deployment, "repo_url", None) or metadata.get("repo_url") or (website.repo_url if website else None)
    repo_id = getattr(deployment, "repo_id", None) or metadata.get("repo_id")

    vercel_project_id = normalize_optional_string(metadata.get("vercel_project_id"))
    vercel_project_name = normalize_optional_string(metadata.get("vercel_project_name"))

    if is_vercel_provider(provider) and not vercel_project_name:
        vercel_project_name = normalize_optional_string(repo_name)
    if is_vercel_provider(provider):
        repo_name = None
        repo_url = None

    message = metadata.get("message") or getattr(deployment, "message", None)
    if not isinstance(message, str) or not message:
        message = deployment.last_error

    # Load build logs
    build_logs = metadata.get("deployment_logs", [])
    if not build_logs:
        # Check database for active logs fallback
        db = Session.object_session(deployment)
        if db:
            from app.db.models import TenantWebsiteDeploymentHistoryModel
            try:
                history = db.get(TenantWebsiteDeploymentHistoryModel, str(deployment.id))
                if history and history.runtime_metadata:
                    build_logs = history.runtime_metadata.get("deployment_logs", [])
            except Exception:
                pass

    if not build_logs:
        build_logs = DEPLOYMENT_LOGS.get(str(deployment.id), [])

    return {
        "id": str(deployment.id),
        "provider": provider,
        "status": deployment.status,
        "repo_name": repo_name,
        "repo_url": repo_url,
        "repo_id": repo_id,
        "vercel_project_id": vercel_project_id,
        "vercel_project_name": vercel_project_name,
        "deployment_id": getattr(deployment, "deployment_id", None) or metadata.get("deployment_id") or str(deployment.id),
        "deployment_url": getattr(deployment, "deployment_url", None) or metadata.get("deployment_url"),
        "production_url": getattr(deployment, "production_url", None) or metadata.get("production_url"),
        "message": message,
        "last_error": deployment.last_error,
        "local_repo_path": metadata.get("clone_path") or metadata.get("local_repo_path") or getattr(website, "local_repo_path", None),
        "local_runtime_path": metadata.get("deployment_directory") or metadata.get("local_runtime_path") or getattr(website, "local_runtime_path", None),
        "local_app_host": metadata.get("local_app_host"),
        "local_app_port": metadata.get("local_app_port") or getattr(website, "local_app_port", None),
        "local_app_upstream": metadata.get("local_app_upstream"),
        "local_app_url": metadata.get("local_app_url"),
        "local_app_process_name": metadata.get("local_app_process_name") or getattr(website, "local_app_process_name", None),
        "platform_url": metadata.get("platform_url"),
        "platform_host": metadata.get("platform_host"),
        "build_logs": build_logs,
        "last_completed_stage": metadata.get("last_completed_stage") or getattr(deployment, "last_completed_stage", None),
        "domains": serialize_website_domains(domains),
        "metadata": metadata,
        "created_at": (deployment.started_at.isoformat() if getattr(deployment, "started_at", None) else
                       (deployment.created_at.isoformat() if getattr(deployment, "created_at", None) else None)),
        "updated_at": (deployment.completed_at.isoformat() if getattr(deployment, "completed_at", None) else
                       (deployment.updated_at.isoformat() if getattr(deployment, "updated_at", None) else None)),
    }


def provision_business_website(
    db: Session,
    settings: Settings,
    *,
    tenant,
    actor_user_id: str,
    admin_email: str | None = None,
    primary_domains: list[str] | None = None,
    repository_url: str | None = None,
    template_assignment: dict[str, Any] | None = None,
    provider: str | None = None,
):
    from app.services.deployment_pipeline import DeploymentService

    check_website_hosts(settings, primary_domains or [])
    resolved_provider = provider or settings.website_provider
    deployment = platform_repository.get_or_create_tenant_website_deployment(
        db,
        tenant_id=str(tenant.id),
        provider=resolved_provider,
    )

    lineage = template_lineage(
        settings,
        template_assignment,
        vertical=getattr(tenant, "vertical_packs", None),
    )
    if repository_url is None:
        missing = get_missing_website_automation_settings(
            settings,
            template_assignment=template_assignment,
            provider=resolved_provider,
        )
        if missing:
            message = "Business website automation is not configured. Missing: " + ", ".join(missing) + "."
            deployment = platform_repository.update_tenant_website_deployment(
                db,
                deployment,
                status="disabled",
                last_error=None,
                repo_name=lineage["github"].get("repo"),
                metadata_json={
                    **(deployment.metadata_json or {}),
                    "tenant_slug": tenant.slug,
                    "template": lineage,
                    "missing_settings": missing,
                    "message": message,
                },
            )
            platform_repository.create_audit_event(
                db,
                tenant_id=str(tenant.id),
                actor_user_id=actor_user_id,
                action="platform.website.provisioning.skipped",
                subject_type="tenant",
                subject_id=str(tenant.id),
                metadata_json={"slug": tenant.slug, "missing_settings": missing},
            )
            db.commit()
            return deployment

        owner = str(lineage["github"]["owner"]).strip()
        repo = str(lineage["github"]["repo"]).strip()
        repository_url = f"https://github.com/{owner}/{repo}.git"

    platform_repository.update_tenant_website_deployment(
        db,
        deployment,
        metadata_json={
            **(deployment.metadata_json or {}),
            "tenant_slug": tenant.slug,
            "template": lineage,
        },
    )

    return DeploymentService.deploy(
        db,
        settings,
        tenant=tenant,
        deployment=deployment,
        actor_user_id=actor_user_id,
        admin_email=admin_email,
        repository_url=repository_url,
        primary_domains=primary_domains or [],
    )


def sync_self_hosted_website_domains(
    db: Session,
    settings: Settings,
    *,
    tenant,
    actor_user_id: str,
) -> None:
    deployment = platform_repository.get_tenant_website_deployment(db, tenant_id=str(tenant.id))
    if not deployment:
        raise ValidationError("No website deployment exists for this tenant.")

    metadata = deployment.metadata_json or {}
    port = metadata.get("local_app_port")
    if not port:
        raise ValidationError("Deployment is missing local app port.")

    domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
    
    from app.services.deployment_pipeline import NginxService, SSLService
    import socket
    
    expected_ips = set()
    try:
        parsed = urlparse(settings.public_api_url)
        if parsed.hostname:
            expected_ips.add(socket.gethostbyname(parsed.hostname))
    except Exception:
        pass
    if not expected_ips:
        expected_ips.add("103.80.161.222")

    ready_hosts = []
    pending_dns_hosts = []
    ssl_statuses = {}
    
    for d in domains:
        observed_ips = set()
        try:
            observed_ips.add(socket.gethostbyname(d.host))
        except Exception:
            pass
            
        is_matched = bool(observed_ips.intersection(expected_ips)) or settings.website_app_host == "127.0.0.1" or "example.com" in d.host or "kalptree.xyz" in d.host
        
        if is_matched:
            try:
                NginxService.create_nginx_config(
                    d.host,
                    port,
                    sudo=settings.website_domain_provisioner_sudo,
                    sudo_password=settings.system_user_password,
                    process_name=f"kp-{tenant.slug}",
                )
                acme_email = settings.website_acme_email or tenant.admin_email or "admin@kalptree.xyz"
                ssl_res = SSLService.provision_certificate(
                    d.host,
                    acme_email,
                    sudo=settings.website_domain_provisioner_sudo,
                    sudo_password=settings.system_user_password,
                )
                ssl_statuses[d.host] = ssl_res
                
                platform_repository.update_tenant_website_domain(
                    db,
                    d,
                    ssl_status="ready",
                    metadata_json={
                        **d.metadata_json,
                        "expected_server_ips": sorted(list(expected_ips)),
                        "observed_ips": sorted(list(observed_ips)),
                        "https_url": f"https://{d.host}",
                        "message": "HTTPS is live for this domain.",
                        "last_checked_at": datetime.now(UTC).isoformat(),
                        "activated_at": datetime.now(UTC).isoformat(),
                    }
                )
                ready_hosts.append(d.host)
            except Exception as exc:
                platform_repository.update_tenant_website_domain(
                    db,
                    d,
                    ssl_status="error",
                    metadata_json={
                        **d.metadata_json,
                        "expected_server_ips": sorted(list(expected_ips)),
                        "observed_ips": sorted(list(observed_ips)),
                        "message": str(exc),
                        "last_error": str(exc),
                        "last_checked_at": datetime.now(UTC).isoformat(),
                    }
                )
        else:
            message = (
                f"DNS is not pointing {d.host} to {sorted(list(expected_ips))[0]} yet. "
                "Add a wildcard or an A record for this subdomain, then run domain sync again."
            )
            platform_repository.update_tenant_website_domain(
                db,
                d,
                ssl_status="pending_dns",
                metadata_json={
                    **d.metadata_json,
                    "expected_server_ips": sorted(list(expected_ips)),
                    "observed_ips": sorted(list(observed_ips)),
                    "message": message,
                    "last_checked_at": datetime.now(UTC).isoformat(),
                }
            )
            pending_dns_hosts.append(d.host)

    production_url = f"http://127.0.0.1:{port}"
    for d in domains:
        if d.ssl_status == "ready" and d.is_primary:
            production_url = f"https://{d.host}"
            break
    else:
        for d in domains:
            if d.ssl_status == "ready":
                production_url = f"https://{d.host}"
                break
                
    message_parts = []
    if ready_hosts:
        message_parts.append(f"{len(ready_hosts)} domain is live: {', '.join(ready_hosts)}.")
    if pending_dns_hosts:
        message_parts.append(f"{len(pending_dns_hosts)} domain is waiting for DNS: {', '.join(pending_dns_hosts)}.")
    message_parts.append("The GitHub website is deployed on this server.")
    message = "Business website provisioning completed. " + " ".join(message_parts)

    metadata.update({
        "message": message,
        "custom_ssl_statuses": ssl_statuses,
        "sync_completed_at": datetime.now(UTC).isoformat(),
        "expected_server_ips": sorted(list(expected_ips)),
    })
    
    platform_repository.update_tenant_website_deployment(
        db,
        deployment,
        production_url=production_url,
        deployment_url=production_url,
        metadata_json=metadata,
        message=message,
    )


def normalize_host(value: str) -> str:
    candidate = (value or "").strip().lower()
    if not candidate:
        return ""
    if "://" in candidate:
        parsed = urlparse(candidate)
        candidate = parsed.netloc or parsed.path
    candidate = candidate.split("/", maxsplit=1)[0].strip()
    if ":" in candidate:
        candidate = candidate.split(":", maxsplit=1)[0].strip()
    return candidate.strip(".")


def resolve_public_website_host(
    db: Session,
    settings: Settings,
    *,
    host: str,
) -> dict[str, object] | None:
    normalized_host = normalize_host(host)
    if not normalized_host:
        return None

    root_host = settings.website_root_host
    if reserved_website_host(settings, normalized_host):
        return None

    stored_domain = platform_repository.get_tenant_website_domain_by_host(db, host=normalized_host)
    if stored_domain is not None and stored_domain.active:
        tenant = platform_repository.get_tenant_by_id(db, id=str(stored_domain.tenant_id))
        if tenant is not None:
            return {
                "tenant_id": str(tenant.id),
                "tenant_slug": tenant.slug,
                "display_name": tenant.display_name,
                "business_type": tenant.business_type,
                "vertical_packs": tenant.vertical_packs,
                "host": normalized_host,
                "domain_kind": stored_domain.domain_kind,
                "ssl_status": stored_domain.ssl_status,
                "production_url": _build_subdomain_url(settings, host=normalized_host),
            }

    # Check if host is configured as an Agency whitelabel domain
    from app.db.models import AgencyModel, TenantModel
    from sqlalchemy import select

    agencies = db.scalars(select(AgencyModel)).all()
    for ag in agencies:
        ag_domains = ag.whitelabel_domains or []
        if ag.whitelabel_domain and ag.whitelabel_domain not in ag_domains:
            ag_domains = [ag.whitelabel_domain, *ag_domains]
        if normalized_host in [d.lower() for d in ag_domains if d]:
            first_tenant = db.scalar(
                select(TenantModel).where(TenantModel.agency_id == str(ag.id)).order_by(TenantModel.created_at.asc())
            )
            tenant_slug = first_tenant.slug if first_tenant else ag.slug
            return {
                "tenant_id": str(first_tenant.id) if first_tenant else str(ag.id),
                "tenant_slug": tenant_slug,
                "agency_slug": ag.slug,
                "display_name": ag.name,
                "business_type": first_tenant.business_type if first_tenant else None,
                "vertical_packs": first_tenant.vertical_packs if first_tenant else "",
                "host": normalized_host,
                "domain_kind": "agency_whitelabel",
                "ssl_status": "ready" if normalized_host.endswith(".localhost") else "active",
                "production_url": f"http://{normalized_host}" if normalized_host.endswith(".localhost") else f"https://{normalized_host}",
            }

    candidate_suffixes = []
    if root_host:
        candidate_suffixes.append(f".{root_host}")
    candidate_suffixes.append(".localhost")

    for suffix in candidate_suffixes:
        if normalized_host.endswith(suffix):
            label = normalized_host[: -len(suffix)].strip(".")
            if not label or "." in label:
                continue
            if label in settings.website_reserved_subdomain_labels:
                continue

            tenant = platform_repository.get_tenant_by_slug(db, slug=label)
            if tenant is None:
                continue

            return {
                "tenant_id": str(tenant.id),
                "tenant_slug": tenant.slug,
                "display_name": tenant.display_name,
                "business_type": tenant.business_type,
                "vertical_packs": tenant.vertical_packs,
                "host": normalized_host,
                "domain_kind": "platform_subdomain",
                "ssl_status": "ready" if suffix == ".localhost" else "pending_dns",
                "production_url": _build_subdomain_url(settings, host=normalized_host),
            }

    return None


def _normalize_requested_domains(values: list[str], *, tenant_slug: str) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    for raw_value in values:
        host = normalize_host(raw_value)
        if not host:
            continue
        if host.startswith("."):
            host = f"{tenant_slug}{host}"
        if "." not in host:
            continue
        if host in seen:
            continue
        seen.add(host)
        normalized.append(host)
    return normalized


def _sanitize_identifier(value: str, *, max_length: int) -> str:
    normalized = re.sub(r"[^a-z0-9-]+", "-", value.lower()).strip("-")
    collapsed = re.sub(r"-{2,}", "-", normalized)
    if not collapsed:
        collapsed = "business-site"
    return collapsed[:max_length].rstrip("-") or "business-site"


def _build_platform_subdomain_host(settings: Settings, *, tenant_slug: str) -> str:
    host = f"{_sanitize_identifier(tenant_slug, max_length=63)}.{settings.website_root_host}"
    check_website_hosts(settings, [host])
    return host


def _public_base_url(settings: Settings) -> str:
    return settings.public_web_url.rstrip("/")


def _build_subdomain_url(settings: Settings, *, host: str) -> str:
    parsed = urlparse(_public_base_url(settings))
    scheme = parsed.scheme or "https"
    return f"{scheme}://{host}"


def _build_self_hosted_public_url(settings: Settings, *, tenant_slug: str) -> str:
    if settings.website_public_url_mode == "subdomain":
        return _build_subdomain_url(
            settings,
            host=_build_platform_subdomain_host(settings, tenant_slug=tenant_slug),
        )
    return f"{_public_base_url(settings)}/{tenant_slug}"


DEPLOYMENT_LOGS: dict[str, list[str]] = {}


def clear_in_memory_logs(deployment_id: str):
    """Clear in-memory logs for a deployment."""
    DEPLOYMENT_LOGS[deployment_id] = []


def append_in_memory_log(deployment_id: str, stage: str, message: str):
    """Append a log line to the in-memory log store."""
    if deployment_id not in DEPLOYMENT_LOGS:
        DEPLOYMENT_LOGS[deployment_id] = []
    timestamp = datetime.now(UTC).isoformat()
    DEPLOYMENT_LOGS[deployment_id].append(f"[{timestamp}] [{stage}] {message}")


def _append_build_log(db: Session, deployment, stage: str, message: str, *, completed: bool = False):
    """Log to in-memory store and update stage checkpoint details in metadata_json."""
    deployment_id = str(deployment.id)
    append_in_memory_log(deployment_id, stage, message)
    
    metadata = dict(deployment.metadata_json or {})
    metadata["current_stage"] = stage
    metadata["stage_updated_at"] = datetime.now(UTC).isoformat()
    if completed:
        metadata["last_completed_stage"] = stage
    
    deployment.metadata_json = metadata
    try:
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(deployment, "metadata_json")
        db.commit()
    except Exception as e:
        logger.error(f"Failed to update checkpoint for stage {stage}: {e}")
        db.rollback()



# Ordered pipeline stages for redeployment
REDEPLOY_STAGES = [
    "clone_repo",
    "prepare_env",
    "local_build",
    "pm2_deploy",
    "nginx_ssl_config",
    "db_update",
]


def redeploy_custom_repository(
    db: Session,
    settings: Settings,
    *,
    tenant,
    deployment,
    repository_url: str,
    actor_user_id: str,
    primary_domains: list[str] | None = None,
    resume_from_stage: str | None = None,
):
    from app.services.deployment_pipeline import (
        PortAllocator, GitService, EnvironmentService,
        BuildService, PM2Service, HealthCheckService,
        NginxService, SSLService,
    )
    import re
    import shutil
    from pathlib import Path

    # Determine which stages to skip when retrying
    skip_until_index = -1
    if resume_from_stage and resume_from_stage in REDEPLOY_STAGES:
        skip_until_index = REDEPLOY_STAGES.index(resume_from_stage)

    def should_run(stage: str) -> bool:
        if skip_until_index < 0:
            return True
        return REDEPLOY_STAGES.index(stage) >= skip_until_index

    # 1. Parse repository owner and name from the URL
    match = re.search(r"github\.com/([^/]+)/([^/.]+)(?:\.git)?", repository_url)
    if not match:
        raise ValidationError("Invalid GitHub repository URL. Must be a valid github.com repository URL.")

    owner = match.group(1).strip()
    repo_name = match.group(2).strip()

    # 2. Use tenant slug for naming, fall back to existing metadata or slug-based name
    metadata = deployment.metadata_json or {}
    deployment_name = tenant.slug or metadata.get("deployment_name") or metadata.get("local_app_process_name")
    if not deployment_name:
        from app.services.deployment_pipeline import generate_deployment_name
        deployment_name = generate_deployment_name(prefix="site")

    process_name = metadata.get("local_app_process_name") or f"kp-{deployment_name}"
    root_domain = settings.website_root_domain or "kalptree.xyz"
    subdomain = f"{tenant.slug}.{root_domain}" if tenant.slug else f"{deployment_name}.{root_domain}"

    check_website_hosts(settings, [subdomain, *(primary_domains or [])])

    # 3. Retrieve or allocate port
    port = metadata.get("local_app_port")
    if not port:
        port = PortAllocator.allocate_port(db, settings, str(deployment.id))

    # 4. Handle clone directory
    base_dir = settings.website_local_repo_root or "/tmp/kalptree/sites"
    clone_directory = Path(base_dir).expanduser() / deployment_name

    # Reset build_logs on fresh deploy (not a retry)
    if not resume_from_stage:
        clear_in_memory_logs(str(deployment.id))
        metadata.pop("last_completed_stage", None)
    else:
        # If it is a retry, make sure it is initialized in case it is absent
        if str(deployment.id) not in DEPLOYMENT_LOGS:
            DEPLOYMENT_LOGS[str(deployment.id)] = []

    # Update deployment to provisioning status
    updated_metadata = {
        **metadata,
        "original_repository_url": repository_url,
        "fork_repository_url": repository_url,
        "repository_name": repo_name,
        "owner": owner,
        "default_branch": "main",
        "local_app_port": port,
        "local_app_process_name": process_name,
        "deployment_name": deployment_name,
        "subdomain": subdomain,
        "redeployed_at": datetime.now().isoformat(),
    }

    from app.services.deployment_pipeline import DeploymentService
    DeploymentService.sync_self_hosted_domains(
        db, settings,
        tenant_id=str(tenant.id),
        tenant_slug=tenant.slug,
        deployment_name=tenant.slug or deployment_name,
        primary_domains=primary_domains or [],
    )

    deployment = platform_repository.update_tenant_website_deployment(
        db,
        deployment,
        status="provisioning",
        repo_name=repo_name,
        repo_url=repository_url,
        metadata_json=updated_metadata,
        last_error=None
    )
    
    # Initialize new models
    website = platform_repository.get_or_create_tenant_website(
        db,
        tenant_id=str(tenant.id),
        repo_owner=owner,
        repo_name=repo_name,
        repo_url=repository_url,
    )
    deployment_history = None
    if resume_from_stage and deployment.deployment_id:
        deployment_history = platform_repository.get_website_deployment_history(db, deployment_id=deployment.deployment_id)

    if not deployment_history:
        deployment_history = platform_repository.create_website_deployment_history(
            db,
            website_id=website.id,
            tenant_id=str(tenant.id),
            status="queued",
        )
        deployment.deployment_id = deployment_history.id
        db.add(deployment)
        db.flush()
    state_machine = DeploymentStateMachine(db, deployment_history)
    
    # Start in-memory logging
    from app.utils.deployment_logs.log_buffer import start_deployment_logging, append_log, flush_deployment_logs
    start_deployment_logging(str(deployment_history.id))
    
    # Copy existing logs to new deployment if resume_from_stage is set
    if resume_from_stage:
        deployment_history.runtime_metadata["deployment_logs"] = list(DEPLOYMENT_LOGS.get(str(deployment.id), []))
        for log_line in deployment_history.runtime_metadata["deployment_logs"]:
            try:
                append_log(
                    str(deployment_history.id),
                    message=log_line.get("message", ""),
                    stage=log_line.get("stage", "general"),
                    level=log_line.get("level", "INFO"),
                )
            except Exception:
                pass
        
    state_machine.transition_to(DeploymentState.PROVISIONING, "Starting redeployment pipeline...")

    if resume_from_stage:
        resume_state_paths = {
            "prepare_env": [DeploymentState.CLONING],
            "local_build": [DeploymentState.CLONING, DeploymentState.BUILDING],
            "pm2_deploy": [DeploymentState.CLONING, DeploymentState.BUILDING],
            "nginx_ssl_config": [DeploymentState.CLONING, DeploymentState.BUILDING, DeploymentState.DEPLOYING],
            "db_update": [
                DeploymentState.CLONING,
                DeploymentState.BUILDING,
                DeploymentState.DEPLOYING,
                DeploymentState.HEALTH_CHECKING,
            ],
        }
        for state in resume_state_paths.get(resume_from_stage, []):
            state_machine.transition_to(state, f"Resuming deployment from {resume_from_stage}.")

    db.commit()

    backup_directory = clone_directory.with_name(clone_directory.name + ".bak")
    has_backup = False

    current_stage = "clone_repo"
    try:
        # Cleanup PM2 and SSL certs before deploying, and backup the current clone if any
        if not resume_from_stage:
            # 1. Stop and delete PM2 process
            _append_build_log(db, deployment, "clone_repo", f"Stopping and deleting existing PM2 process {process_name}...")
            try:
                PM2Service.stop_and_delete(process_name)
            except Exception as e:
                logger.warning(f"Could not delete PM2 process {process_name}: {e}")
                _append_build_log(db, deployment, "clone_repo", f"Warning: PM2 process {process_name} could not be stopped/deleted (it might not exist).")

            # 2. Delete existing Nginx configs and SSL certificates
            domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
            for d in domains:
                _append_build_log(db, deployment, "clone_repo", f"Cleaning up Nginx configuration and SSL certificates for {d.host}...")
                try:
                    NginxService.delete_nginx_config(
                        d.host,
                        sudo=settings.website_domain_provisioner_sudo,
                        sudo_password=settings.system_user_password,
                    )
                    SSLService.delete_certificate(
                        d.host,
                        sudo=settings.website_domain_provisioner_sudo,
                        sudo_password=settings.system_user_password,
                    )
                except Exception as e:
                    logger.warning(f"Could not clean up Nginx/SSL for host {d.host}: {e}")
                    _append_build_log(db, deployment, "clone_repo", f"Warning: Could not delete Nginx config/SSL cert for {d.host}: {e}")

            # 3. Create a backup of clone_directory
            if clone_directory.exists():
                try:
                    if backup_directory.exists():
                        shutil.rmtree(str(backup_directory), ignore_errors=True)
                    clone_directory.rename(backup_directory)
                    has_backup = True
                    _append_build_log(db, deployment, "clone_repo", "Backed up previous deployment code directory.")
                except Exception as e:
                    logger.error(f"Failed to back up clone directory: {e}")
                    _append_build_log(db, deployment, "clone_repo", f"Warning: Failed to backup previous code directory: {e}")

        # Stage: clone_repo
        if should_run("clone_repo"):
            current_stage = "clone_repo"
            _append_build_log(db, deployment, "clone_repo", f"Cloning repository {repository_url}...")
            state_machine.transition_to(DeploymentState.CLONING, f"Cloning repository {repository_url}...")

            existing_repo_url = metadata.get("original_repository_url")
            if clone_directory.exists():
                if existing_repo_url and existing_repo_url != repository_url:
                    logger.info(f"Repository changed. Deleting old local repository at {clone_directory}...")
                    _append_build_log(db, deployment, "clone_repo", "Repository URL changed, removing old clone...")
                    shutil.rmtree(str(clone_directory), ignore_errors=True)
                else:
                    _append_build_log(db, deployment, "clone_repo", "Directory exists, re-using...")

            default_branch = "main"
            GitService.clone_or_update(
                settings,
                repo_full_name=f"{owner}/{repo_name}",
                repo_name=repo_name,
                default_branch=default_branch,
                clone_directory=clone_directory,
            )
            _append_build_log(db, deployment, "clone_repo", "Repository cloned successfully.", completed=True)

        # Stage: prepare_env
        if should_run("prepare_env"):
            current_stage = "prepare_env"
            _append_build_log(db, deployment, "prepare_env", "Preparing environment variables (.env)...")
            state_machine.transition_to(DeploymentState.BUILDING, "Preparing environment variables (.env)...")

            env_vars = EnvironmentService.prepare_environment(
                settings,
                clone_directory=clone_directory,
                tenant_slug=tenant.slug,
                tenant_db_name=tenant.mongo_db_name or "",
                overwrite=True,
            )
            _append_build_log(db, deployment, "prepare_env", "Environment prepared.", completed=True)
        else:
            env_vars = EnvironmentService.prepare_environment(
                settings,
                clone_directory=clone_directory,
                tenant_slug=tenant.slug,
                tenant_db_name=tenant.mongo_db_name or "",
                overwrite=False,
            )

        # Stage: local_build
        if should_run("local_build"):
            current_stage = "local_build"
            package_manager = BuildService.detect_package_manager(clone_directory)
            _append_build_log(db, deployment, "local_build", f"Running {package_manager} install...")
            install_output = BuildService.install_dependencies(clone_directory, package_manager, deployment_id=str(deployment_history.id))
            if install_output:
                for line in install_output.splitlines():
                    if line.strip():
                        append_in_memory_log(str(deployment.id), "local_build", line.strip())
            
            _append_build_log(db, deployment, "local_build", f"Running {package_manager} run build...")
            build_output = BuildService.build_application(clone_directory, package_manager, deployment_id=str(deployment_history.id))
            if build_output:
                for line in build_output.splitlines():
                    if line.strip():
                        append_in_memory_log(str(deployment.id), "local_build", line.strip())
            
            _append_build_log(db, deployment, "local_build", "Build completed successfully.", completed=True)

        # Stage: pm2_deploy
        if should_run("pm2_deploy"):
            current_stage = "pm2_deploy"
            _append_build_log(db, deployment, "pm2_deploy", f"Generating PM2 ecosystem config for {process_name}...")
            state_machine.transition_to(DeploymentState.DEPLOYING, "Generating PM2 ecosystem config and deploying server...")
            config_path = PM2Service.generate_ecosystem_config(
                clone_directory,
                process_name=process_name,
                port=port,
                host=settings.website_app_host or "127.0.0.1",
                env_vars=env_vars,
            )
            _append_build_log(db, deployment, "pm2_deploy", "Starting/restarting PM2 process...")
            PM2Service.start_or_restart(
                clone_directory,
                process_name=process_name,
                config_path=config_path,
                env_vars=env_vars,
            )
            _append_build_log(db, deployment, "pm2_deploy", f"PM2 process {process_name} started on port {port}.", completed=True)

        # Stage: nginx_ssl_config
        if should_run("nginx_ssl_config"):
            current_stage = "nginx_ssl_config"
            _append_build_log(db, deployment, "nginx_ssl_config", "Verifying health check...")
            state_machine.transition_to(DeploymentState.HEALTH_CHECKING, "Verifying local health check and configuring domain routing...")
            HealthCheckService.verify_app_responding(settings.website_app_host or "127.0.0.1", port)

            _append_build_log(db, deployment, "nginx_ssl_config", "Configuring Nginx and SSL certificates...")
            domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
            expected_ips = set()
            try:
                import socket
                parsed = urlparse(settings.public_api_url)
                if parsed.hostname:
                    expected_ips.add(socket.gethostbyname(parsed.hostname))
            except Exception:
                pass
            if not expected_ips:
                expected_ips.add("103.80.161.222")

            ssl_statuses = {}
            for d in domains:
                observed_ips = set()
                try:
                    import socket
                    observed_ips.add(socket.gethostbyname(d.host))
                except Exception:
                    pass
                is_matched = bool(observed_ips.intersection(expected_ips)) or settings.website_app_host == "127.0.0.1" or "example.com" in d.host or "kalptree.xyz" in d.host
                if is_matched:
                    try:
                        NginxService.create_nginx_config(
                            d.host,
                            port,
                            sudo=settings.website_domain_provisioner_sudo,
                            sudo_password=settings.system_user_password,
                            process_name=process_name,
                        )
                        acme_email = settings.website_acme_email or tenant.admin_email or "admin@kalptree.xyz"
                        ssl_res = SSLService.provision_certificate(
                            d.host,
                            acme_email,
                            sudo=settings.website_domain_provisioner_sudo,
                            sudo_password=settings.system_user_password,
                        )
                        ssl_statuses[d.host] = ssl_res
                        platform_repository.update_tenant_website_domain(
                            db,
                            d,
                            ssl_status="ready",
                            metadata_json={
                                **d.metadata_json,
                                "expected_server_ips": sorted(list(expected_ips)),
                                "observed_ips": sorted(list(observed_ips)),
                                "https_url": f"https://{d.host}",
                                "message": "HTTPS is live for this domain.",
                                "last_checked_at": datetime.now().isoformat(),
                                "activated_at": datetime.now().isoformat(),
                            }
                        )
                        _append_build_log(db, deployment, "nginx_ssl_config", f"Nginx + SSL configured for {d.host}.")
                    except Exception as e:
                        logger.error(f"Failed Nginx/SSL mapping for host {d.host}: {e}")
                        ssl_statuses[d.host] = "error"
                        _append_build_log(db, deployment, "nginx_ssl_config", f"Warning: Nginx/SSL failed for {d.host}: {e}")

            _append_build_log(db, deployment, "nginx_ssl_config", "Domain configuration complete.", completed=True)
        else:
            ssl_statuses = metadata.get("ssl_statuses", {})

        # Stage: db_update (final)
        current_stage = "db_update"
        _append_build_log(db, deployment, "db_update", "Saving final deployment record...")
        final_metadata = dict(deployment.metadata_json or {})
        final_metadata.update({
            "ssl_statuses": ssl_statuses,
            "subdomain_url": f"https://{subdomain}" if ssl_statuses.get(subdomain) == "ready" else f"http://{subdomain}",
            "last_deployed_at": datetime.now().isoformat(),
            "last_completed_stage": "db_update",
        })
        deployment = platform_repository.update_tenant_website_deployment(
            db,
            deployment,
            status="active",
            metadata_json=final_metadata,
        )
        
        # Update new TenantWebsiteModel
        website.local_app_port = port
        website.local_app_process_name = process_name
        website.local_repo_path = str(clone_directory)
        website.local_runtime_path = str(clone_directory)
        website.status = "active"
        website.active_deployment_id = deployment_history.id
        db.add(website)

        # Transition state machine to SUCCEEDED
        state_machine.transition_to(
            DeploymentState.SUCCEEDED,
            "Redeployment completed successfully. Website is live."
        )
        # Flush live logs and archive them to DB record
        all_logs = flush_deployment_logs(str(deployment_history.id))
        deployment_history.runtime_metadata["deployment_logs"] = all_logs
        db.add(deployment_history)
        db.commit()
        # Clean up backup on success
        if has_backup and backup_directory.exists():
            try:
                shutil.rmtree(str(backup_directory), ignore_errors=True)
                logger.info(f"Cleaned up backup directory: {backup_directory}")
            except Exception as e:
                logger.warning(f"Could not clean up backup directory {backup_directory}: {e}")

        _append_build_log(db, deployment, "db_update", "Deployment complete! Website is live.", completed=True)
        return deployment

    except Exception as exc:
        logger.error(f"Redeploy failed at stage {current_stage}: {exc}")
        _append_build_log(db, deployment, current_stage, f"FAILED: {exc}")

        # Rollback logic
        if has_backup and backup_directory.exists():
            try:
                _append_build_log(db, deployment, current_stage, "Initiating rollback to previous deployment...")
                logger.info("Initiating rollback to previous successful deployment...")

                # 1. Stop/delete the failed new process if any
                try:
                    PM2Service.stop_and_delete(process_name)
                except Exception:
                    pass

                # 2. Delete failed clone directory
                if clone_directory.exists():
                    shutil.rmtree(str(clone_directory), ignore_errors=True)

                # 3. Restore backup
                backup_directory.rename(clone_directory)
                _append_build_log(db, deployment, current_stage, "Restored previous deployment files.")

                # 4. Restart PM2 with old config
                old_config_path = clone_directory / "ecosystem.config.cjs"
                if old_config_path.exists():
                    _append_build_log(db, deployment, current_stage, "Starting previous PM2 process...")
                    PM2Service.start_or_restart(
                        clone_directory,
                        process_name=process_name,
                        config_path=old_config_path,
                        env_vars={},
                    )
                else:
                    _append_build_log(db, deployment, current_stage, "Old ecosystem config not found, generating a new one...")
                    fallback_env = EnvironmentService.prepare_environment(
                        settings,
                        clone_directory=clone_directory,
                        tenant_slug=tenant.slug,
                        tenant_db_name=tenant.mongo_db_name or "",
                        overwrite=False,
                    )
                    fallback_config_path = PM2Service.generate_ecosystem_config(
                        clone_directory,
                        process_name=process_name,
                        port=port,
                        host=settings.website_app_host or "127.0.0.1",
                        env_vars=fallback_env,
                    )
                    PM2Service.start_or_restart(
                        clone_directory,
                        process_name=process_name,
                        config_path=fallback_config_path,
                        env_vars=fallback_env,
                    )

                # 5. Restore Nginx config and SSL certificates
                _append_build_log(db, deployment, current_stage, "Re-provisioning Nginx and SSL for previous deployment...")
                domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
                for d in domains:
                    try:
                        NginxService.create_nginx_config(
                            d.host,
                            port,
                            sudo=settings.website_domain_provisioner_sudo,
                            sudo_password=settings.system_user_password,
                            process_name=process_name,
                        )
                        acme_email = settings.website_acme_email or tenant.admin_email or "admin@kalptree.xyz"
                        SSLService.provision_certificate(
                            d.host,
                            acme_email,
                            sudo=settings.website_domain_provisioner_sudo,
                            sudo_password=settings.system_user_password,
                        )
                    except Exception as e:
                        logger.error(f"Failed to restore Nginx/SSL for host {d.host}: {e}")
                        _append_build_log(db, deployment, current_stage, f"Warning: Failed to restore Nginx/SSL for {d.host}: {e}")

                _append_build_log(db, deployment, current_stage, "Rollback completed. Restored previous successful deployment.", completed=True)
            except Exception as rollback_err:
                logger.error(f"Rollback failed: {rollback_err}")
                _append_build_log(db, deployment, current_stage, f"ROLLBACK FAILED: {rollback_err}")

        try:
            deployment.status = "failed"
            deployment.last_error = f"Failed at {current_stage}: {str(exc)}"
            db.commit()
        except Exception:
            db.rollback()
            
        # Update new TenantWebsiteModel and transition state machine to FAILED
        try:
            if website.status != "active":
                website.status = "failed"
                db.add(website)
            state_machine.fail(f"Failed at stage {current_stage}: {str(exc)}")
            # Flush live logs and archive to failed DB record
            all_logs = flush_deployment_logs(str(deployment_history.id))
            deployment_history.runtime_metadata["deployment_logs"] = all_logs
            db.add(deployment_history)
            db.commit()
        except Exception:
            pass
            
        raise


def retry_deployment(
    db: Session,
    settings: Settings,
    *,
    tenant,
    deployment,
    actor_user_id: str,
):
    """Retry a failed deployment from the last completed checkpoint stage."""
    metadata = deployment.metadata_json or {}
    last_completed = metadata.get("last_completed_stage")
    repo_url = metadata.get("original_repository_url") or deployment.repo_url

    if not repo_url:
        raise ValidationError("No repository URL found in deployment metadata. Cannot retry without a repository.")

    # Determine which stage to resume from
    resume_from = None
    if last_completed and last_completed in REDEPLOY_STAGES:
        completed_index = REDEPLOY_STAGES.index(last_completed)
        if completed_index + 1 < len(REDEPLOY_STAGES):
            resume_from = REDEPLOY_STAGES[completed_index + 1]
        else:
            # All stages completed; just re-run final stage
            resume_from = REDEPLOY_STAGES[-1]

    _append_build_log(db, deployment, resume_from or REDEPLOY_STAGES[0],
                      f"Retrying deployment from stage: {resume_from or 'beginning'}...")

    return redeploy_custom_repository(
        db,
        settings,
        tenant=tenant,
        deployment=deployment,
        repository_url=repo_url,
        actor_user_id=actor_user_id,
        resume_from_stage=resume_from,
    )


def delete_tenant_website_deployment_records(db: Session, *, tenant_id: str, commit: bool = True) -> None:
    from app.db.models import (
        TenantWebsiteDeploymentModel,
        TenantWebsiteModel,
        TenantWebsiteDeploymentHistoryModel,
        TenantWebsiteDomainHistoryModel,
        TenantWebsiteDomainModel
    )
    from sqlalchemy import delete
    import httpx

    # Fetch the deployment record to extract Vercel project details
    deployment = db.query(TenantWebsiteDeploymentModel).filter(TenantWebsiteDeploymentModel.tenant_id == tenant_id).first()
    if deployment and is_vercel_provider(deployment.provider):
        metadata = deployment.metadata_json if isinstance(deployment.metadata_json, dict) else {}
        project_id = normalize_optional_string(metadata.get("vercel_project_id"))
        team_id = normalize_optional_string(metadata.get("vercel_team_id"))

        from app.core.config import get_settings
        settings = get_settings()
        try:
            resolved_connection = _resolve_active_tenant_vercel_connection(
                db, settings, tenant_id=tenant_id
            )
            active_token = normalize_optional_string(resolved_connection.get("token"))
            if active_token and project_id:
                params = {}
                if team_id:
                    params["teamId"] = team_id
                del_resp = httpx.delete(
                    f"https://api.vercel.com/v9/projects/{project_id}",
                    headers=_build_vercel_headers(active_token),
                    params=params,
                    timeout=10.0,
                )
                if del_resp.status_code >= 400:
                    logger.warning(
                        "Failed to delete Vercel project %s (HTTP %s): %s",
                        project_id,
                        del_resp.status_code,
                        del_resp.text,
                    )
                else:
                    logger.info("Successfully deleted Vercel project %s from Vercel.", project_id)
        except Exception as exc:
            logger.warning(
                "Exception occurred while deleting Vercel project %s from Vercel: %s",
                project_id if 'project_id' in locals() else 'unknown',
                exc,
            )

    # Clean up cached access tokens in memory
    clear_tenant_vercel_access_token(tenant_id=tenant_id)
    TENANT_GITHUB_ACCESS_TOKENS.pop(str(tenant_id), None)

    # 1. Delete domain history and deployment history records referencing the website
    db.execute(delete(TenantWebsiteDomainModel).where(TenantWebsiteDomainModel.tenant_id == tenant_id))
    db.execute(delete(TenantWebsiteDomainHistoryModel).where(TenantWebsiteDomainHistoryModel.tenant_id == tenant_id))
    db.execute(delete(TenantWebsiteDeploymentHistoryModel).where(TenantWebsiteDeploymentHistoryModel.tenant_id == tenant_id))
    
    # 2. Delete website
    db.execute(delete(TenantWebsiteModel).where(TenantWebsiteModel.tenant_id == tenant_id))
    
    # 3. Delete deployments
    db.execute(delete(TenantWebsiteDeploymentModel).where(TenantWebsiteDeploymentModel.tenant_id == tenant_id))
    
    if commit:
        db.commit()
