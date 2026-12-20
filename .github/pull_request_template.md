## Summary

Describe the change and why it is needed.

## Checklist

- [ ] Tests and docs are updated for behavior or path changes
- [ ] `python3 -m pytest` passes
- [ ] `python3 -m ruff check kit installer gateway remote tests scripts` passes
- [ ] Shell scripts pass `shellcheck` and `bash -n`
- [ ] No `.env` files, model weights, personal hostnames, or real Tailscale IPs are included
- [ ] Loopback bindings and prompt-free audit logging are unchanged, or the security impact is explained
