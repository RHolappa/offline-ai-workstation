#!/bin/bash
# Optional helper for an HTTPS service published on the tailnet at port 8443.
set -euo pipefail
umask 077

host=${TS_HOSTNAME:-workstation}
tailnet=${TS_TAILNET:-}
ip=${REMOTE_HOST:-}
if [[ -z "$tailnet" || -z "$ip" ]]; then
    echo "Set TS_TAILNET and REMOTE_HOST. Example: workstation and 100.64.0.10" >&2
    exit 1
fi
if [[ ! $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$ ]]; then
    echo "TS_HOSTNAME must be a short DNS label." >&2
    exit 1
fi
if [[ ! $tailnet =~ ^[A-Za-z0-9][A-Za-z0-9.-]+\.ts\.net$ ]]; then
    echo "TS_TAILNET must look like <your-tailnet>.ts.net." >&2
    exit 1
fi
if [[ ! $ip =~ ^100\.(6[4-9]|[7-9][0-9]|1[0-1][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
    echo "REMOTE_HOST must be a Tailscale IPv4 address in 100.64.0.0/10." >&2
    exit 1
fi
name="${host}.${tailnet}"
url="https://$name:8443/"
chrome="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
if [[ ! -x "$chrome" ]]; then
    echo "Google Chrome was not found in Applications."
    exit 1
fi

if ! /usr/bin/grep -Fxq "$ip" <<< "$(/usr/bin/dig +time=2 +tries=1 +short @100.100.100.100 "$name" A)"; then
    echo "Tailscale did not confirm the workstation address. Check the Tailscale connection."
    exit 1
fi
code=$(/usr/bin/curl -qsS --noproxy '*' --resolve "$name:8443:$ip" --max-time 10 -o /dev/null -w '%{http_code}' "$url")
if [[ "$code" != 200 ]]; then
    echo "The service replied HTTP $code. Check owner permissions."
    exit 1
fi
if [[ "${1-}" == --test ]]; then
    echo "The service responds through Tailscale. TLS check succeeded."
    exit 0
fi
echo "Opening the service in a separate Chrome window. Local DNS settings stay unchanged."
exec "$chrome" --user-data-dir="$HOME/Library/Application Support/offline-ai/Chrome" \
    --no-first-run --no-default-browser-check --incognito \
    --host-resolver-rules="MAP $name $ip" "$url"
