# 路线 B · 闲置电脑 / 迷你主机 Linux 服务器部署指南（首选参考路线）

适用于装有 **Ubuntu 22.04/24.04、Debian 12、Linux Mint 22** 的闲置笔记本、旧台式机或 N100 迷你主机。

---

## 一、为什么路线 B 是最稳妥的首选参考架构？

1. **双网卡天然桥接，不改开发商弱电箱一根网线**：
   * 很多精装房开发商弱电箱自带一台 PoE 路由器（`192.168.0.x`，专门给日顺网关和墙面屏供电），而业主自己又买了小米/华硕路由器（`192.168.31.x`）。
   * 只需让 Linux 主机的 **有线网口插开发商网口（拿 `192.168.0.x`）**、**Wi-Fi 连自家路由器（拿 `192.168.31.x`）**——主机天然同时直达两个网段！
   * ⚠️ **安全提醒**：无需开启系统级 IP 转发（`ip_forward`），也无需把两张网卡做二层桥接，更不要随意改动开发商路由的 DHCP/防火墙，避免干扰小区楼宇内网设备。
   * *(如果后续你用小米路由器 AP Mesh 把全屋合并成了单网段，只需保留一根有线网线即可，配置更清爽。)*
2. **原生 `systemd` 托管 + Docker 跑 HA**：
   * `rishun-ha-bridge` 纯标准库 Python 3.9+ 常驻内存仅 **~15 MB**，`systemd` 守护开机自启、崩溃 5 秒自愈；
   * Home Assistant 和 Mosquitto 用 Docker 或系统包部署在本机 `127.0.0.1`，延迟 `< 2ms`。

---

## 二、准备基础环境（若尚未安装 HA 与 Mosquitto）

### 1. 关闭桌面系统休眠（防止合盖或闲置断联）
```bash
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
```

### 2. 安装 Mosquitto 并配置账号密码
```bash
sudo apt-get update && sudo apt-get install -y mosquitto mosquitto-clients
sudo mosquitto_passwd -c /etc/mosquitto/passwd rishun_mqtt
sudo tee /etc/mosquitto/conf.d/rishun.conf >/dev/null <<'EOF'
listener 1883 127.0.0.1
allow_anonymous false
password_file /etc/mosquitto/passwd
EOF
sudo systemctl enable --now mosquitto
```

### 3. 启动 Home Assistant Container（如尚未部署）
```bash
sudo mkdir -p /opt/homelab/homeassistant/config
docker run -d \
  --name homeassistant \
  --restart unless-stopped \
  --network host \
  -e TZ=Asia/Shanghai \
  -v /opt/homelab/homeassistant/config:/config \
  -v /etc/localtime:/etc/localtime:ro \
  ghcr.io/home-assistant/home-assistant:stable
```

---

## 三、探测自家户型并一键部署 `rishun-ha-bridge`

```bash
# 1. 环境体检
python3 -m rishun_bridge doctor --json

# 2. 只读探测开发商网段网关（双网卡主机请显式指定开发商网段，如 192.168.0.0/24）
python3 -m rishun_bridge discover --subnet 192.168.0.0/24 --json

# 3. 幂等安装 systemd 服务（自动先跑全量离线单元测试）
bash deploy/linux/install.sh
```

### 4. 编辑凭据并重启服务
```bash
sudo nano /opt/homelab/rishun-bridge/.env
# 填入 GATEWAY_HOST=<探测到的网关IP>、GATEWAY_SCAN_SUBNET=192.168.0.0/24、
# MQTT_USER=rishun_mqtt、MQTT_PASSWORD=<你的密码>

sudo systemctl restart rishun-ha-bridge.service
journalctl -u rishun-ha-bridge.service -n 30 --no-pager
```

---

## 四、分层验收与卸载

```bash
PYTHONPATH=/opt/homelab/rishun-bridge python3 -m rishun_bridge verify \
  --gateway-host <你的网关IP> \
  --mqtt-host 127.0.0.1 \
  --mqtt-user rishun_mqtt \
  --mqtt-password "<你的密码>" \
  --json
```

如需彻底卸载 systemd 服务（幂等无残留）：
```bash
bash deploy/linux/install.sh --uninstall
```
