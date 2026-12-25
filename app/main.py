from contextlib import asynccontextmanager
import os
import re

from fastapi import Depends, FastAPI, HTTPException, Request, Response, staticfiles
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import (
    get_redoc_html,
    get_swagger_ui_html,
    get_swagger_ui_oauth2_redirect_html,
)
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from app.api.router import api_router
from app.core.config import get_settings
from app.core.swagger_auth import (
    create_swagger_session_token,
    swagger_json_auth,
    verify_swagger_session,
)
from app.core.vertical_docs import DOC_GROUPS, documentation_routes
from app.db.migrate_email import migrate_email_schema
from app.db.migrate_identity import migrate_identity_schema
from app.db.migrate_knowledge import migrate_knowledge_schema
from app.db.migrate_provisioning import migrate_provisioning_schema
from app.db.mongo import get_runtime_mongo_database
from app.db.session import clear_db_caches, init_db
from app.logging.audit_queue import audit_batch_queue
from app.logging.logger import log_request_middleware
from app.modules.ai_dashboard.lifecycle import start_ai_dashboard, stop_ai_dashboard
from app.repositories.kcp import ensure_kcp_control_indexes
from app.services.blueprint_v2 import ensure_blueprint_v2_indexes


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()
    skip_startup_migrations = (
        os.getenv("KALP_SKIP_STARTUP_MIGRATIONS", "").lower() == "true"
        or settings.skip_startup_migrations
    )
    if not skip_startup_migrations:
        init_db(settings)
        migrate_identity_schema(settings)
        migrate_provisioning_schema(settings)
        migrate_email_schema(settings)
        migrate_knowledge_schema(settings)
        try:
            ensure_blueprint_v2_indexes(get_runtime_mongo_database(settings))
        except Exception:
            pass
        try:
            ensure_kcp_control_indexes(get_runtime_mongo_database(settings))
        except Exception:
            pass

    audit_batch_queue.start()
    await start_ai_dashboard(
        _,
        skip_mongo_init=(skip_startup_migrations or settings.runtime_doc_store_mode == "memory"),
    )
    try:
        yield
    finally:
        await stop_ai_dashboard(_)
        await audit_batch_queue.stop()
        clear_db_caches()


def create_app() -> FastAPI:
    settings = get_settings()
    public_web_origin = settings.public_web_url.rstrip("/")
    root_web_host = settings.website_root_host or "kalptree.xyz"
    app_subdomain_origin_regex = rf"^https://([a-z0-9-]+\.)*{re.escape(root_web_host)}$"

    application = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://localhost:3001",
            "http://localhost:3002",
            "http://localhost:3003",
            "http://localhost:3005",
            "http://127.0.0.1:3005",
            "http://localhost:5173",
            "http://localhost:5176",
            "http://localhost:5177",
            "http://127.0.0.1:5176",
            "http://127.0.0.1:5177",
            "http://localhost:8081",
            public_web_origin,
        ],
        allow_origin_regex=app_subdomain_origin_regex,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    base_dir = os.path.dirname(os.path.abspath(__file__))
    public_dir = os.path.join(base_dir, "public")
    os.makedirs(public_dir, exist_ok=True)
    application.mount("/public", staticfiles.StaticFiles(directory=public_dir), name="public")
    static_dir = os.path.join(os.path.dirname(base_dir), "static")
    os.makedirs(static_dir, exist_ok=True)
    application.mount("/static", staticfiles.StaticFiles(directory=static_dir), name="static")

    application.include_router(api_router)

    def resolve_docs_prefix(request: Request) -> str:
        host = request.headers.get("x-forwarded-host") or request.headers.get("host", "")
        host = host.lower()
        if host.startswith(("127.0.0.1", "localhost", "testserver")) or host.endswith(":8012"):
            return ""
        return "/api"

    @application.middleware("http")
    async def add_root_path(request: Request, call_next):
        prefix = resolve_docs_prefix(request)
        if prefix:
            request.scope["root_path"] = prefix
        return await call_next(request)

    application.middleware("http")(log_request_middleware)

    class SwaggerLoginRequest(BaseModel):
        username: str
        password: str

    @application.post("/docs/login", include_in_schema=False)
    def docs_login(credentials: SwaggerLoginRequest, response: Response):
        s = get_settings()
        if credentials.username == s.swagger_username and credentials.password == s.swagger_password:
            token = create_swagger_session_token()
            response.set_cookie(
                key="swagger_session",
                value=token,
                httponly=True,
                max_age=86400,
                samesite="lax",
            )
            return {"status": "ok"}
        raise HTTPException(status_code=401, detail="Invalid credentials")

    @application.post("/docs/logout", include_in_schema=False)
    def docs_logout(response: Response):
        response.delete_cookie("swagger_session")
        return {"status": "ok"}

    @application.get("/docs", include_in_schema=False)
    def custom_swagger_ui_html(request: Request, user: str | None = Depends(verify_swagger_session)):
        if user is None:
            return JSONResponse(status_code=401, content={"detail": "Swagger authentication required"})
        prefix = resolve_docs_prefix(request)
        return get_swagger_ui_html(
            openapi_url=f"{prefix}/openapi.json",
            title=f"{application.title} - Swagger UI",
            oauth2_redirect_url=f"{prefix}/docs/oauth2-redirect",
        )

    @application.get("/docs/oauth2-redirect", include_in_schema=False)
    def swagger_ui_redirect():
        return get_swagger_ui_oauth2_redirect_html()

    @application.get("/redoc", include_in_schema=False)
    def redoc_html(request: Request, user: str | None = Depends(verify_swagger_session)):
        if user is None:
            return JSONResponse(status_code=401, content={"detail": "Swagger authentication required"})
        prefix = resolve_docs_prefix(request)
        return get_redoc_html(
            openapi_url=f"{prefix}/openapi.json",
            title=f"{application.title} - ReDoc",
        )

    @application.get("/openapi.json", include_in_schema=False, dependencies=[Depends(swagger_json_auth)])
    @application.get("/openapi/{vertical}.json", include_in_schema=False, dependencies=[Depends(swagger_json_auth)])
    def openapi_endpoint(request: Request, vertical: str = "all"):
        if vertical not in DOC_GROUPS:
            raise HTTPException(status_code=404, detail="Unknown API documentation group")
        prefix = resolve_docs_prefix(request)
        servers = [{"url": prefix}] if prefix else None
        return get_openapi(
            title=application.title,
            version=application.version,
            routes=documentation_routes(application.routes, vertical),
            servers=servers,
        )

    return application


app = create_app()
