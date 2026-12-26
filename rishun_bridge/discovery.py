"""Read-only subnet discovery & protocol handshake verification for MintGW602M gateways."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import subprocess
from dataclasses import dataclass
from typing import Any, Optional

from .protocol import (
    ProtocolRegistry,
    SNGenerator,
    build_get_all_status_cmd,
    build_get_scenes_cmd,
    build_initial_cmd,
    normalize_did,
)
from .redaction import PROTOCOL_DEFAULT_PHONE, gateway_fingerprint, normalize_mac_hex, redact_ip, redact_mac
from .stream_parser import JsonStreamParser

logger = logging.getLogger(__name__)

_EXCLUDED_IFACE_PREFIXES = (
    "lo",
    "docker",
    "br-",
    "veth",
    "virbr",
    "tailscale",
    "utun",
    "wg",
    "tun",
    "tap",
    "awdl",
    "llw",
    "bridge",
    "vmnet",
    "vboxnet",
    "zt",
)


@dataclass
class GatewayProbeResult:
    host: str
    port: int
    gateway_mac: str
    gateway_id: str
    model: str
    initial_packet: dict[str, Any]
    scenes_packet: Optional[dict[str, Any]] = None
    status_packet: Optional[dict[str, Any]] = None


def _is_candidate_lan_ipv4(ip_str: str) -> bool:
    try:
        addr = ipaddress.IPv4Address(ip_str)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_link_local or addr.is_multicast:
        return False
    # Exclude CGNAT / Tailscale 100.64.0.0/10
    if addr in ipaddress.IPv4Network("100.64.0.0/10"):
        return False
    return addr.is_private


def detect_local_ipv4_subnets() -> list[dict[str, str]]:
    """Detect local private IPv4 `/24` LAN subnets without external dependencies."""
    found: list[dict[str, str]] = []
    seen_subnets: set[str] = set()

    def _record(iface: str, ip_str: str) -> None:
        low = iface.lower()
        if any(low.startswith(p) for p in _EXCLUDED_IFACE_PREFIXES):
            return
        if not _is_candidate_lan_ipv4(ip_str):
            return
        net = str(ipaddress.IPv4Network(f"{ip_str}/24", strict=False))
        if net not in seen_subnets:
            seen_subnets.add(net)
            found.append({"interface": iface, "ip": ip_str, "subnet": net})

    # 1. Linux `ip -4 -o addr show`
    try:
        proc = subprocess.run(
            ["ip", "-4", "-o", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            for line in proc.stdout.splitlines():
                m = re.match(r"^\d+:\s+([^\s:]+)\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+", line.strip())
                if m:
                    _record(m.group(1), m.group(2))
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass

    # 2. macOS / BSD `ifconfig`
    if not found:
        try:
            proc = subprocess.run(
                ["ifconfig"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout:
                cur_iface = ""
                for line in proc.stdout.splitlines():
                    if line and not line[0].isspace() and ":" in line:
                        cur_iface = line.split(":", 1)[0].strip()
                    elif cur_iface:
                        m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
                        if m:
                            _record(cur_iface, m.group(1))
        except (FileNotFoundError, subprocess.SubprocessError, OSError):
            pass

    # 3. Cross-platform UDP route fallback (works on Windows too)
    if not found:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.connect(("192.168.0.1", 80))
                local_ip = sock.getsockname()[0]
                _record("default", local_ip)
            finally:
                sock.close()
        except OSError:
            pass

    return found


_STRICT_GATEWAY_MAC_RE = re.compile(
    r"^(?:(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}|[0-9A-Fa-f]{12})$"
)


def _extract_valid_gateway_mac(obj: dict[str, Any], tree: dict[str, Any]) -> str:
    """Return normalized 12-hex MAC only when raw gatewayMac is a strict 48-bit MAC."""
    raw = tree.get("gatewayMac") if tree.get("gatewayMac") is not None else obj.get("gatewayMac")
    if not isinstance(raw, str):
        return ""
    clean = raw.strip()
    if not _STRICT_GATEWAY_MAC_RE.fullmatch(clean):
        return ""
    return normalize_mac_hex(clean)


def _is_valid_initial_response(obj: Any) -> bool:
    """Strictly verify MintGW602M `initial` response markers and room/device structure.

    Rejects empty/minimal responses such as `{"returnCode":"4","rootJson":{"rooms":[]}}`
    that lack both a strict 12-hex 48-bit `gatewayMac` and any populated room/device entries.
    """
    if not isinstance(obj, dict):
        return False
    rc = str(obj.get("returnCode") or "").strip()
    cmd = str(obj.get("Command") or obj.get("command") or "").strip().lower()
    if rc != "4" and cmd != "initial":
        return False

    has_root_json = isinstance(obj.get("rootJson"), dict)
    tree = obj["rootJson"] if has_root_json else obj
    rooms = tree.get("rooms")
    if not isinstance(rooms, list):
        return False

    has_populated_device = False
    for room in rooms:
        if not isinstance(room, dict) or not isinstance(room.get("rdevices"), list):
            return False
        rid_ok = isinstance(room.get("rid"), str) and bool(room["rid"].strip())
        for dev in room["rdevices"]:
            if not isinstance(dev, dict):
                return False
            raw_did = dev.get("did") if dev.get("did") is not None else dev.get("sourceId")
            if rid_ok and isinstance(raw_did, str) and normalize_did(raw_did):
                has_populated_device = True

    has_valid_mac = bool(_extract_valid_gateway_mac(obj, tree))
    return has_valid_mac or has_populated_device


async def probe_gateway_host(
    host: str,
    port: int = 11315,
    *,
    phone_num: str = PROTOCOL_DEFAULT_PHONE,
    connect_timeout: float = 0.8,
    read_timeout: float = 3.0,
    fetch_full: bool = False,
) -> Optional[GatewayProbeResult]:
    """Connect read-only to `host:port`, send `initial` handshake, and verify MintGW602M response."""
    reader: Optional[asyncio.StreamReader] = None
    writer: Optional[asyncio.StreamWriter] = None
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=connect_timeout,
        )
        sn = SNGenerator()
        parser = JsonStreamParser()

        async def _send_json(payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            writer.write(raw)
            await writer.drain()

        await _send_json(build_initial_cmd(phone_num, sn.next_sn()))

        initial_pkt: Optional[dict[str, Any]] = None
        scenes_pkt: Optional[dict[str, Any]] = None
        status_pkt: Optional[dict[str, Any]] = None

        deadline = asyncio.get_running_loop().time() + read_timeout
        while initial_pkt is None:
            rem = deadline - asyncio.get_running_loop().time()
            if rem <= 0:
                return None
            chunk = await asyncio.wait_for(reader.read(8192), timeout=rem)
            if not chunk:
                return None
            for obj in parser.feed(chunk):
                if _is_valid_initial_response(obj):
                    initial_pkt = obj
                    break

        tree = initial_pkt.get("rootJson") if isinstance(initial_pkt.get("rootJson"), dict) else initial_pkt
        raw_mac = _extract_valid_gateway_mac(initial_pkt, tree)
        gw_mac = raw_mac if raw_mac else "UNKNOWN"
        fallback_seed = f"HOST:{host}:{port}"
        gw_id = gateway_fingerprint(gw_mac if gw_mac != "UNKNOWN" else fallback_seed)
        model = str(tree.get("model") or initial_pkt.get("model") or "MINT_GW_602M").strip()

        if fetch_full:
            await asyncio.sleep(0.15)
            await _send_json(build_get_scenes_cmd(phone_num, sn.next_sn()))
            await asyncio.sleep(0.15)
            await _send_json(build_get_all_status_cmd(phone_num, sn.next_sn()))

            full_deadline = asyncio.get_running_loop().time() + max(read_timeout, 2.5)
            while scenes_pkt is None or status_pkt is None:
                rem = full_deadline - asyncio.get_running_loop().time()
                if rem <= 0:
                    break
                try:
                    chunk = await asyncio.wait_for(reader.read(8192), timeout=min(rem, 1.0))
                except asyncio.TimeoutError:
                    break
                if not chunk:
                    break
                for obj in parser.feed(chunk):
                    rc = str(obj.get("returnCode") or "").strip()
                    if rc == "6" and scenes_pkt is None:
                        scenes_pkt = obj
                    elif rc == "5" and status_pkt is None:
                        status_pkt = obj

        return GatewayProbeResult(
            host=host,
            port=port,
            gateway_mac=gw_mac,
            gateway_id=gw_id,
            model=model,
            initial_packet=initial_pkt,
            scenes_packet=scenes_pkt,
            status_packet=status_pkt,
        )
    except Exception:
        return None
    finally:
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass


async def scan_subnet_for_gateways(
    subnet_cidr: str,
    port: int = 11315,
    *,
    phone_num: str = PROTOCOL_DEFAULT_PHONE,
    concurrency: int = 64,
    connect_timeout: float = 0.6,
    read_timeout: float = 2.5,
) -> list[GatewayProbeResult]:
    """Concurrently scan a private IPv4 subnet (up to /24) and verify MintGW602M protocol handshake."""
    net = ipaddress.IPv4Network(subnet_cidr, strict=False)
    if net.prefixlen < 24:
        raise ValueError(f"Refusing to scan subnet larger than /24: {subnet_cidr}")
    if not (net.network_address.is_private or net.network_address.is_loopback):
        raise ValueError(f"Refusing to scan non-private subnet: {subnet_cidr}")

    sem = asyncio.Semaphore(max(1, min(concurrency, 128)))
    hosts = [str(h) for h in net.hosts()]

    async def _probe(ip_str: str) -> Optional[GatewayProbeResult]:
        async with sem:
            return await probe_gateway_host(
                ip_str,
                port,
                phone_num=phone_num,
                connect_timeout=connect_timeout,
                read_timeout=read_timeout,
                fetch_full=False,
            )

    results = await asyncio.gather(*(_probe(h) for h in hosts))
    found = [r for r in results if r is not None]
    # Deduplicate by (host, gateway_id)
    seen: set[tuple[str, str]] = set()
    unique: list[GatewayProbeResult] = []
    for item in found:
        key = (item.host, item.gateway_id)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


async def discover_home(
    *,
    host: Optional[str] = None,
    subnet: Optional[str] = None,
    gateway_id: Optional[str] = None,
    port: int = 11315,
    phone_num: str = PROTOCOL_DEFAULT_PHONE,
    include_all_scenes: bool = False,
    redact: bool = True,
    connect_timeout: float = 0.8,
    read_timeout: float = 3.0,
) -> dict[str, Any]:
    """High-level Agent-native discovery envelope.

    - Explicit `--host`: probes ONLY that exact host (never silently switches hosts).
    - `--subnet` or auto subnet detection: scans `/24`, verifies protocol handshake.
    - `--gateway-id`: safely disambiguates multiple candidates by privacy-safe `gw_<8hex>` fingerprint.
    - Returns `AMBIGUOUS_GATEWAY` when >1 gateways respond (never guesses).
    """
    warnings: list[str] = []
    wanted_gw_id = gateway_id.strip().lower() if gateway_id and gateway_id.strip() else None

    if host and host.strip().lower() != "auto":
        target_host = host.strip()
        probe = await probe_gateway_host(
            target_host,
            port,
            phone_num=phone_num,
            connect_timeout=max(connect_timeout, 2.5),
            read_timeout=read_timeout,
            fetch_full=True,
        )
        if probe is None:
            return {
                "schema_version": "1.0",
                "operation": "discover",
                "status": "error",
                "code": "GATEWAY_NOT_FOUND",
                "retryable": True,
                "requires_user_action": True,
                "next_action": "check_gateway_host_and_network",
                "data": {
                    "target_host": redact_ip(target_host) if redact else target_host,
                    "port": port,
                },
                "warnings": [
                    "Specified host did not respond with a valid MintGW602M `initial` handshake."
                ],
            }
        candidates = [probe]
    else:
        subnets_to_scan: list[str] = []
        if subnet:
            subnets_to_scan.append(subnet.strip())
        else:
            detected = detect_local_ipv4_subnets()
            subnets_to_scan = [d["subnet"] for d in detected]
            if not subnets_to_scan:
                return {
                    "schema_version": "1.0",
                    "operation": "discover",
                    "status": "blocked",
                    "code": "NO_LOCAL_SUBNET",
                    "retryable": False,
                    "requires_user_action": True,
                    "next_action": "specify_subnet_or_host",
                    "data": {"detected_subnets": []},
                    "warnings": [
                        "Could not detect a private LAN /24 interface; pass --host <IP> or --subnet <CIDR>."
                    ],
                }

        all_found: list[GatewayProbeResult] = []
        for cidr in subnets_to_scan:
            try:
                found = await scan_subnet_for_gateways(
                    cidr,
                    port,
                    phone_num=phone_num,
                    connect_timeout=connect_timeout,
                    read_timeout=read_timeout,
                )
                all_found.extend(found)
            except ValueError as exc:
                return {
                    "schema_version": "1.0",
                    "operation": "discover",
                    "status": "error",
                    "code": "INVALID_SUBNET",
                    "retryable": False,
                    "requires_user_action": True,
                    "next_action": "specify_valid_private_cidr",
                    "data": {"subnet": cidr, "detail": str(exc)},
                    "warnings": [],
                }

        if len(all_found) == 0:
            return {
                "schema_version": "1.0",
                "operation": "discover",
                "status": "error",
                "code": "GATEWAY_NOT_FOUND",
                "retryable": True,
                "requires_user_action": True,
                "next_action": "check_gateway_host_and_network",
                "data": {
                    "scanned_subnets": [redact_ip(s.split("/")[0]) + "/24" if redact else s for s in subnets_to_scan],
                    "port": port,
                },
                "warnings": [
                    "No MintGW602M gateway responded on scanned LAN subnets. Verify you are on the developer/smart-home subnet (often 192.168.0.x)."
                ],
            }

        if wanted_gw_id:
            all_found = [c for c in all_found if c.gateway_id.lower() == wanted_gw_id]
            if len(all_found) == 0:
                return {
                    "schema_version": "1.0",
                    "operation": "discover",
                    "status": "error",
                    "code": "GATEWAY_NOT_FOUND",
                    "retryable": True,
                    "requires_user_action": True,
                    "next_action": "check_gateway_host_and_network",
                    "data": {
                        "requested_gateway_id": wanted_gw_id,
                        "scanned_subnets": [redact_ip(s.split("/")[0]) + "/24" if redact else s for s in subnets_to_scan],
                        "port": port,
                    },
                    "warnings": [
                        f"No responding MintGW602M gateway matched --gateway-id {wanted_gw_id}."
                    ],
                }

        if len(all_found) > 1:
            candidate_rows: list[dict[str, Any]] = []
            for idx, c in enumerate(all_found, start=1):
                c_tree = (
                    c.initial_packet.get("rootJson")
                    if isinstance(c.initial_packet.get("rootJson"), dict)
                    else c.initial_packet
                )
                c_rooms = c_tree.get("rooms") if isinstance(c_tree, dict) else []
                candidate_rows.append(
                    {
                        "candidate_index": idx,
                        "host": redact_ip(c.host) if redact else c.host,
                        "port": c.port,
                        "gateway_id": c.gateway_id,
                        "gateway_mac": redact_mac(c.gateway_mac) if redact else c.gateway_mac,
                        "model": c.model,
                        "room_count": len(c_rooms) if isinstance(c_rooms, list) else 0,
                    }
                )
            return {
                "schema_version": "1.0",
                "operation": "discover",
                "status": "blocked",
                "code": "AMBIGUOUS_GATEWAY",
                "retryable": False,
                "requires_user_action": True,
                "next_action": "select_gateway",
                "data": {
                    "candidate_count": len(all_found),
                    "candidates": candidate_rows,
                    "selection_options": {
                        "safe_redacted_command": "python3 -m rishun_bridge discover --gateway-id <gateway_id> --json",
                        "local_exact_ip_command": "python3 -m rishun_bridge discover --no-redact --json",
                    },
                },
                "warnings": [
                    "Multiple gateways responded. Re-run with `--gateway-id <gw_xxxxxxxx>` (safe under default redaction), or run locally with `--no-redact` (do not paste raw output into public chat) and select `--host <EXACT_IP>`."
                ],
            }

        # Re-probe single discovered gateway with full scenes + getallstatus
        selected = all_found[0]
        full_probe = await probe_gateway_host(
            selected.host,
            port,
            phone_num=phone_num,
            connect_timeout=max(connect_timeout, 2.0),
            read_timeout=read_timeout,
            fetch_full=True,
        )
        candidates = [full_probe or selected]

    gw = candidates[0]
    registry = ProtocolRegistry(
        phone_num=phone_num,
        excluded_dids=set(),
        include_all_scenes=include_all_scenes,
        fallback_identity=f"HOST:{gw.host}:{gw.port}",
    )
    registry.parse_initial(gw.initial_packet)
    if gw.scenes_packet is not None:
        registry.parse_scenes(gw.scenes_packet)
    else:
        warnings.append("Gateway did not return scenes list within probe timeout (normal for minimal setups).")
    if gw.status_packet is not None:
        registry.parse_all_status(gw.status_packet)
    else:
        warnings.append("Gateway did not return initial getallstatus snapshot within probe timeout.")

    inventory = registry.build_inventory_summary(redact=redact)
    inventory["gateway"]["host"] = redact_ip(gw.host) if redact else gw.host
    inventory["gateway"]["port"] = gw.port

    if registry.conflicts:
        warnings.append(
            f"Detected {len(registry.conflicts)} channel conflict(s); isolated from automatic control."
        )
    if registry.unknown_devices:
        warnings.append(
            f"Detected {len(registry.unknown_devices)} unknown/unsupported device(s); listed read-only."
        )

    return {
        "schema_version": "1.0",
        "operation": "discover",
        "status": "ok",
        "code": "OK",
        "retryable": False,
        "requires_user_action": bool(registry.conflicts),
        "next_action": "review_conflicts" if registry.conflicts else "generate_deploy_plan",
        "data": inventory,
        "warnings": warnings,
    }
