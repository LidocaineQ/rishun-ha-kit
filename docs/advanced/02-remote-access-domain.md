# 进阶篇 ② · 公网域名远程访问（告别不稳定的 VPN / Tailscale）

> **难度**：进阶（★★★☆☆） · **费用**：仅 1 个个人域名（约 ¥10–35/年）

在外面想直接打开手机 Home Assistant App 控制家里设备，推荐以下两种主流方案，**严禁直接把日顺 `11315` 或 MQTT `1883` 暴露到公网**！

---

## 一、两种方案对比

| 方案 | 成本 | 速度 | 穿透兼容性 | 适用场景 |
| :--- | :--- | :--- | :--- | :--- |
| **方案 A · Cloudflare Tunnel（零公网 IP 推荐）** | 仅域名费（Tunnel 免费） | 中等（0.3–1.5s） | **全网通吃**（纯 IPv4 公司网、多层路由、无公网 IP 均可） | 隔着光猫 + 开发商路由拿不到公网 IPv6 时首选 |
| **方案 B · 家庭宽带 IPv6 + DDNS** | 仅域名费 | 极快（20ms 境内直连） | 手机 5G/绝大多数 Wi-Fi 可连；极少数老旧纯 IPv4 公司网不通 | 主路由直连光猫且可关闭/放行 IPv6 防火墙时首选 |

---

## 二、方案 A：Cloudflare Tunnel 5 分钟配置要点

1. 注册一个常规后缀域名（如 `.top` / `.xyz` / `.com`，下文统一以 RFC 样例域名 `example.com` 演示），在域名商后台将 DNS 名称服务器（NS）修改为 Cloudflare 分配的两条记录。
2. 登录 Cloudflare Zero Trust → **Networks → Tunnels → Create a tunnel (`Cloudflared`)**，在 `Public Hostname` 中添加：
   * 子域名：`ha.example.com`
   * 目标服务：`HTTP` → `127.0.0.1:8123`
3. 在运行 Home Assistant 的宿主机上按页面提示以 `systemd` 或 Docker 方式运行 `cloudflared` 守护进程。

---

## 三、HA 2026+ 反向代理设置避坑（重要！）

如果配置完域名打开提示 **`400 Bad Request`**（HA 日志报 `A request from a reverse proxy was received from 127.0.0.1`）：
* ⚠️ **Home Assistant 2026+ 版本已将 `http:` 反向代理配置从 `configuration.yaml` 迁移到网页 UI**（写在 YAML 里会报弃用告警甚至被忽略）。
* **正确配置位置**：在局域网进入 HA 网页 → **设置 → 系统 → 网络（Settings > System > Network）** → 配置反向代理信任网段，加入 `127.0.0.1`、`::1` 及你的内网/Docker 代理网段并保存重启。

---

## 四、公网暴露必做安全加固清单

1. **必须开启双重验证（2FA）**：HA 左下角个人头像 → **安全** → 启用 **多重身份验证模块（TOTP 验证码）**。
2. **手机 HA App 配好内外网自动切换**：
   * 伴侣应用设置 → 填入家庭 Wi-Fi 名称、内部网址 `http://<内网IP>:8123`、外部网址 `https://ha.example.com`，回家秒走局域网、出门自动切加密域名。
3. **只暴露 HA 8123 经 HTTPS 反代**：绝对不要为 `11315`（日顺网关）或 `1883`（MQTT）开启公网隧道或端口映射。
