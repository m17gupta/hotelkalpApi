import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.core.config import Settings

GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"
USER_AGENT = "kalp-business-api/0.1"

logger = logging.getLogger(__name__)


class TemplatePushError(RuntimeError):
    pass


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
        import json
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = Request(url, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=30) as resp:
            import json
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace") if exc.fp else str(exc)
        raise TemplatePushError(f"GitHub API error {exc.code}: {detail}") from exc
    except URLError as exc:
        raise TemplatePushError(f"GitHub API connection failed: {exc.reason}") from exc


def create_github_template_repo(
    *,
    settings: Settings,
    repo_name: str,
    description: str,
    private: bool = True,
) -> dict[str, Any]:
    token = settings.github_token
    if not token:
        raise TemplatePushError("KALPZERO_GITHUB_TOKEN is not configured")

    org = getattr(settings, "github_template_org", None) or settings.github_repo_owner
    if not org:
        raise TemplatePushError("GitHub repo owner/org is not configured")

    payload: dict[str, object] = {
        "name": repo_name,
        "description": description,
        "private": private,
        "is_template": True,
        "auto_init": False,
    }

    return _github_request(
        method="POST",
        url=f"{GITHUB_API_BASE}/orgs/{org}/repos",
        token=token,
        payload=payload,
    )


def repo_exists(*, settings: Settings, repo_name: str) -> bool:
    token = settings.github_token
    if not token:
        return False
    org = getattr(settings, "github_template_org", None) or settings.github_repo_owner
    if not org:
        return False
    try:
        _github_request(
            method="GET",
            url=f"{GITHUB_API_BASE}/repos/{org}/{repo_name}",
            token=token,
        )
        return True
    except TemplatePushError:
        return False


def push_local_template_to_github(
    *,
    settings: Settings,
    vertical: str,
    local_template_path: str | Path,
    github_repo_name: str,
) -> dict[str, Any]:
    local_path = Path(local_template_path)
    if not local_path.is_dir():
        raise TemplatePushError(f"Local template path does not exist: {local_path}")

    token = settings.github_token
    if not token:
        raise TemplatePushError("KALPZERO_GITHUB_TOKEN is not configured")

    org = getattr(settings, "github_template_org", None) or settings.github_repo_owner

    if not repo_exists(settings=settings, repo_name=github_repo_name):
        create_github_template_repo(
            settings=settings,
            repo_name=github_repo_name,
            description=f"Kalp {vertical} website template v1",
            private=True,
        )

    repo_clone_url = f"https://x-access-token:{token}@github.com/{org}/{github_repo_name}.git"

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"kalp-push-{vertical}-"))
    try:
        _run_git_command("clone", repo_clone_url, str(tmp_dir / github_repo_name), cwd=tmp_dir)
        repo_path = tmp_dir / github_repo_name

        for item in local_path.iterdir():
            dest = repo_path / item.name
            if item.is_dir():
                shutil.copytree(item, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dest)

        gitignore_src = local_path / ".gitignore"
        gitignore_dst = repo_path / ".gitignore"
        if gitignore_src.exists() and not gitignore_dst.exists():
            shutil.copy2(gitignore_src, gitignore_dst)

        _run_git_command("add", ".", cwd=repo_path)
        _run_git_command("commit", "-m", f"Initial {vertical} template v1", cwd=repo_path)
        _run_git_command("push", "origin", "main", cwd=repo_path)

        return {
            "repo_name": github_repo_name,
            "repo_full_name": f"{org}/{github_repo_name}",
            "vertical": vertical,
            "is_template": True,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _run_git_command(*args: str, cwd: Path) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip()
        raise TemplatePushError(f"Git command failed: git {' '.join(args)} - {detail}") from exc
    except subprocess.TimeoutExpired as exc:
        raise TemplatePushError(f"Git command timed out: git {' '.join(args)}") from exc
