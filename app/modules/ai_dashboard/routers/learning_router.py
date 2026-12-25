"""
Continuous Learning API
Handles GitHub webhooks for passive learning and active repo crawling.
"""

import os
import uuid
import requests
from fastapi import APIRouter, Request, BackgroundTasks, Depends
from pydantic import BaseModel
from typing import Optional
import asyncio
from app.modules.ai_dashboard.services.ai_council.knowledge import AgencyKnowledge
from app.modules.ai_dashboard.services.github_learner import GitHubLearner
from app.modules.ai_dashboard.services.kalpa_auth import verify_token, verify_token_claims

router = APIRouter()

# Lazy: AgencyKnowledge constructor creates OpenAIEmbeddings internally,
# so defer creation until first use (after dotenv loads OPENAI_API_KEY)
_brain = None
def get_brain():
    global _brain
    if _brain is None:
        _brain = AgencyKnowledge()
    return _brain

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
ENABLE_GITHUB_AUTO_SYNC = os.getenv("ENABLE_GITHUB_AUTO_SYNC", "false").strip().lower() in {"1", "true", "yes", "on"}

# Shared learner instance — lazy to avoid OpenAI init at import time
_learner = None
def get_learner():
    global _learner
    if _learner is None:
        _learner = GitHubLearner()
    return _learner


# ── Schemas ──

class LearnRepoRequest(BaseModel):
    repo: str                           # e.g. "helloupendra/kalpa"
    branch: Optional[str] = "main"
    agents: Optional[list] = None       # Filter: ["veda", "chitra"] or None for all

class WatchRepoRequest(BaseModel):
    repo: str
    branch: Optional[str] = "main"

# ══════════════════════════════════════════════
# GITHUB SELF-LEARNING ENDPOINTS
# ══════════════════════════════════════════════

@router.on_event("startup")
async def start_polling():
    """Start auto-sync only when explicitly enabled via env."""
    if not ENABLE_GITHUB_AUTO_SYNC:
        print("ℹ️ GitHub Auto-Sync is disabled (set ENABLE_GITHUB_AUTO_SYNC=true to enable).")
        return
    import asyncio
    asyncio.create_task(run_auto_sync())

async def run_auto_sync():
    """Polls watched repos every 5 minutes."""
    while True:
        try:
            # print("🔄 Auto-Sync: Checking for updates...")
            updates = get_learner().check_for_updates()
            if updates:
                print(f"✅ Auto-Sync: Updated {len(updates)} repos: {updates}")
        except Exception as e:
            print(f"❌ Auto-Sync Error: {e}")
        
        await asyncio.sleep(300) # 5 minutes

@router.get("/github-token-status")
async def github_token_status(username: str = Depends(verify_token)):
    """Check if GitHub token is configured and valid."""
    result = get_learner().validate_token()
    return result

@router.get("/github-repos")
async def github_repos():
    """List all repositories accessible to the server's GitHub token. Public — token is server-side."""
    repos = get_learner().list_repos()
    if isinstance(repos, dict) and "error" in repos:
        return {"error": repos["error"], "repos": []}
    return {"repos": repos, "count": len(repos)}

@router.get("/github-watched")
async def github_watched(username: str = Depends(verify_token)):
    """List all watched repositories."""
    return {"watched": get_learner().list_watched()}

@router.get("/github-history")
async def github_history(username: str = Depends(verify_token)):
    """List past learning sessions."""
    return {"history": get_learner().get_history()}

@router.post("/github-watch")
async def github_watch(request: WatchRepoRequest, username: str = Depends(verify_token)):
    """Add a repository to the watch list."""
    success = get_learner().watch_repo(request.repo, request.branch)
    return {"status": "watched" if success else "already_watched", "repo": request.repo}

@router.post("/github-unwatch")
async def github_unwatch(request: WatchRepoRequest, username: str = Depends(verify_token)):
    """Remove a repository from the watch list."""
    success = get_learner().unwatch_repo(request.repo)
    return {"status": "unwatched" if success else "not_found", "repo": request.repo}

@router.post("/github-learn")
async def github_learn(
    request: LearnRepoRequest,
    background_tasks: BackgroundTasks,
    auth_context: dict = Depends(verify_token_claims),
):
    """Start learning from a GitHub repository (runs in background)."""
    task_id = str(uuid.uuid4())[:8]
    tenant_id = auth_context.get("tenant_id") if auth_context.get("role") == "business_admin" else None

    # Run learning in background so API returns immediately
    background_tasks.add_task(
        get_learner().learn_repo,
        repo=request.repo,
        branch=request.branch,
        agents=request.agents,
        task_id=task_id,
        tenant_id=tenant_id,
    )

    return {
        "task_id": task_id,
        "status": "started",
        "repo": request.repo,
        "tenant_id": tenant_id,
        "message": f"🧠 Learning from {request.repo} has started!"
    }

@router.get("/github-status/{task_id}")
async def github_status(task_id: str, auth_context: dict = Depends(verify_token_claims)):
    """Check the progress of a learning task."""
    progress = get_learner().get_progress(task_id)
    if progress.get("status") != "not_found" and auth_context.get("role") == "business_admin":
        if progress.get("tenant_id") != auth_context.get("tenant_id"):
            return {"status": "not_found"}
    return progress

@router.get("/github-status")
async def github_status_all(auth_context: dict = Depends(verify_token_claims)):
    """List all learning tasks and their progress."""
    if auth_context.get("role") == "business_admin":
        tenant_id = auth_context.get("tenant_id")
        tasks = {
            task_id: task
            for task_id, task in get_learner().progress.items()
            if task.get("tenant_id") == tenant_id
        }
        return {"tasks": tasks}
    return {"tasks": get_learner().progress}

@router.post("/github-stop/{task_id}")
async def github_stop(task_id: str, auth_context: dict = Depends(verify_token_claims)):
    """Stop an active learning task."""
    progress = get_learner().get_progress(task_id)
    if progress.get("status") != "not_found" and auth_context.get("role") == "business_admin":
        if progress.get("tenant_id") != auth_context.get("tenant_id"):
            return {"status": "not_found", "task_id": task_id}
    success = get_learner().stop_task(task_id)
    return {"status": "stopped" if success else "not_found", "task_id": task_id}


# ══════════════════════════════════════════════
# GITHUB WEBHOOK (Passive Learning)
# ══════════════════════════════════════════════

def fetch_commit_diff(url_api):
    """Fetches the actual code changes (diff) from GitHub."""
    headers = {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github.v3.diff"
    }
    response = requests.get(url_api, headers=headers)
    if response.status_code == 200:
        return response.text
    return None


async def process_deep_learning(payload: dict):
    """Background task to process GitHub webhook push events."""
    commits = payload.get("commits", [])
    repo_full_name = payload.get("repository", {}).get("full_name", "")

    for commit in commits:
        commit_id = commit["id"]
        author = commit["author"]["name"]
        message = commit["message"]

        # Construct API URL for this commit
        commit_url = f"https://api.github.com/repos/{repo_full_name}/commits/{commit_id}"

        # Get the actual code changes
        diff_content = fetch_commit_diff(commit_url)

        if diff_content:
            learning_material = f"""
AUTHOR: {author}
COMMIT MESSAGE: {message}
CODE CHANGES (DIFF):
{diff_content[:8000]}
            """

            get_brain().learn_new_memory(
                content=learning_material,
                source=f"Commit {commit_id[:7]}",
                agent_name="veda"
            )
            print(f"🧠 Veda processed code changes for commit {commit_id[:7]}")
        else:
            print(f"⚠️ Could not fetch diff for {commit_id}")


@router.post("/github-webhook")
async def github_webhook(request: Request, background_tasks: BackgroundTasks):
    """Receive GitHub push events and learn from code changes."""
    payload = await request.json()
    background_tasks.add_task(process_deep_learning, payload)
    return {"status": "Deep learning initiated"}
