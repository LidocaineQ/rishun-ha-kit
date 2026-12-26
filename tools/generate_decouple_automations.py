#!/usr/bin/env python3
"""Deterministic Home Assistant 2026 automation generator for decoupled smart lights.

Designed so lightweight AI agents (e.g. DeepSeek) and homeowners never have to
hand-write Jinja2 templates or risk creating infinite switch <-> light loops.

Features:
- Zero third-party Python dependencies (pure Python 3.9+ stdlib).
- Supports `--mode one_way` (default, safest) and `--mode bidirectional`.
- Supports `--format package` (default, standard HA Package with top-level
  `automation:` key under `config/packages/rishun_decouple.yaml`) and
  `--format list` (bare list for explicit `automation: !include` workflows).
- Enforces strict multi-gateway isolation: MQTT realtime events subscribe to
  `<topic_prefix>/<gateway_id>/event/<DID>_<CID>` AND verify payload
  `gateway_id == <gateway_id>`.
- Rejects duplicate mappings, many-to-one conflicts, invalid entity domains
  (e.g. accidentally binding a `fan.*` entity to a light switch), cyclic pairs,
  newlines, and unsafe YAML characters.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+$")
_SLUG_RE = re.compile(r"^[a-z0-9_]{2,48}$")
_GATEWAY_ID_RE = re.compile(r"^gw_[a-z0-9_]{4,24}$")
_DID_RE = re.compile(r"^[0-9A-Fa-f]{4,16}$")
_CID_RE = re.compile(r"^[0-9A-Fa-f]{1,4}$")
_MQTT_TOPIC_RE = re.compile(r"^[A-Za-z0-9_./-]{1,128}$")


class MappingValidationError(ValueError):
    """Raised when a decouple mapping config contains invalid or conflicting entries."""


def _yaml_quote(text: str) -> str:
    """Safely double-quote an arbitrary string for YAML 1.2 without PyYAML."""
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )
    return f'"{escaped}"'


def _sanitize_label(raw: Any, fallback: str) -> str:
    s = " ".join(str(raw or "").split())
    return s[:48] if s else fallback


def _validate_mqtt_topic(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str):
        raise MappingValidationError(f"`{field_name}` must be a string, got {type(raw).__name__}")
    val = raw.strip().strip("/")
    if not val or "\n" in raw or "\r" in raw or not _MQTT_TOPIC_RE.match(val):
        raise MappingValidationError(
            f"`{field_name}` contains invalid MQTT/YAML characters (allowed [A-Za-z0-9_./-], no spaces/wildcards/newlines): {raw!r}"
        )
    if "//" in val:
        raise MappingValidationError(f"`{field_name}` must not contain empty topic segments: {raw!r}")
    return val


def validate_mapping_config(cfg: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize mapping config before rendering YAML."""
    if not isinstance(cfg, dict):
        raise MappingValidationError("Top-level mapping JSON must be an object.")

    topic_prefix = _validate_mqtt_topic(
        cfg.get("topic_prefix") if cfg.get("topic_prefix") is not None else "rishun2ha",
        "topic_prefix",
    )

    top_gateway_id_raw = cfg.get("gateway_id")
    top_gateway_id = ""
    if top_gateway_id_raw is not None and str(top_gateway_id_raw).strip():
        if not isinstance(top_gateway_id_raw, str):
            raise MappingValidationError("`gateway_id` must be a string.")
        top_gateway_id = top_gateway_id_raw.strip().lower()
        if top_gateway_id == "gw_unknown" or not _GATEWAY_ID_RE.match(top_gateway_id):
            raise MappingValidationError(
                f"`gateway_id` must be a non-unknown gateway slug matching ^gw_[a-z0-9_]{{4,24}}$, got {top_gateway_id_raw!r}"
            )

    raw_mappings = cfg.get("mappings")
    if not isinstance(raw_mappings, list) or len(raw_mappings) == 0:
        raise MappingValidationError("`mappings` must be a non-empty list.")

    seen_ids: set[str] = set()
    seen_rishun: set[str] = set()
    seen_targets: set[str] = set()
    seen_mqtt_keys: set[tuple[str, str, str]] = set()
    normalized_mappings: list[dict[str, Any]] = []

    for idx, item in enumerate(raw_mappings, start=1):
        if not isinstance(item, dict):
            raise MappingValidationError(f"mappings[{idx}] must be an object.")

        raw_slug = item.get("id")
        if not isinstance(raw_slug, str):
            raise MappingValidationError(f"mappings[{idx}].id must be a string.")
        slug = raw_slug.strip().lower()
        if not _SLUG_RE.match(slug):
            raise MappingValidationError(
                f"mappings[{idx}].id must match [a-z0-9_]{{2,48}}, got {slug!r}"
            )
        if slug in seen_ids:
            raise MappingValidationError(f"Duplicate mapping id: {slug!r}")
        seen_ids.add(slug)

        name = _sanitize_label(item.get("name"), slug)
        raw_rs = item.get("rishun_entity_id")
        raw_tg = item.get("target_light_entity_id")
        if not isinstance(raw_rs, str) or not isinstance(raw_tg, str):
            raise MappingValidationError(
                f"mappings[{idx}] entity IDs must be strings."
            )
        rishun_entity = raw_rs.strip()
        target_entity = raw_tg.strip()

        if "\n" in raw_rs or "\r" in raw_rs or not _ENTITY_ID_RE.match(rishun_entity) or not rishun_entity.startswith(("light.", "switch.")):
            raise MappingValidationError(
                f"mappings[{idx}].rishun_entity_id must be a valid light.* or switch.* entity, got {rishun_entity!r}"
            )
        if "\n" in raw_tg or "\r" in raw_tg or not _ENTITY_ID_RE.match(target_entity) or not target_entity.startswith("light."):
            raise MappingValidationError(
                f"mappings[{idx}].target_light_entity_id MUST be a valid `light.*` entity (never `fan.*` or `switch.*`), got {target_entity!r}"
            )
        if rishun_entity == target_entity:
            raise MappingValidationError(f"mappings[{idx}] cannot map an entity to itself: {rishun_entity}")
        if rishun_entity in seen_rishun:
            raise MappingValidationError(f"Duplicate rishun_entity_id in mappings: {rishun_entity}")
        if target_entity in seen_targets:
            raise MappingValidationError(f"Many-to-one conflict on target_light_entity_id: {target_entity}")
        if rishun_entity in seen_targets or target_entity in seen_rishun:
            raise MappingValidationError(f"Cyclic dependency involving {rishun_entity} <-> {target_entity}")

        seen_rishun.add(rishun_entity)
        seen_targets.add(target_entity)

        item_gw_raw = item.get("gateway_id")
        if item_gw_raw is not None and str(item_gw_raw).strip():
            if not isinstance(item_gw_raw, str):
                raise MappingValidationError(f"mappings[{idx}].gateway_id must be a string.")
            gw_id = item_gw_raw.strip().lower()
            if gw_id == "gw_unknown" or not _GATEWAY_ID_RE.match(gw_id):
                raise MappingValidationError(
                    f"mappings[{idx}].gateway_id must be a non-unknown gateway slug matching ^gw_[a-z0-9_]{{4,24}}$, got {item_gw_raw!r}"
                )
        else:
            gw_id = top_gateway_id

        raw_did = item.get("rishun_did")
        raw_cid = item.get("rishun_cid")
        if raw_did is not None and not isinstance(raw_did, str):
            raise MappingValidationError(
                f"mappings[{idx}].rishun_did must be a string (e.g. '0301010A'), got {type(raw_did).__name__}"
            )
        if raw_cid is not None and not isinstance(raw_cid, str):
            raise MappingValidationError(
                f"mappings[{idx}].rishun_cid must be a string (e.g. '05'), got {type(raw_cid).__name__}"
            )
        did = (raw_did or "").strip().upper()
        cid = (raw_cid or "").strip().upper()
        mqtt_event_topic = ""
        if did or cid:
            if not _DID_RE.match(did) or not _CID_RE.match(cid):
                raise MappingValidationError(
                    f"mappings[{idx}] has invalid rishun_did={did!r} or rishun_cid={cid!r}"
                )
            if not gw_id:
                raise MappingValidationError(
                    f"mappings[{idx}] sets rishun_did/rishun_cid but is missing `gateway_id` "
                    "(required for multi-gateway MQTT event isolation; copy `data.gateway.gateway_id` from discover --json)."
                )
            cid = cid.zfill(2) if len(cid) == 1 else cid
            if (gw_id, did, cid) in seen_mqtt_keys:
                raise MappingValidationError(
                    f"Duplicate (gateway_id, rishun_did, rishun_cid): ({gw_id}, {did}, {cid})"
                )
            seen_mqtt_keys.add((gw_id, did, cid))
            mqtt_event_topic = f"{topic_prefix}/{gw_id}/event/{did}_{cid}"

        normalized_mappings.append(
            {
                "id": slug,
                "name": name,
                "gateway_id": gw_id,
                "rishun_entity_id": rishun_entity,
                "target_light_entity_id": target_entity,
                "mqtt_event_topic": mqtt_event_topic,
            }
        )

    away_cfg = cfg.get("away_soft_off")
    normalized_away: dict[str, Any] | None = None
    if away_cfg is not None:
        if not isinstance(away_cfg, dict):
            raise MappingValidationError("`away_soft_off` must be an object when provided.")
        if away_cfg.get("enabled", True):
            trig_entities = away_cfg.get("trigger_entities") or []
            trig_topics = away_cfg.get("trigger_mqtt_topics") or []
            soft_targets = away_cfg.get("target_light_entity_ids") or [
                m["target_light_entity_id"] for m in normalized_mappings
            ]
            if (
                not isinstance(trig_entities, list)
                or not isinstance(trig_topics, list)
                or not isinstance(soft_targets, list)
            ):
                raise MappingValidationError(
                    "`away_soft_off` trigger_entities, trigger_mqtt_topics, and target_light_entity_ids must be lists."
                )

            clean_trig_entities: list[str] = []
            for te in trig_entities:
                if not isinstance(te, str) or "\n" in te or "\r" in te or not _ENTITY_ID_RE.match(te.strip()):
                    raise MappingValidationError(f"Invalid away trigger entity: {te!r}")
                clean_trig_entities.append(te.strip())

            clean_trig_topics: list[str] = []
            for mt in trig_topics:
                clean_trig_topics.append(_validate_mqtt_topic(mt, "away_soft_off.trigger_mqtt_topics"))

            clean_soft_targets: list[str] = []
            for tl in soft_targets:
                if (
                    not isinstance(tl, str)
                    or "\n" in tl
                    or "\r" in tl
                    or not _ENTITY_ID_RE.match(tl.strip())
                    or not tl.strip().startswith("light.")
                ):
                    raise MappingValidationError(
                        f"away_soft_off.target_light_entity_ids must contain only valid light.* entity IDs, got {tl!r}"
                    )
                clean_soft_targets.append(tl.strip())

            if clean_trig_entities or clean_trig_topics:
                if not clean_soft_targets:
                    raise MappingValidationError(
                        "away_soft_off must specify at least one valid target_light_entity_id."
                    )
                normalized_away = {
                    "trigger_entities": clean_trig_entities,
                    "trigger_mqtt_topics": clean_trig_topics,
                    "target_light_entity_ids": clean_soft_targets,
                }

    return {
        "topic_prefix": topic_prefix,
        "gateway_id": top_gateway_id,
        "mappings": normalized_mappings,
        "away_soft_off": normalized_away,
    }


def render_automations_yaml(
    normalized: dict[str, Any],
    *,
    mode: str = "one_way",
    output_format: str = "package",
) -> str:
    """Render HA 2026+ compliant automation YAML with strict loop-prevention guards.

    `output_format`:
      - `package` (default): standard Home Assistant Package file with top-level `automation:` key
        loaded via `homeassistant: packages: !include_dir_named packages`.
      - `list`: bare YAML list (`- id: ...`) for direct `automation: !include ...` usage.
    """
    if mode not in ("one_way", "bidirectional"):
        raise MappingValidationError(f"Unsupported mode: {mode!r}")
    if output_format not in ("package", "list"):
        raise MappingValidationError(f"Unsupported output_format: {output_format!r}")

    item_lines: list[str] = []

    for m in normalized["mappings"]:
        slug = m["id"]
        name = m["name"]
        gw_id = m["gateway_id"]
        rs = m["rishun_entity_id"]
        tg = m["target_light_entity_id"]
        ev_topic = m["mqtt_event_topic"]
        rs_domain, rs_obj = rs.split(".", 1)

        # 1. Forward: Wall Rishun switch -> Smart Light ON/OFF
        item_lines.extend(
            [
                f"- id: {_yaml_quote(f'rishun_decouple_{slug}_forward')}",
                f"  alias: {_yaml_quote(f'{name}：日顺面板控制智能灯亮灭')}",
                f"  description: {_yaml_quote('常通电智能灯解耦控制：仅同步开关亮灭，保留亮度/色温，不触碰风扇。')}",
                "  mode: restart",
                "  triggers:",
                "    - trigger: state",
                f"      entity_id: {_yaml_quote(rs)}",
                '      from: "off"',
                '      to: "on"',
                "      id: to_on",
                "    - trigger: state",
                f"      entity_id: {_yaml_quote(rs)}",
                '      from: "on"',
                '      to: "off"',
                "      id: to_off",
            ]
        )
        if ev_topic:
            item_lines.extend(
                [
                    "    - trigger: mqtt",
                    f"      topic: {_yaml_quote(ev_topic)}",
                    "      id: mqtt_event",
                ]
            )
        item_lines.extend(
            [
                "  variables:",
                f"    target_light: {_yaml_quote(tg)}",
            ]
        )
        if ev_topic and gw_id:
            item_lines.append(f"    expected_gateway_id: {_yaml_quote(gw_id)}")
            item_lines.extend(
                [
                    "    desired_state: >-",
                    "      {% if trigger.id == 'to_on' %}on",
                    "      {% elif trigger.id == 'to_off' %}off",
                    "      {% elif trigger.id == 'mqtt_event' and trigger.payload_json is defined",
                    "              and trigger.payload_json.get('gateway_id', '') == expected_gateway_id %}",
                    "        {% set act = trigger.payload_json.get('action', '') | lower %}",
                    "        {% if act == 'open' %}on{% elif act == 'close' %}off{% else %}ignore{% endif %}",
                    "      {% else %}ignore{% endif %}",
                ]
            )
        else:
            item_lines.extend(
                [
                    "    desired_state: >-",
                    "      {% if trigger.id == 'to_on' %}on",
                    "      {% elif trigger.id == 'to_off' %}off",
                    "      {% else %}ignore{% endif %}",
                ]
            )
        item_lines.extend(
            [
                "  conditions:",
                "    - condition: template",
                "      value_template: \"{{ desired_state in ['on', 'off'] }}\"",
                "    - condition: template",
                "      value_template: \"{{ states(target_light) in ['on', 'off'] }}\"",
                "    - condition: template",
                '      value_template: "{{ states(target_light) != desired_state }}"',
                "  actions:",
                "    - choose:",
                "        - conditions:",
                "            - condition: template",
                "              value_template: \"{{ desired_state == 'on' }}\"",
                "          sequence:",
                "            - action: light.turn_on",
                "              target:",
                '                entity_id: "{{ target_light }}"',
                "        - conditions:",
                "            - condition: template",
                "              value_template: \"{{ desired_state == 'off' }}\"",
                "          sequence:",
                "            - action: light.turn_off",
                "              target:",
                '                entity_id: "{{ target_light }}"',
                "",
            ]
        )

        # 2. Optional Reverse Sync: Smart Light -> Wall Rishun LED indicator
        if mode == "bidirectional":
            item_lines.extend(
                [
                    f"- id: {_yaml_quote(f'rishun_decouple_{slug}_reverse_led')}",
                    f"  alias: {_yaml_quote(f'{name}：智能灯状态反向对齐日顺面板背光')}",
                    f"  description: {_yaml_quote('语音/App 开关智能灯后，带防抖与冷却反向同步墙面空载指示灯。')}",
                    "  mode: restart",
                    "  triggers:",
                    "    - trigger: state",
                    f"      entity_id: {_yaml_quote(tg)}",
                    "      to:",
                    '        - "on"',
                    '        - "off"',
                    "      for:",
                    "        milliseconds: 600",
                    "      id: target_changed",
                    "    - trigger: homeassistant",
                    "      event: start",
                    "      id: ha_start",
                    "  variables:",
                    f"    smart_light: {_yaml_quote(tg)}",
                    f"    rishun_switch: {_yaml_quote(rs)}",
                    "  actions:",
                    "    - if:",
                    "        - condition: trigger",
                    "          id: ha_start",
                    "      then:",
                    "        - delay:",
                    "            seconds: 25",
                    "      else:",
                    "        - if:",
                    "            - condition: template",
                    "              value_template: >-",
                    f"                {{% set lc = states.{rs_domain}.{rs_obj}.last_changed %}}",
                    "                {{ (now() - lc).total_seconds() < 2.5 }}",
                    "          then:",
                    "            - delay:",
                    "                seconds: 2",
                    "    - condition: template",
                    "      value_template: >-",
                    "        {{ states(smart_light) in ['on', 'off']",
                    "           and states(rishun_switch) in ['on', 'off']",
                    "           and states(smart_light) != states(rishun_switch) }}",
                    "    - choose:",
                    "        - conditions:",
                    "            - condition: template",
                    "              value_template: \"{{ is_state(smart_light, 'on') }}\"",
                    "          sequence:",
                    f"            - action: {rs_domain}.turn_on",
                    "              target:",
                    '                entity_id: "{{ rishun_switch }}"',
                    "        - conditions:",
                    "            - condition: template",
                    "              value_template: \"{{ is_state(smart_light, 'off') }}\"",
                    "          sequence:",
                    f"            - action: {rs_domain}.turn_off",
                    "              target:",
                    '                entity_id: "{{ rishun_switch }}"',
                    "",
                ]
            )

    away = normalized.get("away_soft_off")
    if away:
        item_lines.extend(
            [
                '- id: "rishun_decouple_away_soft_off_lights"',
                '  alias: "离家场景：软关闭已解耦智能主灯（不断电）"',
                '  description: "仅软关闭用户白名单内的常通电智能照明，不影响其他设备。"',
                "  mode: single",
                "  triggers:",
            ]
        )
        for te in away["trigger_entities"]:
            item_lines.extend(["    - trigger: state", f"      entity_id: {_yaml_quote(te)}"])
        for mt in away["trigger_mqtt_topics"]:
            item_lines.extend(["    - trigger: mqtt", f"      topic: {_yaml_quote(mt)}"])
        item_lines.extend(
            [
                "  conditions:",
                "    - condition: template",
                "      value_template: \"{{ trigger.to_state is not defined or trigger.to_state.state not in ['unknown', 'unavailable'] }}\"",
                "  actions:",
                "    - action: light.turn_off",
                "      target:",
                "        entity_id:",
            ]
        )
        for tl in away["target_light_entity_ids"]:
            item_lines.append(f"          - {_yaml_quote(tl)}")
        item_lines.append("")

    if output_format == "package":
        header = [
            "# Auto-generated by rishun-smart-home-kit tools/generate_decouple_automations.py",
            f"# Mode: {mode} | Format: Home Assistant Package (explicit turn_on/turn_off only; zero toggle; zero fan control)",
            "# Recommended setup in Home Assistant configuration.yaml:",
            "#   homeassistant:",
            "#     packages: !include_dir_named packages",
            "# Save this file as: config/packages/rishun_decouple.yaml",
            "",
            "automation:",
        ]
        indented = [(f"  {line}" if line else "") for line in item_lines]
        return "\n".join(header + indented)

    header = [
        "# Auto-generated by rishun-smart-home-kit tools/generate_decouple_automations.py",
        f"# Mode: {mode} | Format: bare list (for direct `automation: !include ...` usage)",
        "",
    ]
    return "\n".join(header + item_lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate loop-proof Home Assistant 2026 automations for decoupled smart lights."
    )
    parser.add_argument("--config", required=True, help="Path to mapping JSON file")
    parser.add_argument(
        "--mode",
        choices=["one_way", "bidirectional"],
        default="one_way",
        help="Control mode: one_way (default safest) or bidirectional (with LED sync)",
    )
    parser.add_argument(
        "--format",
        choices=["package", "list"],
        default="package",
        dest="output_format",
        help="Output YAML format: package (default, top-level `automation:` for config/packages/) or list",
    )
    parser.add_argument(
        "--output",
        default="rishun_decouple.yaml",
        help="Output managed YAML file path (default: rishun_decouple.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print generated YAML to stdout without writing files",
    )
    args = parser.parse_args(argv)

    try:
        raw = json.loads(Path(args.config).read_text(encoding="utf-8"))
        normalized = validate_mapping_config(raw)
        rendered = render_automations_yaml(
            normalized,
            mode=args.mode,
            output_format=args.output_format,
        )
    except (OSError, json.JSONDecodeError, MappingValidationError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 1

    if args.dry_run:
        sys.stdout.write(rendered)
        return 0

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8")
    sys.stderr.write(
        f"Generated {len(normalized['mappings'])} decoupled light mapping(s) "
        f"(mode={args.mode}, format={args.output_format}) -> {out_path}\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
