"""
GitHub Self-Learning Engine
Crawls GitHub repositories and feeds knowledge to AI agents via ChromaDB.
"""

import os
import time
import base64
import json
import hashlib
from datetime import datetime
import requests
from typing import Optional
from urllib.parse import quote
from langchain_text_splitters import RecursiveCharacterTextSplitter, Language
from app.modules.ai_dashboard.services.ai_council.knowledge import AgencyKnowledge

# ── Agent Routing Rules ──

AGENT_ROUTES = {
    # Extensions → agent name
    "veda": {
        "extensions": [".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".go", ".rs", ".rb", ".php"],
        "paths": ["src/", "lib/", "app/", "server/", "api/", "utils/"],
    },
    "chitra": {
        "extensions": [".css", ".scss", ".sass", ".less", ".svg", ".figma"],
        "paths": ["styles/", "css/", "design/", "theme/", "ui/"],
    },
    "kalpa": {
        "extensions": [".md", ".txt", ".rst", ".doc"],
        "paths": ["docs/", "wiki/", "plans/", "business/"],
        "filenames": ["README", "CONTRIBUTING", "CHANGELOG", "LICENSE"],
    },
    "drishti": {
        "extensions": [".test.js", ".spec.js", ".test.ts", ".spec.ts", ".test.py"],
        "paths": ["test/", "tests/", "spec/", "__tests__/", "qa/", "e2e/"],
        "filenames": ["pytest", "jest.config", "cypress"],
    },
    "maya": {
        "extensions": [".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".mp4"],
        "paths": ["images/", "assets/", "media/", "public/img", "static/"],
    },
}

# Files/dirs to always skip
SKIP_PATTERNS = [
    "node_modules/", "__pycache__/", ".git/", "venv/", "dist/", "build/",
    ".next/", ".nuxt/", ".cache/", "vendor/", "coverage/", ".env",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    ".min.js", ".min.css", ".map",
]

# Max file size to process (500KB)
MAX_FILE_SIZE = 500_000

# Persistence file for watched repos
WATCH_FILE = "./data/watched_repos.json"
HISTORY_FILE = "./data/learning_history.json"


class GitHubLearner:
    """
    Actively crawls GitHub repos and feeds knowledge to agents.
    """

    def __init__(self, token: Optional[str] = None):
        self.token = token or os.getenv("GITHUB_TOKEN", "")
        self._brain = None  # Lazy — only created when first write happens (needs OPENAI_API_KEY)
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"
        self.last_error = ""
        # Progress tracking
        self.progress = {}
        self.cancelled_tasks = set()
        # Load persisted data
        self.watched_repos = self._load_watched_repos()
        self.history = self._load_history()

    @property
    def brain(self):
        """Lazily create AgencyKnowledge so OpenAIEmbeddings only inits when needed."""
        if self._brain is None:
            self._brain = AgencyKnowledge()
        return self._brain

    def _api_get(self, url: str, accept: Optional[str] = None):
        """Makes an authenticated GitHub API request with rate-limit handling."""
        headers = {**self.headers}
        if accept:
            headers["Accept"] = accept
        response = requests.get(url, headers=headers, timeout=25)

        # Handle rate limiting
        if response.status_code == 403:
            remaining = int(response.headers.get("X-RateLimit-Remaining", 1))
            if remaining == 0:
                reset_time = int(response.headers.get("X-RateLimit-Reset", 0))
                sleep_for = max(reset_time - int(time.time()), 1)
                print(f"⏳ Rate limited. Sleeping {sleep_for}s...")
                time.sleep(min(sleep_for, 60))  # Max 60s wait
                return self._api_get(url, accept)  # Retry

        return response

    def _response_detail(self, response: requests.Response) -> str:
        try:
            payload = response.json()
            message = str(payload.get("message") or "").strip()
            errors = payload.get("errors")
            if isinstance(errors, list) and errors:
                error_bits = []
                for item in errors:
                    if isinstance(item, dict):
                        code = str(item.get("code") or "").strip()
                        field = str(item.get("field") or "").strip()
                        msg = str(item.get("message") or "").strip()
                        fragment = " ".join(bit for bit in [field, code, msg] if bit).strip()
                        if fragment:
                            error_bits.append(fragment)
                if error_bits:
                    message = f"{message} ({'; '.join(error_bits)})".strip()
            if message:
                return message
        except Exception:
            pass
        body = str(response.text or "").strip()
        if body:
            return body[:240]
        return f"HTTP {response.status_code}"

    def _format_api_error(self, context: str, response: requests.Response) -> str:
        return f"{context} failed ({response.status_code}): {self._response_detail(response)}"

    def _extract_tree_files(self, response: requests.Response) -> list:
        tree = response.json().get("tree", [])
        files = []
        for item in tree:
            if item.get("type") != "blob":
                continue
            path = str(item.get("path") or "")
            if not path:
                continue
            if any(skip in path for skip in SKIP_PATTERNS):
                continue
            size = item.get("size", 0)
            if size > MAX_FILE_SIZE:
                continue
            files.append({"path": path, "size": size, "sha": item.get("sha")})
        return files

    def _fetch_tree_for_ref(self, repo: str, ref: str) -> list:
        encoded_ref = quote(str(ref or "").strip(), safe="")
        if not encoded_ref:
            return []

        # Fast path: try direct tree API with ref.
        resp = self._api_get(
            f"https://api.github.com/repos/{repo}/git/trees/{encoded_ref}?recursive=1"
        )
        if resp.status_code == 200:
            return self._extract_tree_files(resp)

        # Fallback path: branch ref -> commit sha -> tree sha.
        branch_resp = self._api_get(
            f"https://api.github.com/repos/{repo}/branches/{encoded_ref}"
        )
        if branch_resp.status_code != 200:
            self.last_error = self._format_api_error(f"GitHub branch lookup '{repo}@{ref}'", branch_resp)
            return []

        commit_sha = str(branch_resp.json().get("commit", {}).get("sha") or "").strip()
        if not commit_sha:
            self.last_error = f"GitHub branch lookup '{repo}@{ref}' returned no commit SHA."
            return []

        commit_resp = self._api_get(
            f"https://api.github.com/repos/{repo}/git/commits/{commit_sha}"
        )
        if commit_resp.status_code != 200:
            self.last_error = self._format_api_error(f"GitHub commit lookup '{repo}@{ref}'", commit_resp)
            return []

        tree_sha = str(commit_resp.json().get("tree", {}).get("sha") or "").strip()
        if not tree_sha:
            self.last_error = f"GitHub commit '{commit_sha[:12]}' has no tree SHA."
            return []

        tree_resp = self._api_get(
            f"https://api.github.com/repos/{repo}/git/trees/{quote(tree_sha, safe='')}?recursive=1"
        )
        if tree_resp.status_code != 200:
            self.last_error = self._format_api_error(f"GitHub tree lookup '{repo}@{ref}'", tree_resp)
            return []
        return self._extract_tree_files(tree_resp)

    # ... (rest of the file until learn_repo) ...

    def _load_history(self):
        if os.path.exists(HISTORY_FILE):
            try:
                with open(HISTORY_FILE, "r") as f:
                    return json.load(f)
            except Exception:
                return []
        return []

    def _save_history(self):
        os.makedirs(os.path.dirname(HISTORY_FILE), exist_ok=True)
        try:
            with open(HISTORY_FILE, "w") as f:
                json.dump(self.history, f, indent=2)
        except Exception as e:
            print(f"❌ Failed to save history: {e}")

    def get_history(self):
        return self.history

    def learn_repo(
        self,
        repo: str,
        branch: str = "main",
        agents: Optional[list] = None,
        task_id: str = "default",
        tenant_id: Optional[str] = None,
        source_id: Optional[str] = None,
    ) -> dict:
        """
        The main entry point. Crawls a repo and teaches the agents.
        Also AUTO-WATCHES the repo for future updates.

        Args:
            repo: Full repo name e.g. "helloupendra/kalpa"
            branch: Branch to crawl (default: main)
            agents: Optional filter — only teach these agents
            task_id: Unique ID for progress tracking
            tenant_id: Optional tenant scope for business-owner training
        """
        # Auto-watch this repo
        self.watch_repo(repo, branch)
        self.last_error = ""

        selected_agents = [
            str(agent).strip().lower()
            for agent in (agents or [])
            if str(agent).strip()
        ]
        # UI connects one GitHub node to one agent. If exactly one is provided,
        # train that agent directly (including custom agents).
        force_target_agent = selected_agents[0] if len(selected_agents) == 1 else None

        # Clear cancelled state if reusing ID
        if task_id in self.cancelled_tasks:
            self.cancelled_tasks.remove(task_id)

        self.progress[task_id] = {
            "status": "starting",
            "repo": repo,
            "total_files": 0,
            "processed": 0,
            "skipped": 0,
            "errors": 0,
            "memories_created": 0,
            "agent_breakdown": {},
            "selected_agents": selected_agents,
            "eligible_files": 0,
            "ingested_files": 0,
            "current_file": "",
            "start_time": time.time(),
            "scanned_files": 0,
            "queued_files": 0,
            "tenant_id": tenant_id,
            "source_id": source_id,
            "elapsed_seconds": 0.0,
            "indexed_files": [],
            "manifest_truncated": False,
        }

        try:
            # 1. Fetch file tree
            self.progress[task_id]["status"] = "fetching_tree"
            files = self._fetch_tree(repo, branch)
            if not files:
                self.progress[task_id]["status"] = "error"
                self.progress[task_id]["error"] = self.last_error or "Could not fetch repo tree. Check repo name and branch."
                return self.progress[task_id]

            self.progress[task_id]["scanned_files"] = len(files)

            # Build actual training queue so progress reflects real ingestion work.
            queue = []
            for file_info in files:
                path = file_info["path"]
                routed_agent = self._route_to_agent(path)
                agent = force_target_agent or routed_agent

                if selected_agents and not force_target_agent and routed_agent not in selected_agents:
                    continue

                if routed_agent == "maya" and agent != "maya":
                    continue

                queue.append(
                    {
                        "path": path,
                        "routed_agent": routed_agent,
                        "agent": agent,
                    }
                )

            self.progress[task_id]["queued_files"] = len(queue)
            self.progress[task_id]["total_files"] = len(queue)

            if not queue:
                self.progress[task_id]["status"] = "error"
                self.progress[task_id]["error"] = (
                    "No trainable files found for this repo/agent filter."
                )
                return self.progress[task_id]

            self.progress[task_id]["status"] = "learning"

            # 2. Process each file
            for i, file_info in enumerate(queue):
                path = file_info["path"]
                routed_agent = file_info["routed_agent"]
                agent = file_info["agent"]
                self.progress[task_id]["current_file"] = path
                self.progress[task_id]["processed"] = i + 1

                if task_id in self.cancelled_tasks:
                    self.progress[task_id]["status"] = "cancelled"
                    self.progress[task_id]["error"] = "Training stopped by user."
                    self.progress[task_id]["elapsed_seconds"] = round(
                        time.time() - self.progress[task_id]["start_time"], 2
                    )
                    return self.progress[task_id]

                # Route media as metadata only for Maya.
                # If training a non-Maya target, skip media files.
                if routed_agent == "maya":
                    doc_id = (
                        f"{source_id}_{hashlib.sha1(path.encode('utf-8')).hexdigest()[:12]}"
                        if source_id
                        else None
                    )
                    self.brain.learn_new_memory(
                        content=f"ASSET: {path} (from repo {repo})",
                        source=f"github:{repo}/{path}",
                        agent_name="maya",
                        tenant_id=tenant_id,
                        source_id=source_id,
                        document_id=doc_id,
                    )
                    self.progress[task_id]["memories_created"] += 1
                    self.progress[task_id]["eligible_files"] += 1
                    self.progress[task_id]["ingested_files"] += 1
                    self.progress[task_id]["agent_breakdown"]["maya"] = \
                        self.progress[task_id]["agent_breakdown"].get("maya", 0) + 1
                    manifest = self.progress[task_id].get("indexed_files")
                    if isinstance(manifest, list):
                        if len(manifest) < 5000:
                            manifest.append(
                                {
                                    "path": path,
                                    "chunks": 1,
                                    "preview": "Asset metadata entry",
                                }
                            )
                        else:
                            self.progress[task_id]["manifest_truncated"] = True
                    continue

                self.progress[task_id]["eligible_files"] += 1

                # Fetch file content
                content = self._fetch_file_content(repo, path)
                if not content or len(content.strip()) < 20:
                    self.progress[task_id]["skipped"] += 1
                    continue

                # Chunk and teach
                try:
                    chunks = self._chunk_content(content, path)
                    doc_id = (
                        f"{source_id}_{hashlib.sha1(path.encode('utf-8')).hexdigest()[:12]}"
                        if source_id
                        else None
                    )
                    for chunk in chunks:
                        if task_id in self.cancelled_tasks:
                            self.progress[task_id]["status"] = "cancelled"
                            self.progress[task_id]["error"] = "Training stopped by user."
                            self.progress[task_id]["elapsed_seconds"] = round(
                                time.time() - self.progress[task_id]["start_time"], 2
                            )
                            self.progress[task_id]["current_file"] = ""
                            return self.progress[task_id]
                        # Prefix with context
                        enriched = f"FILE: {path}\nREPO: {repo}\n\n{chunk}"
                        self.brain.learn_new_memory(
                            content=enriched,
                            source=f"github:{repo}/{path}",
                            agent_name=agent,
                            tenant_id=tenant_id,
                            source_id=source_id,
                            document_id=doc_id,
                        )
                        self.progress[task_id]["memories_created"] += 1

                    if chunks:
                        self.progress[task_id]["ingested_files"] += 1
                        preview = " ".join(str(chunks[0] or "").strip().split())
                        if len(preview) > 360:
                            preview = f"{preview[:357]}..."
                        manifest = self.progress[task_id].get("indexed_files")
                        if isinstance(manifest, list):
                            if len(manifest) < 5000:
                                manifest.append(
                                    {
                                        "path": path,
                                        "chunks": len(chunks),
                                        "preview": preview,
                                    }
                                )
                            else:
                                self.progress[task_id]["manifest_truncated"] = True
                    else:
                        self.progress[task_id]["skipped"] += 1

                    self.progress[task_id]["agent_breakdown"][agent] = \
                        self.progress[task_id]["agent_breakdown"].get(agent, 0) + len(chunks)

                except Exception as e:
                    error_msg = str(e)
                    self.progress[task_id]["errors"] += 1
                    print(f"❌ Error processing {path}: {error_msg}")

                    lowered = error_msg.lower()
                    if ("invalid_api_key" in lowered) or ("401" in lowered and "api" in lowered):
                        self.progress[task_id]["status"] = "error"
                        self.progress[task_id]["error"] = "Invalid OpenAI API Key inside .env"
                        self.progress[task_id]["elapsed_seconds"] = round(
                            time.time() - self.progress[task_id]["start_time"], 2
                        )
                        return self.progress[task_id]

            self.progress[task_id]["elapsed_seconds"] = round(
                time.time() - self.progress[task_id]["start_time"], 2
            )
            self.progress[task_id]["current_file"] = ""

            # 3. Final status
            if self.progress[task_id]["memories_created"] <= 0:
                self.progress[task_id]["status"] = "error"
                self.progress[task_id]["error"] = (
                    "Learning finished without ingesting any content. "
                    "Check repository permissions, file types, and OPENAI_API_KEY."
                )
                return self.progress[task_id]

            self.progress[task_id]["status"] = "complete"
            self.progress[task_id]["current_file"] = ""
            
            # Save to History
            history_entry = {
                "task_id": task_id,
                "repo": repo,
                "branch": branch,
                "timestamp": datetime.now().isoformat(),
                "total_files": self.progress[task_id]["total_files"],
                "processed": self.progress[task_id]["processed"],
                "memories_created": self.progress[task_id]["memories_created"],
                "skipped": self.progress[task_id]["skipped"],
                "errors": self.progress[task_id]["errors"],
                "eligible_files": self.progress[task_id]["eligible_files"],
                "ingested_files": self.progress[task_id]["ingested_files"],
                "agents": self.progress[task_id]["agent_breakdown"],
                "status": "complete",
                "tenant_id": tenant_id,
                "elapsed_seconds": self.progress[task_id]["elapsed_seconds"],
            }
            self.history.insert(0, history_entry)
            self._save_history()
            
            # Update watch status
            self.watched_repos[repo]["last_synced"] = time.time()
            # Find the latest commit SHA for this repo to avoid immediate re-sync
            try:
                 commits_resp = self._api_get(f"https://api.github.com/repos/{repo}/commits/{branch}")
                 if commits_resp.status_code == 200:
                     self.watched_repos[repo]["last_sha"] = commits_resp.json()["sha"]
                     self._save_watched_repos()
            except Exception: pass
            
            return self.progress[task_id]

        except Exception as e:
            self.progress[task_id]["status"] = "error"
            self.progress[task_id]["error"] = str(e)
            self.progress[task_id]["elapsed_seconds"] = round(
                time.time() - self.progress[task_id]["start_time"], 2
            )
            print(f"❌ Critical Error: {e}")
            return self.progress[task_id]

    def get_progress(self, task_id: str = "default") -> dict:
        """Get the current progress of a learning task."""
        return self.progress.get(task_id, {"status": "not_found"})

    def stop_task(self, task_id: str) -> bool:
        """Flags a task for cancellation on its next file iteration."""
        if task_id in self.progress and self.progress[task_id]["status"] not in ["complete", "error", "cancelled"]:
            self.cancelled_tasks.add(task_id)
            return True
        return False

    # ══════════════════════════════════════════════
    # REPO DISCOVERY
    # ══════════════════════════════════════════════

    def list_repos(self, sort: str = "updated", per_page: int = 30) -> list:
        """List all repos accessible to the authenticated user."""
        if not self.token:
            return {"error": "GITHUB_TOKEN not configured in .env"}

        repos = []
        page = 1
        while True:
            resp = self._api_get(
                f"https://api.github.com/user/repos?sort={sort}&per_page={per_page}&page={page}"
            )
            if resp.status_code != 200:
                return {"error": f"GitHub API error: {resp.status_code}", "detail": resp.json().get("message", "")}

            batch = resp.json()
            if not batch:
                break

            for r in batch:
                repos.append({
                    "full_name": r["full_name"], # owner/repo
                    "name": r["name"],
                    "description": r.get("description", ""),
                    "language": r.get("language", "Unknown"),
                    "stars": r.get("stargazers_count", 0),
                    "forks": r.get("forks_count", 0),
                    "updated_at": r.get("updated_at", ""),
                    "private": r.get("private", False),
                    "default_branch": r.get("default_branch", "main"),
                    "size": r.get("size", 0),  # in KB
                    "html_url": r.get("html_url", ""),
                    # Add watch status
                    "is_watched": r["full_name"] in self.watched_repos,
                    "last_synced": self.watched_repos.get(r["full_name"], {}).get("last_synced", None)
                })
            page += 1
            if len(batch) < per_page:
                break

        return repos

    def validate_token(self) -> dict:
        """Check if the token is valid and return user info."""
        if not self.token:
            return {"valid": False, "error": "No token configured"}

        resp = self._api_get("https://api.github.com/user")
        if resp.status_code == 200:
            user = resp.json()
            return {
                "valid": True,
                "username": user.get("login"),
                "name": user.get("name"),
                "avatar": user.get("avatar_url"),
                "repos_count": user.get("public_repos", 0),
            }
        return {"valid": False, "error": resp.json().get("message", "Invalid token")}

    # ══════════════════════════════════════════════
    # CONTINUOUS LEARNING (WATCH & SYNC)
    # ══════════════════════════════════════════════

    def _load_watched_repos(self):
        if os.path.exists(WATCH_FILE):
            try:
                with open(WATCH_FILE, "r") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save_watched_repos(self):
        os.makedirs(os.path.dirname(WATCH_FILE), exist_ok=True)
        with open(WATCH_FILE, "w") as f:
            json.dump(self.watched_repos, f, indent=2)

    def watch_repo(self, repo: str, branch: str = "main"):
        """Add a repo to the watch list."""
        if repo not in self.watched_repos:
            # We don't save SHA yet, will be fetched on first sync
            self.watched_repos[repo] = {
                "branch": branch,
                "last_sha": None,
                "last_synced": None
            }
            self._save_watched_repos()
            return True
        return False

    def unwatch_repo(self, repo: str):
        """Remove a repo from the watch list."""
        if repo in self.watched_repos:
            del self.watched_repos[repo]
            self._save_watched_repos()
            return True
        return False

    def list_watched(self):
        return self.watched_repos

    def check_for_updates(self):
        """
        Polls all watched repos for new commits.
        Returns list of updated repos.
        """
        updates = []
        for repo_name, data in self.watched_repos.items():
            branch = data.get("branch", "main")
            last_sha = data.get("last_sha")
            
            # 1. Get latest commit SHA
            resp = self._api_get(f"https://api.github.com/repos/{repo_name}/commits/{branch}")
            if resp.status_code != 200:
                print(f"⚠️ Could not fetch commit for {repo_name}: {resp.status_code}")
                continue
            
            commit = resp.json()
            current_sha = commit["sha"]
            
            # 2. Compare SHA
            if current_sha != last_sha:
                print(f"🚀 New update detected for {repo_name}: {current_sha[:7]}")
                
                # Fetch Diff and Learn
                commit_message = commit.get("commit", {}).get("message", "")
                author = commit.get("commit", {}).get("author", {}).get("name", "Unknown")
                
                self._learn_commit_diff(repo_name, current_sha, author, commit_message)
                
                # Update State
                self.watched_repos[repo_name]["last_sha"] = current_sha
                self.watched_repos[repo_name]["last_synced"] = time.time()
                self._save_watched_repos()
                updates.append(repo_name)
        
        return updates

    def _learn_commit_diff(self, repo: str, sha: str, author: str, message: str):
        """Fetches the diff for a specific commit and teaches agents."""
        diff_resp = self._api_get(
            f"https://api.github.com/repos/{repo}/commits/{sha}",
            accept="application/vnd.github.v3.diff"
        )
        
        if diff_resp.status_code == 200:
            diff_content = diff_resp.text
            
            learning_material = f"""
UPDATE FROM: {repo} (Auto-Sync)
AUTHOR: {author}
COMMIT: {message}
CHANGES (DIFF):
{diff_content[:15000]} # Limit size
            """
            
            # Veda (Architect) learns all code changes
            self.brain.learn_new_memory(
                content=learning_material,
                source=f"github:{repo}/commit/{sha[:7]}",
                agent_name="veda"
            )
            
            # Also notify Kalpa (Analyst) about the update
            self.brain.learn_new_memory(
                content=f"Repo {repo} updated by {author}. Message: {message}",
                source=f"github:{repo}/commit/{sha[:7]}",
                agent_name="kalpa"
            )
            print(f"🧠 Learned update for {repo} ({sha[:7]})")

    # ══════════════════════════════════════════════
    # FILE TREE CRAWLER
    # ══════════════════════════════════════════════

    def _fetch_tree(self, repo: str, branch: str = "main") -> list:
        """Fetch the entire file tree of a repo recursively."""
        self.last_error = ""
        repo_name = str(repo or "").strip().strip("/")
        branch_name = str(branch or "main").strip() or "main"
        if branch_name.startswith("refs/heads/"):
            branch_name = branch_name.split("refs/heads/", 1)[1] or "main"

        files = self._fetch_tree_for_ref(repo_name, branch_name)
        if files:
            return files

        # If requested branch fails, retry with default branch for resilience.
        repo_resp = self._api_get(f"https://api.github.com/repos/{repo_name}")
        if repo_resp.status_code == 200:
            default_branch = str(repo_resp.json().get("default_branch") or "").strip()
            if default_branch and default_branch != branch_name:
                fallback_files = self._fetch_tree_for_ref(repo_name, default_branch)
                if fallback_files:
                    self.last_error = ""
                    return fallback_files
        else:
            self.last_error = self._format_api_error(f"GitHub repo lookup '{repo_name}'", repo_resp)

        if not self.last_error:
            self.last_error = f"Could not fetch repo tree for {repo_name}@{branch_name}."
        return []

    def _fetch_file_content(self, repo: str, path: str) -> Optional[str]:
        """Fetch and decode a single file's content."""
        resp = self._api_get(
            f"https://api.github.com/repos/{repo}/contents/{path}"
        )
        if resp.status_code != 200:
            return None

        data = resp.json()
        content = data.get("content", "")
        encoding = data.get("encoding", "")

        if encoding == "base64":
            try:
                return base64.b64decode(content).decode("utf-8", errors="replace")
            except Exception:
                return None
        return content

    # ══════════════════════════════════════════════
    # SMART AGENT ROUTING
    # ══════════════════════════════════════════════

    def _route_to_agent(self, file_path: str) -> str:
        """Determines which agent should learn a file based on path/extension."""
        path_lower = file_path.lower()
        basename = os.path.basename(path_lower)

        # 1. Check Drishti first (test files have priority)
        drishti_rules = AGENT_ROUTES["drishti"]
        for ext in drishti_rules["extensions"]:
            if path_lower.endswith(ext):
                return "drishti"
        for p in drishti_rules["paths"]:
            if p in path_lower:
                return "drishti"
        for fn in drishti_rules.get("filenames", []):
            if fn.lower() in basename:
                return "drishti"

        # 2. Check Maya (binary/media — we skip content, learn metadata only)
        for ext in AGENT_ROUTES["maya"]["extensions"]:
            if path_lower.endswith(ext):
                return "maya"
        for p in AGENT_ROUTES["maya"]["paths"]:
            if p in path_lower:
                return "maya"

        # 3. Check Kalpa (docs/README)
        kalpa_rules = AGENT_ROUTES["kalpa"]
        for fn in kalpa_rules.get("filenames", []):
            if fn.lower() in basename:
                return "kalpa"
        for ext in kalpa_rules["extensions"]:
            if path_lower.endswith(ext):
                return "kalpa"
        for p in kalpa_rules["paths"]:
            if p in path_lower:
                return "kalpa"

        # 4. Check Chitra (styling)
        for ext in AGENT_ROUTES["chitra"]["extensions"]:
            if path_lower.endswith(ext):
                return "chitra"
        for p in AGENT_ROUTES["chitra"]["paths"]:
            if p in path_lower:
                return "chitra"

        # 5. Default to Veda (code)
        for ext in AGENT_ROUTES["veda"]["extensions"]:
            if path_lower.endswith(ext):
                return "veda"

        # 6. Unknown → Veda as fallback
        return "veda"

    # ══════════════════════════════════════════════
    # CHUNKING
    # ══════════════════════════════════════════════

    def _chunk_content(self, content: str, file_path: str) -> list[str]:
        """Split content into digestible chunks based on file type."""
        ext = os.path.splitext(file_path)[1].lower()

        if ext in [".py"]:
            splitter = RecursiveCharacterTextSplitter.from_language(
                Language.PYTHON, chunk_size=2000, chunk_overlap=200
            )
        elif ext in [".js", ".jsx", ".ts", ".tsx"]:
            splitter = RecursiveCharacterTextSplitter.from_language(
                Language.JS, chunk_size=2000, chunk_overlap=200
            )
        elif ext in [".md", ".rst"]:
            splitter = RecursiveCharacterTextSplitter.from_language(
                Language.MARKDOWN, chunk_size=1500, chunk_overlap=150
            )
        elif ext in [".css", ".scss"]:
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=1500, chunk_overlap=100,
                separators=["\n\n", "\n}", "\n", " "]
            )
        else:
            splitter = RecursiveCharacterTextSplitter(
                chunk_size=1000, chunk_overlap=100
            )

        chunks = splitter.split_text(content)
        return chunks

    # ══════════════════════════════════════════════
    # MAIN LEARNING ENGINE
    # ══════════════════════════════════════════════
