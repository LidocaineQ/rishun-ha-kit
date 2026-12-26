"""Incremental UTF-8 + cJSON TCP stream parser for Vastwise / MintGW602M.

The MintGW602M gateway (port 11315) sends raw UTF-8 JSON objects over a
persistent TCP connection with NO framing header and NO newline delimiter:
- Multiple JSON objects may arrive concatenated in a single TCP segment (sticky packets).
- A large JSON object (e.g. ~25 KB `initial` device tree) may span many TCP segments,
  including splitting multi-byte UTF-8 Chinese characters across segment boundaries.
- Occasional leading whitespace, NUL bytes, or corrupted fragments must not wedge
  the connection permanently.
"""

from __future__ import annotations

import codecs
import json
import logging
from typing import Any

from .redaction import redact_text

logger = logging.getLogger(__name__)

_JSON_KEYWORDS = ("true", "false", "null")
_NUMBER_PARTIAL_CHARS = frozenset("-+.eE0123456789")


def _is_plausible_incomplete_json(buf: str, err: json.JSONDecodeError) -> bool:
    """Return True if `err` on `buf` (where `buf[0] == '{'`) can be resolved by more bytes.

    Distinguishes genuine half-packets (which will become valid once remaining TCP
    segments arrive) from mid-stream syntax corruption (which could never become
    valid no matter what bytes are appended).
    """
    msg = err.msg
    if msg.startswith("Unterminated string"):
        return True

    tail = buf[err.pos :]
    if msg.startswith("Invalid \\uXXXX escape") and len(tail) <= 6:
        return True

    if tail.strip() == "":
        return True

    if msg.startswith("Expecting value"):
        if tail == "-":
            return True
        if len(tail) <= 5 and any(kw.startswith(tail) for kw in _JSON_KEYWORDS):
            return True
        return False

    if msg.startswith("Expecting ',' delimiter"):
        if (
            len(tail) <= 3
            and tail[0] in ".eE"
            and all(ch in _NUMBER_PARTIAL_CHARS for ch in tail)
        ):
            return True
        return False

    return False


class JsonStreamParser:
    """Stateful incremental parser turning raw TCP byte chunks into JSON dicts."""

    def __init__(self, max_buffer_size: int = 1024 * 1024) -> None:
        if max_buffer_size <= 0:
            raise ValueError("max_buffer_size must be positive")
        self.max_buffer_size = max_buffer_size
        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._json_decoder = json.JSONDecoder()
        self._buffer: str = ""
        self.discarded_bytes_count: int = 0
        self.overflow_count: int = 0

    @property
    def buffered_length(self) -> int:
        """Current number of decoded characters buffered awaiting completion."""
        return len(self._buffer)

    def reset(self) -> None:
        """Reset UTF-8 incremental decoder and text buffer (e.g. on TCP reconnect)."""
        self._utf8_decoder.reset()
        self._buffer = ""

    def feed(self, data: bytes) -> list[dict[str, Any]]:
        """Feed raw TCP bytes and return zero or more parsed JSON object dicts."""
        if not data:
            return []

        decoded = self._utf8_decoder.decode(data, final=False)
        if not decoded:
            return []

        self._buffer += decoded

        if len(self._buffer) > self.max_buffer_size:
            self.overflow_count += 1
            keep_from = len(self._buffer) - (self.max_buffer_size // 2)
            next_brace = self._buffer.find("{", keep_from)
            if next_brace == -1:
                discarded = len(self._buffer)
                self._buffer = ""
            else:
                discarded = next_brace
                self._buffer = self._buffer[next_brace:]
            self.discarded_bytes_count += discarded
            logger.error(
                "Gateway JSON stream buffer exceeded %d chars; discarded %d chars to recover",
                self.max_buffer_size,
                discarded,
            )

        objects: list[dict[str, Any]] = []
        buf = self._buffer
        pos = 0
        n = len(buf)

        while pos < n:
            brace_idx = buf.find("{", pos)
            if brace_idx == -1:
                skipped = buf[pos:]
                noise = skipped.strip(" \t\r\n\x00")
                if noise:
                    self.discarded_bytes_count += len(noise)
                    logger.warning(
                        "Discarding %d chars of non-JSON noise from stream: %r",
                        len(noise),
                        redact_text(noise[:80]),
                    )
                pos = n
                break

            if brace_idx > pos:
                prefix = buf[pos:brace_idx]
                noise = prefix.strip(" \t\r\n\x00")
                if noise:
                    self.discarded_bytes_count += len(noise)
                    logger.warning(
                        "Skipping %d chars of leading garbage before '{': %r",
                        len(noise),
                        redact_text(noise[:80]),
                    )
                pos = brace_idx

            try:
                obj, end_idx = self._json_decoder.raw_decode(buf, pos)
            except json.JSONDecodeError as exc:
                candidate = buf[pos:]
                relative_err = json.JSONDecodeError(exc.msg, candidate, exc.pos - pos)
                if _is_plausible_incomplete_json(candidate, relative_err):
                    break

                next_brace = buf.find("{", pos + 1)
                if next_brace == -1:
                    discarded_frag = buf[pos:]
                    self.discarded_bytes_count += len(discarded_frag)
                    logger.warning(
                        "Discarding corrupt JSON fragment (%d chars): %r",
                        len(discarded_frag),
                        redact_text(discarded_frag[:120]),
                    )
                    pos = n
                    break

                discarded_frag = buf[pos:next_brace]
                self.discarded_bytes_count += len(discarded_frag)
                logger.warning(
                    "Recovering from corrupt JSON fragment (%d chars): %r",
                    len(discarded_frag),
                    redact_text(discarded_frag[:120]),
                )
                pos = next_brace
                continue

            pos = end_idx
            if isinstance(obj, dict):
                objects.append(obj)
            else:
                logger.warning("Ignored non-object JSON value from gateway")

        self._buffer = buf[pos:]
        return objects
