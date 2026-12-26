---
name: rishun-smart-home-kit
description: >-
  Agent-native toolkit to auto-discover Guangzhou Rishun (Vastwise / MintGW602M)
  whole-home wired smart devices across arbitrary apartment floorplans, bridge
  them locally into Home Assistant via zero-dependency Python + MQTT, connect
  Xiaomi Home / XiaoAi voice, and safely configure advanced decoupled smart
  lighting, remote domain access, and whole-home networking.
---

# Rishun Smart Home Kit — Agent Skill

This skill delegates all authoritative workflow steps, safety red-lines, and
JSON command contracts to [AGENTS.md](./AGENTS.md) and [agent/workflow.json](./agent/workflow.json).

## Quick Execution Sequence for Any Agent

1. Read [AGENTS.md](./AGENTS.md) and [agent/workflow.json](./agent/workflow.json) first.
2. Run `python3 -m rishun_bridge doctor --json` (Phase 0) to detect OS, tools, and LAN subnets.
3. Run `python3 -m rishun_bridge discover --json` (Phase 1) to read-only probe the apartment's real Rishun gateway and floorplan inventory (never guess DIDs/CIDs).
4. Confirm deployment route (A: NAS/Docker, B: Linux Server, C: Always-on PC) with the user, present a plan (Phase 2A), deploy (Phase 2B), and run `python3 -m rishun_bridge verify --json` (Phase 3).
5. Proceed to Phase 4 (Mijia + XiaoAi) and optional Phase 5 (advanced modules) only as requested by the user.
6. Before committing or sharing any output, run `python3 tools/check_sanitization.py --strict`.
