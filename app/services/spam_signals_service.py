from __future__ import annotations

import logging
import re
import threading
import time

import requests

log = logging.getLogger(__name__)

_TOR_LIST_URL = 'https://check.torproject.org/torbulkexitlist'
_TOR_CACHE_TTL_SECONDS = 6 * 3600  # Tor's exit list changes constantly; a few hours' staleness is fine for this use.

_tor_cache: dict = {'ips': set(), 'fetched_at': 0.0}
_refresh_lock = threading.Lock()

_URL_RE = re.compile(r'https?://|www\.', re.IGNORECASE)
_MAX_LINKS = 2  # legitimate enquiries essentially never contain more than one or two links


def _refresh_tor_list() -> None:
    # Called with _refresh_lock held; releases it when done.
    try:
        resp = requests.get(_TOR_LIST_URL, timeout=5)
        resp.raise_for_status()
        ips = {line.strip() for line in resp.text.splitlines() if line.strip()}
        if ips:
            _tor_cache['ips'] = ips
            _tor_cache['fetched_at'] = time.time()
            log.info('Tor exit list refreshed: %d addresses', len(ips))
    except Exception as exc:
        # Keep serving whatever was cached before (or empty/fail-open if this
        # is the very first fetch) rather than blocking every submission
        # because Tor's list server had a bad moment.
        log.warning('Tor exit list refresh failed: %s', exc)
        # Back off instead of retrying on every request while the list
        # server is down.
        _tor_cache['fetched_at'] = time.time() - _TOR_CACHE_TTL_SECONDS + 600
    finally:
        _refresh_lock.release()


def is_tor_exit_node(ip: str | None) -> bool:
    """Known spam pattern for this site's forms: submissions from Tor exit
    nodes. A B2B IT-support contact form has essentially zero legitimate use
    of Tor, so this is a high-confidence, low-collateral-damage signal."""
    if not ip:
        return False
    # Refreshed inside this request, at most every 6 hours (no background
    # thread). A failed fetch fails open and backs off for 10 minutes.
    if time.time() - _tor_cache['fetched_at'] > _TOR_CACHE_TTL_SECONDS and _refresh_lock.acquire(blocking=False):
        _refresh_tor_list()
    return ip in _tor_cache['ips']


def has_excessive_links(*texts: str | None) -> bool:
    """Classic, low-false-positive spam signal -- real enquiries don't come
    stuffed with links; SEO/pharma/casino spam almost always does. Counts
    across every field given (name and company too: they appear in the
    confirmation email, so links there must count)."""
    return sum(len(_URL_RE.findall(t)) for t in texts if t) > _MAX_LINKS
