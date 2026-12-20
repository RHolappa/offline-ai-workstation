#!/usr/bin/env python3
"""Client for the Ubuntu workstation over Tailscale. Run interactively or with --test."""

import argparse
import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys

HOSTNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}")
USERNAME = re.compile(r"[a-z_][a-z0-9_-]{0,31}")


def settings():
    hostname = os.environ.get("TS_HOSTNAME", "workstation")
    user = os.environ.get("REMOTE_USER", "operator")
    if not HOSTNAME.fullmatch(hostname):
        raise SystemExit("TS_HOSTNAME must be a short DNS label.")
    if not USERNAME.fullmatch(user):
        raise SystemExit("REMOTE_USER must be a Unix account name.")
    return hostname, user


def workstation(status):
    hostname, _ = settings()
    if status.get("BackendState") != "Running":
        raise SystemExit("Sign in to Tailscale on this computer first.")
    owner = status["Self"]["UserID"]
    if not owner:
        raise SystemExit("Confirm that this computer is joined with your own Tailscale account.")
    matches = [
        peer
        for peer in (status.get("Peer") or {}).values()
        if peer.get("DNSName", "").split(".")[0] == hostname
        and peer.get("OS") == "linux"
        and peer.get("UserID") == owner
    ]
    if not matches:
        raise SystemExit(
            f"The Ubuntu workstation {hostname} is not visible in Tailscale. Check the device name and account."
        )
    if len(matches) != 1:
        raise SystemExit(f"More than one machine is named {hostname}. Check the names in Tailscale.")
    peer = matches[0]
    if not peer.get("Online"):
        raise SystemExit(f"{hostname} is offline. Check power, disk unlock, and the network.")
    if not peer.get("sshHostKeys"):
        raise SystemExit(
            "Tailscale SSH keys are missing. On Ubuntu check sudo tailscale set --ssh and the tailnet SSH policy."
        )
    for address in peer["TailscaleIPs"]:
        if ipaddress.ip_address(address) in ipaddress.ip_network("100.64.0.0/10"):
            return address
    raise SystemExit("No Tailscale IPv4 address was found for the workstation.")


def connection(address, test):
    _, user = settings()
    quoted_user = shlex.quote(user)
    # Tailscale supplies the host keys. Use the peer IP even without client DNS integration.
    command = [
        "tailscale",
        "ssh",
        user + "@" + address,
        "-F",
        "none",
        "-o",
        "HostName=" + address,
        "-o",
        "ForwardAgent=no",
        "-o",
        "IdentityAgent=none",
        "-o",
        "BatchMode=yes",
        "-o",
        "PubkeyAuthentication=no",
        "-o",
        "ConnectTimeout=45",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=3",
    ]
    if test:
        return command + [
            f'test "$(id -un)" = {quoted_user} && hostname && id -un && '
            "curl --noproxy '*' -fsS --max-time 10 http://127.0.0.1:3000/health && "
            "echo ' Open WebUI OK'"
        ]
    opener = "/usr/bin/open" if sys.platform == "darwin" else "xdg-open"
    return command + [
        "-o",
        "GatewayPorts=no",
        "-o",
        "ExitOnForwardFailure=yes",
        "-L",
        "127.0.0.1:13000:127.0.0.1:3000",
        "-o",
        "PermitLocalCommand=yes",
        "-o",
        f"LocalCommand={opener} http://127.0.0.1:13000",
    ]


def main():
    parser = argparse.ArgumentParser(description="Open an Ubuntu shell and Open WebUI through Tailscale.")
    parser.add_argument("--test", action="store_true", help="Check SSH and Open WebUI without opening a browser.")
    args = parser.parse_args()
    os.environ["PATH"] += ":/opt/homebrew/bin:/usr/local/bin"
    try:
        _, user = settings()
        status = json.loads(subprocess.check_output(["tailscale", "status", "--json"]))
        command = connection(workstation(status), args.test)
        if not args.test:
            print(f"Remote shell user is {user}. Approve the Tailscale sign-in prompt if asked.")
            print("Open WebUI opens at http://127.0.0.1:13000. End the session with exit.", flush=True)
        os.execvp(command[0], command)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Check the Tailscale connection on this computer. {error}")


if __name__ == "__main__":
    main()
