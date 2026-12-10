from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from functools import wraps

from flask import abort, current_app, g
from flask_jwt_extended import get_jwt, get_jwt_identity, verify_jwt_in_request


@dataclass
class CurrentUser:
    """The signed-in admin, resolved entirely from JWT claims set at Microsoft
    login time (see app/blueprints/admin/routes.py:microsoft_callback) --
    there's no local users table. `id` is the email; kept under that name so
    every existing `actor_user_id=g.current_user.id` audit-log call site
    didn't need to change."""

    id: str
    email: str
    full_name: str
    roles: list[str]


# oid -> (still_admin, checked_at). Per process; each worker re-checks on its own.
_role_cache: dict[str, tuple[bool, float]] = {}
_role_cache_lock = threading.Lock()
# If Graph is unreachable, keep honouring a positive result this long.
_ROLE_CHECK_GRACE_SECONDS = 3600


def _still_admin(oid: str | None) -> bool:
    """Re-check the Entra app role at most every ADMIN_ROLE_RECHECK_SECONDS.

    The JWT's roles claim is only a snapshot from login; without this, an
    admin whose role was removed (or whose account was disabled) kept full
    access until the 8-hour token expired."""
    interval = current_app.config.get('ADMIN_ROLE_RECHECK_SECONDS', 300)
    if interval <= 0:
        return True
    if not oid:
        return False
    now = time.monotonic()
    with _role_cache_lock:
        cached = _role_cache.get(oid)
    if cached and now - cached[1] < interval:
        return cached[0]
    from app.services.ms_auth_service import has_admin_app_role
    try:
        allowed = has_admin_app_role(oid)
    except Exception:
        current_app.logger.exception('admin_role_recheck_failed')
        # Graph outage: fall back to a recent positive answer, else deny.
        return bool(cached and cached[0] and now - cached[1] < _ROLE_CHECK_GRACE_SECONDS)
    with _role_cache_lock:
        _role_cache[oid] = (allowed, now)
    return allowed


def roles_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            verify_jwt_in_request()
            claims = get_jwt()
            user_roles = claims.get('roles', [])
            if not any(role in user_roles for role in roles):
                abort(403, description='Admin role required')
            if not _still_admin(claims.get('oid')):
                abort(403, description='Admin role required')
            email = get_jwt_identity()
            g.current_user = CurrentUser(
                id=email,
                email=email,
                full_name=claims.get('full_name', email),
                roles=user_roles,
            )
            return fn(*args, **kwargs)

        return wrapper

    return decorator
