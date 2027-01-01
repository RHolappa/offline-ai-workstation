"""Create .env or fill missing keys. Values are not printed to the terminal or command line.

Copy the llama-server key into .env without putting it on the command line:
    sudo cat /srv/ai/stack/llama.key | python3 init.py --llama-key-stdin
"""
import os
import re
import secrets
import sys
from pathlib import Path

GENERATED = {
    "LITELLM_MASTER_KEY": lambda: f"sk-{secrets.token_hex(32)}",
    "GATEWAY_CLIENT_KEY": lambda: f"sk-{secrets.token_hex(32)}",
    "LITELLM_SALT_KEY": lambda: f"sk-{secrets.token_hex(32)}",
    # Hex alone is safe in the database URL.
    "POSTGRES_PASSWORD": lambda: secrets.token_hex(24),
}
DEFAULTS = {
    "AWS_REGION": "eu-north-1",
    "LLAMA_SERVER_API_BASE": "http://127.0.0.1:8081/v1",
    "LLAMA_SERVER_API_KEY": "none",
}


def _names(text):
    return {line.split("=", 1)[0] for line in text.splitlines() if "=" in line and not line.startswith("#")}


def _fill_empty_defaults(text):
    changed = []
    lines = []
    for line in text.splitlines():
        if "=" in line and not line.startswith("#"):
            name, value = line.split("=", 1)
            if name in DEFAULTS and not value:
                lines.append(f"{name}={DEFAULTS[name]}")
                changed.append(name)
                continue
        lines.append(line)
    filled = "\n".join(lines)
    if text.endswith("\n"):
        filled += "\n"
    return filled, changed


def set_llama_key(target, key):
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", key):
        raise SystemExit("The llama-server key must be 16-256 letters, digits, '-' or '_'. .env was not changed.")
    if target.is_symlink() or (target.stat().st_mode & 0o777) != 0o600:
        raise SystemExit("Check .env and mode 0600. The file was not changed.")
    text = target.read_text(encoding="utf-8")
    line = f"LLAMA_SERVER_API_KEY={key}"
    text, count = re.subn(r"(?m)^LLAMA_SERVER_API_KEY=.*$", lambda _: line, text)
    if not count:
        text += ("" if text.endswith("\n") or not text else "\n") + line + "\n"
    target.write_text(text, encoding="utf-8")
    target.chmod(0o600)
    print(".env updated: LLAMA_SERVER_API_KEY")


def main():
    root = Path(__file__).resolve().parent
    target = root / ".env"
    if sys.argv[1:] == ["--llama-key-stdin"]:
        if not target.exists():
            create_or_update(root, target)
        set_llama_key(target, sys.stdin.read().strip())
        return
    if sys.argv[1:]:
        raise SystemExit("Usage: python3 init.py [--llama-key-stdin]")
    create_or_update(root, target)


def create_or_update(root, target):
    if target.exists():
        if target.is_symlink() or (target.stat().st_mode & 0o777) != 0o600:
            raise SystemExit("Check .env and mode 0600. The file was not changed.")
        current = target.read_text(encoding="utf-8")
        current, filled_defaults = _fill_empty_defaults(current)
        names = _names(current)
        missing = [name for name in GENERATED if name not in names]
        absent_defaults = [name for name in DEFAULTS if name not in names]
        if not missing and not filled_defaults and not absent_defaults:
            print(".env is up to date. The file was not changed.")
            return
        additions = [f"{name}={GENERATED[name]()}\n" for name in missing]
        additions += [f"{name}={DEFAULTS[name]}\n" for name in absent_defaults]
        if additions and not current.endswith("\n"):
            current += "\n"
        target.write_text(current + "".join(additions), encoding="utf-8")
        target.chmod(0o600)
        print(".env updated: " + ", ".join(missing + filled_defaults + absent_defaults))
        return
    settings = (root / ".env.example").read_text(encoding="utf-8")
    for name, make in GENERATED.items():
        settings = settings.replace(f"{name}=\n", f"{name}={make()}\n")
    for name, value in DEFAULTS.items():
        settings = settings.replace(f"{name}=\n", f"{name}={value}\n")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as env:
        env.write(settings)
    print(".env created. AWS credentials are still empty.")


if __name__ == "__main__":
    main()
