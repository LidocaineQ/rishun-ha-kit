#!/usr/bin/env python3
"""Repository privacy & PII sanitization gate.

Scans EVERY text file in the repository (including this scanner itself) and
exits non-zero if any real hardware MACs, personal phone numbers, non-example
emails, tokens, `project_cert` assignments, non-allowlisted personal domains,
absolute home-directory usernames, apartment building/unit/room codes,
Tailscale CGNAT host IPs, or property intercom IPs appear.

Manual pre-publish checklist (items automated regex cannot prove with 100% certainty):
- Verify `git log --format='%an <%ae>'` uses a privacy-safe / GitHub noreply email.
- Verify no screenshots or binary images contain unit numbers, QR codes, or tokens.
- Verify free-text Chinese prose contains no real estate compound names.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

# Explicit synthetic placeholders allowed in documentation and unit tests
ALLOWED_SYNTHETIC_MACS: frozenset[str] = frozenset(
    {
        "020000AABBCC",
        "020000112233",
        "020000445566",
        "02:00:00:AA:BB:CC",
        "02:00:00:11:22:33",
        "02:00:00:44:55:66",
        "00:00:00:00:00:00",
        "FF:FF:FF:FF:FF:FF",
        "AA:BB:CC:DD:EE:FF",
        "00010000000000010A01",
        "00010000000000010A02",
        "00010000000000010A03",
        "00010000000000010A04",
    }
)

ALLOWED_EMAIL_DOMAINS: frozenset[str] = frozenset(
    {"example.com", "example.org", "example.net", "localhost", "users.noreply.github.com"}
)

ALLOWED_PHONE_PLACEHOLDERS: frozenset[str] = frozenset({"1008610086"})

ALLOWED_HOME_USERNAMES: frozenset[str] = frozenset(
    {
        "user",
        "youruser",
        "username",
        "example",
        "homeassistant",
        "rishun",
        "rishun-bridge",
        "runner",
        "root",
        "ubuntu",
        "debian",
        "mint",
        "pi",
        "admin",
    }
)

ALLOWED_CERT_PLACEHOLDERS: frozenset[str] = frozenset(
    {"example", "placeholder", "redacted", "your_cert", "your-cert", "changeme", "dummy"}
)

# Public documentation, software registry, vendor, and RFC example domains allowed in URLs/hosts
ALLOWED_PUBLIC_DOMAINS: frozenset[str] = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "localhost",
        "homeassistant.local",
        "github.com",
        "raw.githubusercontent.com",
        "ghcr.io",
        "docker.io",
        "hub.docker.com",
        "docs.docker.com",
        "pypi.org",
        "python.org",
        "home-assistant.io",
        "hacs.xyz",
        "cloudflare.com",
        "dash.cloudflare.com",
        "one.dash.cloudflare.com",
        "developers.cloudflare.com",
        "bemfa.com",
        "cloud.bemfa.com",
        "aliyun.com",
        "dnspod.cn",
        "cloud.tencent.com",
        "mi.com",
        "xiaomi.com",
        "json-schema.org",
        "opensource.org",
        "eclipse.org",
        "mosquitto.org",
        "tailscale.com",
        "zerotier.com",
        "openwrt.org",
        "synology.com",
        "qnap.com",
        "roborock.com",
        "midea.com",
    }
)


def _domain_allowed(host: str) -> bool:
    low = host.strip().lower().rstrip(".")
    if low in ALLOWED_PUBLIC_DOMAINS:
        return True
    for base in ALLOWED_PUBLIC_DOMAINS:
        if low.endswith("." + base):
            return True
    return False


_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("colon_mac", re.compile(r"\b(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}\b")),
    ("dmac_20hex", re.compile(r"\b000100[0-9A-Fa-f]{14}\b")),
    ("mainland_phone", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("email", re.compile(r"\b[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{16,}|github_pat_[A-Za-z0-9_]{16,})\b")),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("hex_32_secret", re.compile(r"(?i)(?:uid|token|secret|key)\s*[:=]\s*['\"]?[0-9a-f]{32,}['\"]?")),
    (
        "project_cert",
        re.compile(
            r"""(?i)(?:["']?)\b(?:project_cert|projectcert|cert_id|certificate_id)\b(?:["']?)\s*[:=]\s*["']?([A-Za-z0-9._-]{6,})["']?"""
        ),
    ),
    (
        "home_path_username",
        re.compile(r"(?:/Users/|/home/|C:\\Users\\)([A-Za-z0-9._-]{2,32})\b"),
    ),
    (
        "apartment_unit_code",
        re.compile(
            r"(?:\d{1,3}\s*[栋幢座号#]\s*[-–]?\s*\d{1,3}\s*(?:单元|楼|层)?\s*[-–]?\s*\d{2,4}\s*[室户房]?|\b\d{1,2}[栋幢座]\d{3,4}[室户房]?\b)"
        ),
    ),
    (
        "private_domain",
        re.compile(r"\bhttps?://([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)(?::\d+)?"),
    ),
    (
        "bare_domain",
        re.compile(
            r"(?<![A-Za-z0-9@._/-])\b([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.(?:top|xyz|cn|com|net|org|me|cc|vip|icu|site|club|tech|online|store|live|work|info|biz|hk|tw|sg))\b(?![A-Za-z0-9_(-])"
        ),
    ),
    ("real_ipv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")),
]

# Optional maintainer-only local blocklist via env var (comma-separated regex terms, never committed to repo)
_EXTRA_TERMS_RAW = os.environ.get("SANITIZATION_EXTRA_PATTERNS", "").strip()
if _EXTRA_TERMS_RAW:
    _extra_parts = [t.strip() for t in _EXTRA_TERMS_RAW.split(",") if t.strip()]
    if _extra_parts:
        _RULES.append(
            ("extra_local_pattern", re.compile("(?i)(?:" + "|".join(_extra_parts) + ")"))
        )

_IGNORED_DIRS: frozenset[str] = frozenset(
    {".git", "__pycache__", ".pytest_cache", ".venv", "venv", "node_modules"}
)


def _is_disallowed_ip(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return False
    # Allow RFC CIDR network base addresses used in filter definitions
    if ip_str in ("100.64.0.0", "10.0.0.0"):
        return False
    # Block Tailscale CGNAT 100.64.0.0/10 host IPs
    if addr in ipaddress.IPv4Network("100.64.0.0/10"):
        return True
    # Block 10.0.0.0/8 private/intercom host IPs
    if addr in ipaddress.IPv4Network("10.0.0.0/8"):
        return True
    return False


def scan_text(text: str, rel_path: str) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule_name, pattern in _RULES:
            for match in pattern.finditer(line):
                val = match.group(0)
                if rule_name == "colon_mac":
                    if val.upper() in ALLOWED_SYNTHETIC_MACS:
                        continue
                elif rule_name == "dmac_20hex":
                    if val.upper() in ALLOWED_SYNTHETIC_MACS:
                        continue
                elif rule_name == "mainland_phone":
                    if val in ALLOWED_PHONE_PLACEHOLDERS:
                        continue
                elif rule_name == "email":
                    domain = match.group(1).lower()
                    if domain in ALLOWED_EMAIL_DOMAINS:
                        continue
                elif rule_name == "project_cert":
                    cert_val = match.group(1).lower()
                    if any(tok in cert_val for tok in ALLOWED_CERT_PLACEHOLDERS):
                        continue
                elif rule_name == "home_path_username":
                    uname = match.group(1).lower()
                    if uname in ALLOWED_HOME_USERNAMES:
                        continue
                elif rule_name in ("private_domain", "bare_domain"):
                    host = match.group(1).lower()
                    if host in ("logger.info", "logging.info"):
                        continue
                    # Skip IPv4 literals handled by real_ipv4 rule
                    try:
                        ipaddress.IPv4Address(host)
                        continue
                    except ValueError:
                        pass
                    if _domain_allowed(host):
                        continue
                elif rule_name == "real_ipv4":
                    if not _is_disallowed_ip(val):
                        continue

                findings.append(
                    {
                        "file": rel_path,
                        "line": lineno,
                        "rule": rule_name,
                        "match_preview": val[:20] + ("..." if len(val) > 20 else ""),
                    }
                )
    return findings


def scan_directory(root: Path) -> list[dict[str, Any]]:
    """Scan all text files under `root` including this scanner script itself."""
    findings: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*")):
        if any(part in _IGNORED_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="ignore")
        rel = str(path.relative_to(root))
        findings.extend(scan_text(text, rel))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify repository contains zero leaked PII or secrets.")
    parser.add_argument("--root", default=".", help="Repository root directory (default: .)")
    parser.add_argument("--strict", action="store_true", help="Exit 1 on any finding (default behavior)")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    findings = scan_directory(root)
    report = {
        "ok": len(findings) == 0,
        "finding_count": len(findings),
        "findings": findings,
        "manual_checklist": [
            "Verify git author/committer email uses GitHub noreply or non-personal email.",
            "Verify screenshots/images contain no unit numbers, QR codes, or real credentials.",
            "Verify free-text prose contains no real estate compound names.",
        ],
    }
    if args.as_json:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    else:
        if report["ok"]:
            sys.stdout.write("SANITIZATION PASS: 0 sensitive items detected.\n")
        else:
            sys.stdout.write(f"SANITIZATION FAIL: {len(findings)} finding(s):\n")
            for f in findings:
                sys.stdout.write(f"  - {f['file']}:{f['line']} [{f['rule']}] {f['match_preview']}\n")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
