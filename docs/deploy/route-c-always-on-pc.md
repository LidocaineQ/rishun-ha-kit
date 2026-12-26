# 路线 C · 常开机 Windows / macOS 电脑部署指南（体验与兼容路线）

如果你手头暂时没有 NAS 或闲置 Linux 主机，想先在平时常开机的 Windows 台式机或 Mac 上把日顺全屋智能跑通体验，可以参考本指南。

---

## 一、先说大实话：桌面系统长期跑智能家居的 3 个硬局限

1. **休眠与自动重启断联**：Windows 自动更新重启、macOS 息屏休眠都会导致 HA 与桥接断线（墙面原装日顺开关不受影响，但语音、手机 HA 和常通电智能灯自动化会暂停）。
2. **Docker Desktop 网络模型差异**：Windows / macOS 上的 Docker Desktop 跑在轻量虚拟机内，即使新版本开启了实验性 host networking，其局域网多播/mDNS 与多网卡路由行为仍与原生 Linux 存在差异（日顺 TCP `11315` 单播和 MQTT 单播一般不受影响，但 Home Assistant 中的部分米家/HomeKit 局域网广播发现可能受限）。
3. **功耗偏高**：普通台式机 24 小时待机通常 40–80W，长期运行建议稳定后迁移至 **路线 A（NAS）** 或 **路线 B（N100/旧笔记本 Linux）**。

---

## 二、三种实操形态（按推荐度排序）

### 形态 C1（最推荐长期兼容）：在 Windows / macOS 里跑一台轻量 Linux 虚拟机（VMware / VirtualBox / UTM / Hyper-V）
* 给虚拟机分配 **2 核 CPU + 2GB 内存 + 20GB 硬盘**，网络模式选 **桥接模式（Bridged，直接获取真实局域网 IP，切勿选 NAT！）**，系统装 Ubuntu Server / Debian。
* 虚拟机内部 100% 按 [路线 B（Linux 服务器）](route-b-linux-server.md) 部署，同时规避 Docker Desktop 的网络隔离问题。

### 形态 C2（最快 5 分钟体验）：原生 Python 运行 `rishun-ha-bridge` + 对接已有 HA/MQTT
如果你已经在局域网另一台设备上装了 HA 和 Mosquitto，只需在 Windows/macOS 原生 Python 3.9+ 上直接探测和试跑桥接器（零 `pip install` 依赖）：
```bash
# 1. 检测环境
python3 -m rishun_bridge doctor --json

# 2. 只读探测家里网关（务必先连入开发商网关所在局域网）
python3 -m rishun_bridge discover --subnet 192.168.0.0/24 --json

# 3. 前台试运行桥接（Ctrl+C 随时停止）
python3 -m rishun_bridge run \
  --gateway-host 192.168.0.3 \
  --mqtt-host <你的MQTT地址> \
  --mqtt-user rishun_mqtt \
  --mqtt-password "<你的密码>"
```

### 形态 C3（Docker Desktop 体验全栈）
* 在 Windows（WSL2 后端）或 macOS 安装 Docker Desktop。
* 因为桌面版 Docker Desktop 不建议直接套用 Linux `network_mode: host`，需新建自定义 bridge Compose：
  * 映射 `8123:8123`（HA）和 `127.0.0.1:1883:1883`（Mosquitto）；
  * 容器内 `MQTT_HOST=mosquitto`，`GATEWAY_HOST=<开发商网关真实局域网 IP>`（不要填 `auto`，因为容器虚拟网卡拿不到宿主机真实局域网 `/24`！）。
* **电源必做设置**：
  * **Windows**：控制面板 → 电源选项 → 关闭“使计算机进入睡眠状态”并关闭网卡节能。
  * **macOS**：系统设置 → 节能 → 开启“显示器关闭时防止自动进入睡眠”和“断电后自动启动”（或终端执行 `caffeinate -s`）。
