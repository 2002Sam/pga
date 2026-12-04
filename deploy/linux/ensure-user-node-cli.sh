#!/usr/bin/env bash
# Install Linux Node/npm and PGA agent CLIs without touching Windows npm state.
set -euo pipefail

[[ "$(uname -s)" == Linux ]] || { echo "This helper is for Linux/WSL." >&2; exit 1; }
command -v curl >/dev/null && command -v tar >/dev/null && command -v sha256sum >/dev/null || {
    echo "curl, tar, and sha256sum are required." >&2; exit 1;
}

tools="$HOME/.local/share/pga-tools"
mkdir -p "$tools" "$HOME/.local/bin" "$HOME/.cache/pga-tools/npm" "$HOME/.local/share/pga-tools/npm"
linux_path="$HOME/.local/bin:$HOME/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
node_bin=""
# Sanitize Windows npm settings before even probing a native npm executable.
unset NPM_CONFIG_PREFIX NPM_CONFIG_CACHE NPM_CONFIG_USERCONFIG NPM_CONFIG_GLOBALCONFIG NPM_CONFIG_REGISTRY
unset npm_config_prefix npm_config_cache npm_config_userconfig npm_config_globalconfig npm_config_registry
export npm_config_userconfig=/dev/null
export npm_config_cache="$HOME/.cache/pga-tools/npm"

# Accept only a working Linux Node + npm from ordinary Linux locations. This
# excludes WSL-inherited Windows node.exe/npm.cmd and Windows npm configuration.
PATH="$linux_path" command -v node >/dev/null 2>&1 && PATH="$linux_path" command -v npm >/dev/null 2>&1 && {
    candidate="$(PATH="$linux_path" command -v node)"
    if [[ "$candidate" != /mnt/* ]] && PATH="$linux_path" node -e 'process.exit(process.platform === "linux" && Number(process.versions.node.split(".")[0]) >= 22 ? 0 : 1)' >/dev/null 2>&1 && \
       env PATH="$linux_path" npm_config_userconfig=/dev/null npm_config_cache="$HOME/.cache/pga-tools/npm" npm --version >/dev/null 2>&1; then
        node_bin="$(dirname "$(readlink -f "$candidate")")"
    fi
}

if [[ -z "$node_bin" ]]; then
    case "$(uname -m)" in
        x86_64|amd64) arch=x64 ;;
        aarch64|arm64) arch=arm64 ;;
        *) echo "Unsupported Linux CPU architecture: $(uname -m)" >&2; exit 1 ;;
    esac
    tmp="$(mktemp -d "$tools/.node-download.XXXXXXXX")"
    trap 'rm -rf -- "$tmp"' EXIT
    curl --proto '=https' --proto-redir '=https' -fsSL https://nodejs.org/dist/index.tab -o "$tmp/index.tab"
    version="$(awk -F '\t' 'NR > 1 && $10 != "" && $10 != "-" { print $1; exit }' "$tmp/index.tab")"
    [[ "$version" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "Could not determine the current Node LTS release." >&2; exit 1; }
    archive="node-${version}-linux-${arch}.tar.xz"
    curl --proto '=https' --proto-redir '=https' -fsSL "https://nodejs.org/dist/${version}/${archive}" -o "$tmp/$archive"
    curl --proto '=https' --proto-redir '=https' -fsSL "https://nodejs.org/dist/${version}/SHASUMS256.txt" -o "$tmp/SHASUMS256.txt"
    expected="$(awk -v file="$archive" '$2 == file { print $1; exit }' "$tmp/SHASUMS256.txt")"
    [[ "$expected" =~ ^[[:xdigit:]]{64}$ ]] || { echo "Official Node checksum entry was missing." >&2; exit 1; }
    printf '%s  %s\n' "$expected" "$tmp/$archive" | sha256sum --check --status || {
        echo "Node archive did not match the official SHASUMS256.txt." >&2; exit 1;
    }
    tar -xJf "$tmp/$archive" -C "$tmp"
    versioned="$tools/node-${version}-linux-${arch}"
    if [[ ! -x "$versioned/bin/node" ]]; then
        mv -- "$tmp/node-${version}-linux-${arch}" "$versioned"
    fi
    link_tmp="$tools/.node-link.$$"
    ln -s "$versioned" "$link_tmp"
    mv -Tf "$link_tmp" "$tools/node"
    node_bin="$tools/node/bin"
    rm -rf -- "$tmp"
    trap - EXIT
    echo "Installed Node ${version} under $versioned (official SHA256 verified)."
fi

export PATH="$node_bin:$tools/npm/bin:$HOME/.local/bin:$HOME/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
# Pin global installs to this Linux user's PGA tools directory.
export npm_config_prefix="$tools/npm"
node -e 'if (process.platform !== "linux" || Number(process.versions.node.split(".")[0]) < 22) process.exit(1)'
npm --version >/dev/null
npm install --global @anthropic-ai/claude-code @openai/codex @google/gemini-cli

# Persist the runtime and CLI paths for later systemd user service launches.
if [[ "${1:-}" == "--no-service" ]]; then
    echo "CLI runtime installed. --no-service requested; left the PGA systemd service configuration untouched."
    exit 0
fi
if [[ "$(id -u)" == 0 ]]; then
    # Root installations use a system unit. write_launcher() includes this
    # account's tools paths directly, so no per-user systemd drop-in applies.
    echo "CLI runtime installed for the root-managed PGA service; launcher PATH includes it."
    exit 0
fi
dropdir="$HOME/.config/systemd/user/pga.service.d"
dropin="$dropdir/90-pga-user-cli-path.conf"
mkdir -p "$dropdir"
content='[Service]
Environment="PATH=%h/.local/share/pga-tools/node/bin:%h/.local/share/pga-tools/npm/bin:%h/.local/bin:%h/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"'
if [[ -e "$dropin" ]] && [[ "$(cat "$dropin")" != "$content" ]]; then
    echo "Preserving existing service drop-in: $dropin" >&2
    echo "Add %h/.local/share/pga-tools/node/bin and %h/.local/share/pga-tools/npm/bin to its PATH." >&2
    exit 1
fi
if [[ ! -e "$dropin" ]]; then
    printf '%s\n' "$content" > "$dropin"
    chmod 600 "$dropin"
fi
systemctl --user daemon-reload
echo "PGA CLI runtime and service PATH are configured for this Linux user. The running service was left undisturbed."
echo "The managed launcher uses this PATH on its next start; restart PGA when it is idle to update its current process."
