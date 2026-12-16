# -*- coding: utf-8 -*-
"""ComfyUI HTTP transport with an INJECTABLE callable (stdlib only).

``fetch_json`` talks to a ComfyUI server:

- ``GET {base}/system_stats``  -> reachability + basic server info
- ``GET {base}/object_info``   -> installed node classes + loader combos

The HTTP layer is injectable: pass ``http_get(url, timeout) -> (status, body)``
to avoid real sockets entirely (unit tests do exactly that — NO network).
The default implementation uses :mod:`urllib.request`.

Base URL resolution order: explicit argument > ``COMFY_API`` env var >
``http://127.0.0.1:8188`` (ComfyUI default).

Anything that goes wrong (unreachable, non-200, bad JSON, timeout) becomes a
result dict with ``status == "blocked"`` and a readable ``reason`` — never an
exception escaping to the caller, never a crash.
"""

import json
import os
import urllib.request

#: Default ComfyUI API base (ComfyUI's stock port).
DEFAULT_BASE = "http://127.0.0.1:8188"

#: Env var overriding the default base when no argument is given.
BASE_ENV_VAR = "COMFY_API"

#: Request timeout in seconds (DESKTOP_ENV D0 spec: 3-5s window).
DEFAULT_TIMEOUT = 4.0


def resolve_base(base=None, environ=None):
    """Return the ComfyUI base URL: arg > COMFY_API env > default."""
    if base:
        return str(base).rstrip("/")
    env = os.environ if environ is None else environ
    from_env = env.get(BASE_ENV_VAR)
    if from_env:
        return str(from_env).rstrip("/")
    return DEFAULT_BASE


def _default_http_get(url, timeout):
    """Real HTTP GET via urllib. Returns (status_code, bytes)."""
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # nosec - caller-supplied base
        return int(resp.status), resp.read()


def fetch_json(base, path, http_get=None, timeout=None):
    """GET ``{base}{path}`` and parse JSON.

    Returns one of::

        {"status": "ok",      "data": <parsed JSON>}
        {"status": "blocked", "reason": "<readable failure reason>"}

    Never raises. ``http_get`` defaults to :func:`_default_http_get`.
    """
    getter = http_get or _default_http_get
    url = resolve_base(base) + path
    effective_timeout = DEFAULT_TIMEOUT if timeout is None else timeout
    try:
        status, body = getter(url, effective_timeout)
    except Exception as exc:  # urllib errors, timeouts, socket errors, fake-transport errors
        return {"status": "blocked",
                "reason": "GET %s failed: %s: %s" % (url, type(exc).__name__, exc)}
    if status != 200:
        return {"status": "blocked",
                "reason": "GET %s returned HTTP %s" % (url, status)}
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except Exception as exc:
        return {"status": "blocked",
                "reason": "GET %s returned invalid JSON: %s" % (url, exc)}
    return {"status": "ok", "data": data}


def get_system_stats(base, http_get=None, timeout=None):
    """Fetch ``/system_stats`` (DESKTOP_ENV §四: API unreachable -> blocked)."""
    return fetch_json(base, "/system_stats", http_get=http_get, timeout=timeout)


def get_object_info(base, http_get=None, timeout=None):
    """Fetch ``/object_info`` (node classes + loader combo lists)."""
    return fetch_json(base, "/object_info", http_get=http_get, timeout=timeout)
