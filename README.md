# LF24 反应器 MCP 控制包

一套给**所有智能体**使用的 LF24 平行光化学反应器控制能力：MCP 服务器负责串口收发，本 Markdown 记录设备结构、协议和工具用法。

> 远程拉库安装、注册到 DSH 或其他 MCP 客户端：见 [install.md](install.md)。

设备由 **6 个区块（Block 1–6）**组成。每个区块包含 **1 块磁搅板 + 1 块光源控制板**；两种板都有 4 个通道 **CH1–CH4**，共用同一个串口（默认 `COM3`，115200 8N1）：

| 子系统 | 规格 | 协议 |
|---|---|---|
| 磁搅板 | 每个 Block 1 块，4 个通道 CH1–CH4 | ASCII 帧 `7E:...:E8\r\n` |
| 光源控制板 | 每个 Block 1 块（Modbus 从站号 = Block 号），4 个通道 CH1–CH4；每路最大 5000 mW，255 级亮度控制 | Modbus RTU，功能码 `0x03`/`0x06`，寄存器 `0x0060`–`0x0063` |

**通道编号统一：** MCP、本文档和工具参数中的所有通道都使用 **CH1–CH4**。底层磁搅板串口帧仍使用 CH0–CH3，MCP 服务器自动换算（MCP CH1 = 硬件 CH0，…，MCP CH4 = 硬件 CH3）。

**光源亮度：** 每路光源最大功率为 **5000 mW**，采用 **255 级**控制；Modbus 寄存器值范围 **0–255**，`0` 为关闭，`255` 为满功率（5000 mW）。按线性换算每级约 **19.6 mW**（5000 / 255，估算值，实际输出以设备为准）。

> 串口同一时刻只能被一个进程占用。不要让其他程序同时打开 COM3；每次工具调用会自行打开、读写并关闭串口。

**指令节拍：** 相邻两条串口指令之间至少间隔 **200 ms**；MCP 服务器已自动在每条指令前执行该间隔，多次读取/写入时会相应变慢。

## 安装

本目录已经是一个 DSH bundle，包含 `package.json`、`cordis.patch.yml` 和 `server.py`。**本机 desktop Profile 已安装并验证**，所有会话/智能体都能看到工具 `mcp__lf24__*`。如需在新 Profile 或另一台机器上安装，在插件管理器的 **Plugins > Add plugin** 中选择本目录，或由智能体调用 `plugin_manager`：

```json
{ "action": "install_bundle", "target": "C:\\Users\\Dominic\\Documents\\deepseek-harness\\default-workspace\\lf24-mcp" }
```

配置项：

- `serverName`: `lf24`（工具名前缀 `mcp__lf24__`）
- `command`: 带 pyserial 的 Python（当前为 `D:\esp\v6.0.1\tools\python\python.exe`）
- `LF24_PORT` / `LF24_BAUD`: 默认 `COM3` / `115200`

依赖：Python 3.11+ 与 `pyserial`。本机已验证。

## MCP 工具

所有工具结果均为 JSON 文本；`set_*` 会在发送指令后**回读**设备寄存器确认目标值。

| 工具（完整名） | 作用 | 关键参数 |
|---|---|---|
| `mcp__lf24__get_device_guide` | 返回设备拓扑和完整操作介绍 | 无 |
| `mcp__lf24__scan_ports` | 扫描串口并可探测每个端口是否为 LF24 | `probe`：默认 `true`，设为 `false` 只列出端口 |
| `mcp__lf24__select_port` | 选择并切换当前 MCP 进程使用的串口 | `port`：如 `COM3`、`/dev/ttyUSB0` |
| `mcp__lf24__get_status` | 读取全部 6 个区块的磁搅和光源 | 无 |
| `mcp__lf24__get_stirrer` | 读取磁搅目标/实际转速 | `block`: 1–6 或 `"all"` |
| `mcp__lf24__set_stirrer` | 设置磁搅目标转速 | `block`、`channel`（1–4 或 `"all"`）、`rpm` |
| `mcp__lf24__get_lights` | 读取光源亮度 | `slave`: 1–6 或 `"all"` |
| `mcp__lf24__set_lights` | 设置光源亮度 | `slave`、`channel`（`CH1`–`CH4` 或 `"all"`）、`value`（0–255，255 = 5000 mW） |
| `mcp__lf24__set_channel` | 同时设置同一区块同一通道的磁搅转速和光源亮度 | `block`（1–6）、`channel`（1–4）、`rpm`、`brightness`（0–255） |
| `mcp__lf24__apply_all` | 设置整机：全部磁搅转速 + 全部光源亮度 | `rpm`、`brightness` |

**区块与通道对应：** 每个区块的磁搅板和光源板都使用 `CH1–CH4`，相同编号为同一通道；光源板的 Modbus 从站号等于区块号。`set_channel` 同时设置同一区块、同一通道编号的磁搅和光源。

**串口扫描与选择：** 先调用 `scan_ports` 查看端口和 `lf24` 探测结果，再调用 `select_port` 切换。切换只对当前 MCP 服务器进程生效，重启后回到 `LF24_PORT` 配置值；需要永久修改时运行 `python install.py --port COMx` 并重新加载插件。

### 示例

```json
// 所有磁搅 200 RPM
{"name": "set_stirrer", "arguments": {"block": "all", "channel": "all", "rpm": 200}}

// Block 1 的 CH1 为 500 RPM
{"name": "set_stirrer", "arguments": {"block": 1, "channel": 1, "rpm": 500}}

// 从站 2 的 CH2 亮度 150
{"name": "set_lights", "arguments": {"slave": 2, "channel": "CH2", "value": 150}}

// Block 1 CH1：磁搅 200 RPM，对应光源 255（满功率）
{"name": "set_channel", "arguments": {"block": 1, "channel": 1, "rpm": 200, "brightness": 255}}

// 整机 200 RPM，全部光源 255
{"name": "apply_all", "arguments": {"rpm": 200, "brightness": 255}}
```

### 安全

- `set_stirrer` / `set_lights` / `apply_all` 会立即产生物理动作（电机转动、光源发光）。参数不明确时，先让用户确认目标值。
- 读取类工具（`get_*`）随时安全。
- 光源亮度范围 `0–255`，`0` 为关闭，`255` 为最大（每路 5000 mW）。
- 磁搅 `rpm` 设定范围：`0`（关闭）或 `200–3000` RPM；`1–199` 和 `>3000` 会被拒绝。
- 只改动要求的部分，不要顺手启停其他通道。

## 协议速查

### 磁搅（ASCII，底层硬件帧）

> 以下为磁搅板原始协议示例，通道编号是硬件使用的 CH0–CH3；MCP 对外统一为 CH1–CH4，并自动转换。

```text
设置：7E:SET:CJ:<Block|all>:<CH|all>:<RPM>:E8
请求：7E:REQ:CJ:<Block>:E8
返回：7E:RES:<Block>:CH0:<TGT>:<RPM>:CH1:<TGT>:<RPM>:CH2:<TGT>:<RPM>:CH3:<TGT>:<RPM>:E8
```

示例：

```text
7E:SET:CJ:1:0:1500:E8       Block 1 硬件 CH0（MCP CH1）→ 1500 RPM
7E:SET:CJ:all:1:800:E8      所有 Block 硬件 CH1（MCP CH2）→ 800 RPM
7E:SET:CJ:1:all:1500:E8     Block 1 所有通道 → 1500 RPM
7E:REQ:CJ:1:E8              读取 Block 1
```

### 光源（Modbus RTU）

- 从站地址：1–6
- 功能码：`0x03` 读保持寄存器，`0x06` 写单个保持寄存器
- 寄存器：CH1=`0x0060`、CH2=`0x0061`、CH3=`0x0062`、CH4=`0x0063`
- 数据范围：`0–255`
- CRC16/MODBUS：初值 `0xFFFF`，多项式 `0xA001`，低字节在前

示例：从站 1、CH2=150（0x0096）：

```text
01 06 00 61 00 96 58 7A
```

## 故障排查

- **工具报空响应**：确认反应器已上电、串口为 COM3，且没有其他程序占用串口。
- **所有数值突然归零/出现 `AT32F421 FreeModbus RTU ... System Ready!`**：设备发生复位。等待数秒，重新读取状态，并在需要时重新下发设定。
- **工具没有出现**：确认 bundle 已安装并启用，然后在新会话或重载配置后检查 `mcp__lf24__*`。
- **更换串口**：临时切换用 `select_port`；永久修改用 `python install.py --port COMx` 更新 `cordis.patch.yml`，然后重新加载插件行。

## 文件

| 文件 | 说明 |
|---|---|
| `server.py` | 自包含 MCP stdio 服务器（Python，依赖 pyserial） |
| `cordis.patch.yml` | DSH MCP 客户端配置 |
| `package.json` | DSH bundle 清单 |
| `locale/*.json` | 插件管理器显示标题/描述 |
| `icon.svg` | 插件图标 |
| `README.md` | 本文档 |
| `install.md` | 远程拉库、安装、注册到不同 MCP 客户端的步骤 |
| `install.py` | 按本机 Python/路径/串口生成 `cordis.patch.yml` |
| `requirements.txt` | Python 依赖（pyserial） |
| `test_client.py` | 只读 MCP 自检 |
