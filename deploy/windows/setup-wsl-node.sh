#!/usr/bin/env bash
# Prepare and run the local PGA node from WSL's Linux filesystem.
set -euo pipefail

source_checkout="${1:-}"
port="${2:-}"
tailscale_exe="${3:-}"
action="${4:-setup}"
role="${5:-ask}"
invite_role="${6:-sync}"
[[ "$tailscale_exe" != - ]] || tailscale_exe=""
[[ "$action" =~ ^(setup|prepare|check|repair|versions)$ ]] || {
    echo "ACTION must be setup, prepare, check, repair, or versions." >&2
    exit 2
}
[[ -n "$source_checkout" && -n "$port" ]] || {
    echo "usage: setup-wsl-node.sh SOURCE_CHECKOUT PORT TAILSCALE_EXE ACTION" >&2
    exit 2
}
source_checkout="$(cd -- "$source_checkout" && pwd -P)"
target="$HOME/PGA/pga"

[[ "$port" =~ ^[0-9]{1,5}$ ]] && ((10#$port >= 1 && 10#$port <= 65535)) || {
    echo "Invalid PGA port." >&2
    exit 2
}
[[ -f "$source_checkout/pyproject.toml" && -f "$source_checkout/deploy/linux/install-linux.sh" ]] || {
    echo "Source checkout is incomplete: $source_checkout" >&2
    exit 1
}
[[ "$(id -u)" != 0 ]] || { echo "Run this as the ordinary WSL user." >&2; exit 1; }

if [[ "$action" == check ]]; then
    target="$HOME/PGA/pga"
    if [[ ! -f "$target/pyproject.toml" || ! -x "$target/.venv/bin/python" ]]; then
        printf 'WSL_PGA_PREPARED=false\nPGA_SERVICE_ACTIVE=false\nPGA_HEALTH=false\nPGA_MOBILE=false\n'
        printf '{"available":false,"pair_ready":false}\n'
        exit 0
    fi
    cd -- "$target"
    if systemctl --user is-active --quiet pga.service; then service_active=true; else service_active=false; fi
    if [[ "$service_active" == true ]] && curl --noproxy '*' -fsS --max-time 4 "http://127.0.0.1:$port/healthz" >/dev/null 2>&1; then health=true; else health=false; fi
    if [[ "$service_active" == true ]] && curl --noproxy '*' -fsS --max-time 4 "http://127.0.0.1:$port/mobile/" >/dev/null 2>&1 \
        && curl --noproxy '*' -fsS --max-time 4 "http://127.0.0.1:$port/mobile/mobile.webmanifest" >/dev/null 2>&1; then mobile=true; else mobile=false; fi
    if [[ -f scripts/agent_setup.py ]] && env PYTHONPATH="$target/src${PYTHONPATH:+:$PYTHONPATH}" .venv/bin/python scripts/agent_setup.py --check >/dev/null 2>&1; then
        agent_runtime=true
    else
        agent_runtime=false
    fi
    printf 'WSL_PGA_PREPARED=true\nPGA_SERVICE_ACTIVE=%s\nPGA_HEALTH=%s\nPGA_MOBILE=%s\nAGENT_RUNTIME_READY=%s\n' \
        "$service_active" "$health" "$mobile" "$agent_runtime"
    if [[ -f scripts/mesh_preflight.py ]]; then
        env PYTHONPATH="$target/src${PYTHONPATH:+:$PYTHONPATH}" .venv/bin/python scripts/mesh_preflight.py --root "$target" || true
    else
        printf '{"available":false,"pair_ready":false}\n'
    fi
    if [[ "$health" == true ]] && curl --noproxy '*' -fsS --max-time 4 "http://127.0.0.1:$port/v1/mesh/status" 2>/dev/null \
        | .venv/bin/python -c 'import json,sys; d=json.load(sys.stdin); print(json.dumps({"mesh_status_available":True,"peer_count":len(d.get("peers",[])),"error_count":len(d.get("errors",[]))},separators=(",",":")))'; then
        :
    else
        printf '{"mesh_status_available":false,"peer_count":0,"error_count":0}\n'
    fi
    exit 0
fi

if [[ "$action" == repair || "$action" == versions ]]; then
    target="$HOME/PGA/pga"
    [[ -f "$target/pyproject.toml" && -x "$target/.venv/bin/python" && -f "$target/scripts/agent_setup.py" ]] || {
        echo "PGA runtime diagnostic module is not installed. Run prepare first." >&2
        exit 1
    }
    cd -- "$target"
    if [[ "$action" == repair ]]; then
        exec env PYTHONPATH="$target/src${PYTHONPATH:+:$PYTHONPATH}" .venv/bin/python scripts/agent_setup.py --repair
    fi
    exec env PYTHONPATH="$target/src${PYTHONPATH:+:$PYTHONPATH}" .venv/bin/python scripts/agent_setup.py --version
fi

# Explicit Prepare adds only missing diagnostic tools to older active checkouts.
# Existing files with different bytes may be customized, so preserve them for review.
if [[ "$action" == prepare && -d "$target" ]]; then
    [[ -f "$source_checkout/scripts/prepare_wsl_tools.py" ]] || {
        echo "Source bundle is missing the WSL helper updater." >&2
        exit 1
    }
    if python3 "$source_checkout/scripts/prepare_wsl_tools.py" --source "$source_checkout" --target "$target"; then
        :
    else
        status=$?
        if (( status == 2 )); then
            echo "A differing helper file was preserved. Review it before rerunning Prepare." >&2
        fi
        exit "$status"
    fi
fi

active_pid="$(systemctl --user show pga.service -p MainPID --value 2>/dev/null || true)"
active_root=""
if [[ "$active_pid" =~ ^[1-9][0-9]*$ && -e "/proc/$active_pid/cwd" ]]; then
    active_root="$(readlink -f "/proc/$active_pid/cwd" 2>/dev/null || true)"
fi
if [[ -n "$active_root" && "$active_root" != "$target" ]]; then
    echo "An active PGA service already uses $active_root." >&2
    echo "Stopped here without creating another checkout. Preserve and inspect that installation first." >&2
    exit 1
fi

if [[ -n "$active_root" && "$active_root" == "$target" && ! -x "$target/.venv/bin/python" ]]; then
    echo "PGA is active at $target but its virtual environment is missing." >&2
    echo "Stopped without changing the running checkout." >&2
    exit 1
fi

for candidate in "$HOME/pga" "$HOME/Documents/PGA/pga"; do
    if [[ "$candidate" != "$target" && -f "$candidate/pyproject.toml" ]]; then
        echo "Another PGA source checkout exists at $candidate." >&2
        echo "Stopped here rather than creating a second installation." >&2
        exit 1
    fi
done

if [[ -e "$target" ]]; then
    [[ -f "$target/pyproject.toml" ]] || {
        echo "The expected checkout path exists but is not a PGA source tree: $target" >&2
        exit 1
    }
    checkout="$target"
    echo "Using existing Linux checkout: $checkout"
else
    mkdir -p "$HOME/PGA"
    temporary="$(mktemp -d "$HOME/PGA/.pga-stage.XXXXXXXX")"
    cleanup() { rm -rf -- "$temporary"; }
    trap cleanup EXIT
    tar -C "$source_checkout" \
        --exclude=.env --exclude=.venv --exclude=mesh.yaml --exclude=.mesh.yaml.join --exclude=mesh.iroh.yaml --exclude=.mesh.iroh.yaml'*' \
        --exclude=.pga-install --exclude=.git --exclude=agents.yaml --exclude=models.yaml --exclude=logs --exclude=uploads \
        --exclude=workspaces --exclude=state --exclude=notes \
        -cf - . | tar -C "$temporary" -xf -
    [[ -f "$temporary/pyproject.toml" ]] || { echo "Copied source is incomplete." >&2; exit 1; }
    mv -T -- "$temporary" "$target"
    trap - EXIT
    checkout="$target"
    echo "Created Linux-native checkout: $checkout"
fi
cd -- "$checkout"
if [[ ! -f "$checkout/src/pga/mesh/pairing.py" || ! -f "$checkout/src/pga/mesh/setup.py" ]]; then
    echo "This Linux checkout predates PGA mesh pairing. Update its PGA application source and migrations to this release before pairing: $checkout" >&2
    [[ "$action" != setup ]] || exit 1
fi
run_mesh_wizard() {
    # Use the wizard shipped with this launcher, and the selected runtime's
    # code, configuration, and database. The existing checkout can be customized.
    local args=(--transport iroh)
    if [[ -n "$tailscale_exe" ]]; then
        args=(--transport tailscale --tailscale "$tailscale_exe")
    else
        "$checkout/.venv/bin/python" "$source_checkout/scripts/install_iroh_runtime.py" "$source_checkout" "$checkout"
    fi
    [[ "$role" == ask ]] || args+=(--role "$role")
    args+=(--invite-role "$invite_role")
    env PYTHONPATH="$checkout/src${PYTHONPATH:+:$PYTHONPATH}" "$checkout/.venv/bin/python" \
        "$source_checkout/scripts/network.py" --installed-checkout "$checkout" "${args[@]}"
}
if [[ "$active_root" == "$checkout" ]] && systemctl --user is-active --quiet pga.service; then
    if [[ "$action" == setup ]]; then
        run_mesh_wizard
        exit 0
    fi
    if [[ "$action" == prepare ]]; then
        echo "PGA service is already active at this checkout; left the runtime and running service unchanged."
        exit 0
    fi
fi

python_bin=""
if [[ -x "$checkout/.venv/bin/python" ]] &&
    "$checkout/.venv/bin/python" -c 'import sys; raise SystemExit(sys.version_info < (3,11))'; then
    python_bin="$checkout/.venv/bin/python"
elif [[ -x "$checkout/.venv/bin/python" ]]; then
    echo "Existing .venv uses Python below 3.11. It was preserved. Inspect this checkout before continuing." >&2
    exit 1
fi

if [[ -z "$python_bin" ]]; then
    if command -v python3.12 >/dev/null 2>&1 &&
        python3.12 -c 'import sys, venv, ensurepip; raise SystemExit(sys.version_info < (3,12))' 2>/dev/null; then
        python_bin="$(command -v python3.12)"
    else
        uv="$HOME/.local/bin/uv"
        if ! command -v uv >/dev/null 2>&1 && [[ ! -x "$uv" ]]; then
            command -v curl >/dev/null 2>&1 || { echo "curl is required to install user-scoped uv." >&2; exit 1; }
            temporary_installer="$(mktemp -d)"
            trap 'rm -rf -- "$temporary_installer"' EXIT
            curl --proto '=https' --proto-redir '=https' -fsSL \
                https://astral.sh/uv/install.sh -o "$temporary_installer/install-uv.sh"
            UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 \
                sh "$temporary_installer/install-uv.sh"
            rm -rf -- "$temporary_installer"
            trap - EXIT
        fi
        [[ -x "$uv" ]] || uv="$(command -v uv)"
        export UV_PYTHON_INSTALL_DIR="$HOME/.local/share/uv/python"
        "$uv" python install 3.12
        python_bin="$(UV_PYTHON_PREFERENCE=only-managed "$uv" python find 3.12)"
        "$python_bin" -c 'import sys, venv, ensurepip; raise SystemExit(sys.version_info < (3,12))'
        echo "Using user-managed Python: $python_bin"
    fi
fi

# A virtual environment can exist after an interrupted install, before systemd is ready.
if [[ "$action" == prepare ]]; then
    PGA_PYTHON="$python_bin" bash "$checkout/deploy/linux/install-linux.sh" \
        --headless --port "$port" --install-clis
    echo "PGA runtime prepared. Mesh pairing and Tailscale Serve were not changed."
    exit 0
fi

PGA_PYTHON="$python_bin" bash "$checkout/deploy/linux/install-linux.sh" \
    --headless --port "$port" --install-clis

run_mesh_wizard
