import os
import re
import shutil
import subprocess
import tempfile
import time
import json
import socket
import string
import random
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from base64 import b64encode
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.services.website_hosts import check_website_hosts
from app.repositories import platform as platform_repository
from app.utlis.repo import _wait_for_repo_ready
from app.utlis.writeenv import _write_runtime_env_file
from app.utils.deployment_state_machine.deployment_state_machine import DeploymentState
from app.utils.deployment_state_machine.deployment_state_machine_manager import DeploymentStateMachine
from app.utils.deployment_logs.log_buffer import start_deployment_logging, append_log, flush_deployment_logs

logger = logging.getLogger(__name__)

USER_AGENT = "kalp-business-api/0.1"
GITHUB_API_BASE = "https://api.github.com"
GITHUB_API_VERSION = "2022-11-28"

class WebsiteProvisioningError(RuntimeError):
    pass


def execute_and_stream_command(cmd: list[str], cwd: str, deployment_id: str | None, stage: str) -> str:
    """Executes a terminal command and streams output line-by-line to our log buffer."""
    import subprocess
    import shutil
    from app.utils.deployment_logs.log_buffer import append_log

    resolved_cmd = list(cmd)
    if resolved_cmd:
        exe = shutil.which(resolved_cmd[0])
        if exe:
            resolved_cmd[0] = exe

    process = subprocess.Popen(
        resolved_cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,  # Redirect errors to stdout stream
        text=True,
        bufsize=1,
        shell=(os.name == "nt"),
    )
    
    accumulated_logs = []
    # Read output line-by-line as it prints in terminal
    if process.stdout:
        for line in process.stdout:
            stripped_line = line.rstrip()
            accumulated_logs.append(stripped_line)
            
            # Agar active deployment ID present hai, tab memory buffer me stream karein
            if deployment_id:
                append_log(deployment_id, stripped_line, stage=stage, level="INFO")
            else:
                logger.info(stripped_line)
        
    process.wait()
    if process.returncode != 0:
        raise subprocess.CalledProcessError(
            process.returncode, cmd, output="\n".join(accumulated_logs)
        )
        
    return "\n".join(accumulated_logs)


def request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, object] | list[dict[str, object]] | None = None,
) -> dict[str, object]:
    request_headers = {
        "User-Agent": USER_AGENT,
        **headers,
    }
    request_body = None
    if payload is not None:
        request_body = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"

    request = Request(url, data=request_body, headers=request_headers, method=method)
    try:
        with urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        try:
            error_data = json.loads(exc.read().decode("utf-8"))
            message = error_data.get("message", exc.reason)
        except Exception:
            message = exc.reason
        raise WebsiteProvisioningError(f"GitHub API request failed: {message}") from exc
    except Exception as exc:
        raise WebsiteProvisioningError(f"GitHub API request failed: {exc}") from exc


class GitHubService:
    @staticmethod
    def parse_github_url(url: str) -> tuple[str, str]:
        cleaned = url.strip().rstrip("/")
        if cleaned.endswith(".git"):
            cleaned = cleaned[:-4]
        if "github.com/" in cleaned:
            cleaned = cleaned.split("github.com/")[-1]
        parts = cleaned.split("/")
        if len(parts) < 2:
            raise WebsiteProvisioningError(f"Invalid GitHub repository URL: {url}")
        owner = parts[-2]
        repo = parts[-1]
        return owner, repo

    @classmethod
    def fork_repository(cls, settings: Settings, original_url: str) -> dict[str, Any]:
        owner, repo = cls.parse_github_url(original_url)
        token = (settings.github_token or "").strip()
        if not token:
            raise WebsiteProvisioningError("GitHub repository sync requires KALPZERO_GITHUB_TOKEN.")
        
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": GITHUB_API_VERSION,
        }
        
        url = f"{GITHUB_API_BASE}/repos/{owner}/{repo}/forks"
        payload = {}
        logger.info(f"Forking repository {owner}/{repo} to our account...")
        try:
            fork_data = request_json("POST", url, headers=headers, payload=payload)
        except Exception as exc:
            raise WebsiteProvisioningError(f"Failed to trigger fork for {owner}/{repo}: {exc}")
            
        fork_owner = fork_data["owner"]["login"]
        fork_repo = fork_data["name"]
        
        logger.info(f"Waiting for fork {fork_owner}/{fork_repo} to become ready...")
        ready_data = _wait_for_repo_ready(owner=fork_owner, repo=fork_repo, headers=headers, timeout_seconds=90)
        
        return {
            "original_repository_url": original_url,
            "fork_repository_url": ready_data["html_url"],
            "repository_name": ready_data["name"],
            "owner": fork_owner,
            "default_branch": ready_data.get("default_branch") or "main",
        }


class GitService:
    @staticmethod
    def verify_git_exists() -> None:
        if not shutil.which("git"):
            raise WebsiteProvisioningError("git command is not installed or not available in PATH.")

    @staticmethod
    def _build_git_http_auth_header(settings: Settings) -> str:
        token = (settings.github_token or "").strip()
        if not token:
            raise WebsiteProvisioningError("GitHub repository sync requires KALPZERO_GITHUB_TOKEN.")
        encoded = b64encode(f"x-access-token:{token}".encode("utf-8")).decode("ascii")
        return f"Basic {encoded}"

    @classmethod
    def clone_or_update(
        cls,
        settings: Settings,
        *,
        repo_full_name: str,
        repo_name: str,
        default_branch: str,
        clone_directory: Path,
    ) -> None:
        cls.verify_git_exists()
        clone_directory.parent.mkdir(parents=True, exist_ok=True)
        
        auth_header = cls._build_git_http_auth_header(settings)
        repo_url = f"https://github.com/{repo_full_name}.git"
        
        if (clone_directory / ".git").exists():
            logger.info(f"Directory {clone_directory} already exists, updating...")
            try:
                subprocess.run(
                    ["git", "-c", f"http.extraheader=AUTHORIZATION: {auth_header}", "fetch", "origin", default_branch, "--depth", "1"],
                    cwd=str(clone_directory),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                subprocess.run(
                    ["git", "reset", "--hard", "FETCH_HEAD"],
                    cwd=str(clone_directory),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                subprocess.run(
                    ["git", "clean", "-fd"],
                    cwd=str(clone_directory),
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            except subprocess.CalledProcessError as exc:
                detail = exc.stderr.strip() or exc.stdout.strip() or "git fetch/reset failed"
                raise WebsiteProvisioningError(f"Failed to update existing clone: {detail}") from exc
        else:
            temp_parent = Path(tempfile.mkdtemp(prefix=f".{repo_name}-clone-", dir=str(clone_directory.parent)))
            temp_repo_path = temp_parent / repo_name
            try:
                logger.info(f"Cloning {repo_url} branch {default_branch} into {temp_repo_path}...")
                subprocess.run(
                    [
                        "git",
                        "-c",
                        f"http.extraheader=AUTHORIZATION: {auth_header}",
                        "clone",
                        "--depth",
                        "1",
                        "--branch",
                        default_branch,
                        repo_url,
                        str(temp_repo_path),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=180,
                )
                if clone_directory.exists():
                    shutil.rmtree(clone_directory, ignore_errors=True)
                temp_repo_path.rename(clone_directory)
            except subprocess.CalledProcessError as exc:
                detail = exc.stderr.strip() or exc.stdout.strip() or "git clone failed"
                raise WebsiteProvisioningError(f"Failed to clone repository: {detail}") from exc
            finally:
                if temp_parent.exists():
                    shutil.rmtree(temp_parent, ignore_errors=True)


class EnvironmentService:
    @staticmethod
    def prepare_environment(
        settings: Settings,
        *,
        clone_directory: Path,
        tenant_slug: str,
        tenant_db_name: str,
        overwrite: bool = False,
    ) -> dict[str, str]:
        env_file = clone_directory / ".env"
        example_file = clone_directory / ".env.example"
        
        if not env_file.exists() or overwrite:
            if example_file.exists():
                shutil.copy2(example_file, env_file)
            else:
                env_file.touch()

        public_api_base_url = settings.public_api_url.rstrip("/")
        if not public_api_base_url:
            raise WebsiteProvisioningError("KALPZERO_PUBLIC_API_URL settings is missing.")
            
        env_vars = {
            "NEXT_TELEMETRY_DISABLED": "1",
            "NEXT_PUBLIC_API_BASE_URL": public_api_base_url,
            "NEXT_PUBLIC_TENANT_ID": tenant_db_name,
            "KALP_BUSINESS_API_URL": public_api_base_url,
            "KALP_TENANT_DB": tenant_db_name,
            "KALP_TENANT_SLUG": tenant_slug,
            "NEXT_PUBLIC_KALP_CHECKOUT_ENABLED": "false",
        }
        
        if settings.website_allow_legacy_runtime_secrets:
            runtime_mongo_url = settings.runtime_mongo_url.strip()
            if not runtime_mongo_url:
                raise WebsiteProvisioningError("Legacy runtime secrets are enabled but MongoDB URL is missing.")
            env_vars.update({
                "MONGODB_URI": runtime_mongo_url,
                "TENANT_DB_NAME": tenant_db_name,
                "JWT_SECRET": settings.jwt_secret,
            })
            
        _write_runtime_env_file(clone_directory, env_vars)
        return env_vars


class BuildService:
    @staticmethod
    def detect_package_manager(clone_directory: Path) -> str:
        return "npm"

    @classmethod
    def install_dependencies(cls, clone_directory: Path, package_manager: str, deployment_id: str | None = None) -> str:
        node_modules = clone_directory / "node_modules"
        if node_modules.exists():
            logger.info("node_modules folder already exists. Skipping installation.")
            return "node_modules exists, skipping installation."

        if package_manager == "pnpm":
            if not shutil.which("pnpm"):
                raise WebsiteProvisioningError("pnpm package manager is not installed on the system.")
            cmd = (
                ["pnpm", "install", "--frozen-lockfile", "--ignore-workspace"]
                if (clone_directory / "pnpm-lock.yaml").exists()
                else ["pnpm", "install"]
            )
        elif package_manager == "yarn":
            if not shutil.which("yarn"):
                raise WebsiteProvisioningError("yarn package manager is not installed on the system.")
            cmd = (
                ["yarn", "install", "--frozen-lockfile"]
                if (clone_directory / "yarn.lock").exists()
                else ["yarn", "install"]
            )
        else:
            if not shutil.which("npm"):
                raise WebsiteProvisioningError("npm package manager is not installed on the system.")
            cmd = (
                ["npm", "ci", "--no-audit", "--no-fund"]
                if (clone_directory / "package-lock.json").exists()
                else ["npm", "install", "--no-audit", "--no-fund"]
            )
        logger.info(f"Installing dependencies using {package_manager}: {cmd}")
        try:
            if deployment_id:
                return execute_and_stream_command(cmd, str(clone_directory), deployment_id, "local_build")
            run_cmd = list(cmd)
            if os.name == "nt" and run_cmd:
                exe = shutil.which(run_cmd[0])
                if exe: run_cmd[0] = exe
            completed = subprocess.run(
                run_cmd,
                cwd=str(clone_directory),
                check=True,
                capture_output=True,
                text=True,
                timeout=600,
                shell=(os.name == "nt"),
            )
            return completed.stdout + "\n" + completed.stderr
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.output or exc.stdout or "").strip() or "dependency installation failed"
            raise WebsiteProvisioningError(f"Failed to install dependencies: {detail}") from exc

    @classmethod
    def build_application(cls, clone_directory: Path, package_manager: str, deployment_id: str | None = None) -> str:
        if package_manager == "pnpm":
            cmd = ["pnpm", "build"]
        elif package_manager == "yarn":
            cmd = ["yarn", "build"]
        else:
            cmd = ["npm", "run", "build"]
        logger.info(f"Building application using {package_manager}: {cmd}")
        try:
            if deployment_id:
                return execute_and_stream_command(cmd, str(clone_directory), deployment_id, "local_build")
            run_cmd = list(cmd)
            if os.name == "nt" and run_cmd:
                exe = shutil.which(run_cmd[0])
                if exe: run_cmd[0] = exe
            completed = subprocess.run(
                run_cmd,
                cwd=str(clone_directory),
                check=True,
                capture_output=True,
                text=True,
                timeout=600,
                shell=(os.name == "nt"),
            )
            return completed.stdout + "\n" + completed.stderr
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or exc.output or exc.stdout or "").strip() or "build failed"
            raise WebsiteProvisioningError(f"Build failed: {detail}") from exc


class PortAllocator:
    @staticmethod
    def is_port_free(host: str, port: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return True
            except OSError:
                return False

    @classmethod
    def allocate_port(cls, db: Session, settings: Settings, deployment_id: str) -> int:
        used_ports = set()
        for candidate in platform_repository.list_website_deployments(db):
            if str(candidate.id) == str(deployment_id):
                continue
            metadata = candidate.metadata_json or {}
            port = metadata.get("local_app_port")
            if isinstance(port, int):
                used_ports.add(port)

        start = settings.website_app_port_start or 3400
        end = settings.website_app_port_end or 4399
        host = settings.website_app_host or "127.0.0.1"

        for port in range(start, end + 1):
            if port not in used_ports:
                if cls.is_port_free(host, port):
                    return port
                else:
                    logger.warning(f"Port {port} is free in DB but occupied on system. Checking next...")

        raise WebsiteProvisioningError("No available ports found in the configured range.")


class PM2Service:
    @staticmethod
    def verify_pm2_exists() -> str:
        pm2_path = shutil.which("pm2")
        if not pm2_path:
            raise WebsiteProvisioningError("pm2 is not installed on this system.")
        return pm2_path

    @classmethod
    def generate_ecosystem_config(
        cls,
        clone_directory: Path,
        process_name: str,
        port: int,
        host: str,
        env_vars: dict[str, str],
    ) -> Path:
        config_path = clone_directory / "ecosystem.config.cjs"
        package_json_path = clone_directory / "package.json"
        
        is_next = False
        is_vite = False
        
        if package_json_path.exists():
            try:
                with open(package_json_path, "r", encoding="utf-8") as f:
                    pkg = json.load(f)
                    dependencies = pkg.get("dependencies", {}) or {}
                    devDependencies = pkg.get("devDependencies", {}) or {}
                    if "next" in dependencies:
                        is_next = True
                    elif "vite" in dependencies or "vite" in devDependencies:
                        is_vite = True
            except Exception as e:
                logger.error(f"Failed to read package.json: {e}")
                
        # Fallback directory check
        if not is_next and not is_vite:
            if (clone_directory / "node_modules/next/dist/bin/next").exists():
                is_next = True
            elif (clone_directory / "node_modules/vite").exists():
                is_vite = True

        script = "npm.cmd" if os.name == "nt" else "npm"
        if is_next:
            args = f"run start -- --hostname {host} --port {port}"
        elif is_vite:
            args = f"run preview -- --host {host} --port {port}"
        else:
            args = f"run start -- --hostname {host} --port {port}"

        config_content = f"""module.exports = {{
  apps: [
    {{
      name: "{process_name}",
      script: "{script}",
      args: "{args}",
      cwd: "{clone_directory.as_posix()}",
      env: {{
        NODE_ENV: "production",
        {",".join(f'"{k}": "{v}"' for k, v in env_vars.items())}
      }}
    }}
  ]
}};
"""
        config_path.write_text(config_content, encoding="utf-8")
        return config_path

    @classmethod
    def start_or_restart(cls, clone_directory: Path, process_name: str, config_path: Path, env_vars: dict[str, str]) -> dict[str, Any]:
        pm2_bin = cls.verify_pm2_exists()
        
        status_check = subprocess.run([pm2_bin, "show", process_name], capture_output=True, text=True, shell=(os.name == "nt"))
        if status_check.returncode == 0:
            logger.info(f"PM2 process {process_name} already exists. Restarting...")
            cmd = [pm2_bin, "restart", process_name]
        else:
            logger.info(f"PM2 process {process_name} does not exist. Starting new process using ecosystem config...")
            cmd = [pm2_bin, "start", str(config_path)]

        try:
            subprocess.run(cmd, cwd=str(clone_directory), check=True, capture_output=True, text=True, shell=(os.name == "nt"))
            subprocess.run([pm2_bin, "save"], check=True, capture_output=True, text=True, shell=(os.name == "nt"))
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip() or exc.stdout.strip() or "pm2 command failed"
            raise WebsiteProvisioningError(f"PM2 execution failed: {detail}") from exc

        pm2_id = None
        status = "offline"
        uptime = 0
        
        for _ in range(5):
            jlist_proc = subprocess.run([pm2_bin, "jlist"], capture_output=True, text=True, shell=(os.name == "nt"))
            if jlist_proc.returncode == 0:
                try:
                    processes = json.loads(jlist_proc.stdout)
                    for proc in processes:
                        if proc.get("name") == process_name:
                            pm2_id = proc.get("pm_id")
                            status = proc.get("pm2_env", {}).get("status", "unknown")
                            uptime = proc.get("pm2_env", {}).get("pm_uptime", 0)
                            break
                except Exception:
                    pass
            if status == "online":
                break
            time.sleep(2)

        if status != "online":
            raise WebsiteProvisioningError(f"PM2 process {process_name} failed to come online. Status: {status}")

        return {
            "pm2_id": pm2_id,
            "process_name": process_name,
            "status": status,
            "uptime": uptime,
        }

    @classmethod
    def stop_and_delete(cls, process_name: str) -> None:
        pm2_bin = cls.verify_pm2_exists()
        subprocess.run([pm2_bin, "delete", process_name], capture_output=True, text=True, shell=(os.name == "nt"))
        subprocess.run([pm2_bin, "save"], capture_output=True, text=True, shell=(os.name == "nt"))


class HealthCheckService:
    @staticmethod
    def verify_app_responding(host: str, port: int) -> None:
        url = f"http://{host}:{port}/"
        logger.info(f"Performing health check on {url}...")
        
        last_error = None
        for attempt in range(5):
            try:
                req = Request(url, headers={"User-Agent": USER_AGENT})
                with urlopen(req, timeout=5) as response:
                    if 200 <= response.status < 500:
                        logger.info("Health check passed.")
                        return
            except HTTPError as exc:
                if exc.code < 500:
                    logger.info("Health check passed.")
                    return
                last_error = f"HTTP {exc.code}"
            except Exception as exc:
                last_error = str(exc)
            time.sleep(3)
            
        raise WebsiteProvisioningError(f"Application did not respond to health check. Last error: {last_error}")

    @staticmethod
    def verify_https_responding(url: str) -> None:
        if os.name == "nt" or "testserver" in url or "127.0.0.1" in url or "localhost" in url:
            return
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT})
            with urlopen(req, timeout=10) as response:
                if 200 <= response.status < 500:
                    return
        except Exception as exc:
            raise WebsiteProvisioningError(f"Final HTTPS verification failed for {url}: {exc}")


class NginxService:
    @staticmethod
    def generate_nginx_config(server_name: str, upstream: str, process_name: str | None = None) -> str:
        log_prefix = process_name or server_name
        return f"""server {{
    listen 80;
    server_name {server_name};

    access_log /var/log/nginx/{log_prefix}-access.log;
    error_log /var/log/nginx/{log_prefix}-error.log;

    gzip on;
    gzip_types text/plain text/css application/json application/javascript text/xml application/xml;

    location / {{
        proxy_pass http://{upstream};
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_connect_timeout 60s;
        proxy_send_timeout 60s;
        proxy_read_timeout 60s;

        add_header Content-Security-Policy "frame-ancestors 'self' localhost:* http://localhost:* https://*.kalptree.xyz https://zero.kalptree.xyz;" always;
        add_header X-Content-Type-Options "nosniff" always;
        add_header X-XSS-Protection "1; mode=block" always;
    }}
}}
"""

    @staticmethod
    def generate_agency_whitelabel_config(server_names: list[str]) -> str:
        joined_server_names = " ".join(server_names)
        return f"""server {{
    listen 80;
    listen [::]:80;
    server_name {joined_server_names};

    client_max_body_size 100M;

    location / {{
        proxy_pass http://127.0.0.1:5177;

        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";

        proxy_cache_bypass $http_upgrade;

        proxy_buffer_size 32k;
        proxy_buffers 8 32k;
        proxy_busy_buffers_size 64k;
    }}
}}
"""

    @staticmethod
    def update_server_names(config_content: str, server_names: list[str]) -> str:
        joined_server_names = " ".join(server_names)
        updated_content, replacement_count = re.subn(
            r"(?m)^(\s*server_name\s+)[^;]+;",
            lambda match: f"{match.group(1)}{joined_server_names};",
            config_content,
        )
        if replacement_count == 0:
            raise WebsiteProvisioningError(
                "Existing Nginx config does not contain a server_name directive."
            )
        return updated_content

    @classmethod
    def create_nginx_config(
        cls,
        server_name: str,
        port: int,
        sudo: bool = True,
        sudo_password: str | None = None,
        process_name: str | None = None,
        config_name: str | None = None,
        config_content: str | None = None,
    ) -> str:
        if os.name == "nt" or not os.path.exists("/etc/nginx"):
            logger.warning(
                "Nginx is not available "
                "(Windows/non-Nginx environment). Skipping configuration."
            )
            return "skipped"

        destination_name = config_name or server_name
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", destination_name):
            raise WebsiteProvisioningError("Invalid Nginx configuration filename.")

        if config_content is None:
            upstream = f"127.0.0.1:{port}"
            config_content = cls.generate_nginx_config(server_name, upstream, process_name=process_name)

        fd, temp_path_str = tempfile.mkstemp(
            prefix="nginx-",
            suffix=".conf",
        )
        temp_path = Path(temp_path_str)

        def run_sudo(command: list[str]) -> subprocess.CompletedProcess:
            sudo_command = ["sudo", "-S", "-p", "", *command] if sudo_password else ["sudo", "-n", *command]
            return subprocess.run(
                sudo_command,
                input=f"{sudo_password}\n" if sudo_password else None,
                check=True,
                capture_output=True,
                text=True,
            )

        try:
            # fdopen safely writes and closes the file descriptor.
            with os.fdopen(fd, "w", encoding="utf-8") as temp_file:
                temp_file.write(config_content)

            dest_available = f"/etc/nginx/sites-available/{destination_name}"
            dest_enabled = f"/etc/nginx/sites-enabled/{destination_name}"

            if sudo:
                run_sudo([
                    "cp",
                    str(temp_path),
                    dest_available,
                ])

                run_sudo([
                    "chown",
                    "root:root",
                    dest_available,
                ])

                run_sudo([
                    "chmod",
                    "0644",
                    dest_available,
                ])

                run_sudo([
                    "ln",
                    "-sf",
                    dest_available,
                    dest_enabled,
                ])

                run_sudo([
                    "nginx",
                    "-t",
                ])

                run_sudo([
                    "systemctl",
                    "reload",
                    "nginx",
                ])
            else:
                shutil.copy2(
                    temp_path,
                    dest_available,
                )
                os.chmod(dest_available, 0o644)

                if os.path.lexists(dest_enabled):
                    os.unlink(dest_enabled)

                os.symlink(
                    dest_available,
                    dest_enabled,
                )

                subprocess.run(
                    ["nginx", "-t"],
                    check=True,
                    capture_output=True,
                    text=True,
                )

                subprocess.run(
                    ["nginx", "-s", "reload"],
                    check=True,
                    capture_output=True,
                    text=True,
                )

            return "active"

        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            stdout = (exc.stdout or "").strip()

            detail = stderr or stdout or (
                f"Command failed with exit code {exc.returncode}: "
                f"{' '.join(str(part) for part in exc.cmd)}"
            )

            logger.exception(
                "Nginx configuration failed: %s",
                detail,
            )

            raise WebsiteProvisioningError(
                f"Nginx config generation failed: {detail}"
            ) from exc

        except OSError as exc:
            logger.exception(
                "Nginx file operation failed."
            )

            raise WebsiteProvisioningError(
                f"Nginx file operation failed: {exc}"
            ) from exc

        finally:
            temp_path.unlink(missing_ok=True)

    @classmethod
    def sync_agency_whitelabel_config(
        cls,
        *,
        config_name: str,
        server_names: list[str],
        sudo: bool = True,
        sudo_password: str | None = None,
    ) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", config_name):
            raise WebsiteProvisioningError("Invalid Nginx configuration filename.")

        if not server_names:
            return cls.delete_nginx_config(
                config_name,
                sudo=sudo,
                sudo_password=sudo_password,
                raise_on_error=True,
            )

        if os.name == "nt" or not os.path.exists("/etc/nginx"):
            logger.warning(
                "Nginx is not available (Windows/non-Nginx environment). "
                "Skipping agency white-label configuration."
            )
            return "skipped"

        available_path = Path(f"/etc/nginx/sites-available/{config_name}")
        try:
            if available_path.exists():
                existing_content = available_path.read_text(encoding="utf-8")
                config_content = cls.update_server_names(existing_content, server_names)
            else:
                config_content = cls.generate_agency_whitelabel_config(server_names)
        except OSError as exc:
            raise WebsiteProvisioningError(
                f"Unable to read existing Nginx configuration: {exc}"
            ) from exc

        return cls.create_nginx_config(
            " ".join(server_names),
            5177,
            sudo=sudo,
            sudo_password=sudo_password,
            config_name=config_name,
            config_content=config_content,
        )

    @classmethod
    def delete_nginx_config(
        cls,
        server_name: str,
        sudo: bool = True,
        sudo_password: str | None = None,
        raise_on_error: bool = False,
    ) -> str:
        if os.name == "nt" or not os.path.exists("/etc/nginx"):
            logger.warning("Nginx is not available. Skipping configuration deletion.")
            return "skipped"

        dest_available = f"/etc/nginx/sites-available/{server_name}"
        dest_enabled = f"/etc/nginx/sites-enabled/{server_name}"

        def run_sudo(command: list[str]) -> subprocess.CompletedProcess:
            sudo_command = ["sudo", "-S", "-p", "", *command] if sudo_password else ["sudo", "-n", *command]
            return subprocess.run(
                sudo_command,
                input=f"{sudo_password}\n" if sudo_password else None,
                check=True,
                capture_output=True,
                text=True,
            )

        try:
            if sudo:
                run_sudo(["rm", "-f", dest_enabled])
                run_sudo(["rm", "-f", dest_available])
                run_sudo(["nginx", "-t"])
                run_sudo(["systemctl", "reload", "nginx"])
            else:
                if os.path.lexists(dest_enabled):
                    os.unlink(dest_enabled)
                if os.path.exists(dest_available):
                    os.remove(dest_available)
                subprocess.run(["nginx", "-t"], check=True, capture_output=True, text=True)
                subprocess.run(["nginx", "-s", "reload"], check=True, capture_output=True, text=True)
            logger.info(f"Successfully deleted Nginx config for {server_name}")
            return "removed"
        except Exception as e:
            logger.error(f"Failed to delete Nginx config for {server_name}: {e}")
            if raise_on_error:
                raise WebsiteProvisioningError(
                    f"Nginx config deletion failed: {e}"
                ) from e
            return "error"


class SSLService:
    @classmethod
    def provision_certificate_for_domains(
        cls,
        server_names: list[str],
        email: str,
        *,
        certificate_name: str,
        expand: bool = False,
        force_renewal: bool = False,
        sudo: bool = True,
        sudo_password: str | None = None,
    ) -> str:
        if not server_names:
            raise WebsiteProvisioningError("At least one domain is required for SSL provisioning.")
        if os.name == "nt" or not shutil.which("certbot") or not os.path.exists("/etc/nginx"):
            logger.warning("Certbot or nginx is not installed. Skipping certificate provisioning.")
            return "skipped"

        cmd = [
            "certbot",
            "--nginx",
            "--cert-name",
            certificate_name,
        ]
        for server_name in server_names:
            cmd.extend(["-d", server_name])
        cmd.extend([
            "--non-interactive",
            "--agree-tos",
            "--email",
            email,
            "--redirect",
        ])
        if expand:
            cmd.append("--expand")
        if force_renewal:
            cmd.append("--force-renewal")

        input_value = None
        if sudo and sudo_password:
            cmd = ["sudo", "-S", "-p", "", *cmd]
            input_value = f"{sudo_password}\n"
        elif sudo:
            cmd = ["sudo", "-n", *cmd]

        try:
            subprocess.run(
                cmd,
                input=input_value,
                check=True,
                capture_output=True,
                text=True,
                timeout=180,
            )
            return "ready"
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip() or exc.stdout.strip() or "Certbot failed"
            raise WebsiteProvisioningError(f"SSL provisioning failed: {detail}") from exc
        except subprocess.TimeoutExpired as exc:
            raise WebsiteProvisioningError("Certbot request timed out.") from exc

    @classmethod
    def provision_certificate(
        cls,
        server_name: str,
        email: str,
        sudo: bool = True,
        sudo_password: str | None = None,
    ) -> str:
        if os.name == "nt" or not shutil.which("certbot") or not os.path.exists("/etc/nginx"):
            logger.warning("Certbot or nginx is not installed. Skipping certificate provisioning.")
            return "skipped"

        cmd = [
            "certbot",
            "--nginx",
            "-d",
            server_name,
            "--non-interactive",
            "--agree-tos",
            "--email",
            email,
            "--redirect",
        ]
        input_value = None
        if sudo and sudo_password:
            cmd = ["sudo", "-S", "-p", "", *cmd]
            input_value = f"{sudo_password}\n"
        elif sudo:
            cmd = ["sudo", "-n", *cmd]

        try:
            subprocess.run(
                cmd,
                input=input_value,
                check=True,
                capture_output=True,
                text=True,
                timeout=120,
            )
            return "ready"
        except subprocess.CalledProcessError as exc:
            detail = exc.stderr.strip() or exc.stdout.strip() or "Certbot failed"
            raise WebsiteProvisioningError(f"SSL provisioning failed: {detail}") from exc
        except subprocess.TimeoutExpired as exc:
            raise WebsiteProvisioningError("Certbot request timed out.") from exc

    @classmethod
    def delete_certificate(
        cls,
        server_name: str,
        sudo: bool = True,
        sudo_password: str | None = None,
    ) -> str:
        if os.name == "nt" or not shutil.which("certbot"):
            logger.warning("Certbot is not installed. Skipping certificate deletion.")
            return "skipped"

        cmd = [
            "certbot",
            "delete",
            "--cert-name",
            server_name,
            "--non-interactive",
        ]
        input_value = None
        if sudo and sudo_password:
            cmd = ["sudo", "-S", "-p", "", *cmd]
            input_value = f"{sudo_password}\n"
        elif sudo:
            cmd = ["sudo", "-n", *cmd]

        try:
            subprocess.run(
                cmd,
                input=input_value,
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
            logger.info(f"Successfully deleted SSL certificate for {server_name}")
            return "removed"
        except Exception as e:
            logger.error(f"Failed to delete SSL certificate for {server_name}: {e}")
            return "error"



def generate_deployment_name(prefix: str = "site") -> str:
    chars = string.ascii_lowercase + string.digits
    rand = "".join(random.choices(chars, k=8))
    return f"{prefix}{rand}"


def _update_deployment(
    db: Session,
    deployment,
    *,
    status: str,
    metadata: dict[str, Any] | None = None,
    message: str | None = None,
    **fields,
):
    merged_metadata = dict(deployment.metadata_json or {})
    if status != "failed":
        merged_metadata.pop("provisioning_failed", None)
    if metadata:
        for key, value in metadata.items():
            if value is None:
                merged_metadata.pop(key, None)
            else:
                merged_metadata[key] = value
    if message is not None:
        merged_metadata["message"] = message
    if status != "failed" and "last_error" not in fields:
        fields["last_error"] = None
    fields["status"] = status
    fields["metadata_json"] = merged_metadata
    return platform_repository.update_tenant_website_deployment(db, deployment, **fields)


class DeploymentService:
    @staticmethod
    def sync_self_hosted_domains(
        db: Session,
        settings: Settings,
        *,
        tenant_id: str,
        tenant_slug: str,
        deployment_name: str,
        primary_domains: list[str],
    ) -> None:
        root_domain = settings.website_root_domain or "kalptree.xyz"
        platform_host = f"{deployment_name}.{root_domain}"
        check_website_hosts(settings, [platform_host, *primary_domains])
        
        platform_repository.upsert_tenant_website_domain(
            db,
            tenant_id=tenant_id,
            host=platform_host,
            domain_kind="platform_subdomain",
            ssl_status="pending_dns",
            is_primary=not primary_domains,
            active=True,
            metadata_json={"tenant_slug": tenant_slug, "deployment_name": deployment_name},
        )
        
        for index, host in enumerate(primary_domains):
            platform_repository.upsert_tenant_website_domain(
                db,
                tenant_id=tenant_id,
                host=host,
                domain_kind="custom",
                ssl_status="pending_dns",
                is_primary=index == 0,
                active=True,
                metadata_json={"tenant_slug": tenant_slug, "deployment_name": deployment_name},
            )

    @classmethod
    def deploy(
        cls,
        db: Session,
        settings: Settings,
        *,
        tenant,
        deployment,
        actor_user_id: str,
        admin_email: str | None,
        repository_url: str,
        primary_domains: list[str],
    ) -> dict[str, Any]:
        
        check_website_hosts(settings, primary_domains)
        owner, repo_name = GitHubService.parse_github_url(repository_url)
        website = platform_repository.get_or_create_tenant_website(
            db,
            tenant_id=str(tenant.id),
            repo_owner=owner,
            repo_name=repo_name,
            repo_url=repository_url,
        )
        deployment_history = platform_repository.create_website_deployment_history(
            db,
            website_id=website.id,
            tenant_id=str(tenant.id),
            status="queued",
        )
        deployment.deployment_id = deployment_history.id
        db.add(deployment)
        db.flush()
        start_deployment_logging(str(deployment_history.id))
        state_machine = DeploymentStateMachine(db, deployment_history)

        logs = []
        def log_step(message: str, level: str = "INFO") -> None:
            timestamp = datetime.now(UTC).isoformat()
            log_msg = f"[{timestamp}] {message}"
            logger.info(log_msg)
            logs.append(log_msg)
            
            current_state = state_machine.record.status if 'state_machine' in locals() else "provisioning"
            append_log(str(deployment_history.id), message, stage=current_state, level=level)


        log_step("Starting self-hosted deployment pipeline...")
        state_machine.transition_to(DeploymentState.PROVISIONING, "Starting GitHub repo fork and name generation...")
        process_name = None
        
        try:
            # Step 1: GitHub Fork (Conditional)
            if settings.github_token:
                log_step("Forking repository to platform organization...")
                fork_info = GitHubService.fork_repository(settings, repository_url)
            else:
                log_step("Resolving repository metadata directly from the provided URL...")
                fork_info = {
                    "original_repository_url": repository_url,
                    "fork_repository_url": repository_url,
                    "repository_name": repo_name,
                    "owner": owner,
                    "default_branch": "main",
                }
            log_step(f"Repository metadata resolved successfully. Repo: {fork_info['owner']}/{fork_info['repository_name']}")

            # Step 6: Generate Deployment Name
            log_step("Generating random unique deployment identifier...")
            deployment_name = generate_deployment_name(prefix="site")
            process_name = deployment_name
            root_domain = settings.website_root_domain or "kalptree.xyz"
            subdomain = f"{deployment_name}.{root_domain}"
            log_step(f"Generated name: {deployment_name}, PM2 process: {process_name}, Subdomain: {subdomain}")

            # Step 7: Find Free Port
            log_step("Allocating free port for Next.js server...")
            port = PortAllocator.allocate_port(db, settings, str(deployment.id))
            log_step(f"Allocated port: {port}")

            # Register domains in PostgreSQL
            log_step("Registering domain mappings in database...")
            cls.sync_self_hosted_domains(
                db, settings,
                tenant_id=str(tenant.id),
                tenant_slug=tenant.slug,
                deployment_name=deployment_name,
                primary_domains=primary_domains
            )

            # Update initial status in database
            metadata = {
                "original_repository_url": repository_url,
                "fork_repository_url": fork_info["fork_repository_url"],
                "repository_name": fork_info["repository_name"],
                "owner": fork_info["owner"],
                "default_branch": fork_info["default_branch"],
                "local_app_port": port,
                "local_app_process_name": process_name,
                "deployment_name": deployment_name,
                "subdomain": subdomain,
            }
            
            deployment = _update_deployment(
                db,
                deployment,
                status="provisioning",
                repo_name=fork_info["repository_name"],
                repo_url=fork_info["fork_repository_url"],
                metadata=metadata,
                message="Repository forked successfully. Cloned starting...",
            )
            db.commit()

            # Step 2: Clone Repository
            base_dir = settings.website_local_repo_root or "/tmp/kalptree/sites"
            clone_directory = Path(base_dir).expanduser() / deployment_name
            log_step(f"Cloning repository into {clone_directory}...")
            state_machine.transition_to(DeploymentState.CLONING, f"Cloning repository into {clone_directory}...")
            GitService.clone_or_update(
                settings,
                repo_full_name=f"{fork_info['owner']}/{fork_info['repository_name']}",
                repo_name=fork_info["repository_name"],
                default_branch=fork_info["default_branch"],
                clone_directory=clone_directory,
            )
            log_step("Repository cloned successfully.")

            # Step 3: Prepare Environment Variables (.env)
            log_step("Preparing environment variables (.env)...")
            state_machine.transition_to(DeploymentState.BUILDING, "Preparing environment variables and building application...")
            env_vars = EnvironmentService.prepare_environment(
                settings,
                clone_directory=clone_directory,
                tenant_slug=tenant.slug,
                tenant_db_name=tenant.mongo_db_name or "",
                overwrite=True,
            )
            log_step("Environment prepared.")

            # Step 4: Install Dependencies
            log_step("Detecting package manager...")
            package_manager = BuildService.detect_package_manager(clone_directory)
            log_step(f"Detected: {package_manager}. Installing dependencies...")
            install_output = BuildService.install_dependencies(clone_directory, package_manager, deployment_id=str(deployment_history.id))
            log_step("Dependencies installed successfully.")

            # Step 5: Build Application
            log_step("Building application...")
            build_output = BuildService.build_application(clone_directory, package_manager, deployment_id=str(deployment_history.id))
            log_step("Application built successfully.")

            # Step 8: Generate ecosystem.config.cjs
            log_step("Generating ecosystem.config.cjs config for PM2...")
            state_machine.transition_to(DeploymentState.DEPLOYING, "Generating PM2 configuration and deploying server routing...")
            config_path = PM2Service.generate_ecosystem_config(
                clone_directory,
                process_name=process_name,
                port=port,
                host=settings.website_app_host or "127.0.0.1",
                env_vars=env_vars,
            )
            log_step("ecosystem config written.")

            # Step 9: Start/Restart PM2
            log_step("Starting application under PM2 manager...")
            pm2_info = PM2Service.start_or_restart(
                clone_directory,
                process_name=process_name,
                config_path=config_path,
                env_vars=env_vars,
            )
            log_step(f"PM2 started: Process ID {pm2_info['pm2_id']}, status {pm2_info['status']}")

            # Step 10: Health Check (Local)
            log_step("Verifying application responds on localhost port...")
            HealthCheckService.verify_app_responding(settings.website_app_host or "127.0.0.1", port)
            log_step("Local health check passed.")

            # Step 11: Nginx Configuration
            log_step(f"Creating Nginx virtual host for {subdomain}...")
            nginx_status = NginxService.create_nginx_config(subdomain, port, sudo=settings.website_domain_provisioner_sudo, sudo_password=settings.system_user_password, process_name=process_name)
            log_step(f"Nginx configuration status: {nginx_status}")

            # Custom Domains Nginx setup
            ssl_statuses = {}
            for custom_domain in primary_domains:
                log_step(f"Creating Nginx virtual host for custom domain {custom_domain}...")
                NginxService.create_nginx_config(custom_domain, port, sudo=settings.website_domain_provisioner_sudo, sudo_password=settings.system_user_password, process_name=process_name)

                log_step(f"Provisioning SSL certificate for custom domain {custom_domain}...")
                try:
                    acme_email = settings.website_acme_email or tenant.admin_email or "admin@kalptree.xyz"
                    ssl_res = SSLService.provision_certificate(custom_domain, acme_email, sudo=settings.website_domain_provisioner_sudo, sudo_password=settings.system_user_password)
                    ssl_statuses[custom_domain] = ssl_res
                    log_step(f"SSL for custom domain {custom_domain} is {ssl_res}")
                except Exception as exc:
                    ssl_statuses[custom_domain] = "error"
                    log_step(f"SSL certificate provisioning failed for custom domain {custom_domain}: {exc}")

            # Step 12: Subdomain SSL Certificate
            log_step(f"Provisioning SSL certificate for subdomain {subdomain}...")
            acme_email = settings.website_acme_email or tenant.admin_email or "admin@kalptree.xyz"
            subdomain_ssl_status = "skipped"
            try:
                subdomain_ssl_status = SSLService.provision_certificate(subdomain, acme_email, sudo=settings.website_domain_provisioner_sudo, sudo_password=settings.system_user_password)
                log_step(f"SSL certificate status for subdomain {subdomain}: {subdomain_ssl_status}")
            except Exception as exc:
                log_step(f"SSL certificate provisioning failed for subdomain {subdomain}: {exc}")

            # Step 13: Final Verification
            production_url = f"https://{subdomain}"
            if primary_domains and ssl_statuses.get(primary_domains[0]) == "ready":
                production_url = f"https://{primary_domains[0]}"
            log_step(f"Verifying final public HTTPS response for: {production_url}")
            state_machine.transition_to(DeploymentState.HEALTH_CHECKING, f"Verifying final public HTTPS response for: {production_url}")
            HealthCheckService.verify_https_responding(production_url)
            log_step("HTTPS response verified.")

            # Step 14: Update Database Record (READY)
            metadata.update({
                "local_app_host": settings.website_app_host or "127.0.0.1",
                "local_app_port": port,
                "local_app_upstream": f"{settings.website_app_host or '127.0.0.1'}:{port}",
                "local_app_url": f"http://{settings.website_app_host or '127.0.0.1'}:{port}",
                "local_app_process_name": process_name,
                "local_repo_path": str(clone_directory),
                "local_runtime_path": str(clone_directory),
                "clone_path": str(clone_directory),
                "deployment_directory": str(clone_directory),
                "pm2_status": pm2_info["status"],
                "nginx_status": nginx_status,
                "ssl_status": subdomain_ssl_status,
                "custom_ssl_statuses": ssl_statuses,
                "deployment_logs": logs,
                "runtime_metadata": {
                    "package_manager": package_manager,
                    "pm2_id": pm2_info["pm2_id"],
                    "uptime": pm2_info["uptime"],
                    "timestamp": datetime.now(UTC).isoformat(),
                }
            })
            
            deployment = _update_deployment(
                db,
                deployment,
                status="ready",
                production_url=production_url,
                deployment_url=production_url,
                metadata=metadata,
                message="Business website deployment is completed successfully and is live.",
            )
            
            # Update domains in postgres
            domains = platform_repository.list_tenant_website_domains(db, tenant_id=str(tenant.id))
            for d in domains:
                if d.domain_kind == "platform_subdomain" and subdomain_ssl_status == "ready":
                    platform_repository.update_tenant_website_domain(
                        db, d, ssl_status="ready",
                        metadata_json={**d.metadata_json, "https_url": f"https://{d.host}"}
                    )
                elif d.domain_kind == "custom" and ssl_statuses.get(d.host) == "ready":
                    platform_repository.update_tenant_website_domain(
                        db, d, ssl_status="ready",
                        metadata_json={**d.metadata_json, "https_url": f"https://{d.host}"}
                    )
                    
            platform_repository.create_audit_event(
                db,
                tenant_id=str(tenant.id),
                actor_user_id=actor_user_id,
                action="platform.website.provisioned",
                subject_type="tenant",
                subject_id=str(tenant.id),
                metadata_json={
                    "slug": tenant.slug,
                    "repo_url": deployment.repo_url,
                    "production_url": deployment.production_url,
                    "local_repo_path": str(clone_directory),
                    "primary_domains": primary_domains,
                },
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
                "Business website deployment is completed successfully and is live."
            )
            db.commit()

            # Flush live logs and archive them to DB record

            all_logs = flush_deployment_logs(str(deployment_history.id))
            deployment_history.runtime_metadata["deployment_logs"] = all_logs
            db.add(website)
            db.add(deployment_history)
            db.commit()

            return deployment

        except Exception as exc:
            # Handle rollback/cleanup
            log_step(f"CRITICAL ERROR encountered: {exc}")
            if process_name:
                log_step(f"Cleaning up PM2 process {process_name}...")
                try:
                    PM2Service.stop_and_delete(process_name)
                except Exception:
                    pass
                    
            metadata = deployment.metadata_json or {}
            metadata["deployment_logs"] = logs
            metadata["provisioning_failed"] = True
            
            deployment = _update_deployment(
                db,
                deployment,
                status="failed",
                last_error=str(exc),
                metadata=metadata,
                message=str(exc),
            )
            platform_repository.create_audit_event(
                db,
                tenant_id=str(tenant.id),
                actor_user_id=actor_user_id,
                action="platform.website.provisioning.failed",
                subject_type="tenant",
                subject_id=str(tenant.id),
                metadata_json={
                    "slug": tenant.slug,
                    "error": str(exc),
                },
            )
            
            # Update new TenantWebsiteModel and transition state machine to FAILED
            try:
                if website.status != "active":
                    website.status = "failed"
                    db.add(website)
                state_machine.fail(str(exc))
            except Exception:
                pass
            # Flush live logs and archive to failed DB record
            all_logs = flush_deployment_logs(str(deployment_history.id))
            deployment_history.runtime_metadata["deployment_logs"] = all_logs
            db.add(deployment_history)
            db.commit()
            raise WebsiteProvisioningError(str(exc)) from exc
