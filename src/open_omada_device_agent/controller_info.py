"""Read the controller ID from the controller's web ``/api/info`` page.

The agent needs the controller ID: it goes in ``header.dest`` of every
adoption message. Controller 6.3.0.112 sends it in ``header.dest`` of
PRE_ADOPT_REQUEST, but 6.3.14.2 leaves ``dest`` out (Observed). The
controller's web server answers ``GET /api/info`` without a sign-in, and its
``result.omadacId`` is the same ID (Observed: 6.3.14.2 on port 443).
"""
from __future__ import annotations

import http.client
import json
import logging
import re
import ssl
import urllib.request
from collections.abc import Callable, Iterable
from pathlib import Path

log = logging.getLogger("open_omada.controller_info")

# 443 for a controller built into a gateway or an OC controller, 8043 for the
# software controller's default HTTPS port.
API_INFO_PORTS = (443, 8043)
_CONTROLLER_ID = re.compile(r"^[0-9A-Fa-f]{32}$")
_MAX_BODY = 16 * 1024

Fetch = Callable[[str, ssl.SSLContext, float], bytes]


def _fetch(url: str, context: ssl.SSLContext, timeout: float) -> bytes:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
        return response.read(_MAX_BODY)


def tls_context(verify: bool, ca_file: Path | None) -> ssl.SSLContext:
    """A client context that follows ``OMADA_TLS_VERIFY`` and ``OMADA_TLS_CA_FILE``."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    if verify:
        if ca_file:
            context.load_verify_locations(cafile=ca_file)
        else:
            context.load_default_certs()
    else:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def parse_controller_id(raw: bytes) -> str:
    """``result.omadacId`` from an ``/api/info`` body, or "" if there is none."""
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return ""
    result = data.get("result") if isinstance(data, dict) else None
    controller_id = result.get("omadacId") if isinstance(result, dict) else None
    if isinstance(controller_id, str) and _CONTROLLER_ID.fullmatch(controller_id):
        return controller_id
    return ""


def fetch_controller_id(
    host: str,
    *,
    context: ssl.SSLContext,
    ports: Iterable[int] = API_INFO_PORTS,
    timeout: float = 3.0,
    fetch: Fetch = _fetch,
) -> str:
    """Ask the controller's web server for its ID. Return "" if no port gives one."""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    for port in ports:
        url = f"https://{host}:{port}/api/info"
        try:
            controller_id = parse_controller_id(fetch(url, context, timeout))
        except (OSError, ValueError, http.client.HTTPException) as exc:
            log.info("No controller ID from %s: %s", url, exc)
            continue
        if controller_id:
            log.info("Controller ID %s read from %s", controller_id, url)
            return controller_id
        log.info("No controller ID in the answer from %s", url)
    return ""
