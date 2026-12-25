"""Reusable, isolated sample deployments created from self-hosted tenant sites."""

from __future__ import annotations

import json
import logging
import re
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import AgencyModel
from app.repositories import platform as platform_repository
from app.services.deployment_pipeline import (
    BuildService,
    HealthCheckService,
    NginxService,
    PM2Service,
    PortAllocator,
    SSLService,
    WebsiteProvisioningError,
)
from app.utils.deployment_logs.log_buffer import (
    append_log,
    flush_deployment_logs,
    get_active_logs,
    start_deployment_logging,
)
from app.services.errors import ConflictError, NotFoundError, ValidationError
from app.services.vertical_sample_data import calibrate_vertical_sample_data
from app.services.website_provisioning import is_vercel_provider
from app.utlis.writeenv import _write_runtime_env_file


logger = logging.getLogger(__name__)

SAMPLE_CONTRACT_VERSION = "website-sample/v1"
SAMPLE_MANIFEST_NAME = ".kalp-sample.json"
SAMPLE_STATUS_COPY_READY = "copy_ready"
SAMPLE_STATUS_BUILDING = "building"
SAMPLE_STATUS_READY = "ready"
SAMPLE_STATUS_FAILED = "failed"

_IGNORED_DIRECTORIES = {
    ".git",
    ".next",
    ".turbo",
    "coverage",
    "dist",
    "node_modules",
    "out",
}
_IGNORED_FILES = {
    ".npmrc",
    ".pypirc",
    ".yarnrc",
    ".yarnrc.yml",
    "ecosystem.config.cjs",
    SAMPLE_MANIFEST_NAME,
}
_SLUG_PATTERN = re.compile(r"[^a-z0-9]+")
_HOST_PATTERN = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
)


def _sample_log_key(sample_slug: str) -> str:
    """Stable in-memory log-buffer key for a sample deployment."""
    return f"sample-{sample_slug}"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _sample_slug(value: str) -> str:
    slug = _SLUG_PATTERN.sub("-", value.strip().lower()).strip("-")[:48]
    if len(slug) < 3:
        raise ValidationError("Sample slug must contain at least three letters or numbers.")
    return slug


def _sample_root(settings: Settings) -> Path:
    root = settings.website_samples_root_path.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _manifest_path(sample_directory: Path) -> Path:
    return sample_directory / SAMPLE_MANIFEST_NAME


def _write_manifest(sample_directory: Path, manifest: dict[str, Any]) -> None:
    target = _manifest_path(sample_directory)
    temporary = target.with_name(f"{target.name}.{uuid4().hex}.tmp")
    temporary.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(target)


def _read_manifest(sample_directory: Path) -> dict[str, Any] | None:
    target = _manifest_path(sample_directory)
    if not target.is_file():
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.warning("Skipping unreadable website sample manifest at %s", target)
        return None
    return payload if isinstance(payload, dict) else None


def _safe_repository_url(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return urlunsplit((parsed.scheme, host, parsed.path, "", ""))


def _copy_ignore(directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    directory_path = Path(directory)
    for name in names:
        candidate = directory_path / name
        if (
            name in _IGNORED_DIRECTORIES
            or name in _IGNORED_FILES
            or name == ".env"
            or name.startswith(".env.")
            or candidate.is_symlink()
        ):
            ignored.add(name)
    return ignored


def _detect_sample_package_manager(sample_directory: Path) -> str:
    if (sample_directory / "pnpm-lock.yaml").is_file():
        return "pnpm"
    if (sample_directory / "yarn.lock").is_file():
        return "yarn"
    return BuildService.detect_package_manager(sample_directory)


def _resolve_source_site(db: Session, settings: Settings, tenant) -> tuple[Path, object, object]:
    website = platform_repository.get_tenant_website(db, tenant_id=str(tenant.id))
    deployment = platform_repository.get_tenant_website_deployment(
        db, tenant_id=str(tenant.id)
    )
    if website is None or deployment is None:
        raise ValidationError("This tenant does not have a deployed website to save as a sample.")
    if deployment.status not in {"ready", "success", "succeeded"}:
        raise ValidationError("Only a ready self-hosted website can be saved as a sample.")

    metadata = deployment.runtime_metadata or {}
    provider = (
        metadata.get("provider")
        or website.local_runtime_path
        or "github_self_hosted"
    )
    if is_vercel_provider(str(provider)):
        raise ValidationError(
            "Vercel deployments cannot be copied because their runtime files are not stored on this server."
        )

    raw_source = (
        website.local_repo_path
        or metadata.get("local_repo_path")
        or metadata.get("clone_path")
        or metadata.get("deployment_directory")
    )
    if not raw_source:
        raise ValidationError("The self-hosted deployment has no registered local repository path.")

    sites_root = Path(settings.website_local_repo_root).expanduser().resolve()
    source = _resolve_registered_source_path(raw_source, sites_root)
    if source is None:
        raise ValidationError(
            "The registered website path is outside the configured .business-sites root."
        )
    if not source.is_dir():
        raise NotFoundError(f"The registered website directory does not exist: {source}")
    if not (source / "package.json").is_file():
        raise ValidationError("The registered website directory does not contain package.json.")
    return source, website, deployment


def _resolve_registered_source_path(raw_source: str, sites_root: Path) -> Path | None:
    source = Path(str(raw_source)).expanduser().resolve()
    try:
        source.relative_to(sites_root)
        return source
    except ValueError:
        if ".business-sites" not in source.parts:
            return None

    marker_index = source.parts.index(".business-sites")
    relative_source = Path(*source.parts[marker_index + 1 :])
    remapped_source = (sites_root / relative_source).resolve()
    try:
        remapped_source.relative_to(sites_root)
    except ValueError:
        return None
    return remapped_source


def _ensure_sample_tenant(
    db: Session,
    settings: Settings,
    *,
    source_tenant,
    actor_user_id: str,
):
    from app.services.platform import create_tenant

    configured_slug = _sample_slug(settings.website_sample_tenant_slug)
    tenant = platform_repository.get_tenant_by_slug(db, configured_slug)
    created = False
    if tenant is None:
        agency = db.get(AgencyModel, source_tenant.agency_id)
        if agency is None:
            raise ValidationError("The source tenant agency is unavailable.")
        create_tenant(
            db,
            settings,
            actor_user_id=actor_user_id,
            agency_slug=agency.slug,
            slug=configured_slug,
            display_name="Kalp Ecommerce Sample",
            infra_mode="shared",
            vertical_pack="commerce",
            business_type="ecommerce sample",
            admin_email=None,
            admin_password=None,
            primary_domains=None,
            languages=["en"],
            primary_language="en",
            feature_flags=[],
            dedicated_profile_id=None,
            associate_actor_legacy=False,
        )
        tenant = platform_repository.get_tenant_by_slug(db, configured_slug)
        created = True

    if tenant is None or not tenant.mongo_db_name:
        raise WebsiteProvisioningError("The shared ecommerce sample tenant was not provisioned.")
    if str(tenant.vertical_packs or "").strip().lower() not in {"commerce", "ecommerce"}:
        raise ValidationError(
            f"Configured sample tenant '{configured_slug}' must use the commerce vertical."
        )

    sample_data = calibrate_vertical_sample_data(
        db,
        settings,
        tenant_slug=tenant.slug,
        actor_user_id=actor_user_id,
        requested_packs=["cms", "business", "commerce"],
    )
    return tenant, created, sample_data


def _sample_environment(settings: Settings, *, tenant, destination: Path) -> dict[str, str]:
    api_url = settings.public_api_url.rstrip("/")
    if not api_url:
        raise WebsiteProvisioningError("KALPZERO_PUBLIC_API_URL is required for sample websites.")

    environment = {
        "NEXT_TELEMETRY_DISABLED": "1",
        "NEXT_PUBLIC_API_BASE_URL": api_url,
        "NEXT_PUBLIC_API_URL": api_url,
        "NEXT_PUBLIC_TENANT_ID": str(tenant.mongo_db_name),
        "NEXT_PUBLIC_TENANT_DB": str(tenant.mongo_db_name),
        "NEXT_PUBLIC_TENANT_SLUG": tenant.slug,
        "NEXT_PUBLIC_KALP_SAMPLE_MODE": "true",
        "NEXT_PUBLIC_KALP_CHECKOUT_ENABLED": "false",
        "KALP_BUSINESS_API_URL": api_url,
        "KALP_TENANT_DB": str(tenant.mongo_db_name),
        "KALP_TENANT_SLUG": tenant.slug,
        "MONGODB_DB_NAME": str(tenant.mongo_db_name),
        "TENANT_DB_NAME": str(tenant.mongo_db_name),
        "TENANT_SLUG": tenant.slug,
        "KALP_SAMPLE_MODE": "true",
        "PROJECT_PATH": str(destination),
    }
    if settings.website_allow_legacy_runtime_secrets:
        environment.update(
            {
                "MONGODB_URI": settings.runtime_mongo_url,
                "JWT_SECRET": settings.jwt_secret,
            }
        )
    return environment


def _sample_host(settings: Settings, sample_slug: str, requested_domain: str | None) -> str:
    if requested_domain:
        host = requested_domain.strip().lower().rstrip(".")
        if not _HOST_PATTERN.fullmatch(host):
            raise ValidationError("Sample domain must be a valid hostname without a scheme or path.")
        return host
    return f"sample-{sample_slug}.{settings.website_root_host}"


def _deploy_manifest(
    db: Session,
    settings: Settings,
    *,
    sample_directory: Path,
    manifest: dict[str, Any],
    requested_domain: str | None = None,
) -> dict[str, Any]:
    sample_slug = str(manifest["slug"])
    log_key = _sample_log_key(sample_slug)
    start_deployment_logging(log_key)

    def _log(message: str, stage: str = "general", level: str = "INFO") -> None:
        append_log(log_key, message, stage=stage, level=level)
        logger.info("[%s] %s", log_key, message)

    previous_runtime = manifest.get("runtime") if isinstance(manifest.get("runtime"), dict) else {}
    process_name = str(previous_runtime.get("processName") or f"kp-sample-{sample_slug}")[:120]
    host = _sample_host(settings, sample_slug, requested_domain or previous_runtime.get("host"))
    port = previous_runtime.get("port")

    _log(f"Resolving port for sample '{sample_slug}'...", stage="port_allocation")
    if not isinstance(port, int) or not PortAllocator.is_port_free(
        settings.website_app_host or "127.0.0.1", port
    ):
        port = PortAllocator.allocate_port(db, settings, f"sample-{sample_slug}")
    _log(f"Using port {port}, process name '{process_name}', host '{host}'.", stage="port_allocation")

    manifest["status"] = SAMPLE_STATUS_BUILDING
    manifest["updatedAt"] = _now()
    manifest["lastError"] = None
    manifest["runtime"] = {
        **previous_runtime,
        "host": host,
        "port": port,
        "processName": process_name,
    }
    _write_manifest(sample_directory, manifest)

    try:
        package_manager = _detect_sample_package_manager(sample_directory)
        _log(f"Detected package manager: {package_manager}.", stage="install")

        _log("Installing dependencies...", stage="install")
        BuildService.install_dependencies(sample_directory, package_manager)
        _log("Dependencies installed successfully.", stage="install")

        _log("Building application...", stage="build")
        BuildService.build_application(sample_directory, package_manager)
        _log("Application build complete.", stage="build")

        environment = _sample_environment(
            settings,
            tenant=type(
                "SampleTenantBinding",
                (),
                {
                    "slug": manifest["sampleTenant"]["slug"],
                    "mongo_db_name": manifest["sampleTenant"]["database"],
                },
            )(),
            destination=sample_directory,
        )
        environment["PORT"] = str(port)

        _log("Generating PM2 ecosystem config...", stage="pm2")
        config_path = PM2Service.generate_ecosystem_config(
            sample_directory,
            process_name=process_name,
            port=port,
            host=settings.website_app_host or "127.0.0.1",
            env_vars=environment,
        )
        _log(f"PM2 config written to {config_path}.", stage="pm2")

        _log(f"Stopping existing PM2 process '{process_name}' (if any)...", stage="pm2")
        PM2Service.stop_and_delete(process_name)

        _log(f"Starting PM2 process '{process_name}'...", stage="pm2")
        pm2_result = PM2Service.start_or_restart(
            sample_directory,
            process_name=process_name,
            config_path=config_path,
            env_vars=environment,
        )
        _log(f"PM2 started — status: {pm2_result.get('status')}.", stage="pm2")

        _log(f"Verifying app is responding on port {port}...", stage="health_check")
        HealthCheckService.verify_app_responding(
            settings.website_app_host or "127.0.0.1", port
        )
        _log("Health check passed.", stage="health_check")

        _log(f"Configuring Nginx reverse proxy for '{host}'...", stage="nginx")
        nginx_status = NginxService.create_nginx_config(
            host,
            port,
            sudo=settings.website_domain_provisioner_sudo,
            sudo_password=settings.system_user_password,
            process_name=process_name,
        )
        _log(f"Nginx configured — status: {nginx_status}.", stage="nginx")

        ssl_status = "pending"
        try:
            _log(f"Provisioning SSL certificate for '{host}'...", stage="ssl")
            ssl_status = SSLService.provision_certificate(
                host,
                settings.website_acme_email or "admin@kalptree.xyz",
                sudo=settings.website_domain_provisioner_sudo,
                sudo_password=settings.system_user_password,
            )
            _log(f"SSL provisioned — status: {ssl_status}.", stage="ssl")
        except Exception as exc:
            ssl_status = "failed"
            _log(f"SSL provisioning failed (non-fatal): {exc}", stage="ssl", level="WARNING")
            logger.warning("Sample SSL provisioning failed for %s: %s", host, exc)

        # Use https:// only when SSL was provisioned successfully; fall back to
        # http:// so the URL is immediately reachable even without a certificate.
        scheme = "https" if ssl_status not in {"failed", "pending"} else "http"
        production_url = f"{scheme}://{host}"

        manifest["status"] = SAMPLE_STATUS_READY
        manifest["updatedAt"] = _now()
        manifest["productionUrl"] = production_url
        manifest["runtime"] = {
            "host": host,
            "port": port,
            "processName": process_name,
            "pm2Status": pm2_result.get("status"),
            "nginxStatus": nginx_status,
            "sslStatus": ssl_status,
        }
        manifest["lastError"] = None
        _write_manifest(sample_directory, manifest)
        _log(f"Deployment complete. Live at {production_url} (SSL: {ssl_status}).", stage="done")
        flush_deployment_logs(log_key)
        return manifest
    except Exception as exc:
        manifest["status"] = SAMPLE_STATUS_FAILED
        manifest["updatedAt"] = _now()
        manifest["lastError"] = str(exc)
        _write_manifest(sample_directory, manifest)
        _log(f"Deployment failed: {exc}", stage="error", level="ERROR")
        # Keep logs in buffer so they remain readable after failure
        raise WebsiteProvisioningError(
            f"Sample files were saved, but live deployment failed: {exc}"
        ) from exc


def create_website_sample(
    db: Session,
    settings: Settings,
    *,
    source_tenant_identifier: str,
    actor_user_id: str,
    name: str | None = None,
    slug: str | None = None,
    deploy: bool = True,
    domain: str | None = None,
) -> dict[str, Any]:
    source_tenant = platform_repository.get_tenant_by_id(db, source_tenant_identifier)
    if source_tenant is None:
        source_tenant = platform_repository.get_tenant_by_slug(db, source_tenant_identifier)
    if source_tenant is None:
        raise NotFoundError(f"Tenant '{source_tenant_identifier}' was not found.")

    source, website, deployment = _resolve_source_site(db, settings, source_tenant)
    resolved_name = (name or f"{source_tenant.display_name} Sample").strip()
    if not resolved_name:
        raise ValidationError("Sample name is required.")
    resolved_slug = _sample_slug(slug or source_tenant.slug)
    root = _sample_root(settings)
    destination = (root / resolved_slug).resolve()
    try:
        destination.relative_to(root)
    except ValueError as exc:
        raise ValidationError("Sample destination is outside the configured sample root.") from exc
    if destination.exists():
        raise ConflictError(f"Website sample slug '{resolved_slug}' already exists.")

    sample_tenant, sample_tenant_created, sample_data = _ensure_sample_tenant(
        db,
        settings,
        source_tenant=source_tenant,
        actor_user_id=actor_user_id,
    )

    staging = root / f".{resolved_slug}-{uuid4().hex}.tmp"
    try:
        shutil.copytree(source, staging, ignore=_copy_ignore)
        environment = _sample_environment(
            settings, tenant=sample_tenant, destination=destination
        )
        _write_runtime_env_file(staging, environment)
        staging.replace(destination)
    except Exception:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        raise

    deployment_metadata = deployment.runtime_metadata or {}
    manifest = {
        "contractVersion": SAMPLE_CONTRACT_VERSION,
        "id": str(uuid4()),
        "slug": resolved_slug,
        "name": resolved_name,
        "status": SAMPLE_STATUS_COPY_READY,
        "sampleData": True,
        "productionUrl": None,
        "sourceTenant": {
            "id": str(source_tenant.id),
            "slug": source_tenant.slug,
            "displayName": source_tenant.display_name,
            "websiteId": str(website.id),
            "deploymentId": str(deployment.id),
            "provider": deployment_metadata.get("provider") or website.local_runtime_path,
            "repositoryName": website.repo_name,
            "repositoryUrl": _safe_repository_url(website.repo_url),
            "productionUrl": deployment_metadata.get("production_url"),
        },
        "sampleTenant": {
            "id": str(sample_tenant.id),
            "slug": sample_tenant.slug,
            "database": sample_tenant.mongo_db_name,
            "vertical": sample_tenant.vertical_packs,
            "created": sample_tenant_created,
        },
        "sampleDataset": {
            "version": sample_data["sampleDatasetVersion"],
            "packs": sample_data["packs"],
            "collections": sample_data["collections"],
            "sampleUser": sample_data["sampleCustomer"],
        },
        "localRepoPath": str(destination),
        "environmentKeys": sorted(environment),
        "excludedSourceFiles": sorted(
            [*_IGNORED_DIRECTORIES, *_IGNORED_FILES, ".env", ".env.*", "symlinks"]
        ),
        "runtime": {},
        "lastError": None,
        "createdAt": _now(),
        "updatedAt": _now(),
        "createdBy": actor_user_id,
    }
    _write_manifest(destination, manifest)

    platform_repository.create_audit_event(
        db,
        tenant_id=str(source_tenant.id),
        actor_user_id=actor_user_id,
        action="platform.website_sample.created",
        subject_type="website_sample",
        subject_id=str(manifest["id"]),
        metadata_json={
            "sampleSlug": resolved_slug,
            "sourceTenantSlug": source_tenant.slug,
            "sampleTenantSlug": sample_tenant.slug,
            "sampleDatabase": sample_tenant.mongo_db_name,
            "deployRequested": deploy,
        },
    )
    db.commit()

    if deploy:
        manifest = _deploy_manifest(
            db,
            settings,
            sample_directory=destination,
            manifest=manifest,
            requested_domain=domain,
        )
    return manifest


def list_website_samples(settings: Settings) -> list[dict[str, Any]]:
    root = _sample_root(settings)
    samples = [
        manifest
        for directory in root.iterdir()
        if directory.is_dir()
        and not directory.name.startswith(".")
        and (manifest := _read_manifest(directory)) is not None
    ]
    return sorted(samples, key=lambda item: str(item.get("createdAt") or ""), reverse=True)


def get_website_sample(settings: Settings, *, sample_slug: str) -> dict[str, Any]:
    resolved_slug = _sample_slug(sample_slug)
    directory = (_sample_root(settings) / resolved_slug).resolve()
    manifest = _read_manifest(directory)
    if manifest is None:
        raise NotFoundError(f"Website sample '{resolved_slug}' was not found.")
    return manifest


def deploy_website_sample(
    db: Session,
    settings: Settings,
    *,
    sample_slug: str,
    actor_user_id: str,
    domain: str | None = None,
) -> dict[str, Any]:
    resolved_slug = _sample_slug(sample_slug)
    directory = (_sample_root(settings) / resolved_slug).resolve()
    manifest = _read_manifest(directory)
    if manifest is None:
        raise NotFoundError(f"Website sample '{resolved_slug}' was not found.")
    result = _deploy_manifest(
        db,
        settings,
        sample_directory=directory,
        manifest=manifest,
        requested_domain=domain,
    )
    source_tenant_id = str((result.get("sourceTenant") or {}).get("id") or "")
    platform_repository.create_audit_event(
        db,
        tenant_id=source_tenant_id or None,
        actor_user_id=actor_user_id,
        action="platform.website_sample.deployed",
        subject_type="website_sample",
        subject_id=str(result["id"]),
        metadata_json={
            "sampleSlug": result["slug"],
            "productionUrl": result.get("productionUrl"),
            "sampleTenantSlug": (result.get("sampleTenant") or {}).get("slug"),
        },
    )
    db.commit()
    return result
