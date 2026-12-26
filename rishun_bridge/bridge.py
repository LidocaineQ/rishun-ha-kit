"""Bidirectional Vastwise/MintGW602M TCP JSON <-> Home Assistant MQTT Bridge."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import socket
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from .discovery import detect_local_ipv4_subnets, scan_subnet_for_gateways
from .mqtt_client import AsyncMQTTClient, IncomingMQTTMessage, MQTTError
from .protocol import (
    MqttPublishMessage,
    ProtocolRegistry,
    build_get_all_status_cmd,
    build_get_scenes_cmd,
    build_heartbeat_cmd,
    build_initial_cmd,
)
from .redaction import (
    PROTOCOL_DEFAULT_PHONE,
    gateway_fingerprint,
    matches_gateway_identity,
    redact_gateway_payload,
    redact_ip,
)
from .stream_parser import JsonStreamParser

logger = logging.getLogger(__name__)


class GatewayIdentityError(RuntimeError):
    """Raised when a connected gateway fails expected MAC/fingerprint identity check."""


@dataclass
class BridgeConfig:
    gateway_host: str = "auto"
    gateway_port: int = 11315
    gateway_scan_subnet: Optional[str] = None
    expected_gateway_mac: Optional[str] = None
    auto_discover_subnet: bool = False
    mqtt_host: str = "127.0.0.1"
    mqtt_port: int = 1883
    mqtt_user: Optional[str] = None
    mqtt_password: Optional[str] = None
    mqtt_client_id: Optional[str] = None
    mqtt_keepalive: int = 30
    phone_num: str = PROTOCOL_DEFAULT_PHONE
    # P0 fix: empty by default for multi-floorplan compatibility
    excluded_dids: set[str] = field(default_factory=set)
    include_all_scenes: bool = False
    poll_interval: float = 60.0
    heartbeat_interval: float = 20.0
    gateway_read_timeout: Optional[float] = None
    send_interval: float = 0.12  # >= 100ms required by MintGW602M cJSON TCP receiver
    discovery_prefix: str = "homeassistant"
    topic_prefix: str = "rishun2ha"
    reconnect_min_delay: float = 1.0
    reconnect_max_delay: float = 30.0
    connect_timeout: float = 10.0

    def __post_init__(self) -> None:
        if self.send_interval < 0.10:
            self.send_interval = 0.10


class RishunBridge:
    """Production async bridge daemon connecting MintGW602M (11315) and HA MQTT."""

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.registry = ProtocolRegistry(
            phone_num=config.phone_num,
            excluded_dids=config.excluded_dids,
            include_all_scenes=config.include_all_scenes,
            discovery_prefix=config.discovery_prefix,
            topic_prefix=config.topic_prefix,
        )
        if config.expected_gateway_mac:
            # Pre-seed gateway_mac if explicit raw MAC was configured for stable LWT topic
            exp = config.expected_gateway_mac.strip()
            if not exp.lower().startswith("gw_"):
                self.registry.gateway_mac = exp.upper()

        self.parser = JsonStreamParser()

        self.mqtt = AsyncMQTTClient(
            host=config.mqtt_host,
            port=config.mqtt_port,
            client_id=config.mqtt_client_id,
            username=config.mqtt_user,
            password=config.mqtt_password,
            keepalive=config.mqtt_keepalive,
            will_topic=self.registry.availability_topic,
            will_payload="offline",
            will_qos=1,
            will_retain=True,
            on_message=self._on_mqtt_message,
            on_connect=self._on_mqtt_connect,
            reconnect_min_delay=config.reconnect_min_delay,
            reconnect_max_delay=config.reconnect_max_delay,
            ack_timeout=config.connect_timeout,
        )
        tprefix = self.registry.topic_prefix
        dprefix = self.registry.discovery_prefix
        # Scoped subscriptions for `<prefix>/<gw_slug>/...`
        self.mqtt.add_subscription(f"{tprefix}/+/+/+/set", qos=1)
        self.mqtt.add_subscription(f"{tprefix}/+/+/+/press", qos=1)
        self.mqtt.add_subscription(f"{tprefix}/+/+/+/+/set", qos=1)
        self.mqtt.add_subscription(f"{dprefix}/status", qos=1)

        self._gw_reader: Optional[asyncio.StreamReader] = None
        self._gw_writer: Optional[asyncio.StreamWriter] = None
        self._gw_send_lock = asyncio.Lock()
        self._mqtt_batch_lock = asyncio.Lock()
        self._last_gw_send_mono: float = 0.0
        self._gw_connected_event = asyncio.Event()
        self._gw_ready_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._gw_supervisor_task: Optional[asyncio.Task[None]] = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._active_gateway_host: str = (
            config.gateway_host.split(",")[0].strip() or "auto"
        )
        self._verified_gateway_slug: Optional[str] = (
            gateway_fingerprint(config.expected_gateway_mac)
            if config.expected_gateway_mac
            else None
        )
        self._published_availability_topics: set[str] = set()

    @property
    def is_gateway_connected(self) -> bool:
        return self._gw_connected_event.is_set()

    @property
    def is_gateway_ready(self) -> bool:
        """True only after TCP connect + valid `initial` handshake + identity verification."""
        return self._gw_ready_event.is_set()

    async def start(self) -> None:
        self._stop_event.clear()
        await self.mqtt.start()
        self._gw_supervisor_task = asyncio.create_task(
            self._gateway_supervisor_loop(), name="gateway-supervisor-loop"
        )

    async def run_forever(self) -> None:
        await self.start()
        await self._stop_event.wait()

    async def stop(self) -> None:
        self._stop_event.set()
        self._gw_connected_event.clear()
        self._gw_ready_event.clear()
        await self._close_gateway_writer()

        if self._gw_supervisor_task is not None:
            self._gw_supervisor_task.cancel()
            try:
                await self._gw_supervisor_task
            except asyncio.CancelledError:
                pass
            self._gw_supervisor_task = None

        for task in list(self._bg_tasks):
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._bg_tasks.clear()

        await self.mqtt.stop(
            offline_topic=self.registry.availability_topic,
            offline_payload="offline",
        )

    def _verify_mqtt_epoch(self, required_mqtt_epoch: Optional[int]) -> None:
        if required_mqtt_epoch is None:
            return
        if (
            not self.mqtt.is_connected
            or self.mqtt.connection_epoch != required_mqtt_epoch
        ):
            raise ConnectionError(
                f"Aborting gateway send: MQTT session inactive or changed "
                f"(connected={self.mqtt.is_connected}, msg_epoch={required_mqtt_epoch}, "
                f"current_epoch={self.mqtt.connection_epoch})"
            )

    async def send_gateway_packet(
        self,
        payload: dict[str, Any],
        *,
        required_mqtt_epoch: Optional[int] = None,
    ) -> None:
        """Send a single compact UTF-8 JSON object to gateway with TCP_NODELAY & >=120ms pacing."""
        self._verify_mqtt_epoch(required_mqtt_epoch)
        async with self._gw_send_lock:
            self._verify_mqtt_epoch(required_mqtt_epoch)
            writer = self._gw_writer
            if writer is None or writer.is_closing():
                raise ConnectionError("Gateway TCP connection is not active")

            effective_interval = max(0.10, self.config.send_interval)
            if self._last_gw_send_mono > 0:
                elapsed = time.monotonic() - self._last_gw_send_mono
                remaining = effective_interval - elapsed
                if remaining > 0:
                    await asyncio.sleep(remaining)

            self._verify_mqtt_epoch(required_mqtt_epoch)
            writer = self._gw_writer
            if writer is None or writer.is_closing():
                raise ConnectionError("Gateway TCP connection closed during send pacing")

            raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
            writer.write(raw)
            await writer.drain()
            self._last_gw_send_mono = time.monotonic()
            logger.debug(
                "TX -> Gateway (%dB): %s",
                len(raw),
                json.dumps(redact_gateway_payload(payload), ensure_ascii=False),
            )

    # ------------------------------------------------------------------
    # Gateway TCP Session & Background Loops
    # ------------------------------------------------------------------

    def _effective_gateway_read_timeout(self) -> Optional[float]:
        if self.config.gateway_read_timeout is not None:
            val = float(self.config.gateway_read_timeout)
            if not math.isfinite(val) or val <= 0:
                return None
            return val
        positive_intervals = [
            float(interval)
            for interval in (self.config.heartbeat_interval, self.config.poll_interval)
            if math.isfinite(float(interval)) and interval > 0
        ]
        if not positive_intervals:
            return None
        min_interval = min(positive_intervals)
        return max(min_interval * 2.2, 5.0)

    @staticmethod
    def _configure_gateway_socket(sock: socket.socket) -> dict[str, int]:
        applied: dict[str, int] = {}
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            applied["TCP_NODELAY"] = 1
        except OSError:
            pass

        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            applied["SO_KEEPALIVE"] = 1
        except OSError:
            pass

        optional_tcp_opts: list[tuple[str, int]] = []
        if hasattr(socket, "TCP_KEEPIDLE"):
            optional_tcp_opts.append(("TCP_KEEPIDLE", 15))
        elif hasattr(socket, "TCP_KEEPALIVE"):
            optional_tcp_opts.append(("TCP_KEEPALIVE", 15))
        if hasattr(socket, "TCP_KEEPINTVL"):
            optional_tcp_opts.append(("TCP_KEEPINTVL", 5))
        if hasattr(socket, "TCP_KEEPCNT"):
            optional_tcp_opts.append(("TCP_KEEPCNT", 3))
        if hasattr(socket, "TCP_USER_TIMEOUT"):
            optional_tcp_opts.append(("TCP_USER_TIMEOUT", 12000))

        for opt_name, opt_val in optional_tcp_opts:
            opt_const = getattr(socket, opt_name)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, opt_const, opt_val)
                applied[opt_name] = opt_val
            except OSError:
                pass

        return applied

    async def _close_gateway_writer(self) -> None:
        writer = self._gw_writer
        self._gw_writer = None
        self._gw_reader = None
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _gateway_supervisor_loop(self) -> None:
        delay = self.config.reconnect_min_delay
        while not self._stop_event.is_set():
            try:
                await self._run_gateway_session()
                delay = self.config.reconnect_min_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._gw_connected_event.clear()
                self._gw_ready_event.clear()
                await self._close_gateway_writer()
                await self._publish_availability("offline")
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "Gateway (%s:%d) disconnected/failed: %s; reconnecting in %.1fs",
                    redact_ip(self._active_gateway_host),
                    self.config.gateway_port,
                    exc,
                    delay,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                    break
                except asyncio.TimeoutError:
                    delay = min(self.config.reconnect_max_delay, delay * 2.0)

    def _explicit_candidate_hosts(self) -> list[str]:
        raw = (self.config.gateway_host or "").strip()
        if not raw or raw.lower() == "auto":
            return []
        seen: set[str] = set()
        out: list[str] = []
        for part in raw.split(","):
            h = part.strip()
            if h and h.lower() != "auto" and h not in seen:
                seen.add(h)
                out.append(h)
        return out

    async def _discover_single_gateway_host(self) -> str:
        subnets: list[str] = []
        if self.config.gateway_scan_subnet:
            subnets.append(self.config.gateway_scan_subnet.strip())
        else:
            subnets = [d["subnet"] for d in detect_local_ipv4_subnets()]

        if not subnets:
            raise ConnectionError(
                "Auto-discovery enabled but no private LAN /24 subnet detected; set GATEWAY_HOST or GATEWAY_SCAN_SUBNET."
            )

        found = []
        for cidr in subnets:
            found.extend(
                await scan_subnet_for_gateways(
                    cidr,
                    self.config.gateway_port,
                    phone_num=self.config.phone_num,
                )
            )

        if self.config.expected_gateway_mac:
            matched = [
                c
                for c in found
                if matches_gateway_identity(c.gateway_mac, self.config.expected_gateway_mac)
            ]
            if len(matched) == 1:
                return matched[0].host
            if len(matched) == 0:
                raise GatewayIdentityError(
                    "No discovered gateway matched EXPECTED_GATEWAY_MAC"
                )
            raise ConnectionError("Multiple gateways matched EXPECTED_GATEWAY_MAC")

        if len(found) == 0:
            raise ConnectionError("No MintGW602M gateway responded during subnet scan")
        if len(found) > 1:
            raise ConnectionError(
                f"Ambiguous discovery: {len(found)} gateways responded; pin GATEWAY_HOST or EXPECTED_GATEWAY_MAC"
            )
        return found[0].host

    async def _open_gateway_connection(
        self,
    ) -> tuple[str, asyncio.StreamReader, asyncio.StreamWriter]:
        explicit_hosts = self._explicit_candidate_hosts()
        last_exc: Optional[Exception] = None

        if explicit_hosts:
            per_timeout = (
                min(self.config.connect_timeout, 3.0)
                if len(explicit_hosts) > 1
                else self.config.connect_timeout
            )
            for host in explicit_hosts:
                try:
                    logger.info(
                        "Connecting to MintGW602M gateway %s:%d...",
                        redact_ip(host),
                        self.config.gateway_port,
                    )
                    reader, writer = await asyncio.wait_for(
                        asyncio.open_connection(host, self.config.gateway_port),
                        timeout=per_timeout,
                    )
                    self._active_gateway_host = host
                    return host, reader, writer
                except Exception as exc:
                    last_exc = exc

            # P0 fix: strictly respect explicit single host unless auto_discover_subnet is explicitly enabled
            if not self.config.auto_discover_subnet:
                assert last_exc is not None
                raise last_exc

        discovered_host = await self._discover_single_gateway_host()
        logger.info(
            "Connecting to auto-discovered MintGW602M gateway %s:%d...",
            redact_ip(discovered_host),
            self.config.gateway_port,
        )
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(discovered_host, self.config.gateway_port),
            timeout=self.config.connect_timeout,
        )
        self._active_gateway_host = discovered_host
        return discovered_host, reader, writer

    async def _run_gateway_session(self) -> None:
        connected_host, reader, writer = await self._open_gateway_connection()
        sock = writer.get_extra_info("socket")
        applied_sock_opts: dict[str, int] = {}
        if sock is not None:
            applied_sock_opts = self._configure_gateway_socket(sock)

        self.parser.reset()
        self._gw_reader = reader
        self._gw_writer = writer
        self._last_gw_send_mono = 0.0
        self._gw_connected_event.set()
        self._gw_ready_event.clear()

        read_timeout = self._effective_gateway_read_timeout()
        summary_parts = [f"{name}={val}" for name, val in applied_sock_opts.items()]
        summary_parts.append(
            f"read_timeout={f'{read_timeout:g}s' if read_timeout is not None else 'off'}"
        )
        logger.info(
            "TCP connected to gateway %s:%d (%s); awaiting initial handshake...",
            redact_ip(connected_host),
            self.config.gateway_port,
            ", ".join(summary_parts),
        )

        # P0 fix: do NOT publish `online` until `initial` handshake verifies gateway identity!
        reader_task = asyncio.create_task(
            self._gateway_reader_loop(reader), name="gateway-reader"
        )
        init_task = asyncio.create_task(
            self._gateway_handshake_and_loops(), name="gateway-loops"
        )

        try:
            done, _ = await asyncio.wait(
                [reader_task, init_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
        finally:
            self._gw_connected_event.clear()
            self._gw_ready_event.clear()
            for task in (reader_task, init_task):
                if not task.done():
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            await self._close_gateway_writer()

    async def _gateway_handshake_and_loops(self) -> None:
        phone = self.config.phone_num
        sn = self.registry.sn

        await self.send_gateway_packet(build_initial_cmd(phone, sn.next_sn()))
        await self.send_gateway_packet(build_get_scenes_cmd(phone, sn.next_sn()))
        await self.send_gateway_packet(build_get_all_status_cmd(phone, sn.next_sn()))

        hb_task = asyncio.create_task(self._heartbeat_loop(), name="gateway-heartbeat")
        poll_task = asyncio.create_task(self._poll_status_loop(), name="gateway-poll")
        try:
            done, _ = await asyncio.wait(
                [hb_task, poll_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
        finally:
            for task in (hb_task, poll_task):
                if not task.done():
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass

    async def _heartbeat_loop(self) -> None:
        if self.config.heartbeat_interval <= 0:
            await self._stop_event.wait()
            return
        while not self._stop_event.is_set():
            await asyncio.sleep(self.config.heartbeat_interval)
            pkt = build_heartbeat_cmd(self.config.phone_num, self.registry.sn.next_sn())
            await self.send_gateway_packet(pkt)

    async def _poll_status_loop(self) -> None:
        if self.config.poll_interval <= 0:
            await self._stop_event.wait()
            return
        while not self._stop_event.is_set():
            await asyncio.sleep(self.config.poll_interval)
            pkt = build_get_all_status_cmd(
                self.config.phone_num, self.registry.sn.next_sn()
            )
            await self.send_gateway_packet(pkt)

    def _verify_gateway_identity_from_packet(self, obj: dict[str, Any]) -> None:
        tree = obj.get("rootJson") if isinstance(obj.get("rootJson"), dict) else obj
        mac = str(tree.get("gatewayMac") or obj.get("gatewayMac") or "").strip()
        rc = str(obj.get("returnCode") or "").strip()
        cmd = str(obj.get("Command") or obj.get("command") or "").strip().lower()
        is_initial_pkt = rc == "4" or cmd == "initial" or "rootJson" in obj or "rooms" in tree

        if not mac:
            if not is_initial_pkt:
                return
            if self.config.expected_gateway_mac:
                raise GatewayIdentityError(
                    "Gateway initial packet omitted gatewayMac while expected_gateway_mac is configured"
                )
            host_seed = f"HOST:{self._active_gateway_host}:{self.config.gateway_port}"
            fallback_slug = gateway_fingerprint(host_seed)
            if (
                self._verified_gateway_slug is not None
                and fallback_slug != self._verified_gateway_slug
            ):
                raise GatewayIdentityError(
                    f"Gateway identity changed unexpectedly: {self._verified_gateway_slug} -> {fallback_slug}"
                )
            self.registry.set_fallback_identity(host_seed)
            return

        if self.config.expected_gateway_mac:
            if not matches_gateway_identity(mac, self.config.expected_gateway_mac):
                raise GatewayIdentityError(
                    f"Gateway identity mismatch: got {gateway_fingerprint(mac)}, "
                    f"expected {gateway_fingerprint(self.config.expected_gateway_mac)}"
                )
        elif self._verified_gateway_slug is not None:
            actual_slug = gateway_fingerprint(mac)
            if actual_slug != self._verified_gateway_slug:
                raise GatewayIdentityError(
                    f"Gateway identity changed unexpectedly: {self._verified_gateway_slug} -> {actual_slug}"
                )

    async def _gateway_reader_loop(self, reader: asyncio.StreamReader) -> None:
        while not self._stop_event.is_set():
            read_timeout = self._effective_gateway_read_timeout()
            if read_timeout is not None:
                try:
                    chunk = await asyncio.wait_for(
                        reader.read(8192),
                        timeout=read_timeout,
                    )
                except asyncio.TimeoutError as exc:
                    raise TimeoutError(
                        f"Gateway TCP read timed out after {read_timeout:g}s without inbound data"
                    ) from exc
            else:
                chunk = await reader.read(8192)
            if not chunk:
                raise ConnectionResetError("Gateway closed TCP stream (EOF)")

            messages = self.parser.feed(chunk)
            for obj in messages:
                logger.debug("RX <- Gateway: returnCode=%s", obj.get("returnCode"))
                self._verify_gateway_identity_from_packet(obj)
                was_ready = self._gw_ready_event.is_set()
                try:
                    mqtt_msgs = self.registry.handle_gateway_message(obj)
                except Exception:
                    logger.exception(
                        "Error handling gateway JSON packet: %r",
                        redact_gateway_payload(obj),
                    )
                    continue

                if not was_ready and self.registry.is_initialized:
                    if self.registry.gateway_slug == "gw_unknown":
                        raise GatewayIdentityError(
                            "Refusing to mark bridge ready with ambiguous gw_unknown namespace"
                        )
                    self._verified_gateway_slug = self.registry.gateway_slug
                    self._gw_ready_event.set()
                    logger.info(
                        "Gateway identity verified (%s); publishing online & %d channels",
                        self.registry.gateway_slug,
                        len(self.registry.channels),
                    )
                    await self._sync_availability_and_lwt(publish_online=True)
                elif self.registry.is_initialized and (
                    self.mqtt.will_topic != self.registry.availability_topic
                    or self.registry.stale_availability_topics
                ):
                    await self._sync_availability_and_lwt(publish_online=True)

                await self._publish_batch(mqtt_msgs)

    # ------------------------------------------------------------------
    # MQTT Integration Callbacks
    # ------------------------------------------------------------------

    async def _flush_stale_availability_topics(self, extra_topics: set[str] | None = None) -> None:
        if not self.mqtt.is_connected:
            return
        current_topic = self.registry.availability_topic
        candidates = set(self.registry.stale_availability_topics)
        if extra_topics:
            candidates.update(extra_topics)
        for prev_pub in list(self._published_availability_topics):
            if prev_pub != current_topic:
                candidates.add(prev_pub)
        candidates.discard(current_topic)

        for topic in sorted(candidates):
            try:
                await self.mqtt.publish(topic, "offline", qos=1, retain=True)
                self.registry.stale_availability_topics.discard(topic)
                self._published_availability_topics.discard(topic)
            except (MQTTError, asyncio.TimeoutError, OSError) as exc:
                logger.debug("Skipped retiring stale availability %s: %s", topic, exc)

    async def _sync_availability_and_lwt(self, *, publish_online: bool = True) -> None:
        """Retire any stale availability topic with retained `offline` before switching LWT."""
        current_topic = self.registry.availability_topic
        extra: set[str] = set()
        old_will = self.mqtt.will_topic
        if old_will and old_will != current_topic:
            extra.add(old_will)
        await self._flush_stale_availability_topics(extra_topics=extra)

        if self.mqtt.will_topic != current_topic:
            await self.mqtt.update_will_topic(current_topic)
        elif publish_online:
            await self._publish_availability("online")

    async def _publish_availability(self, status: str) -> None:
        if not self.mqtt.is_connected:
            return
        topic = self.registry.availability_topic
        try:
            await self.mqtt.publish(
                topic,
                status,
                qos=1,
                retain=True,
            )
            if status == "online":
                self._published_availability_topics.add(topic)
            elif status == "offline":
                self._published_availability_topics.discard(topic)
        except (MQTTError, asyncio.TimeoutError, OSError) as exc:
            logger.debug("Skipped availability publish (%s): %s", status, exc)

    async def _publish_batch_unlocked(self, messages: list[MqttPublishMessage]) -> None:
        if not messages or not self.mqtt.is_connected:
            return
        disc_prefix = f"{self.registry.discovery_prefix}/"
        for m in messages:
            if not self.mqtt.is_connected:
                break
            is_disc_deletion = (
                m.retain and m.payload == "" and m.topic.startswith(disc_prefix)
            )
            if (
                is_disc_deletion
                and m.topic not in self.registry.pending_discovery_deletions
            ):
                continue
            try:
                await self.mqtt.publish(
                    topic=m.topic,
                    payload=m.payload,
                    qos=m.qos,
                    retain=m.retain,
                )
            except (MQTTError, asyncio.TimeoutError, OSError) as exc:
                logger.warning("Failed publishing MQTT topic=%s: %s", m.topic, exc)
                break
            if is_disc_deletion:
                self.registry.ack_discovery_deletion(m.topic)

    async def _publish_batch(self, messages: list[MqttPublishMessage]) -> None:
        if not messages or not self.mqtt.is_connected:
            return
        async with self._mqtt_batch_lock:
            await self._publish_batch_unlocked(messages)

    def _schedule_status_resync(self) -> None:
        if self._stop_event.is_set() or not self.is_gateway_ready:
            return
        task = asyncio.create_task(
            self._send_status_resync(), name="gateway-status-resync"
        )
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def _send_status_resync(self) -> None:
        try:
            pkt = build_get_all_status_cmd(
                self.config.phone_num, self.registry.sn.next_sn()
            )
            await self.send_gateway_packet(pkt)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Status resync skipped: %s", exc)

    async def _on_mqtt_connect(self) -> None:
        async with self._mqtt_batch_lock:
            await self._flush_stale_availability_topics()
            avail = "online" if self.is_gateway_ready else "offline"
            await self._publish_availability(avail)
            disc_msgs = self.registry.build_all_discovery_messages(include_scenes=True)
            if disc_msgs:
                logger.info(
                    "Publishing %d HA Discovery configs to MQTT",
                    len(disc_msgs),
                )
            await self._publish_batch_unlocked(disc_msgs)
            state_msgs = self.registry.build_all_state_messages()
            await self._publish_batch_unlocked(state_msgs)

    async def _on_mqtt_message(self, msg: IncomingMQTTMessage) -> None:
        ha_status_topic = f"{self.registry.discovery_prefix}/status"
        if msg.topic == ha_status_topic:
            if msg.text.strip().lower() == "online":
                logger.info("Home Assistant reported online; refreshing Discovery & states")
                await self._on_mqtt_connect()
            return

        if msg.retain:
            logger.warning("Ignoring retained MQTT command on control topic %s", msg.topic)
            return

        logger.info("MQTT CMD <- %s : %s", msg.topic, msg.text)
        if not self.is_gateway_ready:
            logger.warning(
                "Dropping MQTT command because gateway is not ready (%s)", msg.topic
            )
            return

        steps = self.registry.plan_mqtt_command(msg.topic, msg.text)
        if not steps:
            return

        latest_optimistic_states: list[MqttPublishMessage] = []
        last_committed_key: Optional[tuple[str, str]] = None
        last_committed_seq: Optional[int] = None

        for idx, step in enumerate(steps):
            expected_seq = (
                step.planned_rx_seq
                if idx == 0
                else self.registry.get_channel_rx_seq(step.channel_key)
            )
            try:
                await self.send_gateway_packet(
                    step.packet,
                    required_mqtt_epoch=msg.epoch,
                )
            except Exception as exc:
                logger.error(
                    "Failed sending command step %d/%d to gateway (%s): %s",
                    idx + 1,
                    len(steps),
                    msg.topic,
                    exc,
                )
                if idx > 0:
                    self._schedule_status_resync()
                    if latest_optimistic_states and (
                        last_committed_key is None
                        or self.registry.get_channel_rx_seq(last_committed_key)
                        == last_committed_seq
                    ):
                        await self._publish_batch(latest_optimistic_states)
                return

            committed = self.registry.commit_planned_step(
                step, expected_rx_seq=expected_seq
            )
            if committed:
                latest_optimistic_states = committed
                last_committed_key = step.channel_key
                last_committed_seq = self.registry.get_channel_rx_seq(step.channel_key)

        if latest_optimistic_states and (
            last_committed_key is None
            or self.registry.get_channel_rx_seq(last_committed_key)
            == last_committed_seq
        ):
            await self._publish_batch(latest_optimistic_states)


_configure_gateway_socket = RishunBridge._configure_gateway_socket
