#!/usr/bin/env python3
"""Read-only MCP smoke test for the LF24 server (spawns server.py over stdio)."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys


def main() -> int:
    here = pathlib.Path(__file__).resolve().parent
    proc = subprocess.Popen(
        [sys.executable, "-u", str(here / "server.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", cwd=str(here),
    )

    def send(message: dict) -> None:
        proc.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def recv() -> dict:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError("MCP server closed stdout")
        return json.loads(line)

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2026-07-28", "capabilities": {},
                         "clientInfo": {"name": "lf24-smoke-test", "version": "1.0"}}})
        init = recv()["result"]
        print("server:", init["serverInfo"])
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = [t["name"] for t in recv()["result"]["tools"]]
        print("tools:", tools)
        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
              "params": {"name": "get_status", "arguments": {}}})
        result = recv()["result"]
        if result.get("isError"):
            print("get_status error:", result["content"][0]["text"])
            return 1
        print("get_status: OK")
        print(result["content"][0]["text"][:600])
        return 0
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        err = proc.stderr.read()
        if err:
            print("stderr:", err)


if __name__ == "__main__":
    raise SystemExit(main())
