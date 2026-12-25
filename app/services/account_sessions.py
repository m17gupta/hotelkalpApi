"""Credential-bound staff sessions observed from rollout onward; never store JWTs."""
from datetime import UTC, datetime
import hashlib
import hmac
from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from app.db.models import AccountCredentialStateModel, AccountSessionModel, AccountSessionScopeModel


def credential_revision(password_hash, settings):
    return hmac.new(settings.jwt_secret.encode(), ('staff-session:' + password_hash).encode(), hashlib.sha256).hexdigest()


def aware(value):
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def assert_credential(db, user, payload, settings):
    revision = credential_revision(user.hashed_password, settings)
    if payload.credential_revision:
        valid = hmac.compare_digest(revision, payload.credential_revision)
    elif settings.account_session_tracking_enabled:
        state = db.get(AccountCredentialStateModel, user.id)
        valid = not state or not state.legacy_tokens_revoked
    else:
        # Rollout is opt-in. Reset/session endpoints are disabled in this mode.
        valid = True
    if not valid:
        raise HTTPException(401, 'Your password changed. Sign in again.')
    return revision


def observe_session(db, user, payload, token, request, settings, tenant_id):
    revision = assert_credential(db, user, payload, settings)
    if not settings.account_session_tracking_enabled:
        return None
    now = datetime.now(UTC)
    digest = hashlib.sha256(token.encode()).hexdigest()
    row = db.scalar(select(AccountSessionModel).where(AccountSessionModel.token_digest == digest))
    if row and (row.revoked_at or not hmac.compare_digest(row.credential_revision, revision)):
        raise HTTPException(401, 'This login was ended. Sign in again.')
    if not row:
        row = AccountSessionModel(token_digest=digest, user_id=user.id, credential_revision=revision,
            expires_at=datetime.fromtimestamp(payload.exp, UTC), last_seen_at=now,
            ip_address=(request.client.host[:45] if request.client else None),
            user_agent=request.headers.get('user-agent', '')[:500] or None,
            access_surface=payload.access_surface or ('KalpTree Mobile' if request.headers.get('x-kalp-client') == 'kalptree-mobile' else 'Browser / API'),
            last_tenant_id=tenant_id if tenant_id != 'platform_control' else None)
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            row = db.scalar(select(AccountSessionModel).where(AccountSessionModel.token_digest == digest))
            if not row or row.revoked_at:
                raise HTTPException(401, 'This login was ended. Sign in again.')
        db.commit()
    elif (now - aware(row.last_seen_at)).total_seconds() >= 60 or row.last_tenant_id != tenant_id:
        # A concurrent reset may revoke the row. Conditional update never clears that mark.
        db.execute(update(AccountSessionModel).where(AccountSessionModel.id == row.id, AccountSessionModel.revoked_at.is_(None)).values(
            last_seen_at=now, last_tenant_id=tenant_id if tenant_id != 'platform_control' else None))
        db.commit()
    if tenant_id and tenant_id != 'platform_control':
        observed = db.get(AccountSessionScopeModel, (row.id, tenant_id))
        if observed and observed.revoked_at:
            raise HTTPException(403, 'This device no longer has access to the selected business.')
        if observed is None:
            try:
                with db.begin_nested():
                    db.add(AccountSessionScopeModel(session_id=row.id, tenant_id=tenant_id, last_seen_at=now))
                    db.flush()
            except IntegrityError:
                observed = db.get(AccountSessionScopeModel, (row.id, tenant_id))
                if observed is None or observed.revoked_at:
                    raise HTTPException(403, 'This device no longer has access to the selected business.')
            db.commit()
        elif (now - aware(observed.last_seen_at)).total_seconds() >= 60:
            observed.last_seen_at = now
            db.commit()
    return row.id


def revoke_all(db, user_id):
    state = db.get(AccountCredentialStateModel, user_id)
    if state is None:
        state = AccountCredentialStateModel(user_id=user_id, legacy_tokens_revoked=True)
        db.add(state)
    else:
        state.legacy_tokens_revoked = True
    db.execute(update(AccountSessionModel).where(AccountSessionModel.user_id == user_id, AccountSessionModel.revoked_at.is_(None)).values(revoked_at=datetime.now(UTC)))


def device_label(agent):
    value = (agent or '').lower()
    system = 'Android' if 'android' in value else 'iPhone / iPad' if 'iphone' in value or 'ipad' in value else 'Windows' if 'windows' in value else 'Mac' if 'macintosh' in value else 'Linux' if 'linux' in value else 'Unknown device'
    browser = 'Edge' if 'edg/' in value else 'Firefox' if 'firefox/' in value else 'Chrome' if 'chrome/' in value or 'crios/' in value else 'Safari' if 'safari/' in value else 'App / API'
    return f'{system} · {browser}'
