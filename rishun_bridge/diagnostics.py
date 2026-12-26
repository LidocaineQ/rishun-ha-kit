"""Agent-native environment doctor and layered stack verification (`L1`–`L5`)."""

from __future__ import annotations

import asyncio
import json
import platform
import shutil
import socket
import sys
import urllib.error
import urllib.request
from typing import Any, Optional

from .discovery import detect_local_ipv4_subnets, probe_gateway_host
from .mqtt_client import AsyncMQTTClient
from .protocol import ProtocolRegistry
from .redaction import PROTOCOL_DEFAULT_PHONE, redact_ip, redact_mac


def _tcp_port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def run_doctor(*, redact: bool = True) -> dict[str, Any]:
    """Inspect local host capabilities, LAN interfaces, and existing HA/MQTT services."""
    sys_name = platform.system().lower()
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    has_docker = shutil.which("docker") is not None
    has_systemd = sys_name == "linux" and shutil.which("systemctl") is not None
    subnets = detect_local_ipv4_subnets()

    local_mqtt = _tcp_port_open("127.0.0.1", 1883, timeout=0.6)
    local_ha = _tcp_port_open("127.0.0.1", 8123, timeout=0.6)

    if sys_name == "linux" and has_systemd:
        recommended_route = "route_b_linux_server" if not has_docker else "route_a_or_b_linux_docker"
    elif has_docker:
        recommended_route = "route_a_nas_docker" if sys_name == "linux" else "route_c_always_on_pc"
    else:
        recommended_route = "route_c_always_on_pc"

    warnings: list[str] = []
    if sys.version_info < (3, 9):
        warnings.append(f"Python {py_ver} is below supported minimum 3.9.")
    if len(subnets) >= 2:
        warnings.append(
            "Multiple private LAN subnets detected (dual-NIC setup). Pass --subnet or --host explicitly during discovery."
        )
    if sys_name in ("darwin", "windows"):
        warnings.append(
            "Desktop OS detected: beware sleep/auto-reboot and Docker Desktop host-networking differences; see docs/deploy/route-c-always-on-pc.md."
        )

    formatted_subnets = [
        {
            "interface": s["interface"],
            "ip": redact_ip(s["ip"]) if redact else s["ip"],
            "subnet": (redact_ip(s["subnet"].split("/")[0]) + "/24") if redact else s["subnet"],
        }
        for s in subnets
    ]

    return {
        "schema_version": "1.0",
        "operation": "doctor",
        "status": "ok" if sys.version_info >= (3, 9) else "error",
        "code": "OK" if sys.version_info >= (3, 9) else "UNSUPPORTED_PYTHON",
        "retryable": False,
        "requires_user_action": len(subnets) == 0,
        "next_action": "run_discover" if subnets else "specify_subnet_or_host",
        "data": {
            "os": sys_name,
            "arch": platform.machine(),
            "python_version": py_ver,
            "tools": {
                "docker": has_docker,
                "systemd": has_systemd,
            },
            "existing_local_services": {
                "mqtt_1883_open": local_mqtt,
                "homeassistant_8123_open": local_ha,
            },
            "detected_lan_subnets": formatted_subnets,
            "recommended_route": recommended_route,
        },
        "warnings": warnings,
    }


async def _check_mqtt_l3(
    mqtt_host: str,
    mqtt_port: int,
    mqtt_user: Optional[str],
    mqtt_password: Optional[str],
    topic_prefix: str,
    timeout: float = 4.0,
) -> dict[str, Any]:
    client = AsyncMQTTClient(
        host=mqtt_host,
        port=mqtt_port,
        username=mqtt_user or None,
        password=mqtt_password or None,
        ack_timeout=timeout,
        reconnect_min_delay=timeout + 1.0,
    )
    client.add_subscription(f"{topic_prefix}/+/bridge/availability", qos=1)
    try:
        await client.start()
        await client.wait_connected(timeout=timeout)
        return {"status": "pass", "detail": "MQTT CONNECT + SUBACK succeeded"}
    except Exception as exc:
        return {"status": "fail", "detail": str(exc)}
    finally:
        await client.stop()


def _check_ha_l4_l5(
    ha_url: str,
    ha_token: Optional[str],
    *,
    expected_gateway_id: Optional[str] = None,
    expected_min_entities: int = 1,
    timeout: float = 5.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    clean_url = ha_url.rstrip("/")
    if not ha_token:
        return (
            {
                "status": "not_verified",
                "detail": "HA_TOKEN not provided; skipped authenticated Home Assistant API check.",
            },
            {
                "status": "not_verified",
                "detail": "Requires HA_TOKEN to inspect synced rishun entity states.",
            },
        )
    try:
        req = urllib.request.Request(
            f"{clean_url}/api/states",
            headers={"Authorization": f"Bearer {ha_token}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            states = json.loads(resp.read().decode("utf-8"))
        if not isinstance(states, list):
            return (
                {"status": "fail", "detail": "Unexpected /api/states payload"},
                {"status": "not_verified", "detail": "Blocked by L4"},
            )
        gw_slug_low = (expected_gateway_id or "").strip().lower()
        rishun_entities = [
            s
            for s in states
            if isinstance(s, dict)
            and (
                (gw_slug_low and gw_slug_low in str(s.get("entity_id", "")).lower())
                or "rishun" in str(s.get("entity_id", "")).lower()
                or "日顺" in str((s.get("attributes") or {}).get("friendly_name", ""))
            )
        ]
        known_states = [
            s
            for s in rishun_entities
            if str(s.get("state", "")).lower() not in ("unknown", "unavailable", "")
        ]
        total_found = len(rishun_entities)
        active_count = len(known_states)
        min_expected = max(1, int(expected_min_entities))

        if total_found == 0:
            l4_status = "fail"
            l4_detail = "HA API reachable, but 0 Rishun MQTT entities found yet."
        elif total_found < min_expected:
            l4_status = "warn"
            l4_detail = (
                f"Found {total_found} Rishun entities in Home Assistant, "
                f"fewer than expected minimum {min_expected} from L2 gateway inventory."
            )
        else:
            l4_status = "pass"
            l4_detail = f"Found {total_found} Rishun entities in Home Assistant."

        l4 = {
            "status": l4_status,
            "rishun_entity_count": total_found,
            "expected_min_entities": min_expected,
            "detail": l4_detail,
        }

        if total_found == 0:
            l5_status = "not_verified"
            l5_detail = "No Rishun entities registered yet."
        elif active_count == 0:
            l5_status = "fail"
            l5_detail = (
                f"0/{total_found} Rishun entities have live states (all are unknown/unavailable); "
                "bridge availability or MQTT state sync is failing."
            )
        elif active_count < total_found:
            l5_status = "warn"
            l5_detail = (
                f"{active_count}/{total_found} Rishun entities have live non-unknown states "
                f"({total_found - active_count} unknown/unavailable)."
            )
        else:
            l5_status = "pass"
            l5_detail = f"{active_count}/{total_found} Rishun entities have live non-unknown states."

        l5 = {
            "status": l5_status,
            "active_state_count": active_count,
            "total_entity_count": total_found,
            "detail": l5_detail,
        }
        return l4, l5
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        return (
            {"status": "fail", "detail": f"HA API check failed: {exc}"},
            {"status": "not_verified", "detail": "Blocked by L4"},
        )


async def run_verify(
    *,
    gateway_host: str,
    gateway_port: int = 11315,
    mqtt_host: str = "127.0.0.1",
    mqtt_port: int = 1883,
    mqtt_user: Optional[str] = None,
    mqtt_password: Optional[str] = None,
    ha_url: Optional[str] = "http://127.0.0.1:8123",
    ha_token: Optional[str] = None,
    topic_prefix: str = "rishun2ha",
    phone_num: str = PROTOCOL_DEFAULT_PHONE,
    redact: bool = True,
) -> dict[str, Any]:
    """Execute read-only layered verification (`L1`–`L5`) without triggering physical devices."""
    warnings: list[str] = []

    # L1: Network TCP reachability
    gw_tcp = _tcp_port_open(gateway_host, gateway_port, timeout=2.0) if gateway_host and gateway_host != "auto" else False
    mqtt_tcp = _tcp_port_open(mqtt_host, mqtt_port, timeout=2.0)
    ha_tcp = False
    if ha_url:
        try:
            stripped = ha_url.split("://", 1)[-1].split("/", 1)[0]
            h_host, h_port_s = (stripped.rsplit(":", 1) + ["8123"])[:2] if ":" in stripped else (stripped, "8123")
            ha_tcp = _tcp_port_open(h_host, int(h_port_s), timeout=2.0)
        except Exception:
            ha_tcp = False

    l1 = {
        "status": "pass" if (gw_tcp and mqtt_tcp) else "fail",
        "gateway_tcp_open": gw_tcp,
        "mqtt_tcp_open": mqtt_tcp,
        "ha_http_tcp_open": ha_tcp,
    }

    # L2: Gateway protocol handshake & inventory check
    if gw_tcp:
        probe = await probe_gateway_host(
            gateway_host,
            gateway_port,
            phone_num=phone_num,
            connect_timeout=2.5,
            read_timeout=3.0,
            fetch_full=False,
        )
        if probe is not None:
            reg = ProtocolRegistry(phone_num=phone_num)
            reg.parse_initial(probe.initial_packet)
            l2 = {
                "status": "pass",
                "gateway_id": probe.gateway_id,
                "gateway_mac": redact_mac(probe.gateway_mac) if redact else probe.gateway_mac,
                "model": probe.model,
                "discovered_channels": len(reg.channels),
                "discovered_sensors": len(reg.sensors),
            }
        else:
            l2 = {
                "status": "fail",
                "detail": "TCP port open, but peer did not return a valid MintGW602M `initial` packet.",
            }
    else:
        l2 = {"status": "fail", "detail": "Skipped because L1 gateway TCP failed."}

    # L3: MQTT authentication + subscribe
    if mqtt_tcp:
        l3 = await _check_mqtt_l3(
            mqtt_host, mqtt_port, mqtt_user, mqtt_password, topic_prefix
        )
    else:
        l3 = {"status": "fail", "detail": "Skipped because L1 MQTT TCP failed."}

    # L4 & L5: Home Assistant API + live entity state
    expected_gw_id = l2.get("gateway_id") if l2.get("status") == "pass" else None
    expected_min = (
        int(l2.get("discovered_channels", 0)) + int(l2.get("discovered_sensors", 0))
        if l2.get("status") == "pass"
        else 1
    )
    if ha_url and ha_tcp:
        l4, l5 = _check_ha_l4_l5(
            ha_url,
            ha_token,
            expected_gateway_id=expected_gw_id,
            expected_min_entities=max(1, expected_min),
        )
    elif ha_url:
        l4 = {"status": "fail", "detail": "Home Assistant HTTP port unreachable."}
        l5 = {"status": "not_verified", "detail": "Blocked by L4"}
    else:
        l4 = {"status": "not_verified", "detail": "HA URL not provided."}
        l5 = {"status": "not_verified", "detail": "HA URL not provided."}

    core_ok = l1["status"] == "pass" and l2["status"] == "pass" and l3["status"] == "pass"
    ha_failed = l4["status"] == "fail" or l5["status"] == "fail"
    ha_unverified = l4["status"] == "not_verified" or l5["status"] == "not_verified"
    ha_warn = l4["status"] == "warn" or l5["status"] == "warn"

    if not core_ok or ha_failed:
        overall_status = "error"
        code = "VERIFY_FAILED"
        next_action = "inspect_failed_layer"
    elif ha_unverified:
        overall_status = "partial"
        code = "CORE_OK_HA_NOT_VERIFIED"
        next_action = "verify_ha_mqtt_entities"
        warnings.append(
            "Gateway and MQTT passed (L1–L3), but L4–L5 Home Assistant entity checks were not verified (pass --ha-token or check HA UI)."
        )
    elif ha_warn:
        overall_status = "partial"
        code = "HA_STATE_PARTIAL"
        next_action = "inspect_unavailable_entities"
        warnings.append(
            "Gateway and MQTT passed, but Home Assistant entities or live states are only partially available; inspect L4/L5 details."
        )
    else:
        overall_status = "ok"
        code = "OK"
        next_action = "proceed_to_phase_4_or_done"

    return {
        "schema_version": "1.0",
        "operation": "verify",
        "status": overall_status,
        "code": code,
        "retryable": overall_status != "ok",
        "requires_user_action": overall_status != "ok",
        "next_action": next_action,
        "data": {
            "gateway_host": redact_ip(gateway_host) if redact else gateway_host,
            "mqtt_host": redact_ip(mqtt_host) if redact else mqtt_host,
            "layers": {
                "L1_network": l1,
                "L2_gateway_protocol": l2,
                "L3_mqtt_auth": l3,
                "L4_ha_entities": l4,
                "L5_ha_state_sync": l5,
            },
        },
        "warnings": warnings,
    }
