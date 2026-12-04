#!/usr/bin/env bash
# Run on the chosen public gateway, from an extracted PGA release.
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ ! -e .env ]]; then
    read -r -p 'DNS name pointing to this gateway: ' domain
    [[ "$domain" =~ ^[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?(\.[a-zA-Z0-9]([a-zA-Z0-9-]*[a-zA-Z0-9])?)+$ ]] || { echo 'Invalid DNS name.' >&2; exit 2; }
    read -r -s -p 'Choose a strong Safari password for user owner: ' password
    echo
    [[ ${#password} -ge 12 ]] || { echo 'Use at least 12 characters.' >&2; exit 2; }
    hash="$(printf '%s' "$password" | docker run --rm -i caddy:2-alpine caddy hash-password)"
    unset password
    [[ "$hash" == '$2'* ]] || { echo 'Caddy password hashing failed.' >&2; exit 1; }
    (umask 077; set -o noclobber; printf "PGA_GATEWAY_DOMAIN=%s\nPGA_GATEWAY_PASSWORD_HASH='%s'\n" "$domain" "$hash" > .env)
fi
docker compose build gateway
docker compose run --rm --no-deps gateway pair
docker compose up -d
domain="$(sed -n 's/^PGA_GATEWAY_DOMAIN=//p' .env)"
printf 'iPhone Safari: https://%s/mobile/ (user: owner)\n' "$domain"
