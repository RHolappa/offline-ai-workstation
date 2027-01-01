# Troubleshooting

## USB and packages

- **APT reports unmet dependencies.** Stop. Check the ISO, architecture, third-party software selection, and prior changes. Preserve the error, update the connected builder's package list if necessary, and rehearse a new bundle. Never force a broken installation. The connected resolver included spare desktop libraries to accommodate exact-version dependencies. Its simulation cannot reproduce every target package state.
- **Checksum mismatch.** Stop. Compare the separately saved `SHA256SUMS` hash. Do not edit pinned hashes to silence an error.
- **Build stops midway.** Rerun `python3 kit/prepare.py build` with the same destination. Completed downloads are rechecked. Partial transfers resume when the server supports ranges.

## GPU and local model

- **GPU unavailable.** Check `uname -r`, `mokutil --sb-state`, `modinfo nvidia`, and `nvidia-smi`. Use the correct kernel with its matching signed NVIDIA modules. Keep the known-working kernel available in the boot menu. The plan resolved driver 620 and CUDA 13.5. A driver or package revision change may require rebuilding the media.
- **Chat fails.** Check `sudo journalctl -u llama-qwen4 -b -n 100`. The initial values are 8,192 context tokens and 32 CPU MoE layers to leave headroom on 12 GB VRAM. These are starting estimates. See [Unsloth's Qwen4 guide](https://unsloth.ai/docs/models/qwen4) and [the two GGUF shards](https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF/tree/main/UD-Q4_K_XL). Tune only after a successful test. The downloaded vision projector is optional and disabled by default.
- **Longer context.** After a successful local chat, `sudo bash gateway/qwen_context.sh` can raise the per-slot context. Restore with `--restore` if the new setting fails or free VRAM is too low.
- **Slow replies or slow reading of long prompts.** See [performance.md](performance.md) for the larger batch, the measurement scripts, and the llama.cpp upgrade.
- **Qwen fails after an upgrade.** Run `sudo python3 -I gateway/llama_upgrade.py revert`.

## Documents and search

- **PDF or embedding failure.** Inspect `sudo docker compose -f /srv/ai/stack/compose.yaml logs --tail=100 docling open-webui`. Verify the local model paths and the saved Docling server URL. Avoid sharing logs that contain secrets. If an OCR engine needs more assets, add them on the connected builder and repeat the offline rehearsal. Host Tesseract language packs do not change the container OCR engine.
- **Knowledge query misses the test identifier.** Confirm the collection contains `offline-test.pdf`, hybrid search is enabled, and both BGE directories are local paths.

## Gateway

- **Port 4000 is not only on loopback.** Stop the gateway and inspect `ss -ltnp`. The process must listen on `127.0.0.1:4000`.
- **`eu-bedrock` fails with 403.** Check keys, the inference profile, IAM conditions, organization region limits, and model access.
- **Fallback happened.** Read `logs/audit.jsonl`. A `resilient` success served by `local-qwen` means Bedrock failed first. The cloud may still have received the request.
- **Open WebUI cannot see gateway models.** Confirm the extra connection uses `GATEWAY_CLIENT_KEY`, the gateway is healthy, and Open WebUI is on host networking so `127.0.0.1` is the workstation loopback.

## Remote access

- **Tailscale name does not resolve.** Check `tailscale status` on both machines. On macOS, `remote/fix-dns.sh` can add a resolver for your tailnet suffix after Tailscale confirms the device address.
- **Browser shows a certificate or DNS error.** Use the full MagicDNS name so the certificate can be checked. A custom secure-DNS provider in the browser can bypass local resolution.
- **Tunnel port busy.** Close the previous session or run `remote/opencode --close`. The helper refuses a port that another program listens on, because the gateway key would go to that program.

## What has been tested

The stack is tested end to end on the [reference workstation](hardware.md) and runs there 24/7. The newest parts of this repository have not yet run there in this form. The [README](../README.md#status-and-caveats) lists them. On other hardware, treat a clean unit-test run as necessary and not sufficient.
