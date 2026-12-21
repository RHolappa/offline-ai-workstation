#!/bin/bash
# Optional macOS helper that adds a Tailscale resolver for TS_TAILNET.
set -euo pipefail

host=${TS_HOSTNAME:-workstation}
domain=${TS_TAILNET:-}
expected=${REMOTE_HOST:-}
if [[ -z "$domain" || -z "$expected" ]]; then
    echo "Set TS_TAILNET and REMOTE_HOST. Example tailnet: <your-tailnet>.ts.net" >&2
    exit 1
fi
if [[ ! $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$ ]]; then
    echo "TS_HOSTNAME must be a short DNS label." >&2
    exit 1
fi
if [[ ! $domain =~ ^[A-Za-z0-9][A-Za-z0-9.-]+\.ts\.net$ ]]; then
    echo "TS_TAILNET must look like <your-tailnet>.ts.net." >&2
    exit 1
fi
if [[ ! $expected =~ ^100\.(6[4-9]|[7-9][0-9]|1[0-1][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
    echo "REMOTE_HOST must be a Tailscale IPv4 address in 100.64.0.0/10." >&2
    exit 1
fi
name="${host}.${domain}"
file="/etc/resolver/$domain"
resolver=100.100.100.100

if ! /usr/bin/grep -Fxq "$expected" <<< "$(/usr/bin/dig +time=2 +tries=1 +short @"$resolver" "$name" A)"; then
    echo "Tailscale did not confirm the workstation address. Check the Tailscale connection."
    exit 1
fi

if [[ -L "$file" || -e "$file" ]]; then
    if [[ -L "$file" || ! -f "$file" || "$(<"$file")" != "nameserver $resolver" ]]; then
        echo "File $file has a different setting. Leaving it unchanged."
        exit 1
    fi
else
    echo "Adding Tailscale as the resolver for $domain only."
    echo "Enter the Mac administrator password at the sudo prompt. Characters are hidden."
    if [[ ! -d /etc/resolver ]]; then
        /usr/bin/sudo /bin/mkdir -m 755 /etc/resolver
    fi
    /usr/bin/sudo /bin/sh -c "set -Ce; umask 022; printf 'nameserver 100.100.100.100\n' > /etc/resolver/${domain}"
fi

for _ in {1..15}; do
    if /usr/bin/grep -Fq "ip_address: $expected" <<< "$(/usr/bin/dscacheutil -q host -a name "$name")"; then
        code=$(/usr/bin/curl -qsS --noproxy '*' --max-time 8 -o /dev/null -w '%{http_code}' "https://$name:8443/")
        if [[ "$code" == 200 ]]; then
            echo "The workstation responds. Open https://$name:8443/ in the browser."
            exit 0
        fi
        echo "Name lookup works. The service replied HTTP $code."
        exit 1
    fi
    /bin/sleep 1
done
echo "The resolver setting is in place, but macOS does not resolve the name yet."
exit 1
