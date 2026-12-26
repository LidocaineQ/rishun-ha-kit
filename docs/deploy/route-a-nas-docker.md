# 路线 A · NAS / Docker 部署指南

适用于支持 Docker 与 Docker Compose 的 NAS（群晖 DSM、威联通 QTS、飞牛 fnOS、绿联 UGOS Pro、极空间等）或纯 Docker Linux 宿主机（支持 `amd64` / `arm64`）。

---

## 第一步：确认你是「模式 A1」还是「模式 A2」

* **模式 A1（全新三合一）**：NAS 上还没有 Home Assistant 和 MQTT，一次性拉起 `homeassistant` + `mosquitto` + `rishun-ha-bridge`。
* **模式 A2（桥接单容器 · 强烈建议已有 HA 用户选用）**：NAS 上**已经在跑** Home Assistant 和 Mosquitto，**千万不要重复装第二套 HA**，只用 `docker-compose.bridge-only.yml` 单独起 `rishun-ha-bridge`！

> ⚠️ **HA Container vs HA OS 区别提示**：Docker 运行的是 **Home Assistant Container** 版本，没有 HA OS 的 Supervisor / 加载项商店（Add-ons），所有组件（如 Mosquitto、Cloudflared）均以独立 Docker 容器运行，第三方集成（如 `Xiaomi Home`、`Bemfa Cloud`）通过放入 `config/custom_components/` 安装。

---

## 第二步：确认网络可达性（关键！）

1. NAS 必须能够直接 TCP 访问日顺/名特网关的 `11315` 端口（通常位于开发商路由器下的 `192.168.0.x` 网段）。
   * 若你家已按 [进阶篇 ④](../advanced/04-whole-home-network-and-appliances.md) 用小米路由 **AP Mesh** 合并成了单网段，NAS 随便插在哪都能直连。
   * 若家里仍是双网段（开发商 `192.168.0.x` + 自购路由 `192.168.31.x`），需要把 NAS 的一个网口接入开发商网段（双网口 NAS 可各插一网，无需开系统级 IP 转发）。
2. 在 `deploy/docker/` 中，模板采用 `network_mode: host`：
   * **在 `host` 模式下，容器之间通过 `127.0.0.1` 互联**（不能用 Docker Compose 服务名 `mosquitto` 当主机名！）。
   * 若你的 NAS 环境无法使用 `host` 模式（或需隔离端口），需改用自定义 bridge 网络，把 `mosquitto.conf` 的 `listener 1883 127.0.0.1` 改为 `listener 1883`，并在 `.env` 中将 `MQTT_HOST` 指向 Mosquitto 容器名或宿主机内网 IP。

---

## 第三步：准备 Mosquitto 密码与 `.env`

```bash
cd deploy/docker
cp .env.example .env
mkdir -p mosquitto/config mosquitto/data mosquitto/log homeassistant/config
```

### 1. 创建 Mosquitto 认证密码文件（仅模式 A1 需要，严禁匿名裸奔）
```bash
# 首次创建账号 rishun_mqtt（会提示输入密码，请牢记并同步填入 .env 的 MQTT_PASSWORD）
docker run --rm -it \
  -v "$(pwd)/mosquitto/config:/mosquitto/config" \
  eclipse-mosquitto:2.0 \
  mosquitto_passwd -c /mosquitto/config/passwd rishun_mqtt
chmod 600 mosquitto/config/passwd
```

### 2. 编辑 `.env`
先在本机或容器内做一次只读探测确认网关 IP（推荐锁定 IP 避免反复扫描）：
```bash
python3 -m rishun_bridge discover --subnet 192.168.0.0/24 --json
```
然后编辑 `deploy/docker/.env`，填入：
* `GATEWAY_HOST=192.168.0.x`（或留 `auto`，多网卡环境建议加填 `GATEWAY_SCAN_SUBNET=192.168.0.0/24`）
* `MQTT_HOST=127.0.0.1`（模式 A2 填现有 Mosquitto 的 IP）
* `MQTT_USER=rishun_mqtt` 与 `MQTT_PASSWORD=<你刚设的强密码>`

---

## 第四步：启动并验收

### 模式 A1（全新三合一）
```bash
docker compose up -d --build
docker compose logs -f rishun-ha-bridge
```

### 模式 A2（仅部署桥接，复用已有 HA/MQTT）
```bash
docker compose -f docker-compose.bridge-only.yml up -d --build
docker compose -f docker-compose.bridge-only.yml logs -f rishun-ha-bridge
```

看到日志打印 `Gateway identity verified (gw_xxxxxxxx); publishing online & N channels` 即说明桥接器运行正常。随后执行分层验收：
```bash
docker exec rishun-ha-bridge python3 -m rishun_bridge verify \
  --gateway-host <你的网关IP> \
  --mqtt-host 127.0.0.1 \
  --mqtt-user rishun_mqtt \
  --mqtt-password "<你的密码>" \
  --json
```
接着前往 [基础篇 ①：在 HA 中完成 MQTT 添加](../basic/01-rishun-to-ha.md)。

---

## 回滚与卸载
```bash
# 停止并移除容器（保留本地配置卷便于随时恢复）
docker compose down
```
