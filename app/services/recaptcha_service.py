from __future__ import annotations

import logging
from urllib.parse import urlsplit

import requests
from flask import current_app

log = logging.getLogger(__name__)

_VERIFY_URL = 'https://www.google.com/recaptcha/api/siteverify'
_SCORE_THRESHOLD = 0.5


VERIFIED = 'verified'
UNVERIFIED = 'unverified'
BOT = 'bot'


def _origin_of(value: str | None) -> str | None:
    """scheme://host[:port] of an Origin or Referer header value, lower-cased."""
    if not value:
        return None
    parts = urlsplit(value.strip())
    if not parts.scheme or not parts.netloc:
        return None
    return f'{parts.scheme}://{parts.netloc}'.lower()


def recaptcha_verdict(token: str | None, remote_ip: str | None = None, origin: str | None = None) -> str:
    """Classify a public form submission by its reCAPTCHA v3 token.

    VERIFIED   -- a token Google accepted with a good score (or no secret is
                  configured: local dev and testing).
    UNVERIFIED -- no usable verification, but plausibly a real visitor: the
                  token is missing while the Origin/Referer is exactly one of
                  our own origins (an ad blocker stopped Google's script), or
                  Google could not be reached. Callers store the enquiry and
                  notify staff, but must NOT send an email to the submitted
                  address: Origin/Referer are client-supplied, so a script can
                  fake them, and that confirmation email is what made the
                  forms usable as a spam relay.
    BOT        -- rejected token, low score, or a missing token without one
                  of our origins (a direct API call).
    """
    secret = current_app.config.get('RECAPTCHA_SECRET_KEY', '')
    if not secret:
        return VERIFIED
    if not token:
        allowed = {o.lower().rstrip('/') for o in (current_app.config.get('CORS_ORIGINS') or [])}
        # Exact origin match, not a prefix: 'https://ia.uk.evil.example' must not pass.
        if _origin_of(origin) in allowed:
            return UNVERIFIED
        log.warning('reCAPTCHA missing token AND no matching Origin/Referer -- treating as bot')
        return BOT

    try:
        resp = requests.post(
            _VERIFY_URL,
            data={'secret': secret, 'response': token, 'remoteip': remote_ip},
            timeout=5,
        )
        data = resp.json()
    except Exception as exc:
        # Network hiccup talking to Google: keep the enquiry, but treat it as
        # unverified rather than blocking every form over a transient outage.
        log.warning('reCAPTCHA verification request failed: %s', exc)
        return UNVERIFIED

    if not data.get('success'):
        log.warning(
            'reCAPTCHA verification rejected: error-codes=%s',
            data.get('error-codes'),
        )
        return BOT

    score = data.get('score', 0.0)
    if score < _SCORE_THRESHOLD:
        log.warning('reCAPTCHA score too low: score=%s action=%s', score, data.get('action'))
        return BOT
    return VERIFIED


def verify_recaptcha(token: str | None, remote_ip: str | None = None, origin: str | None = None) -> bool:
    """True unless the submission looks like a bot (see recaptcha_verdict)."""
    return recaptcha_verdict(token, remote_ip, origin) != BOT
