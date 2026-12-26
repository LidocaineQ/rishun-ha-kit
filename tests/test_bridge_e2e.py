"""End-to-end tests for RishunBridge with local mock TCP 11315 gateway & mock MQTT 3.1.1 broker."""

from __future__ import annotations

import asyncio
import json
import struct
import unittest

from rishun_bridge.bridge import BridgeConfig, RishunBridge
from rishun_bridge.mqtt_client import (
    PACKET_CONNACK,
    PACKET_CONNECT,
    PACKET_PINGREQ,
    PACKET_PINGRESP,
    PACKET_PUBACK,
    PACKET_PUBLISH,
    PACKET_SUBACK,
    PACKET_SUBSCRIBE,
    decode_varint,
    encode_varint,
    generate_default_client_id,
)
from rishun_bridge.stream_parser import JsonStreamParser
from tests.fixtures import (
    SYNTHETIC_MAC_A,
    SYNTHETIC_MAC_B,
    make_full_4br_initial,
    make_getallstatus_message,
    make_scenes_message,
)


class MockMQTTBroker:
    """Minimal in-memory MQTT v3.1.1 broker for offline E2E verification."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str, bool]] = []
        self.client_ids: list[str] = []
        self._clients: list[asyncio.StreamWriter] = []
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for w in list(self._clients):
            w.close()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _read_packet(self, reader: asyncio.StreamReader) -> tuple[int, bytes] | None:
        first = await reader.read(1)
        if not first:
            return None
        ptype = first[0]
        # Read varint
        mult = 1
        rem = 0
        for _ in range(4):
            b = (await reader.readexactly(1))[0]
            rem += (b & 0x7F) * mult
            if not (b & 0x80):
                break
            mult *= 128
        body = await reader.readexactly(rem) if rem else b""
        return ptype, body

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._clients.append(writer)
        try:
            while True:
                pkt = await self._read_packet(reader)
                if pkt is None:
                    break
                ptype, body = pkt
                cmd = ptype & 0xF0
                if cmd == PACKET_CONNECT:
                    # Skip protocol name, level, flags, keepalive
                    plen = struct.unpack("!H", body[:2])[0]
                    off = 2 + plen + 4
                    cid_len = struct.unpack("!H", body[off : off + 2])[0]
                    cid = body[off + 2 : off + 2 + cid_len].decode("utf-8", errors="replace")
                    self.client_ids.append(cid)
                    writer.write(bytes([PACKET_CONNACK, 0x02, 0x00, 0x00]))
                    await writer.drain()
                elif cmd == (PACKET_SUBSCRIBE & 0xF0):
                    pid = struct.unpack("!H", body[:2])[0]
                    off = 2
                    count = 0
                    while off + 2 <= len(body):
                        tlen = struct.unpack("!H", body[off : off + 2])[0]
                        off += 2 + tlen + 1
                        count += 1
                    qos_grants = bytes([0x01] * max(1, count))
                    writer.write(
                        bytes([PACKET_SUBACK])
                        + encode_varint(2 + len(qos_grants))
                        + struct.pack("!H", pid)
                        + qos_grants
                    )
                    await writer.drain()
                elif cmd == PACKET_PUBLISH:
                    qos = (ptype >> 1) & 0x03
                    retain = bool(ptype & 0x01)
                    tlen = struct.unpack("!H", body[:2])[0]
                    topic = body[2 : 2 + tlen].decode("utf-8")
                    off = 2 + tlen
                    if qos > 0:
                        pid = struct.unpack("!H", body[off : off + 2])[0]
                        off += 2
                        writer.write(bytes([PACKET_PUBACK, 0x02]) + struct.pack("!H", pid))
                        await writer.drain()
                    payload = body[off:].decode("utf-8", errors="replace")
                    self.published.append((topic, payload, retain))
                elif cmd == PACKET_PINGREQ:
                    writer.write(bytes([PACKET_PINGRESP, 0x00]))
                    await writer.drain()
        except Exception:
            pass
        finally:
            if writer in self._clients:
                self._clients.remove(writer)
            writer.close()

    async def inject_publish(self, topic: str, payload: str) -> None:
        tb = topic.encode("utf-8")
        pb = payload.encode("utf-8")
        body = struct.pack("!H", len(tb)) + tb + pb
        pkt = bytes([PACKET_PUBLISH]) + encode_varint(len(body)) + body
        for w in list(self._clients):
            w.write(pkt)
            await w.drain()


class MockRishunGateway:
    def __init__(
        self,
        initial_pkt: dict,
        *,
        send_initial: bool = True,
        initial_delay: float = 0.0,
    ) -> None:
        self.initial_pkt = initial_pkt
        self.send_initial = send_initial
        self.initial_delay = initial_delay
        self.received: list[dict] = []
        self._server: asyncio.AbstractServer | None = None
        self.port: int = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        parser = JsonStreamParser()
        try:
            while True:
                data = await reader.read(4096)
                if not data:
                    break
                for obj in parser.feed(data):
                    self.received.append(obj)
                    cmd = str(obj.get("Command") or "").lower()
                    if cmd == "initial" and self.send_initial:
                        if self.initial_delay > 0:
                            await asyncio.sleep(self.initial_delay)
                        writer.write(json.dumps(self.initial_pkt).encode("utf-8"))
                        await writer.drain()
                    elif cmd == "scenes" and self.send_initial:
                        writer.write(json.dumps(make_scenes_message()).encode("utf-8"))
                        await writer.drain()
                    elif cmd == "getallstatus" and self.send_initial:
                        writer.write(json.dumps(make_getallstatus_message()).encode("utf-8"))
                        await writer.drain()
        except Exception:
            pass
        finally:
            writer.close()


class BridgeE2ETestCase(unittest.TestCase):
    def test_randomized_default_client_id_avoids_docker_pid1_collision(self) -> None:
        c1 = generate_default_client_id()
        c2 = generate_default_client_id()
        self.assertNotEqual(c1, c2)
        self.assertTrue(c1.startswith("rishun-ha-bridge-"))

    def test_bridge_stays_offline_until_initial_handshake_completes(self) -> None:
        async def _run() -> None:
            broker = MockMQTTBroker()
            gw = MockRishunGateway(make_full_4br_initial(), send_initial=False)
            await broker.start()
            await gw.start()
            cfg = BridgeConfig(
                gateway_host="127.0.0.1",
                gateway_port=gw.port,
                mqtt_host="127.0.0.1",
                mqtt_port=broker.port,
                heartbeat_interval=0,
                poll_interval=0,
            )
            bridge = RishunBridge(cfg)
            try:
                await bridge.start()
                await asyncio.sleep(0.4)
                self.assertTrue(bridge.is_gateway_connected)
                self.assertFalse(bridge.is_gateway_ready)
                # Must NEVER have published "online" before initial succeeded
                avail_vals = [p for t, p, _ in broker.published if t.endswith("/bridge/availability")]
                self.assertNotIn("online", avail_vals)
            finally:
                await bridge.stop()
                await gw.stop()
                await broker.stop()

        asyncio.run(_run())

    def test_bridge_full_handshake_online_and_command_roundtrip(self) -> None:
        async def _run() -> None:
            broker = MockMQTTBroker()
            gw = MockRishunGateway(make_full_4br_initial(SYNTHETIC_MAC_A), send_initial=True)
            await broker.start()
            await gw.start()
            cfg = BridgeConfig(
                gateway_host="127.0.0.1",
                gateway_port=gw.port,
                expected_gateway_mac=SYNTHETIC_MAC_A,
                mqtt_host="127.0.0.1",
                mqtt_port=broker.port,
                heartbeat_interval=0,
                poll_interval=0,
            )
            bridge = RishunBridge(cfg)
            try:
                await bridge.start()
                for _ in range(40):
                    avail_vals = [p for t, p, _ in broker.published if t.endswith("/bridge/availability")]
                    if bridge.is_gateway_ready and "online" in avail_vals:
                        break
                    await asyncio.sleep(0.05)
                self.assertTrue(bridge.is_gateway_ready)
                avail_vals = [p for t, p, _ in broker.published if t.endswith("/bridge/availability")]
                self.assertIn("online", avail_vals)

                # Send MQTT command to turn ON living room light
                await broker.inject_publish(
                    f"rishun2ha/{bridge.registry.gateway_slug}/0301010A/05/set", "OFF"
                )
                await asyncio.sleep(0.35)
                cmd_pkts = [p for p in gw.received if isinstance(p.get("Command"), list)]
                self.assertTrue(any(p["Command"][0]["ccmdId"] == "00010301010A05" for p in cmd_pkts))
            finally:
                await bridge.stop()
                await gw.stop()
                await broker.stop()

        asyncio.run(_run())

    def test_bridge_rejects_mismatched_gateway_identity(self) -> None:
        async def _run() -> None:
            broker = MockMQTTBroker()
            gw = MockRishunGateway(make_full_4br_initial(SYNTHETIC_MAC_B), send_initial=True)
            await broker.start()
            await gw.start()
            cfg = BridgeConfig(
                gateway_host="127.0.0.1",
                gateway_port=gw.port,
                expected_gateway_mac=SYNTHETIC_MAC_A,  # Expect A, but gateway returns B!
                mqtt_host="127.0.0.1",
                mqtt_port=broker.port,
                heartbeat_interval=0,
                poll_interval=0,
                reconnect_min_delay=5.0,
            )
            bridge = RishunBridge(cfg)
            try:
                await bridge.start()
                await asyncio.sleep(0.4)
                self.assertFalse(bridge.is_gateway_ready)
                avail_vals = [p for t, p, _ in broker.published if t.endswith("/bridge/availability")]
                self.assertNotIn("online", avail_vals)
            finally:
                await bridge.stop()
                await gw.stop()
                await broker.stop()

        asyncio.run(_run())

    def test_bridge_retires_old_availability_topic_when_lwt_switches_after_initial(self) -> None:
        async def _run() -> None:
            broker = MockMQTTBroker()
            # Delay initial slightly so MQTT finishes CONNECT first under initial `gw_unknown` LWT
            gw = MockRishunGateway(
                make_full_4br_initial(SYNTHETIC_MAC_A),
                send_initial=True,
                initial_delay=0.15,
            )
            await broker.start()
            await gw.start()
            # No expected_gateway_mac -> initial MQTT will_topic starts as gw_unknown
            cfg = BridgeConfig(
                gateway_host="127.0.0.1",
                gateway_port=gw.port,
                mqtt_host="127.0.0.1",
                mqtt_port=broker.port,
                heartbeat_interval=0,
                poll_interval=0,
            )
            bridge = RishunBridge(cfg)
            try:
                await bridge.start()
                for _ in range(50):
                    real_topic = f"rishun2ha/{bridge.registry.gateway_slug}/bridge/availability"
                    if bridge.is_gateway_ready and any(
                        t == real_topic and p == "online" for t, p, _ in broker.published
                    ):
                        break
                    await asyncio.sleep(0.05)

                self.assertTrue(bridge.is_gateway_ready)
                old_topic = "rishun2ha/gw_unknown/bridge/availability"
                real_topic = f"rishun2ha/{bridge.registry.gateway_slug}/bridge/availability"
                self.assertNotEqual(old_topic, real_topic)
                self.assertIn((old_topic, "offline", True), broker.published)
                self.assertIn((real_topic, "online", True), broker.published)
                self.assertEqual(bridge.mqtt.will_topic, real_topic)
            finally:
                await bridge.stop()
                await gw.stop()
                await broker.stop()

        asyncio.run(_run())

    def test_macless_gateways_never_collide_on_gw_unknown_and_expected_mac_enforced(self) -> None:
        async def _run() -> None:
            broker = MockMQTTBroker()
            macless_init = make_full_4br_initial(SYNTHETIC_MAC_A)
            macless_init["rootJson"].pop("gatewayMac", None)
            gw1 = MockRishunGateway(macless_init, send_initial=True)
            gw2 = MockRishunGateway(macless_init, send_initial=True)
            await broker.start()
            await gw1.start()
            await gw2.start()

            b1 = RishunBridge(
                BridgeConfig(
                    gateway_host="127.0.0.1",
                    gateway_port=gw1.port,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    heartbeat_interval=0,
                    poll_interval=0,
                )
            )
            b2 = RishunBridge(
                BridgeConfig(
                    gateway_host="127.0.0.1",
                    gateway_port=gw2.port,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    heartbeat_interval=0,
                    poll_interval=0,
                )
            )
            b_strict = RishunBridge(
                BridgeConfig(
                    gateway_host="127.0.0.1",
                    gateway_port=gw1.port,
                    expected_gateway_mac=SYNTHETIC_MAC_A,
                    mqtt_host="127.0.0.1",
                    mqtt_port=broker.port,
                    heartbeat_interval=0,
                    poll_interval=0,
                    reconnect_min_delay=5.0,
                )
            )
            try:
                await b1.start()
                await b2.start()
                await b_strict.start()
                for _ in range(40):
                    if b1.is_gateway_ready and b2.is_gateway_ready:
                        break
                    await asyncio.sleep(0.05)

                self.assertTrue(b1.is_gateway_ready)
                self.assertTrue(b2.is_gateway_ready)
                self.assertNotEqual(b1.registry.gateway_slug, "gw_unknown")
                self.assertNotEqual(b2.registry.gateway_slug, "gw_unknown")
                self.assertNotEqual(b1.registry.gateway_slug, b2.registry.gateway_slug)
                # Strict bridge expecting a MAC MUST reject MAC-less initial packet
                self.assertFalse(b_strict.is_gateway_ready)
            finally:
                await b_strict.stop()
                await b2.stop()
                await b1.stop()
                await gw2.stop()
                await gw1.stop()
                await broker.stop()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
