"""Clients for the systems a company already runs: Jira, GitHub, and more to come.

Credentials come only from environment variables, read when a client is built, and never go into
the store, a trace, an event or an error message. Every client takes an ``http`` function, so
tests and demos can swap in a fake service without a network.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

Http = Callable[..., Any]


class HttpError(RuntimeError):
    def __init__(self, method: str, url: str, status: int, body: str) -> None:
        super().__init__(f"{method} {url} -> HTTP {status}: {body[:300]}")
        self.status = status


def request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: Any = None,
    timeout: float = 20,
) -> Any:
    """Send one JSON request and return the decoded JSON reply (None for an empty reply)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https or a local fake
            raw = resp.read().decode() or "null"
    except urllib.error.HTTPError as exc:
        raise HttpError(method, url, exc.code, exc.read().decode(errors="replace")) from None
    return json.loads(raw)
