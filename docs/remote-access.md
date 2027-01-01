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
| `remote/opencode --audit` | Shows what OpenCode has done over each model connection |
| `python3 remote/security_check.py` | Checks the workstation, and on macOS this computer, for weakened security settings |
| `remote/open-service.sh` | Optional HTTPS check for a tailnet service on port 8443 |
| `remote/fix-dns.sh` | Optional macOS resolver helper for the tailnet suffix |

Cloud routes send code, files, and tool output to AWS in the configured EU region. Use `local-only` for private work. The audit and the security check need Python 3.11 or newer.

## OpenCode

Create a virtual key for OpenCode as described in [gateway/README.md](../gateway/README.md), save it to `~/.config/offline-ai/opencode-key` with mode 0600, and add the gateway as a provider in `~/.config/opencode/opencode.json`:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "model": "workstation/local-only",
  "providers": {
    "workstation": {
      "name": "Offline AI workstation",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:14000/v1",
        "apiKey": "{file:~/.config/offline-ai/opencode-key}"
      },
      "models": {
        "local-only": { "name": "Qwen, workstation only", "limit": { "context": 32768, "output": 4096 } },
        "eu-bedrock": { "name": "Claude Sonnet, AWS EU", "limit": { "context": 200000, "output": 32000 } }
      }
    }
  }
}
```

The 32,768-token context needs `gateway/qwen_context.sh` on the workstation. If you use another provider id than `workstation`, set `OPENCODE_PROVIDER` to it for the audit.

### Audit

`remote/opencode --audit` builds a local page from OpenCode's own database, which it only reads. The default is the last 30 days. Use `--days 7`, `--all`, or `--no-browser` to change that.

- The page lists each connection, where its content goes, calls, tokens, and cost. For each session it lists requests, files read and changed, commands, web searches, and denied attempts.
- **Worth a look** tells when a session bypassed the gateway, when the connection changed midway, and when a cloud model read a file whose name suggests a secret. When the connection changes, the earlier conversation goes to the new connection too.
- The page is saved to `~/.local/state/offline-ai/audit/opencode.html`, readable only by you. File contents and model replies are left out, and rows that look like secrets are hidden. The filter does not find everything, so read the page before you share it.

## Security check

```sh
export TS_HOSTNAME=workstation
python3 remote/security_check.py            # report now
python3 remote/security_check.py --accept   # accept the current state as the baseline
python3 remote/security_check.py --schedule # macOS: check every 7 days in the background
```

- **Workstation:** ports open beyond loopback and the tailnet, Tailscale Serve and Funnel, firewall, security updates, whether Open WebUI, Qdrant, the gateway, and llama-server require a key, `sudo`, `docker`, and `lxd` members, and key-file permissions. The code travels over SSH and nothing is installed there.
- **Mac:** disk encryption, firewall, macOS updates, remote login, programs that listen on the network, programs that start by themselves, key files, and which tailnet devices can reach the Mac.
- **Limits:** this finds settings that drifted, not malware. A program that takes an accepted name or port is not noticed. What could not be read is listed as not checked, never as in order.
- **Not checked:** individual firewall rules, Docker settings, and application code. Docling and Whisper have no key, see [SECURITY.md](../SECURITY.md).

`--accept` accepts everything in the report, so read it first. A scheduled check notifies only about things you have not accepted or that could not be checked. Remove the schedule with `--unschedule`. Reports are in `~/.local/state/offline-ai/security/reports`.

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
