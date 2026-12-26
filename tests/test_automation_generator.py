"""Unit tests for deterministic HA 2026 decoupled-light automation generator."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Any

from tools.generate_decouple_automations import (
    MappingValidationError,
    render_automations_yaml,
    validate_mapping_config,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_yaml_strict(yaml_text: str) -> Any | None:
    """Parse generated YAML via PyYAML or Ruby stdlib Psych YAML parser if available."""
    try:
        import yaml  # type: ignore

        return yaml.safe_load(yaml_text)
    except ModuleNotFoundError:
        pass
    ruby = shutil.which("ruby")
    if ruby:
        proc = subprocess.run(
            [ruby, "-ryaml", "-rjson", "-e", "puts JSON.generate(YAML.safe_load(STDIN.read))"],
            input=yaml_text,
            text=True,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            raise AssertionError(f"Generated YAML failed strict YAML parsing: {proc.stderr}")
        return json.loads(proc.stdout)
    return None


class AutomationGeneratorTestCase(unittest.TestCase):
    def test_example_mapping_generates_valid_package_and_list_yaml(self) -> None:
        raw = json.loads(
            (REPO_ROOT / "examples" / "decouple-mapping.example.json").read_text(encoding="utf-8")
        )
        norm = validate_mapping_config(raw)

        yaml_pkg_one = render_automations_yaml(norm, mode="one_way", output_format="package")
        self.assertIn("automation:\n", yaml_pkg_one)
        self.assertNotIn("automation rishun_decouple:", yaml_pkg_one)
        self.assertIn("rishun_decouple_living_main_forward", yaml_pkg_one)
        self.assertNotIn("rishun_decouple_living_main_reverse_led", yaml_pkg_one)
        self.assertNotIn("light.toggle", yaml_pkg_one)
        self.assertIn("action: light.turn_on", yaml_pkg_one)
        self.assertIn("action: light.turn_off", yaml_pkg_one)
        # Strict multi-gateway MQTT event topic + payload gateway_id guard
        self.assertIn('"rishun2ha/gw_example/event/0301010A_05"', yaml_pkg_one)
        self.assertIn('expected_gateway_id: "gw_example"', yaml_pkg_one)
        self.assertIn("trigger.payload_json.get('gateway_id', '') == expected_gateway_id", yaml_pkg_one)

        yaml_pkg_bi = render_automations_yaml(norm, mode="bidirectional", output_format="package")
        self.assertIn("rishun_decouple_living_main_reverse_led", yaml_pkg_bi)
        self.assertIn("rishun_decouple_dining_main_reverse_led", yaml_pkg_bi)
        self.assertIn("milliseconds: 600", yaml_pkg_bi)
        self.assertIn("< 2.5", yaml_pkg_bi)
        self.assertIn("rishun_decouple_away_soft_off_lights", yaml_pkg_bi)

        # Parse full rendered package YAML with real YAML parser when available
        parsed_pkg = _parse_yaml_strict(yaml_pkg_bi)
        if parsed_pkg is not None:
            self.assertIsInstance(parsed_pkg, dict)
            self.assertIn("automation", parsed_pkg)
            self.assertEqual(len(parsed_pkg["automation"]), 5)
            for auto in parsed_pkg["automation"]:
                self.assertIn("id", auto)
                self.assertIn("alias", auto)
                self.assertIn("triggers", auto)
                self.assertIn("actions", auto)

        yaml_list = render_automations_yaml(norm, mode="one_way", output_format="list")
        self.assertNotIn("\nautomation:\n", yaml_list)
        parsed_list = _parse_yaml_strict(yaml_list)
        if parsed_list is not None:
            self.assertIsInstance(parsed_list, list)
            self.assertEqual(len(parsed_list), 3)

    def test_requires_gateway_id_when_mqtt_did_cid_present_and_rejects_non_str_or_unknown(self) -> None:
        bad_configs = [
            # Missing gateway_id
            {
                "mappings": [
                    {
                        "id": "living_main",
                        "rishun_did": "0301010A",
                        "rishun_cid": "05",
                        "rishun_entity_id": "light.rishun_demo_01",
                        "target_light_entity_id": "light.xiaomi_demo_01",
                    }
                ]
            },
            # Ambiguous gw_unknown rejected
            {
                "gateway_id": "gw_unknown",
                "mappings": [
                    {
                        "id": "living_main",
                        "rishun_did": "0301010A",
                        "rishun_cid": "05",
                        "rishun_entity_id": "light.rishun_demo_01",
                        "target_light_entity_id": "light.xiaomi_demo_01",
                    }
                ],
            },
            # Integer rishun_did rejected (must be string per mapping.schema.json)
            {
                "gateway_id": "gw_example",
                "mappings": [
                    {
                        "id": "living_main",
                        "rishun_did": 301010,
                        "rishun_cid": "05",
                        "rishun_entity_id": "light.rishun_demo_01",
                        "target_light_entity_id": "light.xiaomi_demo_01",
                    }
                ],
            },
            # Integer rishun_cid rejected (must be string per mapping.schema.json)
            {
                "gateway_id": "gw_example",
                "mappings": [
                    {
                        "id": "living_main",
                        "rishun_did": "0301010A",
                        "rishun_cid": 5,
                        "rishun_entity_id": "light.rishun_demo_01",
                        "target_light_entity_id": "light.xiaomi_demo_01",
                    }
                ],
            },
        ]
        for idx, cfg in enumerate(bad_configs):
            with self.subTest(case=idx):
                with self.assertRaises(MappingValidationError):
                    validate_mapping_config(cfg)

    def test_rejects_fan_entity_binding(self) -> None:
        bad = {
            "mappings": [
                {
                    "id": "dining_fan_mistake",
                    "rishun_entity_id": "light.rishun_demo_01",
                    "target_light_entity_id": "fan.xiaomi_dining_fan",
                }
            ]
        }
        with self.assertRaises(MappingValidationError):
            validate_mapping_config(bad)

    def test_rejects_duplicate_and_many_to_one_and_cycle(self) -> None:
        many_to_one = {
            "mappings": [
                {
                    "id": "a1",
                    "rishun_entity_id": "light.rs_a",
                    "target_light_entity_id": "light.xm_shared",
                },
                {
                    "id": "a2",
                    "rishun_entity_id": "light.rs_b",
                    "target_light_entity_id": "light.xm_shared",
                },
            ]
        }
        with self.assertRaises(MappingValidationError):
            validate_mapping_config(many_to_one)

        cycle = {
            "mappings": [
                {
                    "id": "c1",
                    "rishun_entity_id": "light.a",
                    "target_light_entity_id": "light.b",
                },
                {
                    "id": "c2",
                    "rishun_entity_id": "light.b",
                    "target_light_entity_id": "light.a",
                },
            ]
        }
        with self.assertRaises(MappingValidationError):
            validate_mapping_config(cycle)

    def test_rejects_yaml_injection_and_malformed_away_targets_and_topics(self) -> None:
        bad_cases = [
            # Newline injection in away target_light_entity_ids
            {
                "mappings": [
                    {
                        "id": "m1",
                        "rishun_entity_id": "light.rs_1",
                        "target_light_entity_id": "light.xm_1",
                    }
                ],
                "away_soft_off": {
                    "enabled": True,
                    "trigger_entities": ["scene.leave"],
                    "target_light_entity_ids": ["light.xm_1\n          - switch.injected"],
                },
            },
            # Invalid uppercase / spaces in away target
            {
                "mappings": [
                    {
                        "id": "m1",
                        "rishun_entity_id": "light.rs_1",
                        "target_light_entity_id": "light.xm_1",
                    }
                ],
                "away_soft_off": {
                    "enabled": True,
                    "trigger_entities": ["scene.leave"],
                    "target_light_entity_ids": ["light.Bad Name: true"],
                },
            },
            # Newline / YAML injection in away MQTT topic
            {
                "mappings": [
                    {
                        "id": "m1",
                        "rishun_entity_id": "light.rs_1",
                        "target_light_entity_id": "light.xm_1",
                    }
                ],
                "away_soft_off": {
                    "enabled": True,
                    "trigger_mqtt_topics": ["rishun2ha/gw_example/event/ok\n      payload: evil"],
                    "target_light_entity_ids": ["light.xm_1"],
                },
            },
            # Wildcard in topic_prefix
            {
                "topic_prefix": "rishun2ha/#",
                "mappings": [
                    {
                        "id": "m1",
                        "rishun_entity_id": "light.rs_1",
                        "target_light_entity_id": "light.xm_1",
                    }
                ],
            },
        ]
        for idx, cfg in enumerate(bad_cases):
            with self.subTest(case=idx):
                with self.assertRaises(MappingValidationError):
                    validate_mapping_config(cfg)


if __name__ == "__main__":
    unittest.main()
