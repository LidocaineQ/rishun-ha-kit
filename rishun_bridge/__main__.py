"""CLI and Agent-native entry point for `python3 -m rishun_bridge`.

Supports:
- `python3 -m rishun_bridge` / `python3 -m rishun_bridge run` (daemon mode)
- `python3 -m rishun_bridge doctor --json` (environment & route preflight)
- `python3 -m rishun_bridge discover [--host IP | --subnet CIDR] --json [--redact|--no-redact]`
- `python3 -m rishun_bridge verify --gateway-host IP --json`
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import signal
import sys
from typing import Any, Optional

from .bridge import BridgeConfig, RishunBridge
from .diagnostics import run_doctor, run_verify
from .discovery import discover_home
from .redaction import PROTOCOL_DEFAULT_PHONE

SUBCOMMANDS = frozenset({"run", "doctor", "discover", "verify"})


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _finite_float(raw: str) -> float:
    val = float(raw)
    if not math.isfinite(val):
        raise argparse.ArgumentTypeError(f"must be a finite number, got {raw!r}")
    return val


def _env_optional_float(name: str) -> Optional[float]:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    val = float(raw.strip())
    if not math.isfinite(val):
        raise ValueError(f"{name} must be a finite number, got {raw!r}")
    return val


def _parse_excluded_dids(raw: str) -> set[str]:
    return {item.strip().upper() for item in raw.split(",") if item.strip()}


def _emit_json_envelope(envelope: dict[str, Any]) -> None:
    """Emit exactly one valid JSON object to stdout (logs strictly on stderr)."""
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


class _AgentArgumentParser(argparse.ArgumentParser):
    """ArgumentParser that raises ValueError in `--json` mode instead of printing raw usage to stdout."""

    def __init__(self, *args: Any, json_errors: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._json_errors = json_errors

    def error(self, message: str) -> None:
        if self._json_errors:
            raise ValueError(message)
        super().error(message)


def _add_run_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--gateway-host",
        default=os.environ.get("GATEWAY_HOST", "auto"),
        help="MintGW602M gateway IP, comma list, or 'auto' (default: GATEWAY_HOST or auto)",
    )
    parser.add_argument(
        "--gateway-port",
        type=int,
        default=int(os.environ.get("GATEWAY_PORT", "11315")),
        help="MintGW602M TCP port (default: 11315)",
    )
    parser.add_argument(
        "--gateway-scan-subnet",
        default=os.environ.get("GATEWAY_SCAN_SUBNET", ""),
        help="Optional /24 CIDR for auto discovery (e.g. 192.168.0.0/24)",
    )
    parser.add_argument(
        "--expected-gateway-mac",
        default=os.environ.get("EXPECTED_GATEWAY_MAC", ""),
        help="Optional gateway MAC or gw_<8hex> fingerprint to pin identity",
    )
    parser.add_argument(
        "--auto-discover-subnet",
        action="store_true",
        default=_env_bool("AUTO_DISCOVER_SUBNET", False),
        help="Allow subnet fallback when explicit --gateway-host fails",
    )
    parser.add_argument(
        "--mqtt-host",
        default=os.environ.get("MQTT_HOST", "127.0.0.1"),
        help="MQTT broker host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--mqtt-port",
        type=int,
        default=int(os.environ.get("MQTT_PORT", "1883")),
        help="MQTT broker port (default: 1883)",
    )
    parser.add_argument(
        "--mqtt-user",
        default=os.environ.get("MQTT_USER", ""),
        help="MQTT username (default: MQTT_USER)",
    )
    parser.add_argument(
        "--mqtt-password",
        default=os.environ.get("MQTT_PASSWORD", ""),
        help="MQTT password (default: MQTT_PASSWORD)",
    )
    parser.add_argument(
        "--mqtt-client-id",
        default=os.environ.get("MQTT_CLIENT_ID", ""),
        help="Optional explicit MQTT client ID (default: randomized per instance)",
    )
    parser.add_argument(
        "--phone-num",
        default=os.environ.get("PHONE_NUM", PROTOCOL_DEFAULT_PHONE),
        help="Gateway protocol phoneNum placeholder (default: 1008610086)",
    )
    parser.add_argument(
        "--excluded-dids",
        default=os.environ.get("EXCLUDED_DIDS", ""),
        help="Comma-separated hardware DIDs to exclude (default: empty = discover all)",
    )
    parser.add_argument(
        "--include-all-scenes",
        action="store_true",
        default=_env_bool("INCLUDE_ALL_SCENES", False),
        help="Register disabled scenes in addition to enable=='2' scenes",
    )
    parser.add_argument(
        "--poll-interval",
        type=_finite_float,
        default=_finite_float(os.environ.get("POLL_INTERVAL", "60")),
        help="Seconds between full getallstatus reconciliations (default: 60)",
    )
    parser.add_argument(
        "--heartbeat-interval",
        type=_finite_float,
        default=_finite_float(os.environ.get("HEARTBEAT_INTERVAL", "20")),
        help="Seconds between gateway `times` heartbeats (default: 20)",
    )
    parser.add_argument(
        "--gateway-read-timeout",
        type=_finite_float,
        default=_env_optional_float("GATEWAY_READ_TIMEOUT"),
        help="Seconds before closing a silent gateway TCP connection; <=0 disables",
    )
    parser.add_argument(
        "--send-interval-ms",
        type=_finite_float,
        default=_finite_float(os.environ.get("SEND_INTERVAL_MS", "120")),
        help="Minimum milliseconds between consecutive gateway TCP sends (default: 120)",
    )
    parser.add_argument(
        "--discovery-prefix",
        default=os.environ.get("DISCOVERY_PREFIX", "homeassistant"),
        help="Home Assistant MQTT discovery prefix (default: homeassistant)",
    )
    parser.add_argument(
        "--topic-prefix",
        default=os.environ.get("TOPIC_PREFIX", "rishun2ha"),
        help="Bridge state/command/event topic prefix (default: rishun2ha)",
    )
    parser.add_argument(
        "--log-level",
        default=os.environ.get("LOG_LEVEL", "INFO"),
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity (default: INFO)",
    )


def build_arg_parser(*, json_errors: bool = False) -> argparse.ArgumentParser:
    parser = _AgentArgumentParser(
        prog="rishun_bridge",
        description="Vastwise / MintGW602M (TCP 11315) <-> Home Assistant MQTT Bridge Toolkit",
        json_errors=json_errors,
    )
    sub = parser.add_subparsers(dest="subcommand")

    p_run = sub.add_parser("run", help="Run the persistent MQTT bridge daemon")
    _add_run_arguments(p_run)

    p_doc = sub.add_parser("doctor", help="Inspect host environment & recommend deploy route")
    p_doc.add_argument("--json", action="store_true", dest="as_json", help="Output structured JSON envelope")
    p_doc.add_argument("--no-redact", action="store_true", help="Keep full LAN IPv4 addresses in output")

    p_disc = sub.add_parser("discover", help="Read-only gateway discovery & apartment inventory")
    p_disc.add_argument("--host", default=None, help="Explicit gateway IP (strict; never switches host)")
    p_disc.add_argument("--subnet", default=None, help="Private /24 CIDR to scan (e.g. 192.168.0.0/24)")
    p_disc.add_argument("--gateway-id", default=None, help="Select specific gateway fingerprint (gw_<8hex>) when multiple respond")
    p_disc.add_argument("--port", type=int, default=int(os.environ.get("GATEWAY_PORT", "11315")))
    p_disc.add_argument("--phone-num", default=os.environ.get("PHONE_NUM", PROTOCOL_DEFAULT_PHONE))
    p_disc.add_argument("--include-all-scenes", action="store_true")
    p_disc.add_argument("--json", action="store_true", dest="as_json", help="Output structured JSON envelope")
    p_disc.add_argument("--redact", action="store_true", default=True, help="Redact MACs, IPs & gateway labels (default)")
    p_disc.add_argument("--no-redact", action="store_false", dest="redact", help="Show unredacted local host, MAC & gateway labels")

    p_ver = sub.add_parser("verify", help="Run layered L1-L5 stack verification (read-only)")
    p_ver.add_argument("--gateway-host", default=os.environ.get("GATEWAY_HOST", ""))
    p_ver.add_argument("--gateway-port", type=int, default=int(os.environ.get("GATEWAY_PORT", "11315")))
    p_ver.add_argument("--mqtt-host", default=os.environ.get("MQTT_HOST", "127.0.0.1"))
    p_ver.add_argument("--mqtt-port", type=int, default=int(os.environ.get("MQTT_PORT", "1883")))
    p_ver.add_argument("--mqtt-user", default=os.environ.get("MQTT_USER", ""))
    p_ver.add_argument("--mqtt-password", default=os.environ.get("MQTT_PASSWORD", ""))
    p_ver.add_argument("--ha-url", default=os.environ.get("HA_URL", "http://127.0.0.1:8123"))
    p_ver.add_argument("--ha-token", default=os.environ.get("HA_TOKEN", ""))
    p_ver.add_argument("--topic-prefix", default=os.environ.get("TOPIC_PREFIX", "rishun2ha"))
    p_ver.add_argument("--phone-num", default=os.environ.get("PHONE_NUM", PROTOCOL_DEFAULT_PHONE))
    p_ver.add_argument("--json", action="store_true", dest="as_json", help="Output structured JSON envelope")
    p_ver.add_argument("--no-redact", action="store_true", help="Show unredacted local IPs/MACs")

    return parser


def _normalize_argv(argv: Optional[list[str]]) -> list[str]:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        return ["run"]
    if raw[0] in SUBCOMMANDS or raw[0] in ("-h", "--help"):
        return raw
    # Backward compatibility: `python3 -m rishun_bridge --gateway-host ...` -> `run ...`
    return ["run"] + raw


def build_config_from_args(argv: Optional[list[str]] = None) -> tuple[BridgeConfig, str]:
    norm = _normalize_argv(argv)
    args = build_arg_parser().parse_args(norm)
    send_interval = max(0.10, args.send_interval_ms / 1000.0)
    cfg = BridgeConfig(
        gateway_host=args.gateway_host,
        gateway_port=args.gateway_port,
        gateway_scan_subnet=args.gateway_scan_subnet or None,
        expected_gateway_mac=args.expected_gateway_mac or None,
        auto_discover_subnet=bool(args.auto_discover_subnet),
        mqtt_host=args.mqtt_host,
        mqtt_port=args.mqtt_port,
        mqtt_user=args.mqtt_user or None,
        mqtt_password=args.mqtt_password or None,
        mqtt_client_id=args.mqtt_client_id or None,
        phone_num=args.phone_num,
        excluded_dids=_parse_excluded_dids(args.excluded_dids),
        include_all_scenes=bool(args.include_all_scenes),
        poll_interval=args.poll_interval,
        heartbeat_interval=args.heartbeat_interval,
        gateway_read_timeout=args.gateway_read_timeout,
        send_interval=send_interval,
        discovery_prefix=args.discovery_prefix,
        topic_prefix=args.topic_prefix,
    )
    return cfg, args.log_level


async def _async_run_daemon(cfg: BridgeConfig) -> None:
    bridge = RishunBridge(cfg)
    loop = asyncio.get_running_loop()
    stop_triggered = False

    def _request_stop() -> None:
        nonlocal stop_triggered
        if not stop_triggered:
            stop_triggered = True
            logging.getLogger(__name__).info("Shutdown signal received, stopping bridge...")
            asyncio.create_task(bridge.stop())

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except NotImplementedError:
            pass

    try:
        await bridge.run_forever()
    finally:
        if not stop_triggered:
            await bridge.stop()


def _print_human_summary(envelope: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def main(argv: Optional[list[str]] = None) -> int:
    norm = _normalize_argv(argv)
    want_json = "--json" in norm
    op_name = norm[0] if norm and norm[0] in SUBCOMMANDS else "run"

    # Configure logging strictly to stderr so stdout remains pure JSON in CLI mode
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
    )

    try:
        args = build_arg_parser(json_errors=want_json).parse_args(norm)
    except ValueError as exc:
        if want_json:
            _emit_json_envelope(
                {
                    "schema_version": "1.0",
                    "operation": op_name,
                    "status": "error",
                    "code": "INVALID_ARGUMENTS",
                    "retryable": False,
                    "requires_user_action": False,
                    "next_action": "fix_cli_arguments",
                    "data": {"detail": str(exc)},
                    "warnings": [],
                }
            )
            return 2
        raise

    if args.subcommand == "doctor":
        env = run_doctor(redact=not args.no_redact)
        (_emit_json_envelope if args.as_json else _print_human_summary)(env)
        return 0 if env["status"] == "ok" else 1

    if args.subcommand == "discover":
        try:
            env = asyncio.run(
                discover_home(
                    host=args.host,
                    subnet=args.subnet,
                    gateway_id=args.gateway_id,
                    port=args.port,
                    phone_num=args.phone_num,
                    include_all_scenes=bool(args.include_all_scenes),
                    redact=bool(args.redact),
                )
            )
        except Exception as exc:
            env = {
                "schema_version": "1.0",
                "operation": "discover",
                "status": "error",
                "code": "DISCOVER_EXCEPTION",
                "retryable": True,
                "requires_user_action": True,
                "next_action": "inspect_error_and_retry",
                "data": {"detail": str(exc)},
                "warnings": [],
            }
        (_emit_json_envelope if args.as_json else _print_human_summary)(env)
        return 0 if env["status"] == "ok" else (2 if env["status"] == "blocked" else 1)

    if args.subcommand == "verify":
        if not args.gateway_host:
            env = {
                "schema_version": "1.0",
                "operation": "verify",
                "status": "error",
                "code": "MISSING_GATEWAY_HOST",
                "retryable": False,
                "requires_user_action": True,
                "next_action": "run_discover",
                "data": {"detail": "Provide --gateway-host <IP> or set GATEWAY_HOST."},
                "warnings": [],
            }
        else:
            env = asyncio.run(
                run_verify(
                    gateway_host=args.gateway_host,
                    gateway_port=args.gateway_port,
                    mqtt_host=args.mqtt_host,
                    mqtt_port=args.mqtt_port,
                    mqtt_user=args.mqtt_user or None,
                    mqtt_password=args.mqtt_password or None,
                    ha_url=args.ha_url or None,
                    ha_token=args.ha_token or None,
                    topic_prefix=args.topic_prefix,
                    phone_num=args.phone_num,
                    redact=not args.no_redact,
                )
            )
        (_emit_json_envelope if args.as_json else _print_human_summary)(env)
        return 0 if env["status"] == "ok" else (3 if env["status"] == "partial" else 1)

    # Default: `run` daemon
    cfg, log_level = build_config_from_args(norm)
    logging.getLogger().setLevel(getattr(logging, log_level.upper(), logging.INFO))
    try:
        asyncio.run(_async_run_daemon(cfg))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
