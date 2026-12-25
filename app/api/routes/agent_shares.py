"""Private creation and management with a separate anonymous capability read."""
from datetime import UTC, datetime
from hashlib import sha256

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response

from app.api.routes.scoped_contract import ScopedRoute
from app.core.config import get_settings
from app.core.security import get_current_session
from app.db.mongo import get_runtime_mongo_database
from app.db.redis import get_redis_client
from app.db.session import get_db_session
from app.repositories.agent_shares import Shares
from app.schemas.agent_shares import CreateShare, Created, PublicShare, ShareList
from app.services.agent_shares import ShareService


class ShareRoute(ScopedRoute):
    contract = "agent.shares.v1"


def throttle(request: Request, settings=Depends(get_settings)):
    # Fixed window per source and method, shared by workers. Ignore caller-supplied forwarding headers.
    peer = request.client.host if request.client else "unknown"
    bucket = int(datetime.now(UTC).timestamp()) // 60
    key = f"shares:v1:{request.method}:{bucket}:{sha256(peer.encode()).hexdigest()}"
    pipe = get_redis_client(settings.ops_redis_url).pipeline(transaction=True)
    count, _ = pipe.incr(key).expire(key, 120).execute()
    if count > (10 if request.method == "POST" else 90):
        raise HTTPException(429, "Too many requests. Try again later.")


router = APIRouter(tags=["Agent shares v1"], route_class=ShareRoute, dependencies=[Depends(throttle)])


def service(db=Depends(get_db_session), settings=Depends(get_settings)):
    return ShareService(db, Shares(get_runtime_mongo_database(settings)), settings)


@router.post("/agent/shares", status_code=201, response_model=Created)
def create(payload: CreateShare, session=Depends(get_current_session), api=Depends(service),
           key: str = Header(alias="Idempotency-Key", pattern=r"^[!-~]{8,120}$")):
    return api.create(session, payload, key)


@router.get("/agent/shares", response_model=ShareList)
def owned(session=Depends(get_current_session), api=Depends(service)):
    return api.list(session)


@router.delete("/agent/shares/{id}", status_code=204)
def revoke(id: str, session=Depends(get_current_session), api=Depends(service)):
    api.revoke(session, id)
    return Response(status_code=204)


@router.get("/public/agent/shares/{token}", response_model=PublicShare)
def read(token: str, request: Request, api=Depends(service)):
    return api.read(getattr(request.state, "share_capability", token))


async def hide_share_token(request: Request, call_next):
    """Redact the path in the shared ASGI scope before request and access logging."""
    prefix = "/public/agent/shares/"
    path = request.scope["path"]
    if prefix in path:
        base, _, token = path.partition(prefix)
        request.state.share_capability = token
        path = base + prefix + "redacted"
        request.scope.update(path=path, raw_path=path.encode(), query_string=b"")
    return await call_next(request)
