#!/usr/bin/env python3
"""Fail if repository files contain secrets, .env payloads, or personal identifiers.

The patterns here are general on purpose: a list of your own names would publish them. Put your own words,
one regular expression per line, in .sanitize-local at the repository root. Git ignores that file.
"""
import ipaddress
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ".sanitize-local"
PATTERNS = {
    "AWS access key": r"AKIA[0-9A-Z]{16}",
    "API token": r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|tskey-[A-Za-z0-9-]{10,}|hf_[A-Za-z0-9]{20,}|xox[abp]-[\w-]{10,})",
    "private key": r"BEGIN [A-Z ]*PRIVATE KEY-----\n[A-Za-z0-9+/=]{20,}",
    "AWS account id": r"arn:aws[\w-]*:[\w-]*:[\w-]*:\d{12}:",
    "tailnet name": r"\btail[0-9a-f]{5,8}\b",
    "home folder": r"/(?:Users|home)/(?!operator\b)[A-Za-z][\w.-]*",
    "email address": r"[\w.+-]+@(?!example\.(?:com|org|net)\b)[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}\b",
}
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
# Addresses used as examples in the docs and tests, and Tailscale's own name server.
EXAMPLES = {"100.64.0.0", "100.64.0.9", "100.64.0.10", "100.99.88.77", "100.100.100.100"}
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "venv", "htmlcov"}
SKIP_SUFFIXES = {".pdf", ".png", ".jpg", ".gguf", ".bin", ".pyc"}


def iter_files(root):
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_file() and path.name != LOCAL:
            yield path


def local_patterns(root):
    path = root / LOCAL
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [re.compile(line.strip(), re.IGNORECASE) for line in lines if line.strip() and not line.startswith("#")]


def tailscale_addresses(text):
    for address in re.findall(r"(?<![\d.])100(?:\.\d{1,3}){3}(?![\d.])", text):
        try:
            if address not in EXAMPLES and ipaddress.ip_address(address) in TAILSCALE:
                yield address
        except ValueError:
            continue


def scan(root):
    problems = []
    own = local_patterns(root)
    for path in iter_files(root):
        relative = path.relative_to(root).as_posix()
        name = path.name
        if name == ".env" or (name.startswith(".env.") and name != ".env.example"):
            problems.append(f"secret file present: {relative}")
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        # Say where the problem is, not what it is: CI logs are public too.
        for kind, pattern in PATTERNS.items():
            for match in re.finditer(pattern, text):
                problems.append(f"{kind} in {relative}:{text.count(chr(10), 0, match.start()) + 1}")
        problems += [f"Tailscale address in {relative}" for _ in tailscale_addresses(text)]
        for pattern in own:
            match = pattern.search(text)
            if match:
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"word from {LOCAL} in {relative}:{line}")
        if relative == "gateway/.env.example":
            for line in text.splitlines():
                if "=" in line and not line.startswith("#") and not line.endswith("="):
                    problems.append(f".env.example has a non-empty value: {line.split('=', 1)[0]}")
    return problems


def main():
    problems = scan(ROOT)
    if problems:
        print("Sanitization check failed:")
        for item in problems:
            print(f"  {item}")
        return 1
    print("Sanitization check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
