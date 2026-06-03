"""Smoke test: drive the suppa_mcp server over stdio with a real MCP handshake.

Spawns `python -m suppa_mcp`, performs initialize + tools/list, prints a summary,
then exits. Proves the server actually speaks MCP, not just that it hangs.
"""

import json
import subprocess
import sys
import time


def send(proc, obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()


def read_msg(proc, timeout=15.0):
    """Read one line-delimited JSON-RPC message with an id."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            time.sleep(0.05)
            continue
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" in msg or "result" in msg or "error" in msg:
            return msg
    raise TimeoutError("no response from server")


def main():
    proc = subprocess.Popen(
        [sys.executable, "-m", "suppa_mcp"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    try:
        send(proc, {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "smoke", "version": "0"},
            },
        })
        init = read_msg(proc)
        srv = init.get("result", {}).get("serverInfo", {})
        print(f"initialize OK -> server: {srv.get('name')} {srv.get('version', '')}".strip())

        send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tools = read_msg(proc).get("result", {}).get("tools", [])
        names = [t["name"] for t in tools]
        print(f"tools/list OK -> {len(names)} tools")
        has_migrate = "suppa_migrate_entities_from_v1" in names
        print(f"migration tool present: {has_migrate}")
        print("sample:", ", ".join(names[:5]))
        return 0 if (init.get("result") and names and has_migrate) else 1
    finally:
        proc.terminate()
        try:
            err = proc.stderr.read()
            if err and err.strip():
                print("--- stderr ---")
                print(err[:1500])
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
