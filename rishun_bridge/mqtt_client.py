"""Pure Python standard-library `asyncio` MQTT v3.1.1 client.

Implements OASIS MQTT Version 3.1.1 with zero external pip/apt dependencies:
- Variable Byte Integer (Remaining Length) encoding & decoding (1..4 bytes)
- CONNECT / CONNACK with Username/Password and Last Will & Testament (LWT)
- Cryptographically random default `client_id` suffix (prevents Docker PID=1 collisions)
- PUBLISH (QoS 0 & QoS 1 with PUBACK, Retain support)
- SUBSCRIBE / SUBACK (automatic re-subscription on reconnect)
- PINGREQ / PINGRESP keepalive watchdog
- Asynchronous inbound message dispatch queue (prevents reader-loop deadlocks)
- Automatic exponential-backoff reconnection + `on_connect` hook
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import socket
import struct
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional, Union

logger = logging.getLogger(__name__)

MAX_VARINT = 268_435_455  # 0xFF, 0xFF, 0xFF, 0x7F

PACKET_CONNECT = 0x10
PACKET_CONNACK = 0x20
PACKET_PUBLISH = 0x30
PACKET_PUBACK = 0x40
PACKET_SUBSCRIBE = 0x82
PACKET_SUBACK = 0x90
PACKET_UNSUBSCRIBE = 0xA2
PACKET_UNSUBACK = 0xB0
PACKET_PINGREQ = 0xC0
PACKET_PINGRESP = 0xD0
PACKET_DISCONNECT = 0xE0


class MQTTError(Exception):
    """Base exception for MQTT client errors."""


class MQTTProtocolError(MQTTError):
    """Raised on malformed MQTT v3.1.1 packets."""


class MQTTConnectError(MQTTError):
    """Raised when broker rejects CONNECT with non-zero return code."""

    def __init__(self, return_code: int) -> None:
        super().__init__(f"MQTT CONNACK rejected connection with return_code={return_code}")
        self.return_code = return_code


@dataclass(frozen=True)
class IncomingMQTTMessage:
    topic: str
    payload: bytes
    qos: int
    retain: bool
    epoch: int = 0

    @property
    def text(self) -> str:
        return self.payload.decode("utf-8", errors="replace")


OnMessageCallback = Callable[[IncomingMQTTMessage], Awaitable[None]]
OnConnectCallback = Callable[[], Awaitable[None]]


def generate_default_client_id(prefix: str = "rishun-ha-bridge") -> str:
    """Build a collision-free MQTT client_id with an 8-hex random suffix.

    Avoids PID-only client IDs, which collide (`PID=1`) across multiple Docker
    containers connected to the same MQTT broker and cause mutual disconnect loops.
    """
    clean_prefix = (prefix or "rishun-ha-bridge").strip("-")
    return f"{clean_prefix}-{secrets.token_hex(4)}"


def encode_varint(value: int) -> bytes:
    """Encode an integer (0..268,435,455) as MQTT v3.1.1 Variable Byte Integer."""
    if value < 0 or value > MAX_VARINT:
        raise MQTTProtocolError(f"Remaining Length out of range: {value}")
    out = bytearray()
    while True:
        encoded = value % 128
        value //= 128
        if value > 0:
            encoded |= 0x80
        out.append(encoded)
        if value == 0:
            break
    return bytes(out)


def decode_varint(data: Union[bytes, bytearray, memoryview], offset: int = 0) -> tuple[int, int]:
    """Decode MQTT Variable Byte Integer from `data[offset:]`, returning `(value, next_offset)`."""
    multiplier = 1
    value = 0
    idx = offset
    for _ in range(4):
        if idx >= len(data):
            raise MQTTProtocolError("Incomplete Variable Byte Integer")
        b = data[idx]
        idx += 1
        value += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            return value, idx
        multiplier *= 128
    raise MQTTProtocolError("Malformed Variable Byte Integer (>4 bytes)")


async def read_varint(reader: asyncio.StreamReader) -> int:
    """Read MQTT Variable Byte Integer incrementally from an `asyncio.StreamReader`."""
    multiplier = 1
    value = 0
    for _ in range(4):
        raw = await reader.readexactly(1)
        b = raw[0]
        value += (b & 0x7F) * multiplier
        if (b & 0x80) == 0:
            return value
        multiplier *= 128
    raise MQTTProtocolError("Malformed Variable Byte Integer (>4 bytes)")


def encode_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    if len(raw) > 65535:
        raise MQTTProtocolError(f"UTF-8 string exceeds 65535 bytes: {len(raw)}")
    return struct.pack("!H", len(raw)) + raw


def encode_bytes_field(raw: bytes) -> bytes:
    if len(raw) > 65535:
        raise MQTTProtocolError(f"Binary field exceeds 65535 bytes: {len(raw)}")
    return struct.pack("!H", len(raw)) + raw


def decode_utf8(buf: bytes, offset: int = 0) -> tuple[str, int]:
    if offset + 2 > len(buf):
        raise MQTTProtocolError("Truncated MQTT string length")
    (slen,) = struct.unpack("!H", buf[offset : offset + 2])
    end = offset + 2 + slen
    if end > len(buf):
        raise MQTTProtocolError("Truncated MQTT string body")
    return buf[offset + 2 : end].decode("utf-8", errors="replace"), end


class AsyncMQTTClient:
    """Resilient pure-stdlib `asyncio` MQTT v3.1.1 client with auto-reconnect."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 1883,
        client_id: Optional[str] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        keepalive: int = 30,
        will_topic: Optional[str] = None,
        will_payload: Union[str, bytes] = b"",
        will_qos: int = 1,
        will_retain: bool = True,
        on_message: Optional[OnMessageCallback] = None,
        on_connect: Optional[OnConnectCallback] = None,
        reconnect_min_delay: float = 1.0,
        reconnect_max_delay: float = 30.0,
        ack_timeout: float = 10.0,
    ) -> None:
        self.host = host
        self.port = port
        self.client_id = client_id or generate_default_client_id()
        self.username = username if username else None
        self.password = password if password else None
        self.keepalive = max(5, int(keepalive))
        self.will_topic = will_topic
        self.will_payload = (
            will_payload.encode("utf-8")
            if isinstance(will_payload, str)
            else bytes(will_payload)
        )
        self.will_qos = will_qos
        self.will_retain = will_retain
        self.on_message = on_message
        self.on_connect = on_connect
        self.reconnect_min_delay = reconnect_min_delay
        self.reconnect_max_delay = reconnect_max_delay
        self.ack_timeout = ack_timeout

        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._write_lock = asyncio.Lock()
        self._connected_event = asyncio.Event()
        self._stop_event = asyncio.Event()

        self._next_packet_id: int = 1
        self._pending_pubacks: dict[int, asyncio.Future[None]] = {}
        self._pending_subacks: dict[int, asyncio.Future[bytes]] = {}
        self._subscriptions: dict[str, int] = {}
        self._last_rx_mono: float = 0.0
        self._ping_outstanding: bool = False
        self._connection_epoch: int = 0

        self._inbound_queue: asyncio.Queue[Optional[IncomingMQTTMessage]] = asyncio.Queue(
            maxsize=256
        )
        self._supervisor_task: Optional[asyncio.Task[None]] = None
        self._dispatcher_task: Optional[asyncio.Task[None]] = None

    @property
    def connection_epoch(self) -> int:
        return self._connection_epoch

    @property
    def is_connected(self) -> bool:
        return self._connected_event.is_set()

    async def wait_connected(self, timeout: Optional[float] = None) -> None:
        await asyncio.wait_for(self._connected_event.wait(), timeout=timeout)

    def add_subscription(self, topic_filter: str, qos: int = 1) -> None:
        """Register a topic filter prior to start() so it is subscribed on every connect."""
        self._subscriptions[topic_filter] = max(0, min(1, qos))

    async def update_will_topic(self, new_will_topic: str) -> None:
        """Update LWT topic and cycle MQTT connection once so broker binds the real topic."""
        if self.will_topic == new_will_topic:
            return
        self.will_topic = new_will_topic
        if self.is_connected and self._writer is not None:
            try:
                await self._send_raw(bytes([PACKET_DISCONNECT, 0x00]))
            except Exception:
                pass
            await self._close_transport()

    async def start(self) -> None:
        """Start background connection supervisor and inbound message dispatcher."""
        if self._supervisor_task is not None and not self._supervisor_task.done():
            return
        self._stop_event.clear()
        self._dispatcher_task = asyncio.create_task(
            self._dispatch_loop(), name="mqtt-dispatch-loop"
        )
        self._supervisor_task = asyncio.create_task(
            self._supervisor_loop(), name="mqtt-supervisor-loop"
        )

    async def stop(
        self,
        offline_topic: Optional[str] = None,
        offline_payload: str = "offline",
    ) -> None:
        """Gracefully publish offline availability (if connected), send DISCONNECT, and stop."""
        self._stop_event.set()
        if self.is_connected and self._writer is not None:
            if offline_topic:
                try:
                    await self.publish(
                        offline_topic, offline_payload, qos=1, retain=True
                    )
                except Exception as exc:
                    logger.debug("Ignoring error publishing offline message on stop: %s", exc)
            try:
                await self._send_raw(bytes([PACKET_DISCONNECT, 0x00]))
            except Exception:
                pass

        self._connected_event.clear()
        await self._close_transport()

        if self._supervisor_task is not None:
            self._supervisor_task.cancel()
            try:
                await self._supervisor_task
            except asyncio.CancelledError:
                pass
            self._supervisor_task = None

        await self._inbound_queue.put(None)
        if self._dispatcher_task is not None:
            try:
                await asyncio.wait_for(self._dispatcher_task, timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self._dispatcher_task.cancel()
            self._dispatcher_task = None

    async def subscribe(self, topic_filter: str, qos: int = 1) -> None:
        """Subscribe to a topic filter (and persist across reconnects)."""
        qos = max(0, min(1, int(qos)))
        self._subscriptions[topic_filter] = qos
        if self.is_connected:
            await self._send_subscribe([(topic_filter, qos)])

    async def publish(
        self,
        topic: str,
        payload: Union[str, bytes] = b"",
        qos: int = 0,
        retain: bool = False,
    ) -> None:
        """Publish an MQTT message (QoS 0 or QoS 1)."""
        if not self.is_connected or self._writer is None:
            raise MQTTError(f"Cannot publish to {topic!r}: MQTT not connected")

        qos = max(0, min(1, int(qos)))
        raw_payload = (
            payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
        )

        flags = (qos << 1) | (0x01 if retain else 0x00)
        var_header = bytearray(encode_utf8(topic))

        pkt_id: Optional[int] = None
        ack_fut: Optional[asyncio.Future[None]] = None
        if qos == 1:
            pkt_id = self._alloc_packet_id()
            var_header.extend(struct.pack("!H", pkt_id))
            loop = asyncio.get_running_loop()
            ack_fut = loop.create_future()
            self._pending_pubacks[pkt_id] = ack_fut

        body = bytes(var_header) + raw_payload
        packet = bytes([PACKET_PUBLISH | flags]) + encode_varint(len(body)) + body

        try:
            await self._send_raw(packet)
            if ack_fut is not None:
                await asyncio.wait_for(ack_fut, timeout=self.ack_timeout)
        except asyncio.TimeoutError as exc:
            raise MQTTError(f"MQTT PUBACK timed out for {topic!r}") from exc
        except OSError as exc:
            raise MQTTError(f"MQTT socket write failed for {topic!r}: {exc}") from exc
        finally:
            if pkt_id is not None:
                self._pending_pubacks.pop(pkt_id, None)

    # ------------------------------------------------------------------
    # Internal Transport & Framing
    # ------------------------------------------------------------------

    def _alloc_packet_id(self) -> int:
        for _ in range(65535):
            pid = self._next_packet_id
            self._next_packet_id = 1 if pid >= 65535 else (pid + 1)
            if pid not in self._pending_pubacks and pid not in self._pending_subacks:
                return pid
        raise MQTTError("Exhausted all in-flight MQTT packet identifiers")

    async def _send_raw(self, data: bytes) -> None:
        async with self._write_lock:
            if self._writer is None or self._writer.is_closing():
                raise MQTTError("MQTT socket closed")
            self._writer.write(data)
            await self._writer.drain()

    async def _close_transport(self) -> None:
        self._connection_epoch += 1
        writer = self._writer
        self._writer = None
        self._reader = None
        for fut in list(self._pending_pubacks.values()):
            if not fut.done():
                fut.set_exception(MQTTError("MQTT disconnected before PUBACK"))
        self._pending_pubacks.clear()
        for fut in list(self._pending_subacks.values()):
            if not fut.done():
                fut.set_exception(MQTTError("MQTT disconnected before SUBACK"))
        self._pending_subacks.clear()
        self._drain_stale_inbound_messages()
        if writer is not None:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _drain_stale_inbound_messages(self) -> None:
        """Purge queued inbound commands on disconnect so stale actions never fire after reconnect."""
        sentinel_seen = False
        dropped = 0
        while not self._inbound_queue.empty():
            try:
                item = self._inbound_queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            if item is None:
                sentinel_seen = True
            else:
                dropped += 1
        if sentinel_seen:
            try:
                self._inbound_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        if dropped > 0:
            logger.warning("Purged %d stale queued MQTT message(s) on transport close", dropped)

    def _enqueue_inbound_message(self, msg: IncomingMQTTMessage) -> None:
        if self._inbound_queue.full():
            try:
                oldest = self._inbound_queue.get_nowait()
                if oldest is None:
                    self._inbound_queue.put_nowait(None)
                    return
                logger.warning(
                    "MQTT inbound queue full (256); dropped oldest message topic=%s",
                    oldest.topic,
                )
            except asyncio.QueueEmpty:
                pass
        try:
            self._inbound_queue.put_nowait(msg)
        except asyncio.QueueFull:
            logger.warning("MQTT inbound queue full; dropped incoming topic=%s", msg.topic)

    def _build_connect_packet(self) -> bytes:
        connect_flags = 0x02  # Clean Session = 1
        payload = bytearray(encode_utf8(self.client_id))

        if self.will_topic:
            connect_flags |= 0x04
            connect_flags |= (self.will_qos & 0x03) << 3
            if self.will_retain:
                connect_flags |= 0x20
            payload.extend(encode_utf8(self.will_topic))
            payload.extend(encode_bytes_field(self.will_payload))

        user = self.username
        pwd = self.password
        if pwd is not None and user is None:
            user = ""
        if user is not None:
            connect_flags |= 0x80
            payload.extend(encode_utf8(user))
        if pwd is not None:
            connect_flags |= 0x40
            payload.extend(encode_bytes_field(pwd.encode("utf-8")))

        var_header = (
            encode_utf8("MQTT")
            + bytes([0x04, connect_flags])
            + struct.pack("!H", self.keepalive)
        )
        remaining = var_header + bytes(payload)
        return bytes([PACKET_CONNECT]) + encode_varint(len(remaining)) + remaining

    async def _send_subscribe(self, topics: list[tuple[str, int]]) -> None:
        if not topics:
            return
        pkt_id = self._alloc_packet_id()
        body = bytearray(struct.pack("!H", pkt_id))
        for tfilter, qos in topics:
            body.extend(encode_utf8(tfilter))
            body.append(qos & 0x03)
        packet = bytes([PACKET_SUBSCRIBE]) + encode_varint(len(body)) + bytes(body)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bytes] = loop.create_future()
        self._pending_subacks[pkt_id] = fut
        try:
            await self._send_raw(packet)
            rc_bytes = await asyncio.wait_for(fut, timeout=self.ack_timeout)
            if any(b == 0x80 for b in rc_bytes):
                raise MQTTError(f"Broker rejected SUBSCRIBE for {topics!r}: {list(rc_bytes)}")
        except asyncio.TimeoutError as exc:
            raise MQTTError(f"MQTT SUBACK timed out for {topics!r}") from exc
        except OSError as exc:
            raise MQTTError(f"MQTT SUBSCRIBE write failed: {exc}") from exc
        finally:
            self._pending_subacks.pop(pkt_id, None)

    async def _supervisor_loop(self) -> None:
        delay = self.reconnect_min_delay
        while not self._stop_event.is_set():
            try:
                await self._run_single_session()
                delay = self.reconnect_min_delay
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._connected_event.clear()
                await self._close_transport()
                if self._stop_event.is_set():
                    break
                logger.warning(
                    "MQTT connection (%s:%d) lost/failed: %s; retrying in %.1fs",
                    self.host,
                    self.port,
                    exc,
                    delay,
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                    break
                except asyncio.TimeoutError:
                    delay = min(self.reconnect_max_delay, delay * 2.0)

    async def _run_single_session(self) -> None:
        logger.info(
            "Connecting to MQTT broker %s:%d (client_id=%s)...",
            self.host,
            self.port,
            self.client_id,
        )
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port),
            timeout=self.ack_timeout,
        )
        sock = writer.get_extra_info("socket")
        if sock is not None:
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass

        self._reader = reader
        self._writer = writer
        self._ping_outstanding = False

        await self._send_raw(self._build_connect_packet())
        first_byte = (await asyncio.wait_for(reader.readexactly(1), timeout=self.ack_timeout))[0]
        rem_len = await asyncio.wait_for(read_varint(reader), timeout=self.ack_timeout)
        connack_body = await asyncio.wait_for(reader.readexactly(rem_len), timeout=self.ack_timeout)
        if (first_byte & 0xF0) != PACKET_CONNACK or len(connack_body) < 2:
            raise MQTTProtocolError(f"Expected CONNACK, got header=0x{first_byte:02X}")
        return_code = connack_body[1]
        if return_code != 0:
            raise MQTTConnectError(return_code)

        self._connection_epoch += 1
        session_epoch = self._connection_epoch
        self._last_rx_mono = time.monotonic()
        logger.info("MQTT connected to %s:%d (epoch=%d)", self.host, self.port, session_epoch)

        reader_task = asyncio.create_task(
            self._reader_loop(reader, session_epoch), name="mqtt-reader"
        )
        keepalive_task = asyncio.create_task(self._keepalive_loop(), name="mqtt-keepalive")

        try:
            self._connected_event.set()
            if self._subscriptions:
                await self._send_subscribe(list(self._subscriptions.items()))
                logger.info(
                    "Subscribed to %d MQTT command topic filters",
                    len(self._subscriptions),
                )

            if self.on_connect is not None:
                await self.on_connect()

            done, _ = await asyncio.wait(
                [reader_task, keepalive_task],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                exc = task.exception()
                if exc is not None:
                    raise exc
        finally:
            self._connected_event.clear()
            for task in (reader_task, keepalive_task):
                if not task.done():
                    task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            await self._close_transport()

    async def _reader_loop(self, reader: asyncio.StreamReader, session_epoch: int) -> None:
        try:
            while not self._stop_event.is_set():
                hdr_bytes = await reader.readexactly(1)
                first_byte = hdr_bytes[0]
                pkt_type = first_byte & 0xF0
                flags = first_byte & 0x0F
                rem_len = await read_varint(reader)
                body = await reader.readexactly(rem_len) if rem_len > 0 else b""
                self._last_rx_mono = time.monotonic()

                if pkt_type == PACKET_PUBLISH:
                    qos = (flags >> 1) & 0x03
                    retain = bool(flags & 0x01)
                    topic, offset = decode_utf8(body, 0)
                    pkt_id: Optional[int] = None
                    if qos in (1, 2):
                        if offset + 2 > len(body):
                            raise MQTTProtocolError("Truncated PUBLISH packet identifier")
                        (pkt_id,) = struct.unpack("!H", body[offset : offset + 2])
                        offset += 2
                    payload = body[offset:]
                    if qos == 1 and pkt_id is not None:
                        await self._send_raw(
                            bytes([PACKET_PUBACK, 0x02]) + struct.pack("!H", pkt_id)
                        )
                    self._enqueue_inbound_message(
                        IncomingMQTTMessage(
                            topic=topic,
                            payload=payload,
                            qos=qos,
                            retain=retain,
                            epoch=session_epoch,
                        )
                    )

                elif pkt_type == PACKET_PUBACK:
                    if len(body) >= 2:
                        (pid,) = struct.unpack("!H", body[:2])
                        fut = self._pending_pubacks.get(pid)
                        if fut is not None and not fut.done():
                            fut.set_result(None)

                elif pkt_type == PACKET_SUBACK:
                    if len(body) >= 2:
                        (pid,) = struct.unpack("!H", body[:2])
                        fut_sub = self._pending_subacks.get(pid)
                        if fut_sub is not None and not fut_sub.done():
                            fut_sub.set_result(body[2:])

                elif pkt_type == PACKET_UNSUBACK:
                    pass

                elif pkt_type == PACKET_PINGRESP:
                    self._ping_outstanding = False

                else:
                    logger.debug("Ignored MQTT packet type=0x%02X len=%d", pkt_type, rem_len)
        finally:
            if self._connection_epoch == session_epoch:
                self._connected_event.clear()
                self._connection_epoch += 1
                self._drain_stale_inbound_messages()
            for fut in list(self._pending_pubacks.values()):
                if not fut.done():
                    fut.set_exception(MQTTError("MQTT reader closed before PUBACK"))
            for fut_sub in list(self._pending_subacks.values()):
                if not fut_sub.done():
                    fut_sub.set_exception(MQTTError("MQTT reader closed before SUBACK"))

    async def _keepalive_loop(self) -> None:
        interval = max(2.0, self.keepalive * 0.6)
        while not self._stop_event.is_set():
            await asyncio.sleep(interval)
            if self._ping_outstanding and (time.monotonic() - self._last_rx_mono) > (
                self.keepalive * 1.5
            ):
                raise MQTTError("MQTT keepalive PINGRESP timed out")
            self._ping_outstanding = True
            await self._send_raw(bytes([PACKET_PINGREQ, 0x00]))

    async def _dispatch_loop(self) -> None:
        while True:
            msg = await self._inbound_queue.get()
            if msg is None:
                break
            if msg.epoch != 0 and (
                not self.is_connected or msg.epoch != self._connection_epoch
            ):
                logger.debug(
                    "Skipping stale MQTT message from closed epoch=%d (current=%d) topic=%s",
                    msg.epoch,
                    self._connection_epoch,
                    msg.topic,
                )
                continue
            if self.on_message is not None:
                try:
                    await self.on_message(msg)
                except Exception:
                    logger.exception(
                        "Unhandled exception in MQTT on_message handler for topic=%s",
                        msg.topic,
                    )
