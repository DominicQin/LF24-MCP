#!/usr/bin/env python3
"""Prepare the LF24 MCP bundle on this machine.

Run from the repository root:
    python install.py --port COM3

It rewrites cordis.patch.yml with absolute paths and the selected serial port,
checks that pyserial is importable, and prints a generic MCP client config.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys


def yaml_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default="COM3",
                        help="Serial port (default: COM3; on Linux/macOS e.g. /dev/ttyUSB0)")
    parser.add_argument("--baud", type=int, default=115200,
                        help="Serial baud rate (default: 115200)")
    args = parser.parse_args()

    here = pathlib.Path(__file__).resolve().parent
    server = here / "server.py"
    if not server.exists():
        print(f"ERROR: server.py not found in {here}", file=sys.stderr)
        return 1

    try:
        import serial  # noqa: F401
    except ImportError:
        print("ERROR: pyserial is not installed. Run: python -m pip install -r requirements.txt",
              file=sys.stderr)
        return 1

    python = sys.executable or "python"
    patch = f"""- insert:
    - id: lf24-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: lf24
        transport: stdio
        command: {yaml_quote(python)}
        args:
          - '-u'
          - {yaml_quote(str(server))}
        cwd: {yaml_quote(str(here))}
        env:
          LF24_PORT: {yaml_quote(args.port)}
          LF24_BAUD: {yaml_quote(str(args.baud))}
        failOnStartupError: true
        startupTimeoutMs: 20000
        toolCallTimeoutMs: 30000
"""
    (here / "cordis.patch.yml").write_text(patch, encoding="utf-8")

    print("Updated:", here / "cordis.patch.yml")
    print("Python :", python)
    print("Server :", server)
    print("Port   :", args.port, "at", args.baud, "baud")
    print()
    print("Generic MCP client configuration:")
    print(json.dumps({
        "mcpServers": {
            "lf24": {
                "command": python,
                "args": ["-u", str(server)],
                "env": {"LF24_PORT": args.port, "LF24_BAUD": str(args.baud)},
            }
        }
    }, ensure_ascii=False, indent=2))
    print()
    print("DSH bundle directory:", here)
    print("DSH: Plugins > Add plugin, or plugin_manager install_bundle with this directory.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
