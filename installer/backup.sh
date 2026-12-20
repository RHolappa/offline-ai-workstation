#!/bin/bash
set -euo pipefail
mount=${1:?Pass the mount point of a separate backup disk}
if [[ $EUID != 0 || ! -d $mount ]] || ! mountpoint -q "$mount"; then
    echo 'Missing external mount or sudo.'
    exit 1
fi
repo="$mount/restic"
[[ -f $repo/config ]] || { echo 'Initialize the separate repository first.'; exit 1; }
cd /srv/ai/stack
running=$(docker compose --profile online ps --services --status running)
active=()
if [[ -n $running ]]; then mapfile -t active <<< "$running"; fi
restart() {
    if ((${#active[@]})); then docker compose --profile online start "${active[@]}"; fi
}
if ((${#active[@]})); then
    trap restart EXIT
    docker compose --profile online stop "${active[@]}"
fi
restic -r "$repo" backup /srv/ai/{data,docs,stack,records,notes,inbox,agent} \
    --exclude /srv/ai/agent/venv --exclude /srv/ai/data/webui/cache
