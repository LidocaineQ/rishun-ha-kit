# Rishun Smart Home Kit · 日顺全屋智能 Home Assistant 整合工具箱

> **零外部依赖 · 多户型自动识别 · 纯本地局域网 · Agent 原生（支持 DeepSeek 等轻量模型按步骤执行）**

本仓库面向精装房交付的 **广州日顺（Vastwise）有线总线 + 名特通信模块（`MintGW602M`）** 全屋智能业主，提供从 **零改线基础接入 Home Assistant / 米家 / 小爱音箱**，到 **常通电智能灯双向解耦、公网域名远控、全屋网络统一与中控屏扩展** 的全套工具、部署模板与避坑文档。

> ⚠️ **使用前必读**：本仓库为业主原创的纯本地局域网互操作开源方案，不修改原厂固件、不接入厂商云端；220V 强电改线须由持证电工操作。详见 [SECURITY_AND_DISCLAIMER.md](SECURITY_AND_DISCLAIMER.md)。

---

## 一、快速导航：简单配置 vs 进阶玩法

| 阶段 | 适合谁 | 核心内容 | 文档入口 |
| :--- | :--- | :--- | :--- |
| **选部署路线** | 所有人（先选宿主机） | 1 分钟选定 **NAS Docker / 闲置 Linux 主机 / 常开机 Win·Mac** | [docs/deploy/choose-your-route.md](docs/deploy/choose-your-route.md) |
| **基础篇 ①（简单）** | 零硬件改动、30 分钟跑通 | 自动识别任意户型的灯光/空调/新风/电推窗/传感器并接入 HA | [docs/basic/01-rishun-to-ha.md](docs/basic/01-rishun-to-ha.md) |
| **基础篇 ②（简单）** | 想用小爱同学语音 & 统一米家 | 官方 `Xiaomi Home` 接入米家 + `Bemfa Cloud` 巴法云接入小爱音箱 | [docs/basic/02-mijia-and-xiaoai.md](docs/basic/02-mijia-and-xiaoai.md) |
| **进阶篇 ①（高阶）** | 换装小米吸顶灯/风扇灯不断电 | 常通电改线电工验收指南 + 自动生成无环双向联动 YAML + 巴法云去重 | [docs/advanced/01-constant-power-smart-lights.md](docs/advanced/01-constant-power-smart-lights.md) |
| **进阶篇 ②（高阶）** | 在外面免 VPN 秒开 HA | Cloudflare Tunnel 免费域名穿透 vs IPv6 + HA 2026 反代与 2FA | [docs/advanced/02-remote-access-domain.md](docs/advanced/02-remote-access-domain.md) |
| **进阶篇 ③（高阶）** | 想做墙面大屏中控 | 独立平板首选方案 + 原装安卓屏可逆接管红线与质保风险说明 | [docs/advanced/03-wall-panel-takeover.md](docs/advanced/03-wall-panel-takeover.md) |
| **进阶篇 ④（高阶）** | 全屋网络与跨品牌家电 | 小米路由器 AP Mesh 合并单网段、百兆 AP 面板避坑、美的/石头接入 | [docs/advanced/04-whole-home-network-and-appliances.md](docs/advanced/04-whole-home-network-and-appliances.md) |

---

## 二、为什么支持不同户型自动识别？

不同户型的房间数量、灯具回路、空调台数、是否有厨房电推窗/新风/五合一空气传感器、开关双控位置各不相同。本工具箱**不做任何单户型硬编码**：

```bash
# 1. 体检当前电脑/服务器环境，获取推荐部署路线
python3 -m rishun_bridge doctor --json

# 2. 只读探测自家局域网的日顺网关，自动识别全部房间与设备（默认自动脱敏）
python3 -m rishun_bridge discover --json
# 若有多网卡，可显式指定开发商网段或精确网关 IP：
python3 -m rishun_bridge discover --subnet 192.168.0.0/24 --json

# 3. 部署完成后执行分层只读验收（L1 网络 -> L2 协议 -> L3 MQTT -> L4/L5 HA）
python3 -m rishun_bridge verify --gateway-host 192.168.0.3 --mqtt-host 127.0.0.1 --json
```

---

## 三、AI Agent 一键引导（DeepSeek / Codex / Cursor / Claude / Antigravity）

本仓库原生内置 `AGENTS.md`、`SKILL.md`、`CLAUDE.md` 与确定性状态机 `agent/workflow.json`。你可以直接把本仓库克隆到家里的电脑/服务器上，给任意 AI 编程助手（包括 DeepSeek 等轻量模型）发一句：

> **“请先阅读本仓库的 `AGENTS.md` 和 `agent/workflow.json`，严格按 Phase 0 到 Phase 4 逐步帮我识别自家户型并把日顺智能接入 Home Assistant 和小爱音箱；每一步涉及修改配置或物理确认前先向我确认。”**

---

## 四、仓库结构

```text
rishun-smart-home-kit/
├── AGENTS.md / SKILL.md / CLAUDE.md     # Agent 原生执行手册（单一真相源）
├── agent/                               # 确定性状态机、错误码字典与 JSON Schema
├── rishun_bridge/                       # 零依赖 Python 3.9+ 核心包（桥接/发现/诊断/脱敏）
├── tools/
│   ├── generate_decouple_automations.py # 自动生成防回环 HA 2026 常通电灯控 YAML
│   └── check_sanitization.py            # 隐私脱敏自动化门禁
├── deploy/
│   ├── docker/                          # 路线 A：NAS / Docker（全新三合一 & 桥接单容器）
│   └── linux/                           # 路线 B：Linux 服务器 systemd 幂等安装脚本
├── docs/
│   ├── deploy/                          # 三条部署路线决策与实操指南
│   ├── basic/                           # 基础篇（零改线接入 HA / 米家 / 小爱）
│   └── advanced/                        # 进阶篇（常通电改线 / 域名远控 / 中控屏 / 全屋网）
├── examples/                            # 100% 脱敏示例配置与发现输出样例
├── tests/                               # 全套离线单元测试（含 3 套合成户型与隐私门禁）
├── CHANGELOG.md                         # 持续更新演进记录
├── SECURITY_AND_DISCLAIMER.md           # 安全边界与免责声明
└── LICENSE                              # MIT License
```

---

## 五、本地开发与防泄漏自检

```bash
python3 -m unittest discover -s tests -v
python3 tools/check_sanitization.py --strict
```
