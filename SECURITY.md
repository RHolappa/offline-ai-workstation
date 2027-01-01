# Security

This project is designed for a workstation that can run local inference with the network unplugged, and that can optionally send selected requests to AWS Bedrock in an EU region.

## Design

- **Loopback binding.** Open WebUI, llama-server, Qdrant, Docling, SearXNG, Whisper, LiteLLM, and Postgres listen on `127.0.0.1` only. Docker port publishing uses explicit loopback addresses. UFW denies incoming connections by default.
- **llama-server API key.** The installer generates `/srv/ai/stack/llama.key` (root only, mode 0600). systemd hands it to `llama-server` as a private credential, and Open WebUI and the gateway send it as a bearer token. Other local users, processes, and web pages open in a browser on the workstation cannot use the model directly or bypass the gateway audit log. Only `/health` and `/v1/models` answer without the key. Docling and Whisper still have no key: keep untrusted local users off the workstation.
- **No prompt or content logging.** The gateway audit log records route, model, token counts, cost, duration, key alias, and error class. Prompts, replies, API keys, and provider error text are not written to `logs/audit.jsonl`. LiteLLM message logging and error-log storage are disabled. The LiteLLM container uses the `none` logging driver so provider errors cannot leak request content to Docker logs.
- **Least-privilege Bedrock IAM.** The runtime policy in `gateway/bedrock-eu-least-privilege.json` allows `InvokeModel` and `InvokeModelWithResponseStream` only through the configured EU inference profiles. Replace `<ACCOUNT_ID>` and `<AWS_REGION>` before attaching it. Do not grant console login, Marketplace subscribe, or `global.` profiles to the gateway identity.
- **Virtual keys.** Each client receives a LiteLLM virtual key stored in Postgres. Keys can be limited by model, budget, and request rate, and can be blocked or deleted immediately. The master key stays on the workstation.
- **Tailscale-only remote access.** Optional remote use is intended to go through Tailscale SSH and local port forwards. AI service ports stay on the Ubuntu loopback address. Do not publish those ports on a LAN or the public internet.
- **Tunnel key handling.** `remote/opencode` sends the gateway key only to a local port that your own `ssh` process listens on, and never puts it on a command line.
- **Drift check.** `remote/security_check.py` compares open ports, key requirements, firewall, updates, group membership, and key-file permissions with a state you have accepted. It only reads settings and installs nothing on the workstation.
- **Secrets stay local.** Never commit `.env`, virtual keys, AWS credentials, restic passphrases, or Open WebUI backups. `gateway/.env.example` contains empty values only.

## What this kit does not guarantee

- `OFFLINE_MODE` in Open WebUI requires local model files. It does not isolate the host from the network.
- The `resilient` route tries Bedrock first. A local fallback reply can still mean AWS already received the request. Use `local-only` for content that must stay on the workstation.
- SearXNG, Finna, and Europeana send query text to external services when enabled.
- Chat bots, agent frameworks, and memory services are out of scope and are not installed.

## Reporting a vulnerability

Please report security issues privately. Do not open a public GitHub issue for a vulnerability.

Use GitHub private vulnerability reporting on this repository if it is enabled. Otherwise contact the maintainer through the repository's GitHub security advisory flow. Do not include secrets, prompts, or private documents in the report.

Include the affected component, reproduction steps that do not expose secrets, and the impact you observed. You should receive an acknowledgement after the report is reviewed.
