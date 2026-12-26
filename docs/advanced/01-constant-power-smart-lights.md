# 进阶篇 ① · 智能吸顶灯 / 风扇灯常通电改线与无环双向联动

> **难度**：进阶（★★★★☆） · **前提**：已完成基础篇 ① 和 ② · **安全红线**：220V 强电操作必须由持证电工断电验电后实施！

---

## 一、为什么要把主灯改成“常通电”？

如果直接用原装日顺面板的 220V 继电器控制米家智能吸顶灯或米家风扇灯：
* 一关墙面开关，灯就彻底断电离线，小爱同学和手机全部失联；
* 对**风扇灯**更致命：晚上睡觉按开关关灯时，**头顶风扇也会跟着断电停转**。

由于日顺全屋智能面板采用 **24V 低压独立总线供电**（而非单火偷电），将其底座内的对应 220V 灯线改并到同一照明回路常火端（`COM`）后：
* 智能灯与风扇获得 **24 小时纯净常通电、永不掉线**；
* 墙面高颜值联排开关、多地双控按键**全部保留不拆**，按下去触发日顺空载继电器上报 HA，由 HA 局域网毫秒级软控智能灯亮灭（**只控灯，绝不动风扇**）！

---

## 二、不同户型最易踩的 3 个物理排查坑（给持证电工的核查单）

> ⚠️ **强电安全声明**：本节仅用于帮助业主理解电路逻辑并与持证电工沟通验收。**严禁非专业人员带电作业**，也不要仅凭“听继电器声”或“逻辑通道编号”省略断电验电与实际负载核对。

### 坑 1：逻辑通道号（DID/CID）≠ 一定在同一个墙面暗盒里！
日顺系统为了做双控（例如客餐厅三联排 + 走廊多开），有时会把某盏主灯的**逻辑通信地址**挂在走廊面板的 DID 下（如 `CID 05`/`06`），但走廊面板背面物理底座实际只有 `OUT1`/`OUT2` 两路继电器，而真正的 220V 主灯火线却接在客餐厅联排空出的 `OUT` 孔位上！
* 运行 `python3 -m rishun_bridge discover --json` 后，先看 `data.switch_wiring_hints`（仅为低置信度线索 `confidence: low`）；
* 让电工按规范**先拉下强电箱照明空开断电验电**，拆开疑似暗盒，对照底座丝印（`COM` / `OUT1..OUT4`）与空开回路，必要时通过规范的单路断开送电复测确认实际控制负载，绝不盲改。

### 坑 2：严禁把 3–4 根硬铜线硬塞进开关底座的同一个 `COM` 螺丝孔！
* 86 开关底座 `COM` 端子通常仅适合压紧 1–2 根铜线，硬塞多根极易受力不均导致**虚接发热打火**。
* **规范做法**：由电工在暗盒内使用规格匹配的 **WAGO 快速并线端子或压线帽**将「照明常火进线 + 需常通电的主灯火线 + 1 根给底座 `COM` 供电的短跳线」可靠并接（切勿跨不同空气开关借火线！确保拉闸检修 100% 断电），并做好绝缘保护；严禁让 220V 粗线接触面板另一侧的细 4 芯绿色 24V 总线插头（`G-A-B-V`）。

### 坑 3：阳台 / 主卫等区域可能并未接入日顺总线！
* 实测很多户型里，阳台灯、主卫灯虽采用同外观的发光点按面板，但实际是**脱网独立电子双控开关**（不在 `discover --json` 设备清单里）。
* 切勿盲买“单火版”智能开关接风扇灯（待机电流过小易掉线频闪）；先由电工在断电拆灯后用万用表确认暗盒内是否有真零线 `N`：
  * **有真零线**：换装零火版双键智能开关并开启「转无线开关」；
  * **无零线**：暗盒内规范并通灯火线，墙面贴装 86 型免布线无线双键开关（左键控灯、右键控风扇）。

---

## 三、用确定性工具生成 HA 2026 无环联动 YAML（拒绝手写 Jinja 死循环！）

**千万不要**对解耦开关写简单的 `light.toggle` 自动化——当网关回推确认帧或开启反向同步背光时，`toggle` 极易触发无限闪烁死循环！

本仓库内置了经单元测试验证的确定性生成器 `tools/generate_decouple_automations.py`：

1. **准备你的户型映射 JSON**（复制并修改 [examples/decouple-mapping.example.json](../../examples/decouple-mapping.example.json) 为 `my-mapping.json`）：
   * `gateway_id`：从 `discover --json` 的 `data.gateway.gateway_id` 复制（格式 `gw_<8hex>`），用于多网关 MQTT 实时事件严格隔离；
   * `rishun_entity_id`：日顺空载开关在 HA 中的真实实体 ID（从 HA 实体列表复制，切勿手猜）；
   * `rishun_did` / `rishun_cid`：从 `discover --json` 中复制，用于挂载 `<topic_prefix>/<gateway_id>/event/<DID>_<CID>` 实时事件兜底；
   * `target_light_entity_id`：目标米家/智能灯的真实 `light.*` 实体 ID（脚本强制校验绝不允许填入 `fan.*`，从源头防止误控风扇！）。

2. **先演练预览（默认 `one_way` 单向模式 + 标准 HA Package 格式最稳妥）**：
   ```bash
   python3 tools/generate_decouple_automations.py \
     --config my-mapping.json \
     --mode one_way \
     --dry-run
   ```

3. **确认无误后生成独立受管 Package 文件（如需语音关灯同步熄灭墙面按键背光，可选 `--mode bidirectional`）**：
   ```bash
   python3 tools/generate_decouple_automations.py \
     --config my-mapping.json \
     --mode bidirectional \
     --output packages/rishun_decouple.yaml
   ```
   > 双向模式内置四重防回环护栏：① 显式 `turn_on`/`turn_off` 严禁 `toggle`；② 目标状态已一致即直接跳过；③ 反向同步带 `600ms` 防抖窗与 `2.5s` 冷却防快速连按打架；④ HA 重启 25s 后自动对齐面板背光；⑤ MQTT 实时事件同时按网关主题与 payload `gateway_id` 双重校验，杜绝多网关串台。

4. **以 Home Assistant 官方 `packages` 方式加载（与默认 UI 管理的 `automations.yaml` 完全共存、互不覆盖）**：
   把生成的 `packages/rishun_decouple.yaml`（顶层包含标准 `automation:` 根键）放到 HA 配置目录的 `config/packages/rishun_decouple.yaml`，并在 `config/configuration.yaml` 的 `homeassistant:` 节点下启用 packages 目录（如已存在 `homeassistant:` 节点则合并到同一节点下，勿重复声明两个 `homeassistant:`）：
   ```yaml
   homeassistant:
     packages: !include_dir_named packages
   ```
   > 若你只需要纯自动化列表以手动合并到现有 `automations.yaml`（通过标准 `automation: !include automations.yaml` 加载），可追加 `--format list`。

   然后进入 HA **开发者工具 → 检查配置 → 重启（首次启用 packages 需重启 HA 一次，后续改动仅需“重新加载自动化”）** 即可生效！

5. **收尾必做**：按 [基础篇 ②](../basic/02-mijia-and-xiaoai.md) 清理巴法云中对应的旧日顺主灯离线主题，避免小爱语音重名报错。
