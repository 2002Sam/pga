#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
if [[ ! -f relay.toml ]]; then
    read -r -p 'DNS name pointing at this relay: ' domain
    [[ "$domain" =~ ^[a-zA-Z0-9-]+(\.[a-zA-Z0-9-]+)+$ ]] || { echo 'Invalid DNS name.' >&2; exit 2; }
    read -r -p 'Email for the TLS certificate: ' email
    [[ "$email" =~ ^[[:alnum:].+_%-]+@[[:alnum:].-]+\.[[:alpha:]]+$ ]] || { echo 'Invalid email.' >&2; exit 2; }
    read -r -a devices -p 'Allowed PGA endpoint public keys (space-separated): '
    (( ${#devices[@]} > 0 )) || { echo 'Provide at least one PGA endpoint public key.' >&2; exit 2; }
    for key in "${devices[@]}"; do
        [[ "$key" =~ ^[a-f0-9]{64}$ ]] || { echo 'Invalid endpoint public key.' >&2; exit 2; }
    done
    (
        umask 077
        set -o noclobber
        {
            printf 'http_bind_addr = "0.0.0.0:8080"\nenable_metrics = false\naccess.allowlist = [\n'
            printf '  "%s",\n' "${devices[@]}"
            printf ']\n[tls]\nhttps_bind_addr = "0.0.0.0:8443"\ncert_mode = "LetsEncrypt"\ncert_dir = "/certs"\n'
            printf 'hostname = ["%s"]\ncontact = "%s"\n' "$domain" "$email"
        } > relay.toml
    )
fi
docker compose up -d
