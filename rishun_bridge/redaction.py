"""Runtime and diagnostic data sanitization utilities.

Prevents sensitive gateway identifiers (hardware MACs, 20-hex sub-device MACs,
engineering certificates, sync codes, location strings, IPv4 host octets,
phone numbers, passwords, and tokens) from leaking into logs, crash traces,
or AI Agent conversation contexts.
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
from typing import Any

PROTOCOL_DEFAULT_PHONE = "1008610086"

_MAC_COLON_RE = re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MAINLAND_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_BEARER_RE = re.compile(r"(?i)\b(Bearer\s+)[A-Za-z0-9._\-+/=]{8,}")
_GH_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,})\b")

_MAC_KEYS = frozenset({"gatewaymac", "mac", "dmac", "expected_gateway_mac", "bssid"})
_CERT_KEYS = frozenset({"project_cert", "projectcert", "engineer_cert", "cert_no", "cert"})
_SYNCCODE_KEYS = frozenset({"synccode", "sync_code"})
_LOCATION_KEYS = frozenset({"glocation", "location", "address", "house_no", "room_no"})
_SECRET_KEYS = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "mqtt_password",
        "token",
        "ha_token",
        "access_token",
        "secret",
        "api_key",
        "authorization",
    }
)
_PHONE_KEYS = frozenset({"phonenum", "phone_num", "phone", "mobile"})
_HOST_KEYS = frozenset({"ip", "host", "gateway_host", "mqtt_host", "client_ip"})

_SAFE_EMAIL_DOMAINS = frozenset({"example.com", "example.org", "example.net", "localhost"})


def normalize_mac_hex(raw_mac: Any) -> str:
    """Normalize a MAC-like value to uppercase hex characters only."""
    s = re.sub(r"[^0-9A-Fa-f]", "", str(raw_mac or "").strip()).upper()
    return s


_RAW_MAC_SEED_RE = re.compile(
    r"^(?:(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|[0-9A-Fa-f]{12}|[0-9A-Fa-f]{20})$"
)


def gateway_fingerprint(raw_mac: Any) -> str:
    """Return a deterministic privacy-safe gateway slug `gw_<8-hex-sha256>`.

    Never exposes raw OUI or serial bytes while preserving stable uniqueness
    across reboots and multi-gateway deployments.
    """
    raw_str = str(raw_mac or "").strip()
    if not raw_str or raw_str.upper() == "UNKNOWN":
        return "gw_unknown"
    if re.fullmatch(r"gw_[0-9a-f]{8}", raw_str.lower()):
        return raw_str.lower()
    if _RAW_MAC_SEED_RE.fullmatch(raw_str):
        seed = normalize_mac_hex(raw_str)
    else:
        seed = raw_str.upper()
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]
    return f"gw_{digest}"


def matches_gateway_identity(actual_mac: Any, expected: Any) -> bool:
    """Check if `actual_mac` matches `expected` (accepting raw MAC or `gw_<8hex>` slug)."""
    exp_str = str(expected or "").strip()
    if not exp_str:
        return True
    act_str = str(actual_mac or "").strip()
    if not act_str or act_str.upper() == "UNKNOWN":
        return False
    if exp_str.lower().startswith("gw_"):
        return gateway_fingerprint(act_str) == exp_str.lower()
    return normalize_mac_hex(act_str) == normalize_mac_hex(exp_str)


def redact_mac(value: Any) -> str:
    """Replace a raw 12-hex MAC or 20-hex `dmac` with a non-reversible fingerprint tag."""
    s = str(value or "").strip()
    if not s or s.upper() == "UNKNOWN":
        return s or "UNKNOWN"
    if s.startswith("<REDACTED_MAC:"):
        return s
    fp = gateway_fingerprint(s)[3:]
    return f"<REDACTED_MAC:{fp}>"


def redact_ip(value: Any) -> str:
    """Mask host-identifying octets of non-loopback IPv4 addresses."""
    s = str(value or "").strip()
    if not s or s.lower() in ("auto", "localhost"):
        return s
    try:
        ip = ipaddress.ip_address(s)
    except ValueError:
        return redact_text(s)

    if isinstance(ip, ipaddress.IPv4Address):
        if ip.is_loopback:
            return str(ip)
        octets = str(ip).split(".")
        # Mask broader octets for CGNAT/Tailscale (100.64.0.0/10) and 10.0.0.0/8
        first, second = int(octets[0]), int(octets[1])
        if first == 100 and 64 <= second <= 127:
            return "100.xxx.xxx.xxx"
        if first == 10:
            return "10.xxx.xxx.xxx"
        return f"{octets[0]}.{octets[1]}.{octets[2]}.xxx"

    if ip.is_loopback:
        return str(ip)
    return "<REDACTED_IPV6>"


def redact_secret(value: Any) -> str:
    """Mask non-empty secrets/passwords/tokens."""
    s = str(value or "")
    if not s:
        return ""
    return "***REDACTED***"


def redact_phone(value: Any) -> str:
    """Preserve the protocol placeholder `1008610086` and redact real phone numbers."""
    s = str(value or "").strip()
    if not s or s == PROTOCOL_DEFAULT_PHONE:
        return s
    return "<REDACTED_PHONE>"


def sanitize_untrusted_label(text: Any, max_len: int = 64) -> str:
    """Strip control characters and newlines from untrusted gateway names.

    Protects logs, generated YAML comments, and AI Agent contexts against
    control-character smuggling or multi-line prompt injection inside device names.
    """
    raw = str(text or "")
    cleaned = "".join(ch if (ch >= " " and ch != "\x7f") else " " for ch in raw)
    collapsed = " ".join(cleaned.split())
    if len(collapsed) > max_len:
        return collapsed[:max_len].rstrip()
    return collapsed


def redact_text(text: str) -> str:
    """Scrub embedded tokens, MACs, emails, mainland phone numbers, and IPs from free text."""
    if not text:
        return text

    out = _JWT_RE.sub("***REDACTED_JWT***", text)
    out = _GH_TOKEN_RE.sub("***REDACTED_TOKEN***", out)
    out = _BEARER_RE.sub(r"\1***REDACTED***", out)
    out = _MAC_COLON_RE.sub(lambda m: redact_mac(m.group(0)), out)

    def _replace_email(match: re.Match[str]) -> str:
        domain = match.group(1).lower()
        if domain in _SAFE_EMAIL_DOMAINS:
            return match.group(0)
        return "<REDACTED_EMAIL>"

    out = _EMAIL_RE.sub(_replace_email, out)
    out = _MAINLAND_PHONE_RE.sub("<REDACTED_PHONE>", out)

    def _replace_ip(match: re.Match[str]) -> str:
        candidate = match.group(0)
        try:
            ipaddress.IPv4Address(candidate)
        except ValueError:
            return candidate
        return redact_ip(candidate)

    out = _IPV4_RE.sub(_replace_ip, out)
    return out


def redact_gateway_payload(payload: Any) -> Any:
    """Return a deep-copied structure with all sensitive gateway and auth fields redacted."""
    if isinstance(payload, dict):
        sanitized: dict[str, Any] = {}
        for k, v in payload.items():
            key_str = str(k)
            key_low = key_str.strip().lower()
            if key_low in _MAC_KEYS:
                sanitized[key_str] = redact_mac(v) if v not in (None, "") else v
            elif key_low in _CERT_KEYS:
                sanitized[key_str] = "<REDACTED_CERT>" if v not in (None, "") else v
            elif key_low in _SYNCCODE_KEYS:
                sanitized[key_str] = "<REDACTED_SYNCCODE>" if v not in (None, "") else v
            elif key_low in _LOCATION_KEYS:
                sanitized[key_str] = "<REDACTED_LOCATION>" if v not in (None, "") else v
            elif key_low in _SECRET_KEYS:
                sanitized[key_str] = redact_secret(v) if v is not None else None
            elif key_low in _PHONE_KEYS:
                sanitized[key_str] = redact_phone(v) if v is not None else None
            elif key_low in _HOST_KEYS and isinstance(v, str):
                sanitized[key_str] = redact_ip(v)
            else:
                sanitized[key_str] = redact_gateway_payload(v)
        return sanitized

    if isinstance(payload, list):
        return [redact_gateway_payload(item) for item in payload]

    if isinstance(payload, tuple):
        return tuple(redact_gateway_payload(item) for item in payload)

    if isinstance(payload, str):
        # Also catch bare 20-hex sub-device MACs if they appear in unkeyed strings
        if re.fullmatch(r"[0-9A-Fa-f]{20}", payload.strip()):
            return redact_mac(payload)
        return redact_text(payload)

    return payload
