"""Open the TLS connection an ECSP V2 session runs on."""
from __future__ import annotations

import socket
import ssl


def open_ecsp_tls(
    host: str,
    port: int,
    *,
    timeout: float,
    verify: bool,
    ca_file: str | None = None,
) -> ssl.SSLSocket:
    """Connect to the controller with TLS 1.2, as an EAP does."""
    raw_sock = socket.create_connection((host, port), timeout=timeout)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.maximum_version = ssl.TLSVersion.TLSv1_2

    if verify:
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        if ca_file:
            ctx.load_verify_locations(cafile=ca_file)
        else:
            ctx.load_default_certs()
    else:
        # Omada device-management endpoints commonly use private/self-signed
        # certificates. Verification is therefore operator-controlled.
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE

    try:
        sock = ctx.wrap_socket(raw_sock, server_hostname=host)
    except BaseException:
        raw_sock.close()
        raise
    sock.settimeout(timeout)
    return sock
