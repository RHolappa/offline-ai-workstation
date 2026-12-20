# Remote access

Remote access is optional. AI service ports stay on the Ubuntu loopback address. Use Tailscale SSH and local forwards. Do not publish ports 3000, 4000, 8080, 8081, or 6333 on a LAN or the public internet.

## Configure the client

Copy `remote/env.example` and set:

| Variable | Purpose | Example |
| --- | --- | --- |
| `TS_HOSTNAME` | Tailscale device name of the workstation | `workstation` |
| `REMOTE_HOST` | Tailscale IPv4 address, used by DNS helpers | `100.64.0.10` |
| `REMOTE_USER` | Regular Ubuntu login, not `ai` | `operator` |
| `REMOTE_HOME` | Project directory on Ubuntu | `/home/operator/offline-ai` |
| `TS_TAILNET` | Tailnet DNS suffix | `<your-tailnet>.ts.net` |

The full MagicDNS name is then `<your-host>.<your-tailnet>.ts.net`. Keep real device names and addresses in local environment files, not in Git.

The Mac or Linux client needs Tailscale running on the same personal tailnet as Ubuntu. After a reboot, unlock the encrypted disk at the workstation before connecting.

## Helpers

| Command | Result |
| --- | --- |
| `python3 remote/connect.py` | Ubuntu shell plus Open WebUI at `http://127.0.0.1:13000` |
| `python3 remote/connect.py --test` | Checks SSH and Open WebUI without opening a browser |
| `remote/edit.sh` | Opens the remote project directory in VS Code if the Insiders CLI is installed |
| `remote/opencode` | Starts OpenCode through an SSH tunnel to the gateway |
| `remote/opencode --test` | Checks the tunnel, key, and model list |
| `remote/opencode --close` | Closes the tunnel |
| `remote/open-service.sh` | Optional HTTPS check for a tailnet service on port 8443 |
| `remote/fix-dns.sh` | Optional macOS resolver helper for the tailnet suffix |

Cloud routes send code, files, and tool output to AWS in the configured EU region. Use `local-only` for private work.

## SSH

A typical client alias:

```sshconfig
Host workstation
  HostName 100.64.0.10
  User operator
  ForwardAgent no
```

Replace the example address with the current Tailscale IP. If the device is registered again, confirm the new address and host key before updating the alias. Do not disable host-key checking.

[Tailscale SSH](https://tailscale.com/docs/features/tailscale-ssh) follows tailnet policy. Review that policy separately. These helpers use the regular workstation account. They do not narrow tailnet-wide rights.

To disable SSH remote access, close sessions and run `sudo tailscale set --ssh=false` on the Ubuntu console. `sudo tailscale down` disconnects Tailscale entirely.

## Status

```bash
whoami
hostname
systemctl is-active tailscaled llama-qwen4
curl -fsS http://127.0.0.1:3000/health
```

If the connection fails, check `tailscale status` on both machines.
