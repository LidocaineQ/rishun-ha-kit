"""Comprehensive protocol tests covering all multi-floorplan P0/P1 hardening guarantees."""

from __future__ import annotations

import json
import unittest

from rishun_bridge.protocol import ProtocolRegistry
from tests.fixtures import (
    SYNTHETIC_MAC_A,
    SYNTHETIC_MAC_B,
    make_edge_case_3br_initial,
    make_full_4br_initial,
    make_getallstatus_message,
    make_minimal_2br_initial,
    make_scenes_message,
)


class ProtocolHardeningTestCase(unittest.TestCase):
    def test_default_excluded_dids_is_empty_so_curtains_are_discovered(self) -> None:
        reg = ProtocolRegistry()
        self.assertEqual(reg.excluded_dids, set())
        reg.parse_initial(make_full_4br_initial())
        self.assertIn(("0A010200", "01"), reg.channels)
        self.assertIn(("0A010200", "02"), reg.channels)
        self.assertIn(("10010200", "01"), reg.channels)

    def test_minimal_2br_floorplan_without_sensors_or_fair_parses_cleanly(self) -> None:
        reg = ProtocolRegistry()
        msgs = reg.parse_initial(make_minimal_2br_initial())
        self.assertEqual(len(reg.channels), 5)
        self.assertEqual(len(reg.sensors), 0)
        self.assertEqual(len(reg.conflicts), 0)
        self.assertEqual(len(reg.unknown_devices), 0)
        self.assertTrue(len(msgs) >= 5)

    def test_missing_cid_and_duplicate_key_are_isolated_never_overwritten(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_edge_case_3br_initial())
        # Valid mix_switch with branchtype=lamp MUST be controllable lamp!
        ch = reg.channels[("2001010A", "01")]
        self.assertEqual(ch.dtype, "lamp")
        pkts, _ = reg.translate_mqtt_command(
            f"rishun2ha/{reg.gateway_slug}/2001010A/01/set", "ON"
        )
        self.assertEqual(len(pkts), 1)
        self.assertEqual(pkts[0]["Command"][0]["ccmdId"], "00012001010A01")

        # Duplicate (2101010A, 01) across rooms must NOT overwrite silently -> both isolated
        self.assertNotIn(("2101010A", "01"), reg.channels)
        conflict_codes = {c.code for c in reg.conflicts}
        self.assertIn("MISSING_CID", conflict_codes)
        self.assertIn("DUPLICATE_CHANNEL_KEY", conflict_codes)

    def test_unknown_dtype_is_read_only_and_never_registered_as_broken_switch(self) -> None:
        reg = ProtocolRegistry()
        disc = reg.parse_initial(make_edge_case_3br_initial())
        self.assertNotIn(("22019999", "01"), reg.channels)
        self.assertEqual(len(reg.unknown_devices), 1)
        self.assertEqual(reg.unknown_devices[0].dtype, "mystery_appliance")
        self.assertFalse(any("/switch/" in m.topic for m in disc))

    def test_temp_only_sensor_registers_only_declared_metric(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_edge_case_3br_initial())
        self.assertEqual(list(reg.sensors.keys()), [("2301F101", "CurrentTemperature")])

    def test_empty_rooms_packet_does_not_wipe_populated_inventory(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_full_4br_initial())
        before_count = len(reg.channels)
        self.assertGreater(before_count, 0)

        out = reg.parse_initial({"returnCode": "4", "rootJson": {"rooms": []}})
        self.assertEqual(out, [])
        self.assertEqual(len(reg.channels), before_count)
        self.assertEqual(len(reg.pending_discovery_deletions), 0)

    def test_unknown_states_never_publish_fake_off_before_real_report(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_full_4br_initial())
        # Before getallstatus, NO channel has known state -> zero retained OFF states emitted
        self.assertEqual(reg.build_all_state_messages(), [])

        # After getallstatus, ONLY channels present in snapshot emit state
        state_msgs = reg.parse_all_status(make_getallstatus_message())
        topics = {m.topic for m in state_msgs}
        # 0C01F200/01 (gas) was in snapshot, 0C01F200/05 (motion) was NOT -> must NOT fake OFF
        self.assertIn(f"rishun2ha/{reg.gateway_slug}/0C01F200/01/state", topics)
        self.assertNotIn(f"rishun2ha/{reg.gateway_slug}/0C01F200/05/state", topics)

    def test_same_packet_report_and_event_deduplicates_realtime_event(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_full_4br_initial())
        pkt = {
            "returnCode": "2",
            "sourceId": "0301010A",
            "report": [{"cid": "05", "action": "close"}],
            "event": [{"cid": "05", "action": "close"}],
        }
        msgs = reg.parse_realtime_push(pkt)
        event_msgs = [m for m in msgs if "/event/" in m.topic]
        self.assertEqual(len(event_msgs), 1)
        payload = json.loads(event_msgs[0].payload)
        self.assertEqual(payload["action"], "close")

    def test_room_scoped_temperature_never_leaks_across_rooms(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_full_4br_initial())
        msgs = reg.parse_all_status(make_getallstatus_message())
        # Master bedroom AC (14010700 in rid=0003) has no CurrentTemperature and no sensor in rid=0003;
        # it MUST NOT borrow living room's 24.5C temperature!
        master_temp_topic = f"rishun2ha/{reg.gateway_slug}/14010700/01/current_temp/state"
        self.assertFalse(any(m.topic == master_temp_topic for m in msgs))

    def test_multi_gateway_namespace_isolation(self) -> None:
        reg_a = ProtocolRegistry()
        reg_b = ProtocolRegistry()
        disc_a = reg_a.parse_initial(make_minimal_2br_initial(SYNTHETIC_MAC_A))
        disc_b = reg_b.parse_initial(make_minimal_2br_initial(SYNTHETIC_MAC_B))

        self.assertNotEqual(reg_a.gateway_slug, reg_b.gateway_slug)
        self.assertNotEqual(reg_a.availability_topic, reg_b.availability_topic)
        topics_a = {m.topic for m in disc_a}
        topics_b = {m.topic for m in disc_b}
        self.assertEqual(topics_a & topics_b, set())

        # Gateway B command topic must be rejected by Gateway A
        pkts, _ = reg_a.translate_mqtt_command(
            f"rishun2ha/{reg_b.gateway_slug}/0201010A/01/set", "ON"
        )
        self.assertEqual(pkts, [])

        # Realtime event topics for identical (did, cid) MUST be gateway-scoped and isolated
        ev_pkt = {
            "returnCode": "2",
            "sourceId": "0201010A",
            "report": [{"cid": "01", "action": "open"}],
        }
        msgs_a = [m for m in reg_a.parse_realtime_push(ev_pkt) if "/event/" in m.topic]
        msgs_b = [m for m in reg_b.parse_realtime_push(ev_pkt) if "/event/" in m.topic]
        self.assertEqual(len(msgs_a), 1)
        self.assertEqual(len(msgs_b), 1)
        self.assertEqual(msgs_a[0].topic, f"rishun2ha/{reg_a.gateway_slug}/event/0201010A_01")
        self.assertEqual(msgs_b[0].topic, f"rishun2ha/{reg_b.gateway_slug}/event/0201010A_01")
        self.assertNotEqual(msgs_a[0].topic, msgs_b[0].topic)
        self.assertEqual(json.loads(msgs_a[0].payload)["gateway_id"], reg_a.gateway_slug)
        self.assertEqual(json.loads(msgs_b[0].payload)["gateway_id"], reg_b.gateway_slug)

    def test_gateway_fingerprint_change_cleans_old_discovery_and_availability(self) -> None:
        reg = ProtocolRegistry()
        disc_a = reg.parse_initial(make_minimal_2br_initial(SYNTHETIC_MAC_A))
        scenes_a = reg.parse_scenes(make_scenes_message())
        slug_a = reg.gateway_slug
        avail_a = reg.availability_topic
        old_topics = {m.topic for m in disc_a + scenes_a if m.topic.startswith("homeassistant/")}
        self.assertTrue(len(old_topics) >= 6)

        # Re-initialize with a different gateway MAC
        msgs_b = reg.parse_initial(make_minimal_2br_initial(SYNTHETIC_MAC_B))
        slug_b = reg.gateway_slug
        self.assertNotEqual(slug_a, slug_b)

        # Old availability topic must get retained "offline"
        offline_msgs = [m for m in msgs_b if m.topic == avail_a and m.payload == "offline" and m.retain]
        self.assertEqual(len(offline_msgs), 1)

        # Every old-slug Discovery topic (channels + scenes) must get retained empty deletion
        deleted_topics = {m.topic for m in msgs_b if m.payload == "" and m.retain}
        self.assertTrue(old_topics.issubset(deleted_topics), f"Missing deletions: {old_topics - deleted_topics}")
        # New-slug Discovery topics must be emitted
        new_topics = {m.topic for m in msgs_b if m.payload != "" and m.topic.startswith("homeassistant/")}
        self.assertTrue(any(slug_b in t for t in new_topics))

    def test_inventory_summary_redacts_raw_room_device_scene_labels_by_default(self) -> None:
        raw_init = make_edge_case_3br_initial(SYNTHETIC_MAC_A)
        # Inject sensitive apartment-identifying labels into room, device, and scene names
        raw_init["rootJson"]["rooms"][0]["rname"] = "Tower9-Room1204-Living"
        raw_init["rootJson"]["rooms"][0]["rdevices"][0]["channel"][0]["cname"] = "Room1204-SecretLamp"
        raw_scenes = {
            "returnCode": "6",
            "report": [{"sceneId": "1", "sceneName": "Room1204-HomeScene", "enable": "2"}],
        }
        reg = ProtocolRegistry()
        reg.parse_initial(raw_init)
        reg.parse_scenes(raw_scenes)

        inv_redacted = reg.build_inventory_summary(redact=True)
        blob_redacted = json.dumps(inv_redacted, ensure_ascii=False)
        self.assertTrue(inv_redacted["labels_redacted"])
        self.assertNotIn("Tower9-Room1204-Living", blob_redacted)
        self.assertNotIn("Room1204-SecretLamp", blob_redacted)
        self.assertNotIn("Room1204-HomeScene", blob_redacted)
        self.assertIn(f"rishun2ha/{reg.gateway_slug}/event/2001010A_01", blob_redacted)

        inv_raw = reg.build_inventory_summary(redact=False)
        blob_raw = json.dumps(inv_raw, ensure_ascii=False)
        self.assertFalse(inv_raw["labels_redacted"])
        self.assertIn("Tower9-Room1204-Living", blob_raw)
        self.assertIn("Room1204-SecretLamp", blob_raw)
        self.assertIn("Room1204-HomeScene", blob_raw)

    def test_inventory_summary_and_low_confidence_wiring_hints(self) -> None:
        reg = ProtocolRegistry()
        reg.parse_initial(make_full_4br_initial())
        reg.parse_scenes(make_scenes_message())
        reg.parse_all_status(make_getallstatus_message())
        inv = reg.build_inventory_summary(redact=True)

        self.assertTrue(inv["gateway"]["gateway_mac"].startswith("<REDACTED_MAC:"))
        self.assertEqual(inv["counts"]["rooms"], 5)
        self.assertEqual(inv["counts"]["scenes"], 2)
        hints = inv["switch_wiring_hints"]
        codes = {h["code"] for h in hints}
        self.assertIn("CROSS_ROOM_SHARED_RELAY", codes)
        self.assertIn("CHANNEL_GAP", codes)
        for h in hints:
            self.assertEqual(h["confidence"], "low")
            self.assertTrue(h["requires_physical_confirmation"])
            self.assertFalse(h["automatic_control_allowed"])

    def test_push_window_exposes_window_open_stop_close_without_fake_position(self) -> None:
        reg = ProtocolRegistry()
        disc = reg.parse_initial(make_full_4br_initial())
        by_topic = {m.topic: json.loads(m.payload) for m in disc if m.payload}

        # Kitchen electric push window (10010200/01) is an open/stop/close push-rod actuator
        win_topic = f"homeassistant/cover/rishun_{reg.gateway_slug}_10010200_01/config"
        self.assertIn(win_topic, by_topic)
        win_cfg = by_topic[win_topic]
        self.assertEqual(win_cfg.get("device_class"), "window")
        self.assertEqual(win_cfg.get("payload_open"), "OPEN")
        self.assertEqual(win_cfg.get("payload_stop"), "STOP")
        self.assertEqual(win_cfg.get("payload_close"), "CLOSE")
        self.assertNotIn("set_position_topic", win_cfg)
        self.assertNotIn("position_topic", win_cfg)

        # Position commands to push window must be ignored; OPEN/STOP/CLOSE still work
        pkts_pos, _ = reg.translate_mqtt_command(
            f"rishun2ha/{reg.gateway_slug}/10010200/01/position/set", "50"
        )
        self.assertEqual(pkts_pos, [])
        pkts_open, _ = reg.translate_mqtt_command(
            f"rishun2ha/{reg.gateway_slug}/10010200/01/set", "OPEN"
        )
        self.assertEqual(len(pkts_open), 1)
        self.assertEqual(pkts_open[0]["Command"][0]["cmd"][0]["action"], "open")

        # Regular curtain (0A010200/01) still keeps position control
        curt_topic = f"homeassistant/cover/rishun_{reg.gateway_slug}_0a010200_01/config"
        self.assertIn("set_position_topic", by_topic[curt_topic])


if __name__ == "__main__":
    unittest.main()
