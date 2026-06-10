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
        by_name = {t["name"]: t for t in tools}
        read_ok = (by_name.get("suppa_get_task", {}).get("annotations") or {}).get("readOnlyHint") is True
        destr_ok = (by_name.get("suppa_delete_record", {}).get("annotations") or {}).get("destructiveHint") is True
        print(f"annotations over protocol: read-only={read_ok} destructive={destr_ok}")

        # Server instructions must reach the client, and parameter descriptions
        # must land in the inputSchema the model reads at call time.
        instr_ok = "APPROVAL GATES" in (init.get("result", {}).get("instructions") or "")
        sr = by_name.get("suppa_search_records", {})
        param_ok = "JSON array of filters" in (
            sr.get("inputSchema", {}).get("properties", {}).get("filters_json", {}).get("description", ""))
        print(f"instructions over protocol: {instr_ok}; param descriptions: {param_ok}")

        send(proc, {"jsonrpc": "2.0", "id": 3, "method": "prompts/list", "params": {}})
        prompts = [p["name"] for p in read_msg(proc).get("result", {}).get("prompts", [])]
        prompts_ok = {"plan_my_day", "build_entity", "migrate_from_v1"} <= set(prompts)
        print(f"prompts over protocol: {prompts} -> {prompts_ok}")

        print("sample:", ", ".join(names[:5]))
        return 0 if (init.get("result") and names and has_migrate and read_ok and destr_ok
                     and instr_ok and param_ok and prompts_ok) else 1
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
