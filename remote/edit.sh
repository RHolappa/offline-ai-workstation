#!/bin/bash
set -eu

remote_user=${REMOTE_USER:-operator}
remote_home=${REMOTE_HOME:-/home/${remote_user}/offline-ai}
ssh_host=${TS_HOSTNAME:-workstation}

if [[ ! $remote_user =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]; then
    echo "REMOTE_USER must be a Unix account name." >&2
    exit 1
fi
if [[ ! $ssh_host =~ ^[A-Za-z0-9][A-Za-z0-9.-]{0,62}$ ]]; then
    echo "TS_HOSTNAME must be a short DNS label." >&2
    exit 1
fi
if [[ ! $remote_home =~ ^/[A-Za-z0-9._/-]+$ || $remote_home == *..* ]]; then
    echo "REMOTE_HOME must be an absolute path without shell metacharacters." >&2
    exit 1
fi

editor="/Applications/Visual Studio Code - Insiders.app/Contents/Resources/app/bin/code"
if [[ ! -x "$editor" ]]; then
    echo "Open a VS Code Remote-SSH window to ${ssh_host} and choose ${remote_home}." >&2
    exit 1
fi

# Let the user handle any Tailscale reauthentication in this terminal first.
echo "Connecting to workstation ${ssh_host}. Approve the Tailscale prompt if asked."
ssh -o ConnectTimeout=45 "$ssh_host" "test \"\$(id -un)\" = $(printf '%q' "$remote_user") && test -w $(printf '%q' "$remote_home")"
exec "$editor" --new-window --remote "ssh-remote+${ssh_host}" "${remote_home}/"
