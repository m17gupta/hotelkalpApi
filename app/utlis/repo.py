# app/utlis/repo_ready.py
import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


GITHUB_API_BASE = "https://api.github.com"
USER_AGENT = "kalp-business-api/0.1"
_POLL_INTERVAL_SECONDS = 2
_REQUEST_TIMEOUT_SECONDS = 10


class WebsiteProvisioningError(RuntimeError):
    pass


def _wait_for_repo_ready(
    *,
    owner: str,
    repo: str,
    headers: dict[str, str],
    timeout_seconds: int = 90,
) -> dict[str, object]:
    """Poll GitHub until a template-generated repo is fully populated.

    GitHub creates repos from templates asynchronously: the create call returns
    a repo object, but the initial commit and default branch take a moment to
    materialise. This function blocks until the repo is reachable, has a
    `default_branch`, and that branch resolves to a commit — i.e., it's
    cloneable.
    """
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}"
    request_headers = {"User-Agent": USER_AGENT, **headers}

    deadline = time.monotonic() + timeout_seconds
    last_error: str | None = None
    last_payload: dict[str, object] | None = None

    while time.monotonic() < deadline:
        try:
            request = Request(url, headers=request_headers, method="GET")
            with urlopen(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
                raw = response.read()
            payload = json.loads(raw) if raw else {}
            if isinstance(payload, dict):
                last_payload = payload
                default_branch = payload.get("default_branch")
                if isinstance(default_branch, str) and default_branch:
                    if _branch_has_commit(
                        owner=owner,
                        repo=repo,
                        branch=default_branch,
                        headers=request_headers,
                    ):
                        return payload
                    last_error = f"default branch '{default_branch}' has no commits yet"
                else:
                    last_error = "repo has no default_branch yet"
            else:
                last_error = "unexpected repo payload shape"
        except HTTPError as exc:
            if exc.code == 404:
                last_error = "repo not visible yet (HTTP 404)"
            else:
                last_error = f"HTTP {exc.code}"
        except URLError as exc:
            last_error = str(exc.reason if exc.reason else exc)
        except json.JSONDecodeError:
            last_error = "GitHub returned invalid JSON"

        time.sleep(_POLL_INTERVAL_SECONDS)

    detail = (
        f"GitHub repository {owner}/{repo} did not become ready within "
        f"{timeout_seconds}s."
    )
    if last_error:
        detail = f"{detail} Last error: {last_error}"
    if last_payload is not None:
        # Best-effort fallback so the caller still has the metadata it needs.
        return last_payload
    raise WebsiteProvisioningError(detail)


def _branch_has_commit(
    *,
    owner: str,
    repo: str,
    branch: str,
    headers: dict[str, str],
) -> bool:
    """Return True if the branch resolves to a commit on GitHub."""
    url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/branches/{branch}"
    try:
        request = Request(url, headers=headers, method="GET")
        with urlopen(request, timeout=_REQUEST_TIMEOUT_SECONDS) as response:
            raw = response.read()
    except HTTPError as exc:
        # 404 → branch not created yet. Keep polling.
        if exc.code == 404:
            return False
        return False
    except URLError:
        return False

    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return False

    commit = payload.get("commit") if isinstance(payload, dict) else None
    if isinstance(commit, dict):
        sha = commit.get("sha")
        return isinstance(sha, str) and bool(sha)
    return False