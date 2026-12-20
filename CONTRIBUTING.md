# Contributing

Thank you for helping improve this workstation kit.

## Before you start

- Read `README.md`, `SECURITY.md`, and the guide in `docs/` that matches the change.
- Keep documentation, comments, CLI messages, and filenames in English.
- Do not commit secrets, model weights, USB payloads, `.env` files, or personal hostnames and IP addresses.
- Preserve the offline and loopback defaults. A change that publishes a service port or logs prompt content needs a clear security review.

## Development

```sh
python3 -m pip install -r requirements-dev.txt
python3 -m ruff check kit installer gateway remote tests scripts
python3 -m pytest --cov
python3 scripts/validate_config.py
python3 scripts/sanitize_check.py
shellcheck kit/prepare/packages.sh installer/install.sh installer/backup.sh \
  gateway/activate.sh gateway/test.sh gateway/qwen_context.sh remote/*.sh
bash -n kit/prepare/packages.sh installer/install.sh installer/backup.sh \
  gateway/activate.sh gateway/test.sh gateway/qwen_context.sh remote/*.sh
```

Unit tests use small fixtures. They do not download models or call AWS. `python3 kit/prepare.py check-packages` performs a connected AMD64 dependency resolution and needs Docker.

## Pull requests

1. Create a branch from `main`.
2. Keep the change focused.
3. Update tests and docs when behavior or paths change.
4. Confirm the sanitization checks in the pull request still pass: no personal tailnet names, no real Tailscale IPs, no committed credentials.

## Hardware and rehearsal

The full USB build, NVIDIA boot, CUDA compilation, offline OCR, and end-to-end search still need a rehearsal on spare hardware. If you complete that rehearsal, document the Ubuntu image, driver, GPU, and any deviations from the reference build.
