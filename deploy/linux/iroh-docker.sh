#!/usr/bin/env bash
# Pair a PGA Compose node from its host, preserving the running container's volumes.
set -euo pipefail
cd -- "$(dirname -- "$0")"
compose=(docker compose -f docker-compose.yml)
wizard=(python scripts/network.py --container --transport iroh)
rc=0
"${compose[@]}" exec pga "${wizard[@]}" "$@" || rc=$?
case "$rc" in
    0) exit 0 ;;
    75|76) ;;
    *) exit "$rc" ;;
esac
"${compose[@]}" restart pga
for ((attempt=0; attempt<90; attempt++)); do
    if "${compose[@]}" exec -T pga python -c 'import json,os,urllib.request as u; d=json.load(u.build_opener(u.ProxyHandler({})).open("http://127.0.0.1:"+os.environ["PGA_PORT"]+"/v1/mesh/status",timeout=2)); assert d.get("iroh_endpoint_id")' >/dev/null 2>&1; then
        if [[ "$rc" == 75 ]]; then
            exec "${compose[@]}" exec pga "${wizard[@]}" "$@" --role create
        fi
        exec "${compose[@]}" exec -T pga "${wizard[@]}" --status
    fi
    sleep 2
done
echo 'PGA did not report its iroh endpoint after the container restart.' >&2
exit 1
