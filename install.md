# LF24 MCP 安装指南（远程拉库版）

本目录是一个可直接拉取、安装和运行的 LF24 平行光化学反应器 MCP 服务包。拉取后，任何支持 MCP 的智能体都可以通过 `mcp__lf24__*` 工具读取和操作设备。

仓库地址：<https://github.com/DominicQin/LF24-MCP>

## 1. 快速开始

```powershell
git clone https://github.com/DominicQin/LF24-MCP.git lf24-mcp
cd lf24-mcp
python -m pip install -r requirements.txt
python install.py --port COM3
```

`install.py` 会：

- 检查 `pyserial` 是否可用
- 用当前 Python 和仓库路径重写 `cordis.patch.yml`
- 打印通用 MCP 客户端配置

设备接好后运行只读自检：

```powershell
python test_client.py
```

看到 `get_status: OK` 即表示 MCP 协议、串口和设备通信均正常。自检只调用 `get_status`，不会改变磁搅或光源状态。

## 2. 注册到 DSH

本包是 DSH bundle，`cordis.patch.yml` 已由 `install.py` 生成。在 DSH 中把本目录安装为 Profile 级 bundle：

1. 打开 **Plugins > Add plugin**，选择仓库目录；或
2. 由智能体调用 `plugin_manager`：

```json
{
  "action": "install_bundle",
  "target": "C:\\absolute\\path\\to\\lf24-mcp"
}
```

安装后工具会以 `mcp__lf24__*` 出现。由于是 Profile 级安装，该配置下的新会话、新工作区和子智能体都会自动获得这些工具。

## 3. 注册到其他 MCP 客户端

如果客户端使用 `mcpServers` 配置（Claude Desktop、Claude Code、Cline 等），把 `install.py` 打印的 JSON 放入对应配置。示例：

```json
{
  "mcpServers": {
    "lf24": {
      "command": "C:\\path\\to\\python.exe",
      "args": ["-u", "C:\\path\\to\\lf24-mcp\\server.py"],
      "env": {
        "LF24_PORT": "COM3",
        "LF24_BAUD": "115200"
      }
    }
  }
}
```

Linux/macOS 把 `LF24_PORT` 改为类似 `/dev/ttyUSB0`。路径必须使用绝对路径。

## 4. 环境要求

- Python 3.11+（已验证 3.11）
- `pyserial`（`requirements.txt`）
- 串口：默认 `COM3`，`115200 8N1`
- 设备：LF24 平行光化学反应器
  - 6 个区块（Block 1–6），每个区块包含 1 块磁搅板和 1 块光源控制板
  - 两种板均为 4 路通道 CH1–CH4；光源板 Modbus 从站号 = 区块号
  - 每路光源最大 5000 mW，255 级控制，寄存器值 0–255

修改串口不需要改 `server.py`，重新运行 `install.py --port COMx --baud 115200` 即可。

## 5. 可用操作

| 工具 | 作用 | 参数 |
|---|---|---|
| `get_device_guide` | 返回设备拓扑和完整操作介绍 | 无 |
| `scan_ports` | 扫描串口并探测 LF24 | `probe`：默认 `true` |
| `select_port` | 切换当前 MCP 进程使用的串口 | `port`：如 `COM3` |
| `get_status` | 读取全部磁搅与光源 | 无 |
| `get_stirrer` | 读取磁搅转速 | `block`: 1–6 或 `"all"` |
| `set_stirrer` | 设置磁搅目标转速 | `block`、`channel`（1–4 或 `"all"`）、`rpm`（`0` 或 `200–3000`） |
| `get_lights` | 读取光源亮度 | `slave`: 1–6 或 `"all"` |
| `set_lights` | 设置光源亮度 | `slave`、`channel`（`CH1`–`CH4` 或 `"all"`）、`value`（0–255） |
| `set_channel` | 同时设置同一区块同一通道的磁搅与光源 | `block`（1–6）、`channel`（1–4）、`rpm`、`brightness`（0–255） |
| `apply_all` | 设置整机所有磁搅与所有光源 | `rpm`、`brightness` |

通道约定：MCP 所有输入输出统一使用 CH1–CH4。每个区块的磁搅板和光源板相同编号为同一通道；底层磁搅协议使用 CH0–CH3，MCP 自动转换（MCP CH1 = 硬件 CH0）。

串口选择：`select_port` 只对当前 MCP 服务器进程生效，重启后回到 `LF24_PORT`；永久修改请重新运行 `python install.py --port COMx`。

## 6. 指令节拍与安全

- 相邻串口指令间隔至少 **200 ms**，MCP 服务器已自动执行。
- `set_*` 工具会回读确认目标值；`get_*` 只读，安全。
- 磁搅和光源会立即产生物理动作，参数不明确时先向用户确认。
- 串口被多个子系统共用，不要同时用其他程序打开同一端口。
- 如出现所有数值归零或 `AT32F421 FreeModbus RTU ... System Ready!`，设备可能发生了复位；等待数秒后重新读取，必要时重新下发设定。

## 7. 故障排查

| 现象 | 处理 |
|---|---|
| `pyserial is not installed` | `python -m pip install -r requirements.txt` |
| `cannot open COM3` | 检查端口名、设备上电和是否有其他程序占用 |
| 工具没有出现 | 确认 bundle 已安装并启用；重新加载插件行或新开会话 |
| 换机器后路径错误 | 重新运行 `python install.py --port COMx` |
| 读取无响应 | 确认设备已上电；必要时等待后重试 |

## 8. 自检与协议参考

- 只读 MCP 自检：`python test_client.py`
- 完整协议和示例见 [README.md](README.md)
