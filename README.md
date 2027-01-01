<div align="center">

# Offline AI workstation

**Private AI that works with the cable unplugged, and stays in the EU when it doesn't.**

[![CI](https://github.com/RHolappa/offline-ai-workstation/actions/workflows/ci.yml/badge.svg)](https://github.com/RHolappa/offline-ai-workstation/actions/workflows/ci.yml)
![License: MIT](https://img.shields.io/badge/license-MIT-blue)
![Air-gapped](https://img.shields.io/badge/air--gapped-USB%20install-2ea44f)
![EU data residency](https://img.shields.io/badge/cloud%20fallback-EU%20only-003399)
![No prompt logging](https://img.shields.io/badge/audit%20log-no%20prompts-6f42c1)
![Loopback only](https://img.shields.io/badge/ports-127.0.0.1%20only-555)
![Status](https://img.shields.io/badge/reference%20workstation-tested%20end--to--end%2C%20running%2024%2F7-2ea44f)

</div>

> [!IMPORTANT]
> **Offline first. EU second. Nothing else.**
> Install a full local AI stack on Ubuntu from a USB stick: no network needed, no telemetry, every model and image pinned by hash.
> If you choose to use the cloud, requests go only to AWS Bedrock in an EU region and fall back to local inference.
> Sensitive content can be forced to stay on the machine with the `local-only` route.

| | Offline | EU privacy |
| --- | --- | --- |
| **Install** | Ventoy USB kit, SHA-256 verified models, digest-pinned images | No account or download needed on the workstation |
| **Inference** | `llama-server` with Qwen on your own GPU | Optional Bedrock EU inference profiles only, least-privilege IAM |
| **Documents** | Local RAG: Docling, Qdrant, bge-m3 and the reranker | Documents never leave the disk unless you route them out |
| **Logging** | Telemetry disabled in every service | Audit log stores metadata only, never prompts, replies or keys |
| **Network** | Every service binds to `127.0.0.1`, UFW denies incoming | Remote use only through a Tailscale SSH tunnel |

**Who it is for:** people in the EU who handle confidential material (law, research, journalism, healthcare, public sector) and need a capable assistant that complies with GDPR by design.

**Stack:** `llama-server` with Qwen, Open WebUI, Qdrant, Docling, optional SearXNG and Whisper, and an optional LiteLLM gateway to AWS Bedrock in the EU with automatic fallback to local inference.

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
| `remote/` | Optional Tailscale SSH, Open WebUI tunnel, OpenCode helper with a local audit page, and a security check |
| `docs/` | Hardware, USB kit, install, gateway, performance, remote access, and troubleshooting |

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
6. Optional: raise the context, tune prompt processing, and upgrade llama.cpp with a measured, reversible switch. Details: [docs/performance.md](docs/performance.md).

## Security model

- Services bind to `127.0.0.1`. UFW denies incoming connections.
- The gateway audit log stores metadata only. Prompts, replies, and keys are not written there.
- Bedrock access uses a dedicated IAM identity and the least-privilege policy template.
- Remote access is intended to use Tailscale SSH and loopback tunnels.

Read [SECURITY.md](SECURITY.md) before exposing the machine to any network.

## Status and caveats

**The stack is tested end to end on the [reference workstation](docs/hardware.md) and runs there 24/7:** local chat, document search, and the gateway on Ubuntu 24.04 with an RTX 4070 Super.

This repository is a cleaned-up English edition of that setup. Its newest parts pass the automated tests but have not yet run on that machine in this form: the llama-server API key, the tighter systemd limits, and the update, tuning, llama.cpp upgrade, and security-check scripts. Other hardware needs its own test. Try the kit on a spare disk before you rely on it.

**Out of scope:** chat bots, agent frameworks, and memory services. The kit stops at a local chat, document search, and an optional gateway, so the attack surface stays small.

Speech, SearXNG, Finna, and Europeana remain optional. Archive search and web search need a network when used. Those live integrations have not been tested from this repository.

## Maintainers

```sh
python3 -m pytest -q
```

The final acceptance test is a cold boot on the actual hardware with the network disconnected and the USB removed.

## License

MIT. See [LICENSE](LICENSE).
