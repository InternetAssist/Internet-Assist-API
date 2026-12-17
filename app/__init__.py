from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone

from flask import Flask, g, request
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import config_by_name
from .errors import register_error_handlers
from .extensions import api, cors, db, jwt, limiter, migrate
from .logging import configure_logging
from .utils.response import error_envelope

_REQUEST_ID_RE = re.compile(r'^[a-zA-Z0-9\-]{8,36}$')
_SAFE_METHODS = {'GET', 'HEAD', 'OPTIONS'}


def require_app_env() -> None:
    """Server entry points (wsgi.py, passenger_wsgi.py, waitress_server.py)
    call this first: a server must say which environment it is, so a missing
    APP_ENV can't silently start in development mode with the placeholder
    secret key. `python run.py` (local development) doesn't need it."""
    if not os.getenv('APP_ENV', '').strip():
        raise RuntimeError('APP_ENV is not set. Set APP_ENV=production in .env (or development/testing).')


def create_app() -> Flask:
    configure_logging()
    app = Flask(__name__)

    # Normalised exactly as project_settings.py does for the cookie flags.
    raw_env = os.getenv('APP_ENV', 'development')
    env = raw_env.strip().lower()
    if env not in config_by_name:
        # Refuse to start rather than fall back to development, which would
        # skip the production secret checks (e.g. APP_ENV=prod or a typo).
        raise RuntimeError(
            f'APP_ENV={raw_env!r} is not recognised. Use one of: {", ".join(sorted(config_by_name))}.'
        )
    config_class = config_by_name[env]
    app.config.from_object(config_class)
    app.config['APP_ENV'] = env

    if env == 'production':
        # Fail fast if required secrets are missing or insecure
        config_class.validate()
        # Trust exactly the configured number of proxy hops (see
        # TRUSTED_PROXY_COUNT) so rate limiting and audit logs use the real
        # client IP; 0 trusts no X-Forwarded-* headers at all.
        for key in ('MEDIA_UPLOAD_DIR', 'SITE_SETTINGS_DIR'):
            if not os.getenv(key):
                app.logger.warning(
                    '%s is not set: using the system temp folder, which the OS may clean '
                    '(uploaded CVs/images and settings could be lost). Set it in .env.', key)
        hops = app.config['TRUSTED_PROXY_COUNT']
        if hops > 0:
            app.wsgi_app = ProxyFix(app.wsgi_app, x_for=hops, x_proto=hops, x_host=hops)

    db.init_app(app)
    migrate.init_app(app, db)
    jwt.init_app(app)
    cors.init_app(
        app,
        resources={r'/*': {'origins': app.config['CORS_ORIGINS']}},
        supports_credentials=True,
        # Browsers may reuse a preflight answer for a day instead of sending
        # an extra OPTIONS round trip before each admin/authenticated call.
        max_age=86400,
    )
    limiter.init_app(app)
    api.init_app(app)
    register_error_handlers(app)

    @app.before_request
    def _bind_request_context():
        raw_id = request.headers.get('X-Request-Id', '')
        g.request_id = raw_id if _REQUEST_ID_RE.match(raw_id) else str(uuid.uuid4())
        g.started_at = datetime.now(timezone.utc)

    @app.before_request
    def _require_csrf_header_for_admin_writes():
        # The admin JWT cookie is SameSite=None (see project_settings.py), so a
        # third-party page could submit a plain HTML form -- including the
        # multipart file uploads, which need no JSON body -- and the browser
        # would attach the cookie. A custom header can't be added by a plain
        # form, and adding one from script forces a CORS preflight that the
        # origin allowlist rejects. Bearer-token callers aren't exposed to
        # CSRF, so they're exempt -- but only a real Bearer token: any other
        # Authorization value (Basic/NTLM a browser may attach by itself) is
        # ignored by the JWT check, which then falls back to the cookie.
        if request.method in _SAFE_METHODS or not request.path.startswith('/admin'):
            return None
        if request.headers.get('Authorization', '').startswith('Bearer '):
            return None
        if request.headers.get('X-Requested-With') != 'XMLHttpRequest':
            return error_envelope('csrf_failed', 'Missing X-Requested-With header', None, 403)
        return None

    @app.after_request
    def _attach_request_headers(response):
        response.headers['X-Request-Id'] = getattr(g, 'request_id', '')
        # Security headers
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['X-XSS-Protection'] = '0'  # disabled — modern browsers handle this; value=1 can introduce vulnerabilities
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        response.headers['Permissions-Policy'] = 'geolocation=(), microphone=(), camera=(), payment=()'
        response.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'none'"
        # Default to no-store, but keep an explicit policy set by the view
        # (public images under /media, the email logo, the admin photo) --
        # overwriting those made browsers re-download and the server
        # re-decrypt every image on every page view.
        if 'Cache-Control' not in response.headers:
            response.headers['Cache-Control'] = 'no-store'
        # Remove server fingerprinting headers
        response.headers.pop('Server', None)
        response.headers.pop('X-Powered-By', None)
        if env == 'production':
            response.headers['Strict-Transport-Security'] = 'max-age=63072000; includeSubDomains; preload'
        return response

    @jwt.user_identity_loader
    def _identity_loader(user):
        return user.id if hasattr(user, 'id') else user

    @jwt.token_in_blocklist_loader
    def _check_blocklist(_jwt_header, jwt_data):
        from app.models.token_blacklist import TokenBlacklist
        jti = jwt_data.get('jti')
        if not jti:
            return False
        return TokenBlacklist.is_revoked(jti)

    from app.blueprints.media.routes import blp as media_blp
    from app.blueprints.public.contact_routes import blp as contact_blp
    from app.blueprints.public.quote_routes import blp as quote_blp
    from app.blueprints.public.job_routes import blp as job_blp
    from app.blueprints.public.job_posting_routes import blp as job_posting_blp
    from app.blueprints.public.remote_support_routes import blp as remote_support_blp
    from app.blueprints.public.blog_routes import blp as blog_blp
    from app.blueprints.public.sitemap_routes import blp as sitemap_blp
    from app.blueprints.admin.routes import blp as admin_blp
    from app.blueprints.health.routes import blp as health_blp
    from app.blueprints.settings.routes import blp as settings_blp

    api.register_blueprint(contact_blp)
    api.register_blueprint(quote_blp)
    api.register_blueprint(job_blp)
    api.register_blueprint(job_posting_blp)
    api.register_blueprint(remote_support_blp)
    api.register_blueprint(blog_blp)
    api.register_blueprint(sitemap_blp)
    api.register_blueprint(admin_blp)
    app.register_blueprint(health_blp)
    app.register_blueprint(media_blp)
    app.register_blueprint(settings_blp)

    return app
