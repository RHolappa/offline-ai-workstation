#!/usr/bin/env python3
"""Fail if repository files contain secrets, .env payloads, or forbidden personal identifiers."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = re.compile(
    "|".join(
        [
            "tail" + "b89854",
            r"100\.81\." + "246",
            "viher" + r"\.it",
            "will" + "it",
            "innost" + "ium",
            "hara" + "va",
            "johta" + "ja",
            "TILIN" + "_ID",
            r"/home/" + "koti",
            "/" + "Users" + "/",
            "A" + "KIA" + r"[0-9A-Z]{16}",
            "koti" + "-ai",
            "etay" + "hteys",
        ]
    ),
    re.IGNORECASE,
)
AWS_KEY = re.compile("A" + "KIA" + r"[0-9A-Z]{16}")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv", "venv", "htmlcov"}
SKIP_SUFFIXES = {".pdf", ".png", ".jpg", ".gguf", ".bin", ".pyc"}


def iter_files():
    for path in ROOT.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file():
            yield path


def main():
    problems = []
    for path in iter_files():
        relative = path.relative_to(ROOT).as_posix()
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
        if AWS_KEY.search(text):
            problems.append(f"AWS access key pattern in {relative}")
        match = FORBIDDEN.search(text)
        if match:
            problems.append(f"forbidden identifier {match.group(0)!r} in {relative}")
        if relative == "gateway/.env.example":
            for line in text.splitlines():
                if "=" in line and not line.startswith("#") and not line.endswith("="):
                    problems.append(f".env.example has a non-empty value: {line}")
    if problems:
        print("Sanitization check failed:")
        for item in problems:
            print(f"  {item}")
        return 1
    print("Sanitization check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
