from __future__ import annotations

from flask import current_app, request


def public_api_base() -> str:
    """Absolute base URL of this API for links in emails and API responses.

    Uses PUBLIC_API_URL (defaults to https://api.ia.uk in production). Only
    outside production, when it is unset, does it fall back to the request's
    own host so local development keeps working.
    """
    configured = current_app.config.get('PUBLIC_API_URL', '')
    if configured:
        return configured.rstrip('/')
    return request.host_url.rstrip('/')
