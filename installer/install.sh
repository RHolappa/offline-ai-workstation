#!/bin/bash
# Works only in an installed Ubuntu Desktop system. Never partitions a disk.
set -euo pipefail
export LC_ALL=C
die() { echo "$*" >&2; exit 1; }
state=/var/lib/ai-offline
ai=/srv/ai
stage=${1:-help}
case "$stage" in
    packages|services|test|speech) ;;
    *) echo 'Usage: sudo bash installer/install.sh packages|services|test|speech'; exit 2 ;;
esac
[[ $EUID = 0 && $(uname -m) = x86_64 ]] || die 'Run with sudo on the AMD64 workstation.'
# shellcheck source=/dev/null
. /etc/os-release
[[ $ID = ubuntu && $VERSION_ID = 24.04 && -d /run/systemd/system ]] || die 'Requires Ubuntu 24.04 with systemd.'
[[ ! -e /cdrom/casper && $(findmnt -no FSTYPE /) != overlay ]] || die 'Boot the installed system first.'
[[ -z ${SSH_CONNECTION:-} ]] || die 'Use the local console.'
if [[ $stage = packages ]]; then
    cd "$(dirname "$0")/.."
    [[ -s SHA256SUMS && ! -e .building ]] || die 'Incomplete media.'
    [[ ! -e "$ai" || -f "$state/owned" ]] || die 'Existing /srv/ai. Inspect before installing.'
    if [[ ! -f "$state/owned" ]] && { getent passwd ai || getent group ai; }; then
        die 'An ai account or group already exists. Inspect before installing.'
    fi
    [[ $(df -B1 --output=avail /srv | tail -1) -gt 140000000000 ]] || die 'Reserve at least 140 GB on the Ubuntu SSD.'
    lsblk -o NAME,SIZE,MODEL,TYPE,MOUNTPOINTS
    lsblk -sno TYPE "$(findmnt -no SOURCE /)" | grep -Fx crypt >/dev/null || die 'No encrypted root detected. Check LUKS.'
    [[ ! -e "$state/ready" ]] || die 'Packages already installed. Reboot and use services.'
    echo 'Validating the payload before making changes…'
    sha256sum --strict --quiet -c SHA256SUMS
    install -d -m 755 "$state" "$state/repo" "$state/lists"
    if [[ -e "$state/media" ]]; then sha256sum -c "$state/media"; fi
    sha256sum SHA256SUMS > "$state/media"
    tar -xf packages.tar -C "$state/repo" --no-same-owner
    printf 'deb [trusted=yes] file:%s/repo ./\n' "$state" > "$state/offline.list"
    apt=(apt-get -o Dir::Etc::sourcelist="$state/offline.list" -o Dir::Etc::sourceparts=-
         -o Dir::State::lists="$state/lists" -o APT::Update::Error-Mode=any
         -o Acquire::Languages=none -o Acquire::Retries=0 --no-install-recommends --no-remove)
    mapfile -t roots < <(grep -v '^[[:space:]]*$' installer/packages.txt)
    "${apt[@]}" update
    "${apt[@]}" -s install "${roots[@]}"
    read -r -p 'Install the listed packages on this Ubuntu system and enable UFW? Type INSTALL: ' confirm
    [[ $confirm = INSTALL ]] || die 'Stopped.'
    "${apt[@]}" -y install "${roots[@]}"
    ufw default deny incoming
    ufw default allow outgoing
    ufw --force enable
    if [[ ! -e "$state/owned" ]]; then
        useradd --system --user-group --home-dir /srv/ai --no-create-home --shell /usr/sbin/nologin ai
        touch "$state/owned"
    fi
    install -d -m 755 "$ai" "$state/installer"
    install -d -m 700 "$ai"/{stack,data,docs,records,notes,inbox}
    install -d -o ai -g ai "$ai"/{llama,whisper}
    while read -r hash file; do
        case "$file" in
          installer/*|docs/*|models/*|llama.tar.gz|whisper.tar.gz|README.md)
            dest="$state/$file"
            if [[ $file = models/* ]]; then dest="$ai/$file"; fi
            install -D -m 644 "$file" "$dest"
            printf '%s  %s\n' "$hash" "$dest" | sha256sum --quiet -c - ;;
        esac
    done < SHA256SUMS
    systemctl enable --now docker
    for name in webui qdrant docling searxng; do docker image load -i "images/$name.tar"; done
    while read -r tag manifest config; do
        image=$(docker image inspect -f '{{.Os}}/{{.Architecture}} {{.Id}}' "$tag")
        [[ $image = "linux/amd64 $manifest" || $image = "linux/amd64 $config" ]] || die "Image mismatch: $tag"
    done < images/ids.txt
    printf '%s\n' "export PATH=/usr/local/cuda-13.5/bin:\$PATH" > /etc/profile.d/ai-cuda.sh
    cat /proc/sys/kernel/random/boot_id > "$state/ready"
    echo 'Eject the USB and reboot. Then run sudo bash /var/lib/ai-offline/installer/install.sh services'
    exit
fi
[[ -e "$state/ready" ]] || die 'Complete packages first.'
[[ $(cat "$state/ready") != "$(cat /proc/sys/kernel/random/boot_id)" ]] || die 'Reboot to load the new kernel first.'
cd "$state/installer"
export PATH="/usr/local/cuda-13.5/bin:$PATH"
build() {
    local tool=$1 target=$2
    shift 2
    runuser -u ai -- tar --strip-components=1 -C "$ai/$tool" -xzf "$state/$tool.tar.gz"
    runuser -u ai -- cmake -S "$ai/$tool" -B "$ai/$tool/build" -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF -DFETCHCONTENT_FULLY_DISCONNECTED=ON "$@"
    runuser -u ai -- cmake --build "$ai/$tool/build" -j 4 --target "$target"
}
if [[ $stage = speech ]]; then
    build whisper whisper-server -DWHISPER_BUILD_TESTS=OFF -DWHISPER_BUILD_SERVER=ON
    install -m 644 whisper-local.service /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable --now whisper-local
    exit
fi
nvidia-smi
nvidia-smi --query-gpu=driver_version --format=csv,noheader | grep '^620\.' >/dev/null || die 'Expected Ubuntu driver 620.'
nvcc --version
version=$(docker version -f '{{.Server.Version}}')
dpkg --compare-versions "$version" ge 28.0.0 || die 'Docker Engine 28+ required.'
if [[ $stage = services ]]; then
    [[ ! -e "$state/services" ]] || die 'Services already installed. Use test.'
    nvidia-ctk runtime configure --runtime=docker
    systemctl restart docker
    docker run --pull=never --rm --network none --runtime=nvidia --gpus all \
        --entrypoint nvidia-smi ai-usb/webui:offline
    build llama llama-server -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=89 \
        -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_BUILD_TESTS=OFF
    if [[ ! -s "$ai/stack/llama.key" ]]; then
        (umask 077; openssl rand -hex 32 > "$ai/stack/llama.key")
    fi
    install -m 644 llama-qwen4.service /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable --now llama-qwen4
    install -m 600 compose.yaml "$ai/stack/"
    # A bind mount over /app/backend/data would hide the image's tokenizers,
    # auxiliary embedding model and caches. Seed them before first startup.
    if [[ ! -e "$state/cache-ready" ]]; then
        install -d -m 755 "$ai/data/webui/cache"
        (
            id=$(docker create --pull=never --network none ai-usb/webui:offline)
            trap 'docker container rm "$id" >/dev/null' EXIT
            docker cp "$id:/app/backend/data/cache/." "$ai/data/webui/cache/"
        )
        touch "$state/cache-ready"
    fi
    docker run --pull=never --rm --network none --entrypoint python3 \
        -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 \
        -v "$ai/data/webui/cache:/app/backend/data/cache:ro" \
        -v "$ai/models:/models:ro" ai-usb/webui:offline -c '
import tiktoken
from sentence_transformers import SentenceTransformer, CrossEncoder
tiktoken.get_encoding("cl100k_base")
embed = SentenceTransformer("/models/bge-m3", device="cpu", local_files_only=True)
print("Embedding shape", embed.encode(["Test"]).shape)
rank = CrossEncoder("/models/bge-reranker-v2-m3", device="cpu", local_files_only=True)
print("Reranking score", rank.predict([("Test", "The test succeeded.")]))
'
    (
        cd "$ai/stack"
        umask 077
        if [[ ! -s .env ]]; then
            printf 'WEBUI_SECRET_KEY=%s\nQDRANT_API_KEY=%s\n' "$(openssl rand -hex 32)" "$(openssl rand -hex 32)" > .env
        fi
        grep -q '^LLAMA_API_KEY=' .env || printf 'LLAMA_API_KEY=%s\n' "$(cat llama.key)" >> .env
        if [[ ! -s searxng/settings.yml ]]; then
            mkdir -p searxng
            printf 'use_default_settings: true\nserver:\n  secret_key: "%s"\nsearch:\n  formats: [html, json]\n' \
              "$(openssl rand -hex 32)" > searxng/settings.yml
            chmod 755 searxng
            chmod 644 searxng/settings.yml
        fi
        docker compose config --quiet
        docker compose up -d --pull never
    )
    touch "$state/services"
fi
docker compose -f "$ai/stack/compose.yaml" ps
ufw status verbose
python3 check.py
