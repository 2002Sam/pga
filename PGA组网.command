#!/usr/bin/env bash
set -eu
# Keep the private address and invitation visible in a Finder-launched terminal.
trap 'if [[ -t 0 ]]; then read -r -p "按回车关闭窗口 " _ || true; fi' EXIT
cd -- "$(dirname -- "$0")"
if [[ ! -x .venv/bin/python ]] || ! launchctl print "gui/$(id -u)/local.pga.agent" >/dev/null 2>&1; then
    bash install.sh
fi
.venv/bin/python scripts/network.py "$@"
