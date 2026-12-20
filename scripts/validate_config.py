#!/usr/bin/env python3
"""Validate pinned JSON and YAML configuration files."""
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
JSON_FILES = [
    ROOT / "kit/prepare/models.json",
    ROOT / "kit/prepare/images.json",
    ROOT / "gateway/bedrock-eu-least-privilege.json",
]
YAML_FILES = [
    ROOT / "gateway/litellm_config.yaml",
    ROOT / "installer/compose.yaml",
    ROOT / "gateway/docker-compose.yml",
    ROOT / "gateway/docker-compose.offline.yml",
]


def main():
    for path in JSON_FILES:
        json.loads(path.read_text(encoding="utf-8"))
        print(f"OK  {path.relative_to(ROOT)}")
    for path in YAML_FILES:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(loaded, dict):
            raise SystemExit(f"{path} did not parse as a mapping")
        print(f"OK  {path.relative_to(ROOT)}")
    models = json.loads((ROOT / "kit/prepare/models.json").read_text(encoding="utf-8"))
    for name, model in models.items():
        if not model.get("repo") or not model.get("revision") or not model.get("files"):
            raise SystemExit(f"Incomplete model pin: {name}")
        if len(model["revision"]) != 40:
            raise SystemExit(f"Model revision is not a full commit: {name}")
    images = json.loads((ROOT / "kit/prepare/images.json").read_text(encoding="utf-8"))
    for name, ref in images.items():
        if "@sha256:" not in ref:
            raise SystemExit(f"Image is not digest-pinned: {name}")
    print("Configuration validation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
