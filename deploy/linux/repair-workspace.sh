#!/usr/bin/env bash
# Run as the PGA service user, in the installed PGA directory.
set -euo pipefail
if [[ $# != 1 ]]; then
    echo "Usage: bash repair-workspace.sh 'paired initiating device name or full endpoint ID'" >&2
    exit 2
fi
python=.venv/bin/python
[[ -x "$python" ]] || python=python3
export PATH="$HOME/.local/share/pga-tools/node/bin:$HOME/.local/share/pga-tools/npm/bin:$PATH"
# Validate the live identity and peer before changing this installation.
peer_id=$("$python" - "$1" <<'PY'
import asyncio, sys
from pga.mesh.iroh_pair import load
from pga.mesh.iroh_runtime import operator_command
state = load()
status = asyncio.run(operator_command({"action": "status"}))
peers = [p for p in state.peers if p.role == "sync" and sys.argv[1] in (p.node_name, p.endpoint_id)]
if status["id"] != state.endpoint_id or len(peers) != 1 or "iroh://" + peers[0].endpoint_id not in status["peers"]:
    sys.exit("Run inside the active PGA installation with the exact name or ID of one paired computer.")
print(peers[0].endpoint_id)
PY
)
worker_version() {
    "$python" - <<'PY'
from pga.agents.pool import load
from pga.mesh.workspace import workspace_binary
import subprocess
exe = workspace_binary(load()["agents"].get("codex", {}).get("command"))
if not exe:
    raise SystemExit(1)
subprocess.run([exe, "exec-server", "--help"], stdout=subprocess.DEVNULL, check=True)
subprocess.run([exe, "--version"], check=True)
PY
}
if [[ "$(worker_version 2>/dev/null || true)" != "codex-cli 0.172.0" ]]; then
    if [[ -n "${PGA_WORKSPACE_CODEX:-}" ]]; then
        echo "PGA_WORKSPACE_CODEX selects another binary. Point it to a working Codex 0.172.0 executable." >&2
        exit 1
    fi
    command -v npm >/dev/null || { echo "Install Linux Node.js and npm for the PGA service user first." >&2; exit 1; }
    npm install --prefix "$HOME/.local/share/pga-tools/workspace-codex" @openai/codex@0.172.0
fi
[[ "$(worker_version)" == "codex-cli 0.172.0" ]] || { echo "Workspace CLI validation failed." >&2; exit 1; }
"$python" - "$peer_id" <<'PY'
import asyncio, json, os, sys
from pga.agents.adapters import cli_env
from pga.agents.pool import load, ROOT
from pga.mesh.workspace import workspace_binary

async def probe():
    root = ROOT.parent / "device-workspaces" / sys.argv[1]
    root.mkdir(parents=True, exist_ok=True)
    exe = workspace_binary(load()["agents"].get("codex", {}).get("command"))
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "LANG", "TMPDIR", "SHELL") if k in os.environ}
    proc = await asyncio.create_subprocess_exec(exe, "exec-server", "--listen", "stdio",
        cwd=root, env=cli_env(exe, base=env), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    try:
        request = {"id": 1, "method": "initialize", "params": {"clientName": "pga", "clientVersion": "1"}}
        proc.stdin.write(json.dumps(request).encode() + b"\n")
        await proc.stdin.drain()
        reply = json.loads(await asyncio.wait_for(proc.stdout.readline(), 10))
        if not reply.get("result", {}).get("environmentInfo", {}).get("cwd"):
            sys.exit("exec-server did not return its working directory.")
    finally:
        proc.stdin.close()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

asyncio.run(probe())
PY
"$python" -m pga.mesh.workspace allow "$peer_id"
echo "工作区 Codex 已验证，并已授权指定设备。请在发起端重试。"
