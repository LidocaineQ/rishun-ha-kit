# 基础篇 ① · 零改线将日顺全屋智能自动接入 Home Assistant

> **难度**：简单（★☆☆☆☆） · **耗时**：约 15–30 分钟 · **硬件改动**：零（不拆开关、不改线、不刷网关固件）

完成本篇后，你家所有日顺总线上挂载的设备（不同户型自动适配：任意数量灯光、多台中央空调、新风、电动窗帘/厨房电推窗、五合一空气传感器、燃气/红外安防传感器、回家/离家场景）都会**纯本地毫秒级**出现在 Home Assistant 中，**断宽带外网依然正常工作**。

---

## 第一步：确认你家是否有日顺 + 名特局域网网关

打开强弱电箱，通常能看到：
* 黑色盒体 **名特网络（Mint）`云端智能通信模块 II`（`MintGW602M`）**；
* 导轨式 **广州日顺（Vastwise）智能网关主机** + 24V 电源（`LRS-150-24`）+ 总线集线器（`GB-HUB-8-1-D`）。

只要主机连在同一个局域网，先跑一次**零副作用的只读探测**：
```bash
python3 -m rishun_bridge discover --subnet 192.168.0.0/24 --json
```
检查返回 JSON：
* `status: "ok"` 且 `data.counts` 列出你家对应户型的房间、灯光、空调、新风、窗帘/电推窗与传感器数量 → 100% 兼容！
* 如果返回 `code: "AMBIGUOUS_GATEWAY"`，说明网络中发现多台网关，请在弱电箱确认自家网关 IP 后改用 `--host <IP>`。

---

## 第二步：部署桥接栈（三选一）

选择你确定的部署路线完成安装并确认 `rishun-ha-bridge` 日志输出 `Gateway identity verified`：
* [路线 A：NAS / Docker](../deploy/route-a-nas-docker.md)
* [路线 B：Linux 服务器](../deploy/route-b-linux-server.md)
* [路线 C：常开机 Windows / macOS](../deploy/route-c-always-on-pc.md)

---

## 第三步：在 Home Assistant 添加 MQTT 集成（1 分钟自动发现全部设备）

1. 浏览器打开 Home Assistant（`http://<你的主机IP>:8123`），首次使用完成管理员账号注册。
2. 进入 **设置 → 设备与服务 → 右下角「添加集成」** → 搜索并选择 **`MQTT`**。
3. 填写 Broker 信息：
   * **代理（Broker）**：`127.0.0.1`（若 HA 与 Mosquitto 不在同一台机器，填 Mosquitto 所在内网 IP）
   * **端口**：`1883`
   * **用户名 / 密码**：填写你之前为 Mosquitto 创建的账号密码（如 `rishun_mqtt`）
4. 点击 **提交**！不到 3 秒，Home Assistant 会通过 MQTT Auto-Discovery 自动创建一台名为 **`广州日顺智能家居网关`** 的设备，下面自动挂载你家户型的全部实体！

---

## 第四步：分层验证与可选清理

### 1. 运行自动化验证
```bash
python3 -m rishun_bridge verify \
  --gateway-host <你的网关IP> \
  --mqtt-host 127.0.0.1 \
  --mqtt-user rishun_mqtt \
  --mqtt-password "<你的密码>" \
  --ha-url http://127.0.0.1:8123 \
  --ha-token "<在 HA 个人资料页创建的长期访问令牌>" \
  --json
```
确认 `L1`–`L5` 全部为 `pass`。

### 2. 可选：隐藏已拆除的原装设备
如果你装修时拆除了开发商原装电动窗帘（例如某户型 DID 为 `0A010200`）改成了米家窗帘，不想让失效旧设备出现在 HA 里：
1. 从 `discover --json` 输出中找到该拆除设备的 `did`；
2. 在 `.env` 中填入 `EXCLUDED_DIDS=<该DID>`（多个用英文逗号分隔）；
3. 重启 `rishun-ha-bridge`，桥接器会自动从 HA 中清理对应实体。

### 3. 可选：在 HA 界面修改不顺口的工程房间名
开发商工程配置里常出现“次卧上/次卧下”等代号。**强烈建议不要修改日顺网关底层配置**，直接在 Home Assistant 网页界面重命名实体与区域即可（我们以硬件 `unique_id` 绑定，重启永不还原）。

下一步：[基础篇 ② · 接入米家设备与小爱音箱语音控制](02-mijia-and-xiaoai.md)
