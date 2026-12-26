"""Unit tests for streaming UTF-8 JSON parser (TCP fragmentation & sticky packets)."""

from __future__ import annotations

import json
import unittest

from rishun_bridge.stream_parser import JsonStreamParser


class StreamParserTestCase(unittest.TestCase):
    def test_sticky_frames_and_utf8_split_across_chunks(self) -> None:
        parser = JsonStreamParser()
        obj1 = {"returnCode": "2", "name": "客厅主灯", "action": "open"}
        obj2 = {"returnCode": "2", "name": "餐厅风扇灯", "action": "close"}
        raw = (
            json.dumps(obj1, ensure_ascii=False).encode("utf-8")
            + json.dumps(obj2, ensure_ascii=False).encode("utf-8")
        )
        # Feed 2 bytes at a time to split multi-byte UTF-8 CJK characters
        parsed = []
        for idx in range(0, len(raw), 2):
            parsed.extend(parser.feed(raw[idx : idx + 2]))
        self.assertEqual(parsed, [obj1, obj2])

    def test_leading_garbage_and_braces_inside_strings(self) -> None:
        parser = JsonStreamParser()
        obj = {"note": "brace } inside { string \\\"quoted\\\"", "ok": True}
        raw = b"NOISE_PREFIX" + json.dumps(obj).encode("utf-8")
        parsed = parser.feed(raw)
        self.assertEqual(parsed, [obj])


if __name__ == "__main__":
    unittest.main()
