#!/usr/bin/env python3
"""LF24 parallel photochemical reactor MCP server (stdio, newline-delimited JSON-RPC).

Hardware:
  * 6 blocks (1-6). Each block has one magnetic stirrer board and one light
    control board. Both boards have 4 channels CH1-CH4.
  * Stirrer board: ASCII protocol on the shared serial port, "7E:...:E8\\r\\n".
    Its low-level frames number channels CH0-CH3; the server converts them so
    that all MCP inputs/outputs use CH1-CH4 (MCP CH1 = hardware CH0).
  * Light board: Modbus RTU slave, with slave number equal to the block number.
    Holding registers 0x0060-0x0063 hold brightness 0-255 for CH1-CH4.
    Function 0x03 reads, function 0x06 writes one register.

Environment:
  LF24_PORT (default COM3), LF24_BAUD (default 115200).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from typing import Any

import serial
from serial.tools import list_ports

PORT = os.environ.get("LF24_PORT", "COM3")
BAUD = int(os.environ.get("LF24_BAUD", "115200"))
STIRRER_BLOCKS = range(1, 7)
LIGHT_SLAVES = range(1, 7)
LIGHT_BASE = 0x0060
LIGHT_CHANNELS = ("CH1", "CH2", "CH3", "CH4")
STIRRER_TO_LIGHT = {1: "CH1", 2: "CH2", 3: "CH3", 4: "CH4"}
MIN_RPM = 200
MAX_RPM = 3000
COMMAND_GAP = 0.200
_last_command_end = 0.0


class ProtocolError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Serial helpers
# ---------------------------------------------------------------------------

def _pace() -> None:
    """Wait until at least COMMAND_GAP has passed since the previous command ended."""
    wait = _last_command_end + COMMAND_GAP - time.time()
    if wait > 0:
        time.sleep(wait)


def _mark_command_end() -> None:
    global _last_command_end
    _last_command_end = time.time()


def _open_serial() -> serial.Serial:
    try:
        return serial.Serial(PORT, BAUD, timeout=0.1, write_timeout=1.0)
    except Exception as exc:  # noqa: BLE001
        raise ProtocolError(f"cannot open {PORT} at {BAUD} baud: {exc}") from exc


def _port_sort_key(device: str) -> tuple[int, Any]:
    match = re.search(r"(\d+)$", device)
    return (0, int(match.group(1))) if match else (1, device)


def _list_serial_ports() -> list[dict[str, Any]]:
    ports: list[dict[str, Any]] = []
    seen: set[str] = set()
    for info in list_ports.comports():
        seen.add(info.device)
        ports.append({
            "device": info.device,
            "description": info.description,
            "hwid": info.hwid,
            "manufacturer": getattr(info, "manufacturer", None),
            "product": getattr(info, "product", None),
            "serial_number": getattr(info, "serial_number", None),
            "location": getattr(info, "location", None),
        })
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                index = 0
                while True:
                    try:
                        name, value, _ = winreg.EnumValue(key, index)
                    except OSError:
                        break
                    index += 1
                    if value in seen:
                        continue
                    seen.add(value)
                    ports.append({
                        "device": value,
                        "description": f"Registry: {name}",
                        "hwid": "",
                        "manufacturer": None,
                        "product": None,
                        "serial_number": None,
                        "location": None,
                    })
        except OSError:
            pass
    ports.sort(key=lambda item: _port_sort_key(item["device"]))
    return ports


def _probe_port(device: str, timeout: float = 0.5) -> dict[str, Any]:
    result: dict[str, Any] = {"stirrer": False, "light": False,
                              "lf24": False, "error": None}
    try:
        with serial.Serial(device, BAUD, timeout=0.05, write_timeout=0.5) as ser:
            try:
                raw = _stir_exchange(ser, "REQ:CJ:1:", timeout=timeout)
                result["stirrer"] = b"7E:RES:" in raw
            except Exception as exc:  # noqa: BLE001
                result["error"] = str(exc)
            if not result["stirrer"]:
                try:
                    _light_read_slave(ser, 1)
                    result["light"] = True
                except Exception as exc:  # noqa: BLE001
                    if result["error"] is None:
                        result["error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        result["error"] = str(exc)
    result["lf24"] = result["stirrer"] or result["light"]
    return result


def _stir_exchange(ser: serial.Serial, command: str, timeout: float = 1.5) -> bytes:
    frame = b"7E:" + command.encode("ascii") + b"E8"
    _pace()
    ser.reset_input_buffer()
    ser.write(frame + b"\r\n")
    ser.flush()
    deadline = time.time() + timeout
    buf = b""
    while time.time() < deadline:
        buf += ser.read(4096)
        if b"E8" in buf:
            break
        if not buf:
            time.sleep(0.01)
    _mark_command_end()
    return buf


def _parse_stir_response(raw: bytes) -> dict[str, dict[str, int]]:
    text = raw.decode("ascii", errors="replace")
    start = text.find("7E:RES:")
    end = text.find("E8", start + 7) if start >= 0 else -1
    if start < 0 or end < 0:
        raise ProtocolError(f"no/invalid stirrer response: {raw!r}")
    parts = text[start + 7:end].split(":")
    channels: dict[str, dict[str, int]] = {}
    for i in range(1, len(parts) - 2, 3):
        name = parts[i]
        try:
            target, rpm = int(parts[i + 1]), int(parts[i + 2])
        except (ValueError, IndexError):
            continue
        channels[name] = {"target": target, "rpm": rpm}
    if not channels:
        raise ProtocolError(f"unparsable stirrer response: {raw!r}")
    if "CH0" in channels:
        remapped: dict[str, dict[str, int]] = {}
        for name, value in channels.items():
            if name.startswith("CH") and name[2:].isdigit():
                remapped[f"CH{int(name[2:]) + 1}"] = value
            else:
                remapped[name] = value
        channels = remapped
    return channels


def modbus_crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 0x0001:
                crc >>= 1
                crc ^= 0xA001
            else:
                crc >>= 1
    return crc


def _with_crc(pdu: bytes) -> bytes:
    crc = modbus_crc16(pdu)
    return pdu + bytes((crc & 0xFF, (crc >> 8) & 0xFF))


def _modbus_exchange(ser: serial.Serial, frame: bytes, expected: int,
                     timeout: float = 0.8) -> bytes:
    _pace()
    ser.reset_input_buffer()
    ser.write(frame)
    ser.flush()
    deadline = time.time() + timeout
    buf = b""
    while time.time() < deadline:
        buf += ser.read(256)
        if len(buf) >= expected:
            break
        if not buf:
            time.sleep(0.01)
    _mark_command_end()
    if len(buf) < expected:
        raise ProtocolError(f"no/invalid Modbus response: {buf!r}")
    raw = buf[:expected]
    crc = modbus_crc16(raw[:-2])
    if raw[-2] != (crc & 0xFF) or raw[-1] != (crc >> 8):
        raise ProtocolError(f"Modbus CRC mismatch: {raw.hex(' ')}")
    return raw


# ---------------------------------------------------------------------------
# Argument normalisation
# ---------------------------------------------------------------------------

def _norm_block(value: Any) -> Any:
    if isinstance(value, str) and value.lower() == "all":
        return "all"
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ProtocolError(f"block must be 1-6 or 'all', got {value!r}")
    if n not in STIRRER_BLOCKS:
        raise ProtocolError(f"block must be 1-6 or 'all', got {value!r}")
    return n


def _norm_channel(value: Any) -> Any:
    if isinstance(value, str) and value.lower() == "all":
        return "all"
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ProtocolError(f"channel must be 1-4 or 'all', got {value!r}")
    if n not in range(1, 5):
        raise ProtocolError(f"channel must be 1-4 or 'all', got {value!r}")
    return n


def _norm_slave(value: Any) -> Any:
    if isinstance(value, str) and value.lower() == "all":
        return "all"
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ProtocolError(f"slave must be 1-6 or 'all', got {value!r}")
    if n not in LIGHT_SLAVES:
        raise ProtocolError(f"slave must be 1-6 or 'all', got {value!r}")
    return n


def _norm_light_channel(value: Any) -> Any:
    if isinstance(value, str):
        text = value.strip().upper()
        if text == "ALL":
            return "all"
        if text in LIGHT_CHANNELS:
            return text
    raise ProtocolError(f"light channel must be CH1-CH4 or 'all', got {value!r}")


def _norm_int(value: Any, name: str, low: int, high: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ProtocolError(f"{name} must be an integer, got {value!r}")
    if not low <= n <= high:
        raise ProtocolError(f"{name} must be in {low}..{high}, got {n}")
    return n


def _norm_rpm(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ProtocolError(f"rpm must be an integer, got {value!r}")
    if n != 0 and not MIN_RPM <= n <= MAX_RPM:
        raise ProtocolError(f"rpm must be 0 (off) or {MIN_RPM}-{MAX_RPM}, got {n}")
    return n


# ---------------------------------------------------------------------------
# Stirrer operations
# ---------------------------------------------------------------------------

def _stir_get_one(ser: serial.Serial, block: int) -> dict[str, dict[str, int]]:
    return _parse_stir_response(_stir_exchange(ser, f"REQ:CJ:{block}:"))


def _stir_get(ser: serial.Serial, block: Any) -> dict[str, Any]:
    blocks = list(STIRRER_BLOCKS) if block == "all" else [block]
    out: dict[str, Any] = {"blocks": {}}
    errors: dict[str, str] = {}
    for b in blocks:
        try:
            out["blocks"][str(b)] = _stir_get_one(ser, b)
        except Exception as exc:  # noqa: BLE001
            errors[str(b)] = str(exc)
    if errors:
        out["errors"] = errors
    if not out["blocks"]:
        raise ProtocolError("; ".join(f"block {k}: {v}" for k, v in errors.items()))
    return out


def _stir_set(ser: serial.Serial, block: Any, channel: Any, rpm: int) -> dict[str, Any]:
    block_text = "all" if block == "all" else str(block)
    # MCP exposes CH1-CH4; the stirrer board's wire protocol uses CH0-CH3.
    channel_text = "all" if channel == "all" else str(int(channel) - 1)
    command = f"SET:CJ:{block_text}:{channel_text}:{rpm}:"
    frame = b"7E:" + command.encode("ascii") + b"E8"
    _pace()
    ser.reset_input_buffer()
    ser.write(frame + b"\r\n")
    ser.flush()
    _mark_command_end()
    # SET has no direct reply; the readback confirms the target registers.
    readback = _stir_get(ser, block)
    return {"command": "7E:" + command + "E8", "readback": readback}


# ---------------------------------------------------------------------------
# Light (Modbus) operations
# ---------------------------------------------------------------------------

def _light_read_slave(ser: serial.Serial, slave: int) -> dict[str, int]:
    frame = _with_crc(bytes((slave, 0x03, LIGHT_BASE >> 8, LIGHT_BASE & 0xFF, 0x00, 0x04)))
    raw = _modbus_exchange(ser, frame, 13)
    if raw[1] & 0x80:
        raise ProtocolError(f"Modbus exception from slave {slave}: 0x{raw[2]:02X}")
    if raw[1] != 0x03:
        raise ProtocolError(f"unexpected Modbus function 0x{raw[1]:02X}")
    count = raw[2]
    if count != 8:
        raise ProtocolError(f"unexpected Modbus byte count {count}")
    regs = [int.from_bytes(raw[3 + i:5 + i], "big") for i in range(0, 8, 2)]
    return dict(zip(LIGHT_CHANNELS, regs))


def _light_write_one(ser: serial.Serial, slave: int, channel: str, value: int) -> None:
    reg = LIGHT_BASE + LIGHT_CHANNELS.index(channel)
    pdu = bytes((slave, 0x06, reg >> 8, reg & 0xFF, value >> 8, value & 0xFF))
    frame = _with_crc(pdu)
    raw = _modbus_exchange(ser, frame, 8)
    if raw != frame:
        if raw[1] & 0x80:
            raise ProtocolError(f"Modbus exception from slave {slave}: 0x{raw[2]:02X}")
        raise ProtocolError(f"unexpected Modbus write reply: {raw.hex(' ')}")


def _lights_get(ser: serial.Serial, slave: Any) -> dict[str, Any]:
    slaves = list(LIGHT_SLAVES) if slave == "all" else [slave]
    out: dict[str, Any] = {"slaves": {}}
    errors: dict[str, str] = {}
    for s in slaves:
        try:
            out["slaves"][str(s)] = _light_read_slave(ser, s)
        except Exception as exc:  # noqa: BLE001
            errors[str(s)] = str(exc)
    if errors:
        out["errors"] = errors
    if not out["slaves"]:
        raise ProtocolError("; ".join(f"slave {k}: {v}" for k, v in errors.items()))
    return out


def _lights_set(ser: serial.Serial, slave: Any, channel: Any, value: int) -> dict[str, Any]:
    slaves = list(LIGHT_SLAVES) if slave == "all" else [slave]
    channels = LIGHT_CHANNELS if channel == "all" else (channel,)
    writes = 0
    for s in slaves:
        for ch in channels:
            _light_write_one(ser, s, ch, value)
            writes += 1
    readback = _lights_get(ser, slave)
    return {"writes": writes, "readback": readback}


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

def tool_get_status(_args: dict[str, Any]) -> dict[str, Any]:
    with _open_serial() as ser:
        stir = _stir_get(ser, "all")
        lights = _lights_get(ser, "all")
    return {"port": PORT, "baud": BAUD, "stirrer": stir, "lights": lights}


def tool_scan_ports(args: dict[str, Any]) -> dict[str, Any]:
    probe = bool(args.get("probe", True))
    ports = _list_serial_ports()
    for item in ports:
        item["current"] = item["device"].upper() == PORT.upper()
        if probe:
            item.update(_probe_port(item["device"]))
    return {"current_port": PORT, "baud": BAUD, "ports": ports}


def tool_select_port(args: dict[str, Any]) -> dict[str, Any]:
    global PORT
    requested = args.get("port")
    if not isinstance(requested, str) or not requested.strip():
        raise ProtocolError("port must be a non-empty string, e.g. 'COM3' or '/dev/ttyUSB0'")
    port = requested.strip()
    try:
        with serial.Serial(port, BAUD, timeout=0.1, write_timeout=0.5):
            pass
    except Exception as exc:  # noqa: BLE001
        raise ProtocolError(f"cannot open {port} at {BAUD} baud: {exc}") from exc
    previous = PORT
    PORT = port
    probe = _probe_port(port)
    result: dict[str, Any] = {
        "previous_port": previous,
        "current_port": PORT,
        "baud": BAUD,
        "probe": probe,
    }
    if not probe.get("lf24"):
        result["warning"] = "port selected, but no LF24 response was detected; check power, cable, and port"
    return result


def tool_get_stirrer(args: dict[str, Any]) -> dict[str, Any]:
    block = _norm_block(args.get("block", "all"))
    with _open_serial() as ser:
        return _stir_get(ser, block)


def tool_set_stirrer(args: dict[str, Any]) -> dict[str, Any]:
    block = _norm_block(args.get("block"))
    channel = _norm_channel(args.get("channel"))
    rpm = _norm_rpm(args.get("rpm"))
    with _open_serial() as ser:
        return _stir_set(ser, block, channel, rpm)


def tool_get_lights(args: dict[str, Any]) -> dict[str, Any]:
    slave = _norm_slave(args.get("slave", "all"))
    with _open_serial() as ser:
        return _lights_get(ser, slave)


def tool_set_lights(args: dict[str, Any]) -> dict[str, Any]:
    slave = _norm_slave(args.get("slave"))
    channel = _norm_light_channel(args.get("channel"))
    value = _norm_int(args.get("value"), "value", 0, 255)
    with _open_serial() as ser:
        return _lights_set(ser, slave, channel, value)


def tool_set_channel(args: dict[str, Any]) -> dict[str, Any]:
    block = _norm_block(args.get("block"))
    channel = _norm_channel(args.get("channel"))
    if block == "all" or channel == "all":
        raise ProtocolError("set_channel requires one block (1-6) and one channel (1-4)")
    rpm = _norm_rpm(args.get("rpm"))
    brightness = _norm_int(args.get("brightness"), "brightness", 0, 255)
    light_channel = STIRRER_TO_LIGHT[channel]
    with _open_serial() as ser:
        stir = _stir_set(ser, block, channel, rpm)
        light = _lights_set(ser, block, light_channel, brightness)
    return {
        "block": block,
        "stirrer_channel": f"CH{channel}",
        "light_channel": light_channel,
        "stirrer": stir,
        "lights": light,
    }


def tool_apply_all(args: dict[str, Any]) -> dict[str, Any]:
    rpm = _norm_rpm(args.get("rpm"))
    brightness = _norm_int(args.get("brightness"), "brightness", 0, 255)
    with _open_serial() as ser:
        stir = _stir_set(ser, "all", "all", rpm)
        lights = _lights_set(ser, "all", "all", brightness)
    return {"stirrer": stir, "lights": lights}


def tool_get_device_guide(_args: dict[str, Any]) -> dict[str, Any]:
    return {
        "device": "LF24 parallel photochemical reactor",
        "topology": (
            "6 blocks (1-6). Each block consists of one magnetic stirrer board and "
            "one light control board. Each board has 4 channels CH1-CH4. "
            "The light control board of block N is Modbus slave N."
        ),
        "channels": (
            "All MCP inputs and outputs use CH1-CH4. The stirrer board's raw serial "
            "protocol internally numbers its channels CH0-CH3; the MCP server converts "
            "automatically (MCP CH1 = hardware CH0, ..., MCP CH4 = hardware CH3)."
        ),
        "ranges": {
            "stirrer_rpm": "0 (off) or 200-3000; 1-199 and values above 3000 are rejected",
            "light_brightness": "0-255; 0 = off, 255 = full power (5000 mW per light source)",
        },
        "timing": "At least 200 ms between consecutive serial commands; the server enforces this.",
        "tools": {
            "scan_ports": "List serial ports and probe each for the LF24.",
            "select_port": "Switch the active serial port for this server process.",
            "get_status": "Read all 6 blocks (stirrer target/actual RPM and light brightness).",
            "get_stirrer": "Read stirrer RPM for one block or all blocks.",
            "set_stirrer": "Set stirrer target RPM: block, channel (CH1-CH4 or 'all'), rpm.",
            "get_lights": "Read light brightness for one light slave or all slaves.",
            "set_lights": "Set brightness: slave, channel (CH1-CH4 or 'all'), value (0-255).",
            "set_channel": "Set one channel's stirrer RPM and paired light brightness together.",
            "apply_all": "Set every stirrer channel to rpm and every light channel to brightness.",
        },
        "workflows": [
            "Read current state: get_status",
            "Set Block 1 CH2 stirrer to 200 RPM and its light to 255: set_channel(block=1, channel=2, rpm=200, brightness=255)",
            "Set only stirrers: set_stirrer(block='all', channel='all', rpm=200)",
            "Set only lights: set_lights(slave='all', channel='all', value=255)",
            "Set whole machine: apply_all(rpm=200, brightness=255)",
            "Find the device port: scan_ports(); then select_port(port='COM3')",
        ],
        "safety": (
            "Stirrer RPM and light brightness change physical motion/output immediately. "
            "Confirm ambiguous targets with the user. The serial port is shared by the "
            "stirrer and light boards and must not be opened by another process at the same time."
        ),
    }


# ---------------------------------------------------------------------------
# MCP protocol
# ---------------------------------------------------------------------------

TOOLS = [
    {
        "name": "get_status",
        "description": "Read every block (1-6) of the LF24 reactor: stirrer channels CH1-CH4 (target/actual RPM) and light channels CH1-CH4 (brightness). Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "Read LF24 status", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "get_device_guide",
        "description": "Return the LF24 device topology and operation guide: 6 blocks, each with one stirrer board and one light board, channels CH1-CH4, value ranges, timing, tools, workflows, and safety notes. Read-only.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "annotations": {"title": "Read LF24 operation guide", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "scan_ports",
        "description": "List available serial ports with device metadata. With probe=true (default), open each port and send a read-only LF24 stirrer REQ and Modbus light read to detect the reactor.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "probe": {
                    "type": "boolean",
                    "default": True,
                    "description": "Probe each port for an LF24 device. False lists ports only.",
                }
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Scan serial ports", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "select_port",
        "description": "Change the active serial port for all subsequent LF24 tool calls in this MCP server process. Verifies the port opens, probes for LF24, and warns if no response. Selection is not persisted across server restarts; set LF24_PORT in config or rerun install.py for a persistent default.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "port": {"type": "string",
                         "description": "Serial port name, e.g. 'COM3' or '/dev/ttyUSB0'."}
            },
            "required": ["port"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Select serial port", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "get_stirrer",
        "description": "Read target and actual RPM for stirrer channels CH1-CH4 of one block or all blocks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "block": {
                    "description": "Block number 1-6, or 'all'.",
                    "anyOf": [{"type": "integer", "minimum": 1, "maximum": 6},
                              {"type": "string", "enum": ["all"]}],
                }
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Read stirrer RPM", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "set_stirrer",
        "description": "Set the target RPM of stirrer channels CH1-CH4 and verify the readback. This starts or changes physical rotation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "block": {
                    "description": "Block number 1-6, or 'all' to set every block.",
                    "anyOf": [{"type": "integer", "minimum": 1, "maximum": 6},
                              {"type": "string", "enum": ["all"]}],
                },
                "channel": {
                    "description": "Channel 1-4, or 'all' for every channel of the selected blocks.",
                    "anyOf": [{"type": "integer", "minimum": 1, "maximum": 4},
                              {"type": "string", "enum": ["all"]}],
                },
                "rpm": {
                    "anyOf": [{"type": "integer", "const": 0},
                              {"type": "integer", "minimum": MIN_RPM, "maximum": MAX_RPM}],
                    "description": "Target speed: 0 (off) or 200-3000 RPM.",
                },
            },
            "required": ["block", "channel", "rpm"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Set stirrer RPM", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "get_lights",
        "description": "Read brightness (0-255) of CH1-CH4 for one light Modbus slave or all six slaves.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slave": {
                    "description": "Modbus slave address 1-6, or 'all'.",
                    "anyOf": [{"type": "integer", "minimum": 1, "maximum": 6},
                              {"type": "string", "enum": ["all"]}],
                }
            },
            "additionalProperties": False,
        },
        "annotations": {"title": "Read light brightness", "readOnlyHint": True,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "set_channel",
        "description": "Set one reactor channel: stirrer RPM and the corresponding light brightness together. Channel CH1-CH4 on the same block (light slave = block). Verifies both readbacks. Changes physical motion and light output.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "block": {"type": "integer", "minimum": 1, "maximum": 6,
                          "description": "Block number 1-6."},
                "channel": {"type": "integer", "minimum": 1, "maximum": 4,
                            "description": "Channel 1-4; the same-numbered light channel is changed."},
                "rpm": {
                    "anyOf": [{"type": "integer", "const": 0},
                              {"type": "integer", "minimum": MIN_RPM, "maximum": MAX_RPM}],
                    "description": "Target stirrer speed: 0 (off) or 200-3000 RPM.",
                },
                "brightness": {"type": "integer", "minimum": 0, "maximum": 255,
                               "description": "Light brightness: 0 (off) to 255 (5000 mW)."},
            },
            "required": ["block", "channel", "rpm", "brightness"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Set reactor channel", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "set_lights",
        "description": "Set brightness 0-255 for light channels and verify the readback. This immediately changes light output.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "slave": {
                    "description": "Modbus slave address 1-6, or 'all'.",
                    "anyOf": [{"type": "integer", "minimum": 1, "maximum": 6},
                              {"type": "string", "enum": ["all"]}],
                },
                "channel": {"type": "string", "enum": ["CH1", "CH2", "CH3", "CH4", "all"],
                            "description": "Light channel CH1-CH4, or 'all'."},
                "value": {"type": "integer", "minimum": 0, "maximum": 255,
                          "description": "Brightness: 0 (off) to 255 (full, 5000 mW per light source)."},
            },
            "required": ["slave", "channel", "value"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Set light brightness", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
    {
        "name": "apply_all",
        "description": "Set every stirrer channel of every block to one RPM and every light channel of every slave to one brightness, then verify readbacks. Changes physical motion and light output.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "rpm": {
                    "anyOf": [{"type": "integer", "const": 0},
                              {"type": "integer", "minimum": MIN_RPM, "maximum": MAX_RPM}],
                    "description": "Target RPM for all stirrer channels: 0 (off) or 200-3000.",
                },
                "brightness": {"type": "integer", "minimum": 0, "maximum": 255,
                               "description": "Brightness for all light channels: 0 (off) to 255 (full, 5000 mW per source)."},
            },
            "required": ["rpm", "brightness"],
            "additionalProperties": False,
        },
        "annotations": {"title": "Set whole LF24 machine", "readOnlyHint": False,
                        "destructiveHint": False, "idempotentHint": True,
                        "openWorldHint": False},
    },
]

DISPATCH = {
    "get_status": tool_get_status,
    "get_device_guide": tool_get_device_guide,
    "scan_ports": tool_scan_ports,
    "select_port": tool_select_port,
    "get_stirrer": tool_get_stirrer,
    "set_stirrer": tool_set_stirrer,
    "get_lights": tool_get_lights,
    "set_lights": tool_set_lights,
    "set_channel": tool_set_channel,
    "apply_all": tool_apply_all,
}

INSTRUCTIONS = """\
LF24 parallel photochemical reactor connected on a serial port (default COM3, 115200 8N1).

Hardware layout:
- 6 blocks (1-6). Each block contains one magnetic stirrer board and one light control board.
- Both boards have 4 channels CH1-CH4. MCP uses CH1-CH4 everywhere; the stirrer board's raw protocol internally uses CH0-CH3 and the server converts (MCP CH1 = hardware CH0).
- The light board of block N is Modbus slave N; brightness registers are 0x0060-0x0063 (0-255).

Tool selection:
- Use get_device_guide for the full device topology, ranges, workflows, and tool descriptions.
- Use scan_ports to list serial ports and probe each for the LF24 (read-only).
- Use select_port to switch the active serial port for all subsequent calls in this server process; the selection resets to LF24_PORT on restart.
- Read current state with get_status, get_stirrer, or get_lights.
- Change one part with set_stirrer or set_lights; use "all" for every block/slave/channel.
- Use set_channel to change one channel's stirrer RPM and the same-numbered light channel brightness together on a block (light slave = block).
- Use apply_all to set the whole machine in one call (all stirrers + all lights).
- The set tools read back the device registers and return confirmation; if a device is offline they report the error.

Safety: changing stirrer RPM or light brightness has immediate physical effects. Confirm the target with the user when the requested value is ambiguous. Reads are safe at any time. Each light source is rated 5000 mW with 255-level brightness; register values are 0-255, where 0 is off and 255 is 5000 mW. The serial port is shared by both subsystems; do not access the port concurrently from another process while using these tools.
Stirrer RPM accepts 0 (off) or 200-3000; values in 1-199 and above 3000 are rejected.
The server enforces a 200 ms gap between consecutive serial commands.
"""


def _send(message: dict[str, Any]) -> None:
    data = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
    sys.stdout.buffer.write(data.encode("utf-8"))
    sys.stdout.buffer.flush()


def _reply(msg_id: Any, result: dict[str, Any]) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "result": result})


def _error(msg_id: Any, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}})


def handle(message: dict[str, Any]) -> None:
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}

    if method == "initialize":
        version = params.get("protocolVersion") or "2024-11-05"
        _reply(msg_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "lf24-mcp", "version": "1.0.0"},
            "instructions": INSTRUCTIONS,
        })
        return
    if method in ("notifications/initialized", "initialized"):
        return
    if method and method.startswith("notifications/"):
        return
    if method == "ping":
        _reply(msg_id, {})
        return
    if method == "tools/list":
        _reply(msg_id, {"tools": TOOLS})
        return
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        func = DISPATCH.get(name)
        if func is None:
            _reply(msg_id, {"content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                            "isError": True})
            return
        try:
            payload = func(args)
            text = json.dumps(payload, ensure_ascii=False, indent=2)
            _reply(msg_id, {"content": [{"type": "text", "text": text}]})
        except Exception as exc:  # noqa: BLE001
            _reply(msg_id, {"content": [{"type": "text", "text": f"Error: {exc}"}],
                            "isError": True})
        return
    if method == "resources/list":
        _reply(msg_id, {"resources": []})
        return
    if method == "prompts/list":
        _reply(msg_id, {"prompts": []})
        return
    if msg_id is not None:
        _error(msg_id, -32601, f"Method not found: {method}")


def main() -> int:
    for raw_line in sys.stdin.buffer:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            _error(None, -32700, f"Parse error: {exc}")
            continue
        if isinstance(message, dict):
            handle(message)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
