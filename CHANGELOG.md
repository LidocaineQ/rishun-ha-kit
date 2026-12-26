# Changelog

本项目采用增量演进记录，后续每新增一项全屋智能实践（新户型验证、设备扩展、自动化模板、部署优化）均在此按时间归档。

## [0.1.1] - 2026-12-26
### Fixed
- **电推窗（`推窗` / `window` 推杆电机）去伪百分比控制**：经实机验证，广州日顺网关虽在 `0200` 通用窗帘模板中声明 `adjust percent`，但实际电推窗推杆电机仅支持 `OPEN / STOP / CLOSE` 三态控制而不支持任意百分比开度。现对名称含 `推窗` / `window` 的 `curtain` 通道自动标记 HA `device_class: window` 且省略无效的 `position_topic` / `set_position_topic`（普通电动窗帘仍保留完整 `0–100%` 位置控制）。

## [0.1.0] - 2026-12-25
### Added
- **多户型零硬编码自动发现内核**（`rishun_bridge/`，纯 Python 3.9+ 标准库零依赖）：
  - 默认 `EXCLUDED_DIDS` 归零，自动识别任意户型的灯光、多台空调、新风、窗帘/电推窗、空气传感器、安防节点与场景。
  - 新增 `doctor`、`discover`、`verify` 三个 Agent 原生 CLI 子命令（严格单一 JSON envelope 输出，日志走 stderr）。
  - 新增 `redaction.py` 运行时脱敏、`protocol.py` 通道冲突隔离、未知类型只读保护、空房间清单防清空、`state_known` 防虚假 OFF、同包 `report+event` 去重、同房间温度归属隔离与动态传感器指标识别。
  - 修复多容器/多网关场景下 MQTT `client_id` 碰撞与命名空间隔离，强化 `initial` 握手完成前不发 `online` 的状态机。
- **确定性自动化与隐私工具**（`tools/`）：
  - `tools/generate_decouple_automations.py`：支持 `one_way`（默认）与 `bidirectional`（双向背光同步防回环）模式生成 HA 2026 独立受管 YAML，严格拦截 `fan.*` 误绑与循环冲突。
  - `tools/check_sanitization.py`：仓库级零隐私泄漏门禁扫描器。
- **Agent 原生规范**（`AGENTS.md`、`SKILL.md`、`CLAUDE.md`、`agent/workflow.json`、`agent/error_codes.json`、`agent/schemas/*.json`）：面向 DeepSeek 等轻量模型可直接按状态机执行。
- **三条部署路线与基础/进阶分层文档**：
  - 路线 A（NAS / Docker：A1 全新三合一 & A2 接入已有 HA）、路线 B（闲置 Linux 服务器双网卡/单网段）、路线 C（常开机 Windows/macOS 电脑）。
  - 基础篇（日顺进 HA + 米家与小爱音箱）与进阶篇（智能灯常通电解耦、公网域名远控、中控屏架构与风险红线、全屋 AP Mesh 与跨品牌家电）。
- **全套离线自动化单元测试**（`tests/`）：覆盖 3 套不同合成户型、多网关隔离、端到端模拟网关与 MQTT、自动化生成器及隐私拦截门禁。
