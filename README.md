# Offline AI workstation

Replicate an offline-capable local AI workstation on Ubuntu: `llama-server` with Qwen, Open WebUI, Qdrant, Docling, optional SearXNG and Whisper, plus an optional LiteLLM gateway to AWS Bedrock in the EU with automatic fallback to local inference.

```mermaid
flowchart LR
  subgraph host["Ubuntu 24.04 workstation"]
    UI["Open WebUI · 127.0.0.1:3000"]
    Q["llama-server · qwen4 · 127.0.0.1:8081"]
    QD["Qdrant · 127.0.0.1:6333"]
    D["Docling · 127.0.0.1:5001"]
    GW["LiteLLM · 127.0.0.1:4000"]
    L["logs/audit.jsonl"]
    UI --> Q
    UI --> QD
    UI --> D
    UI -->|optional /v1| GW
    GW -->|local-only| Q
    GW -.->|resilient fallback| Q
    GW --> L
  end
  GW -->|eu-bedrock and resilient| AWS["Bedrock · AWS_REGION · EU profile"]
  Remote["Tailscale SSH client"] -.->|optional tunnel| UI
```

## What you get

| Component | Role |
| --- | --- |
| `kit/` | Connected builder for a Ventoy USB payload |
| `installer/` | Two-pass offline Ubuntu installer, Compose stack, systemd units, checks, backups |
| `gateway/` | LiteLLM + Postgres, virtual keys, prompt-free audit log, Bedrock EU routing |
| `remote/` | Optional Tailscale SSH, Open WebUI tunnel, and OpenCode helpers |
| `docs/` | Hardware, USB kit, install, gateway, remote access, and troubleshooting |

Default data lives under `/srv/ai`. The service account is `ai`. Both are the installer defaults.

## Hardware

The scripts expect a clean Ubuntu 24.04 AMD64 system with encrypted root, an NVIDIA GPU with Ada compute capability 8.9, 12 GB VRAM, and 64 GB RAM. See [docs/hardware.md](docs/hardware.md) for the reference build and disk notes.

## Quick start

1. On a connected Mac or Linux machine, build the USB kit. Details: [docs/offline-usb-kit.md](docs/offline-usb-kit.md).

```sh
python3 kit/prepare.py plan
python3 kit/prepare.py check-packages
python3 kit/prepare.py build "/path/to/mounted/ventoy"
python3 kit/prepare.py verify "/path/to/mounted/ventoy"
```

2. Install Ubuntu offline, then run the two installer passes from the USB `AI-USB` directory. Details: [docs/ubuntu-install.md](docs/ubuntu-install.md).

```sh
sudo bash installer/install.sh packages
# eject USB, reboot, unlock the disk
sudo bash /var/lib/ai-offline/installer/install.sh services
```

3. Open `http://127.0.0.1:3000`, create the first admin, and select `qwen4`.
4. Optional: start the gateway from `gateway/` and add `http://127.0.0.1:4000/v1` in Open WebUI. Use `local-only` for content that must stay on the workstation. Details: [docs/gateway-bedrock.md](docs/gateway-bedrock.md).
5. Optional: configure Tailscale remote access with the templates in `remote/`. Details: [docs/remote-access.md](docs/remote-access.md).

## Security model

- Services bind to `127.0.0.1`. UFW denies incoming connections.
- The gateway audit log stores metadata only. Prompts, replies, and keys are not written there.
- Bedrock access uses a dedicated IAM identity and the least-privilege policy template.
- Remote access is intended to use Tailscale SSH and loopback tunnels.

Read [SECURITY.md](SECURITY.md) before exposing the machine to any network.

## Status and caveats

The AMD64 package plan resolved in Ubuntu 24.04. A small package installed from a local APT index, Telegram library wheels installed from a local cache, and an AMD64 Ubuntu image exported correctly on Apple Silicon. The four service manifests and model metadata were checked.

**The full media build, NVIDIA boot, CUDA compilation, offline OCR, and end-to-end search still need a rehearsal.** Do that on a spare disk before relying on the kit.

The original printed source guide ended some Compose, archive-search, and agent sections before their logic was complete, and it labelled several integrations untested. This repository supplies replacement Compose and archive-search files. It does not reconstruct a Telegram application, a memory MCP service, or other private workstation modules.

Speech, SearXNG, Finna, and Europeana remain optional. Archive search and web search need a network when used. Those live integrations have not been tested from this repository.

## Maintainers

```sh
python3 -m pytest -q
```

The final acceptance test is a cold boot on the actual hardware with the network disconnected and the USB removed.

## License

MIT. See [LICENSE](LICENSE).
