#!/bin/bash
# Update Open WebUI from an image archive exported on a connected computer
# (docker image save of ai-usb/webui:VERSION, linux/amd64). See docs/ubuntu-install.md.
# Usage: sudo bash update-webui.sh webui.tar SHA256 VERSION
# Keeps the old image as ai-usb/webui:before-VERSION and a data backup in
# /srv/ai/backup; restores both if the new version does not come up.
set -euo pipefail
tar=${1:?image archive}; sum=${2:?sha256 of archive}; version=${3:?version, e.g. 0.14.3}
die() { echo "$*" >&2; exit 1; }
[[ $EUID = 0 ]] || die 'Run with sudo.'
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Bad version: $version"
tag=ai-usb/webui:$version
keep=ai-usb/webui:before-$version
stack=/srv/ai/stack
data=/srv/ai/data
stamp=$(date +%Y%m%d-%H%M%S)
backup=/srv/ai/backup/webui-$stamp.tar

echo "$sum  $tar" | sha256sum -c --quiet - || die 'Archive checksum does not match.'
python3 -I - "$tar" "$tag" <<'EOF' || die 'Unexpected image archive.'
import json, sys, tarfile
with tarfile.open(sys.argv[1], 'r:') as archive:
    records = json.load(archive.extractfile('manifest.json'))
    config = json.loads(archive.extractfile(records[0]['Config']).read())
tags = set(records[0].get('RepoTags') or [])
assert len(records) == 1 and {sys.argv[2], 'docker.io/' + sys.argv[2]} & tags, tags
assert (config['os'], config['architecture']) == ('linux', 'amd64')
EOF

running() {
    curl -fsS -m 3 http://127.0.0.1:3000/api/version 2>/dev/null |
        python3 -I -c 'import json, sys; print(json.load(sys.stdin)["version"])' 2>/dev/null
}
current=$(running) || die 'Open WebUI is not answering now. Fix that before updating.'
[[ $current != "$version" ]] || { echo "Already $version."; exit 0; }
cuda() {
    docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$1" |
        grep -c '^USE_CUDA_DOCKER=true' || true
}

docker load -i "$tar"
[[ $(cuda "$tag") = $(cuda ai-usb/webui:offline) ]] || die 'Image variant (CUDA) differs from the current one.'
docker tag ai-usb/webui:offline "$keep"

wait_for() {
    local now
    for _ in $(seq 120); do
        now=$(running) && [[ $now = "$1" ]] && return
        sleep 5
    done
    return 1
}

cd "$stack"
trap 'docker compose start open-webui' ERR
docker compose stop open-webui
install -d -m 700 /srv/ai/backup
tar -C "$data" -cf "$backup" --exclude=webui/cache webui
chmod 600 "$backup"
echo "Backup: $backup (old image $keep, version $current)"

# Unpacking over the failed version's files would keep its SQLite WAL, and the
# restored database would replay it. Swap in a fresh directory instead.
restore_data() {
    local fresh=$data/.webui-restore-$stamp
    mkdir -m 700 "$fresh" && tar -C "$fresh" -xf "$backup" &&
        mv "$data/webui" "$failed" && mv "$fresh/webui" "$data/webui" && rmdir "$fresh" || return 1
    # The cache is not in the backup.
    if [[ -d $failed/cache ]]; then mv "$failed/cache" "$data/webui/cache"; fi
}

rollback() {
    trap - ERR
    failed=$data/webui.failed-$stamp
    echo "Update failed. Restoring $current." >&2
    docker compose stop open-webui || die "Could not stop Open WebUI. Data was not touched. Backup: $backup"
    docker tag "$keep" ai-usb/webui:offline
    restore_data || die "Restoring data failed. Open WebUI is stopped. Backup: $backup"
    docker compose up -d --pull never --no-deps open-webui
    wait_for "$current" || die "Restored $current is not answering. Backup: $backup"
    echo "Open WebUI $current is back. Data of the failed version: $failed. Delete it after inspection." >&2
}
trap rollback ERR

docker tag "$tag" ai-usb/webui:offline
docker compose up -d --pull never --no-deps open-webui
wait_for "$version"
curl -fsS -m 5 http://127.0.0.1:3000/health >/dev/null
trap - ERR
echo "Open WebUI $current -> $version OK."
