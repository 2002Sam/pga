#!/usr/bin/env bash
# Install a full PGA node in an already running ARM64 Debian/Ubuntu UTM guest.
set -euo pipefail

PORT="${PGA_PORT:-8000}"
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PGA_REPO="$(cd -- "$SCRIPT_DIR/../.." && pwd)"
PGA_DIR="${PGA_DIR:-$PGA_REPO}"

if [[ "$(id -u)" -eq 0 ]]; then
    echo "Run this script as the normal Linux user, not root." >&2
    exit 1
fi
if [[ "$(uname -m)" != "aarch64" ]]; then
    echo "This setup targets an ARM64 (aarch64) guest. Current architecture: $(uname -m)" >&2
    exit 1
fi
if ! command -v apt-get >/dev/null 2>&1; then
    echo "This setup requires an apt-based Debian or Ubuntu guest." >&2
    exit 1
fi
if [[ ! "$PORT" =~ ^[0-9]{1,5}$ ]] || (( 10#$PORT < 1 || 10#$PORT > 65535 )); then
    echo "PGA_PORT must be an integer from 1 to 65535." >&2
    exit 2
fi
if [[ ! -f "$PGA_DIR/install.sh" || ! -f "$PGA_DIR/pyproject.toml" ]]; then
    echo "PGA_DIR must contain this version of the PGA source." >&2
    exit 1
fi
cd "$PGA_DIR"
sudo apt-get update
sudo apt-get install -y ca-certificates curl git python3 python3-venv python3-pip postgresql postgresql-client libgomp1
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 12) else "Use Ubuntu 24.04 with Python 3.12 or newer.")'
sudo systemctl enable --now postgresql

if [[ ! -f .env ]]; then
    # The local PostgreSQL socket uses the guest user's OS identity (peer authentication).
    # No password to copy between devices, store in .env or recover after an interrupted install.
    guest_user="$(id -un)"
    [[ "$guest_user" =~ ^[a-z_][a-z0-9_-]{0,30}$ ]] || { echo "Use a standard Linux login name." >&2; exit 1; }
    db_name="pga_${guest_user}"
    if [[ "$(sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$guest_user'")" != 1 ]]; then
        sudo -u postgres createuser -- "$guest_user"
    fi
    if [[ "$(sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$db_name'")" != 1 ]]; then
        sudo -u postgres createdb -O "$guest_user" -- "$db_name"
    fi
    umask 077
    cat > .env <<EOF
PGA_DATABASE_URL=postgresql+psycopg:///$db_name
PGA_HOST=127.0.0.1
PGA_PORT=$PORT
PGA_LLM_PROVIDER=fake
EOF
fi

bash install.sh --database existing --port "$PORT"

exec .venv/bin/python scripts/network.py --transport iroh
