#!/bin/bash
# Runs only in the throwaway amd64 Ubuntu build container.
set -euo pipefail
test -e /.dockerenv && test "$(dpkg --print-architecture)" = amd64 || exit 1
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq -o APT::Update::Error-Mode=any
apt-get install -y --no-install-recommends ca-certificates curl dpkg-dev python3-venv >/dev/null

key() {
    curl -fsSL --retry 4 "$1" -o "/etc/apt/keyrings/$2.asc"
    echo "$3  /etc/apt/keyrings/$2.asc" | sha256sum -c -
}
cuda=https://developer.download.nvidia.com/compute/cuda/repos/ubuntu2404/x86_64
key "$cuda/3bf863cc.pub" cuda 7eb71103e32e813ea3e1c06bdb01b143f36feb8d83ecac2b0c11c9273f9e6822
key https://nvidia.github.io/libnvidia-container/gpgkey nvidia c880576d6cf75a48e5027a871bac70fd0421ab07d2b55f30877b21f1c87959c9
echo "deb [signed-by=/etc/apt/keyrings/cuda.asc] $cuda/ /" >/etc/apt/sources.list.d/cuda.list
echo 'deb [signed-by=/etc/apt/keyrings/nvidia.asc] https://nvidia.github.io/libnvidia-container/stable/deb/amd64 /' >/etc/apt/sources.list.d/nvidia.list
# Use Ubuntu's signed modules and matching user-space driver. No CUDA driver metapackage.
cat >/etc/apt/preferences.d/workstation <<'PINS'
Package: nvidia-* libnvidia-* xserver-xorg-video-nvidia-* cuda-drivers*
Pin: origin developer.download.nvidia.com
Pin-Priority: -1
PINS
apt-get update -qq -o APT::Update::Error-Mode=any
mapfile -t roots </kit/installer/packages.txt
# Cache additional desktop packages for version-locked companion libraries on the
# installed ISO. The target requests only packages.txt from this larger pool.
roots+=(ubuntu-desktop-minimal ubuntu-minimal systemd-sysv systemd-timesyncd systemd-oomd
        systemd-resolved libpam-systemd libnss-systemd libpython3.12t64 libc6-dbg libc-devtools
        locales gcc-14-base python3-apt initramfs-tools)
# Resolve from an empty package database so installed build tools do not hide dependencies.
touch /tmp/empty
opts=(-o Dir::State::status=/tmp/empty -o APT::Install-Recommends=false -o Acquire::Retries=4)
apt-get "${opts[@]}" --print-uris -y install "${roots[@]}" > /tmp/plan
grep -E '^(  .*nvidia|[0-9]+ upgraded|Need to get|After this operation)' /tmp/plan
if grep -q ' nvidia-dkms-.*\.deb ' /tmp/plan; then echo 'Unexpected DKMS dependency' >&2; exit 1; fi
if [[ $1 = check ]]; then exit 0; fi
mkdir -p /tmp/repo/partial /tmp/wheels
apt-get "${opts[@]}" -o Dir::Cache::archives=/tmp/repo -y --download-only install "${roots[@]}"
cd /tmp/repo
dpkg-scanpackages . /dev/null > Packages
# Resolve again with only the files being packed. Fail the build here if the
# download is incomplete, before exporting images and downloading the models.
mkdir /tmp/lists
echo 'deb [trusted=yes] file:/tmp/repo ./' >/tmp/usb.list
local_opts=(-o Dir::Etc::sourcelist=/tmp/usb.list -o Dir::Etc::sourceparts=-
            -o Dir::State::lists=/tmp/lists -o APT::Update::Error-Mode=any)
apt-get "${local_opts[@]}" update
apt-get "${local_opts[@]}" "${opts[@]}" -s install "${roots[@]}" > /tmp/offline-plan
python3 -m venv /tmp/telegram
/tmp/telegram/bin/pip download --only-binary=:all: -d /tmp/wheels 'python-telegram-bot==22.8'
/tmp/telegram/bin/pip install --no-index --find-links /tmp/wheels 'python-telegram-bot==22.8'
/tmp/telegram/bin/python -c 'import telegram, httpx'
tar -cf /out/packages.tar.partial Packages ./*.deb -C /tmp wheels
mv /out/packages.tar.partial /out/packages.tar
