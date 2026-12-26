"""Tests for gateway discovery, protocol handshake verification, and Agent CLI JSON contract."""

from __future__ import annotations

import asyncio
import http.server
import io
import json
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from rishun_bridge.__main__ import main as cli_main
from rishun_bridge.discovery import GatewayProbeResult, discover_home, probe_gateway_host
from rishun_bridge.diagnostics import run_verify
from rishun_bridge.stream_parser import JsonStreamParser
from tests.fixtures import (
    SYNTHETIC_MAC_A,
    SYNTHETIC_MAC_B,
    make_full_4br_initial,
    make_getallstatus_message,
    make_minimal_2br_initial,
    make_scenes_message,
)


async def _start_mock_gateway(
    initial_payload: dict | None,
    *,
    raw_junk: bytes | None = None,
) -> tuple[asyncio.AbstractServer, int]:
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        parser = JsonStreamParser()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                if raw_junk is not None:
                    writer.write(raw_junk)
                    await writer.drain()
                    break
                for obj in parser.feed(data):
                    cmd = str(obj.get("Command") or "").lower()
                    if cmd == "initial" and initial_payload is not None:
                        writer.write(json.dumps(initial_payload).encode("utf-8"))
                        await writer.drain()
                    elif cmd == "scenes":
                        writer.write(json.dumps(make_scenes_message()).encode("utf-8"))
                        await writer.drain()
                    elif cmd == "getallstatus":
                        writer.write(json.dumps(make_getallstatus_message()).encode("utf-8"))
                        await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port


class DiscoveryAndCLITestCase(unittest.TestCase):
    def test_probe_accepts_valid_gateway_and_rejects_non_protocol_port(self) -> None:
        async def _run() -> None:
            srv_ok, port_ok = await _start_mock_gateway(make_full_4br_initial())
            srv_bad, port_bad = await _start_mock_gateway(None, raw_junk=b"HTTP/1.1 200 OK\r\n\r\n")
            try:
                res_ok = await probe_gateway_host("127.0.0.1", port_ok, fetch_full=True)
                self.assertIsNotNone(res_ok)
                assert res_ok is not None
                self.assertEqual(res_ok.gateway_mac, SYNTHETIC_MAC_A)
                self.assertIsNotNone(res_ok.scenes_packet)
                self.assertIsNotNone(res_ok.status_packet)

                res_bad = await probe_gateway_host("127.0.0.1", port_bad, read_timeout=0.5)
                self.assertIsNone(res_bad)

                # Non-Rishun JSON service with a `rooms` list but no MintGW602M returnCode/command MUST be rejected
                srv_fake_json, port_fake_json = await _start_mock_gateway(
                    None,
                    raw_junk=b'{"status":"ok","rooms":[{"name":"lobby"}]}',
                )
                # Empty `returnCode: "4"` with `rootJson.rooms: []` and missing/overlong/malformed `gatewayMac` MUST be rejected
                srv_empty_rc4, port_empty_rc4 = await _start_mock_gateway(
                    {"returnCode": "4", "rootJson": {"rooms": []}},
                )
                srv_long_mac, port_long_mac = await _start_mock_gateway(
                    {"returnCode": "4", "rootJson": {"gatewayMac": "020000AABBCC11223344", "rooms": []}},
                )
                srv_bad_mac, port_bad_mac = await _start_mock_gateway(
                    {"returnCode": "4", "rootJson": {"gatewayMac": "ZZ020000AABBCC", "rooms": []}},
                )
                try:
                    res_fake = await probe_gateway_host("127.0.0.1", port_fake_json, read_timeout=0.5)
                    self.assertIsNone(res_fake)
                    res_empty = await probe_gateway_host("127.0.0.1", port_empty_rc4, read_timeout=0.5)
                    self.assertIsNone(res_empty)
                    res_long = await probe_gateway_host("127.0.0.1", port_long_mac, read_timeout=0.5)
                    self.assertIsNone(res_long)
                    res_bad_mac = await probe_gateway_host("127.0.0.1", port_bad_mac, read_timeout=0.5)
                    self.assertIsNone(res_bad_mac)
                finally:
                    srv_fake_json.close()
                    srv_empty_rc4.close()
                    srv_long_mac.close()
                    srv_bad_mac.close()
                    await srv_fake_json.wait_closed()
                    await srv_empty_rc4.wait_closed()
                    await srv_long_mac.wait_closed()
                    await srv_bad_mac.wait_closed()

                # Two populated gateways omitting gatewayMac on different ports MUST get distinct non-gw_unknown IDs
                macless_init = make_minimal_2br_initial()
                macless_init["rootJson"].pop("gatewayMac", None)
                srv_m1, port_m1 = await _start_mock_gateway(macless_init)
                srv_m2, port_m2 = await _start_mock_gateway(macless_init)
                try:
                    p1 = await probe_gateway_host("127.0.0.1", port_m1, read_timeout=1.0)
                    p2 = await probe_gateway_host("127.0.0.1", port_m2, read_timeout=1.0)
                    self.assertIsNotNone(p1)
                    self.assertIsNotNone(p2)
                    assert p1 is not None and p2 is not None
                    self.assertNotEqual(p1.gateway_id, "gw_unknown")
                    self.assertNotEqual(p2.gateway_id, "gw_unknown")
                    self.assertNotEqual(p1.gateway_id, p2.gateway_id)
                finally:
                    srv_m1.close()
                    srv_m2.close()
                    await srv_m1.wait_closed()
                    await srv_m2.wait_closed()
            finally:
                srv_ok.close()
                srv_bad.close()
                await srv_ok.wait_closed()
                await srv_bad.wait_closed()

        asyncio.run(_run())

    def test_discover_explicit_host_ok_and_redacts_mac(self) -> None:
        async def _run() -> None:
            srv, port = await _start_mock_gateway(make_full_4br_initial())
            try:
                env = await discover_home(host="127.0.0.1", port=port, redact=True)
                self.assertEqual(env["status"], "ok")
                self.assertEqual(env["code"], "OK")
                self.assertTrue(env["data"]["gateway"]["gateway_mac"].startswith("<REDACTED_MAC:"))
                self.assertEqual(env["data"]["counts"]["rooms"], 5)
            finally:
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())

    def test_discover_returns_ambiguous_gateway_when_multiple_found(self) -> None:
        fake_candidates = [
            GatewayProbeResult(
                host="192.168.0.3",
                port=11315,
                gateway_mac=SYNTHETIC_MAC_A,
                gateway_id="gw_aaaaaaaa",
                model="MINT_GW_602M",
                initial_packet=make_minimal_2br_initial(SYNTHETIC_MAC_A),
            ),
            GatewayProbeResult(
                host="192.168.0.4",
                port=11315,
                gateway_mac=SYNTHETIC_MAC_B,
                gateway_id="gw_bbbbbbbb",
                model="MINT_GW_602M",
                initial_packet=make_minimal_2br_initial(SYNTHETIC_MAC_B),
            ),
        ]

        async def _fake_scan(*args, **kwargs):
            return fake_candidates

        async def _fake_probe_full(host, port, **kwargs):
            for c in fake_candidates:
                if c.host == host:
                    return c
            return None

        async def _run() -> None:
            with patch("rishun_bridge.discovery.scan_subnet_for_gateways", side_effect=_fake_scan), patch(
                "rishun_bridge.discovery.probe_gateway_host", side_effect=_fake_probe_full
            ):
                env = await discover_home(subnet="192.168.0.0/24", redact=True)
                self.assertEqual(env["status"], "blocked")
                self.assertEqual(env["code"], "AMBIGUOUS_GATEWAY")
                self.assertTrue(env["requires_user_action"])
                self.assertEqual(env["next_action"], "select_gateway")
                self.assertEqual(env["data"]["candidate_count"], 2)
                self.assertEqual(env["data"]["candidates"][0]["candidate_index"], 1)
                self.assertIn("room_count", env["data"]["candidates"][0])
                self.assertIn("selection_options", env["data"])

                # Safe disambiguation by privacy-safe gateway_id MUST succeed under redaction
                env_sel = await discover_home(
                    subnet="192.168.0.0/24",
                    gateway_id="gw_bbbbbbbb",
                    redact=True,
                )
                self.assertEqual(env_sel["status"], "ok")
                self.assertEqual(env_sel["code"], "OK")
                self.assertTrue(env_sel["data"]["labels_redacted"])

                # Non-matching gateway_id returns GATEWAY_NOT_FOUND
                env_miss = await discover_home(
                    subnet="192.168.0.0/24",
                    gateway_id="gw_deadbeef",
                    redact=True,
                )
                self.assertEqual(env_miss["status"], "error")
                self.assertEqual(env_miss["code"], "GATEWAY_NOT_FOUND")

        asyncio.run(_run())

    def test_cli_doctor_and_invalid_args_and_error_codes_contract(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        error_codes = json.loads(
            (repo_root / "agent" / "error_codes.json").read_text(encoding="utf-8")
        )["codes"]

        buf_out, buf_err = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            rc = cli_main(["doctor", "--json"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf_out.getvalue())
        self.assertEqual(parsed["schema_version"], "1.0")
        self.assertEqual(parsed["operation"], "doctor")
        self.assertIn(parsed["code"], error_codes)

        buf_out2, buf_err2 = io.StringIO(), io.StringIO()
        with redirect_stdout(buf_out2), redirect_stderr(buf_err2):
            rc2 = cli_main(["discover", "--unknown-flag", "--json"])
        self.assertEqual(rc2, 2)
        parsed2 = json.loads(buf_out2.getvalue())
        self.assertEqual(parsed2["status"], "error")
        self.assertEqual(parsed2["code"], "INVALID_ARGUMENTS")
        self.assertEqual(
            parsed2["requires_user_action"],
            error_codes["INVALID_ARGUMENTS"]["requires_user_action"],
        )

        # Ensure all CLI/diagnostics error codes exist in agent/error_codes.json
        for required_code in (
            "OK",
            "CORE_OK_HA_NOT_VERIFIED",
            "HA_STATE_PARTIAL",
            "AMBIGUOUS_GATEWAY",
            "GATEWAY_NOT_FOUND",
            "DISCOVER_EXCEPTION",
            "NO_LOCAL_SUBNET",
            "INVALID_SUBNET",
            "INVALID_ARGUMENTS",
            "MISSING_GATEWAY_HOST",
            "VERIFY_FAILED",
            "UNSUPPORTED_PYTHON",
        ):
            self.assertIn(required_code, error_codes)

    def test_verify_ha_l4_l5_honest_failure_and_partial_and_pass(self) -> None:
        from tests.test_bridge_e2e import MockMQTTBroker

        ha_states_box: dict[str, list[dict]] = {"states": []}

        class _MockHAHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                body = json.dumps(ha_states_box["states"]).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _MockHAHandler)
        ha_port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()

        async def _run() -> None:
            srv, gw_port = await _start_mock_gateway(make_minimal_2br_initial())
            broker = MockMQTTBroker()
            await broker.start()
            try:
                ha_url = f"http://127.0.0.1:{ha_port}"

                # Case A: All entities unavailable -> L5 MUST fail, overall MUST be error (never ok!)
                ha_states_box["states"] = [
                    {"entity_id": f"light.rishun_demo_{i}", "state": "unavailable", "attributes": {}}
                    for i in range(5)
                ]
                env_fail = await run_verify(
                    gateway_host="127.0.0.1",
                    gateway_port=gw_port,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    ha_url=ha_url,
                    ha_token="synthetic_test_token",
                )
                self.assertEqual(env_fail["status"], "error")
                self.assertEqual(env_fail["code"], "VERIFY_FAILED")
                self.assertEqual(env_fail["data"]["layers"]["L5_ha_state_sync"]["status"], "fail")

                # Case B: Only 2 of 5 entities active -> L5 warn, overall partial (HA_STATE_PARTIAL)
                ha_states_box["states"] = [
                    {"entity_id": "light.rishun_demo_1", "state": "on", "attributes": {}},
                    {"entity_id": "light.rishun_demo_2", "state": "off", "attributes": {}},
                    {"entity_id": "light.rishun_demo_3", "state": "unknown", "attributes": {}},
                    {"entity_id": "light.rishun_demo_4", "state": "unavailable", "attributes": {}},
                    {"entity_id": "light.rishun_demo_5", "state": "unavailable", "attributes": {}},
                ]
                env_partial = await run_verify(
                    gateway_host="127.0.0.1",
                    gateway_port=gw_port,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    ha_url=ha_url,
                    ha_token="synthetic_test_token",
                )
                self.assertEqual(env_partial["status"], "partial")
                self.assertEqual(env_partial["code"], "HA_STATE_PARTIAL")
                self.assertEqual(env_partial["data"]["layers"]["L5_ha_state_sync"]["status"], "warn")

                # Case C: All 5 entities live -> L4 pass, L5 pass, overall ok!
                ha_states_box["states"] = [
                    {"entity_id": f"light.rishun_demo_{i}", "state": "on", "attributes": {}}
                    for i in range(5)
                ]
                env_ok = await run_verify(
                    gateway_host="127.0.0.1",
                    gateway_port=gw_port,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    ha_url=ha_url,
                    ha_token="synthetic_test_token",
                )
                self.assertEqual(env_ok["status"], "ok")
                self.assertEqual(env_ok["code"], "OK")
                self.assertEqual(env_ok["data"]["layers"]["L4_ha_entities"]["status"], "pass")
                self.assertEqual(env_ok["data"]["layers"]["L5_ha_state_sync"]["status"], "pass")
            finally:
                await broker.stop()
                srv.close()
                await srv.wait_closed()
                httpd.shutdown()
                httpd.server_close()

        asyncio.run(_run())

    def test_verify_l1_l2_l3_pass_and_ha_not_verified_without_token(self) -> None:
        from tests.test_bridge_e2e import MockMQTTBroker

        async def _run() -> None:
            srv, port = await _start_mock_gateway(make_minimal_2br_initial())
            broker = MockMQTTBroker()
            await broker.start()
            try:
                env = await run_verify(
                    gateway_host="127.0.0.1",
                    gateway_port=port,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    ha_url=None,
                    ha_token=None,
                )
                self.assertEqual(env["operation"], "verify")
                self.assertEqual(env["status"], "partial")
                self.assertEqual(env["code"], "CORE_OK_HA_NOT_VERIFIED")
                self.assertEqual(env["data"]["layers"]["L1_network"]["status"], "pass")
                self.assertEqual(env["data"]["layers"]["L2_gateway_protocol"]["status"], "pass")
                self.assertEqual(env["data"]["layers"]["L3_mqtt_auth"]["status"], "pass")
                self.assertEqual(env["data"]["layers"]["L4_ha_entities"]["status"], "not_verified")
            finally:
                await broker.stop()
                srv.close()
                await srv.wait_closed()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
