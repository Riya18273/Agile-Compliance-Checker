"""Shared GET-with-retry used by the Jira and Confluence clients (read-only: GET requests only)."""
from __future__ import annotations

import logging
import time

import requests

log = logging.getLogger("retry")
RETRY_STATUS = {429, 500, 502, 503, 504}  # rate limit and transient server errors
MAX_WAIT = 30  # seconds; caps a long Retry-After
_sleep = time.sleep  # patched in tests


def _wait_for(attempt: int, response=None) -> float:
    """Seconds to wait: Retry-After when the server sends a number, else 1, 2, 4... (capped)."""
    header = response.headers.get("Retry-After", "") if response is not None else ""
    try:
        return min(float(header), MAX_WAIT) if header else min(2 ** attempt, MAX_WAIT)
    except ValueError:  # Retry-After may be an HTTP date; fall back to backoff
        return min(2 ** attempt, MAX_WAIT)


def get_json(url: str, *, params: dict | None = None, auth: tuple | None = None, attempts: int = 3,
             label: str = "") -> dict:
    """GET and parse JSON. Retries rate limits, 5xx, connection errors and timeouts. 4xx (auth, not found)
    fails at once. After the last attempt the real error is raised."""
    error: Exception | None = None
    for attempt in range(attempts):
        try:
            r = requests.get(url, params=params, auth=auth, timeout=30)
        except (requests.ConnectionError, requests.Timeout) as e:
            error = e
            wait = _wait_for(attempt)
        else:
            if r.status_code not in RETRY_STATUS:
                r.raise_for_status()
                return r.json()
            error = requests.HTTPError(f"{r.status_code} from {label or url}", response=r)
            wait = _wait_for(attempt, r)
        if attempt < attempts - 1:
            log.warning("%s failed (%s); retry %d/%d in %.0fs", label or url, error, attempt + 1, attempts - 1, wait)
            _sleep(wait)
    raise error  # type: ignore[misc]  # attempts >= 1, so the loop ran and error is set
