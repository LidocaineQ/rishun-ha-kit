# 部署路线选择指南（1 分钟对号入座）

日顺桥接服务（`rishun-ha-bridge`）和 Home Assistant 需要 **24 小时在线**才能保证语音、手机 App 和自动化随时响应。根据你家手头现有的硬件，从下面 3 条路线里选 1 条即可：

| 维度 | 路线 A · NAS / Docker | 路线 B · 闲置电脑 / 迷你主机 Linux | 路线 C · 常开机 Windows / macOS |
| :--- | :--- | :--- | :--- |
| **典型设备** | 群晖 / 威联通 / 飞牛 fnOS / 绿联 / 极空间 | 闲置旧笔记本、老台式机、N100 迷你主机、树莓派、Linux Mint / Ubuntu | 平时一直开着的 Windows 台式机或 Mac mini |
| **推荐程度** | ⭐⭐⭐⭐⭐（已有 NAS 首选） | ⭐⭐⭐⭐⭐（首选参考实现，最灵活稳健） | ⭐⭐⭐（适合先体验，长期运行需防休眠） |
| **月均电费** | 几乎零增量（复用 NAS） | 迷你主机/旧笔记本 ~5–15W（每月几元）；旧台式机 ~30–50W | 取决于主力机功耗 |
| **双网段支持** | 需 NAS 接在开发商网段或单网段 AP Mesh 合并后 | **原生无痛**（有线口接开发商 `192.168.0.x` + Wi-Fi 接自家路由 `192.168.31.x`） | 需先确保能同时访问开发商网关与自家网段 |
| **已有 HA 复用** | 支持 **A2 桥接单容器模式**（不重复装 HA） | 支持仅装 `rishun-ha-bridge` systemd 服务 | 支持原生 Python 运行桥接接入远端/本地 HA |
| **主要注意事项** | HA Container 无 Supervisor Add-on 商店；host 模式用 `127.0.0.1` 互联 | 注意关闭桌面自动休眠；配置 `systemd` 开机自启 | **系统休眠与 Windows 自动更新会断联**；Docker Desktop 无原生 Linux host 网络 |
| **详细教程** | [route-a-nas-docker.md](route-a-nas-docker.md) | [route-b-linux-server.md](route-b-linux-server.md) | [route-c-always-on-pc.md](route-c-always-on-pc.md) |

---

## 快速决策树

1. **家里本来就有 24 小时开机的 NAS（支持 Docker / Compose）？** → 直接走 **路线 A**（已装过 HA 选 A2 仅装桥接容器；没装过选 A1 三合一）。
2. **手头有闲置旧电脑 / N100 小主机 / 准备单配一台长期稳定的中控主机？** → 直接走 **路线 B**（装 Ubuntu Server / Debian / Linux Mint，稳定性天花板，支持双网卡直连无需改开发商弱电箱）。
3. **暂时不想买新硬件、也不想重装系统，想先用常开机的 Windows/Mac 跑通看看效果？** → 走 **路线 C**（先验证效果，稳定后再平滑迁移至路线 A 或 B）。

运行环境自检自动获取推荐路线：
```bash
python3 -m rishun_bridge doctor --json
```
