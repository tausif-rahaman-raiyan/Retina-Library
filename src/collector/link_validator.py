"""URL validation, host allowlisting, SSRF blocking, and DRM-exclusion checks."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Sequence
from urllib.parse import urlparse

DRM_OR_PROTECTED_PATTERNS = (
    r"\.mpd(\?|$)",
    r"\.ism(/|$)",
    r"widevine",
    r"fairplay",
    r"playready",
    r"drm",
)


@dataclass(frozen=True)
class LinkValidationResult:
    valid: bool
    normalized_url: str
    reason: str | None = None


def _is_private_or_loopback_ip(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
        return (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return False


def _resolves_to_private_ip(hostname: str) -> bool:
    if hostname in ("localhost", "localhost.localdomain"):
        return True
    if _is_private_or_loopback_ip(hostname):
        return True
    try:
        infos = socket.getaddrinfo(hostname, None)
        for info in infos:
            addr = info[4][0]
            if _is_private_or_loopback_ip(addr):
                return True
    except OSError:
        # DNS resolution may be unavailable in offline unit-test sandboxes; hostname checks still apply.
        return False
    return False


def validate_authorized_url(
    url: str,
    allowed_hosts: Sequence[str],
    *,
    allow_query_params: bool = False,
    resolve_dns: bool = False,
) -> LinkValidationResult:
    raw = (url or "").strip()
    if not raw:
        return LinkValidationResult(False, raw, "Empty URL.")

    parsed = urlparse(raw)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return LinkValidationResult(False, raw, "Only HTTPS URLs with a valid hostname are accepted.")

    if parsed.username or parsed.password:
        return LinkValidationResult(False, raw, "Credential-bearing URLs are not permitted.")

    if not allow_query_params and parsed.query:
        # Allow standard YouTube watch URLs or pagination only when explicitly requested
        return LinkValidationResult(
            False,
            raw,
            "Query-token URLs are rejected unless explicitly permitted for authorized feeds.",
        )

    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or _is_private_or_loopback_ip(host):
        return LinkValidationResult(False, raw, "Loopback and private network addresses are blocked.")

    if resolve_dns and _resolves_to_private_ip(host):
        return LinkValidationResult(False, raw, "Hostname resolves to a private or loopback IP address.")

    normalized_hosts = [h.strip().lower().lstrip("*.") for h in allowed_hosts if h.strip()]
    if not normalized_hosts:
        return LinkValidationResult(False, raw, "SOURCE_ALLOWED_HOSTS is not configured.")

    if not any(host == allowed or host.endswith("." + allowed) for allowed in normalized_hosts):
        return LinkValidationResult(False, raw, f"Host '{host}' is not in SOURCE_ALLOWED_HOSTS.")

    lowered = raw.lower()
    for pattern in DRM_OR_PROTECTED_PATTERNS:
        if re.search(pattern, lowered):
            return LinkValidationResult(False, raw, "Protected/DRM stream URLs are not supported or bypassed.")

    return LinkValidationResult(True, raw)
