"""Assemble the offline files directly on an already mounted Ventoy partition."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

KIT = Path(__file__).resolve().parent
HERE = Path(os.environ.get("AI_KIT_ROOT", KIT.parent)).resolve()
USB_NAME = os.environ.get("AI_USB_NAME", "AI-USB")
UBUNTU = "ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391"
ISO = "ubuntu-24.04.5.1-desktop-amd64.iso"
IMAGES = json.loads((KIT / "prepare/images.json").read_text())
MODELS = json.loads((KIT / "prepare/models.json").read_text())
DOWNLOADS = {
    ISO: (
        "https://releases.ubuntu.com/24.04/" + ISO,
        6250332160,
        "4da4a0c9035da8e68a59a838674f403f0a54472c78a83b4fb7f78d03588f85a7",
    ),
    "llama.tar.gz": (
        "https://codeload.github.com/ggml-org/llama.cpp/tar.gz/221f47fe6e5871505825470cbd5ed77cf2100f75",
        41080098,
        "2d11e8e15b8764255c64d4a1d6ab316e43d09fb2cdab29d474e63196d031e8ac",
    ),
    "whisper.tar.gz": (
        "https://codeload.github.com/ggml-org/whisper.cpp/tar.gz/refs/tags/v1.9.6",
        10064959,
        "7ab15dc88022d2425ad94dcffd8abbf1b6d7018089b4e48d6b40780738e0b445",
    ),
}
for folder, model in MODELS.items():
    for name, (size, digest) in model["files"].items():
        url = f"https://huggingface.co/{model['repo']}/resolve/{model['revision']}/{name}"
        DOWNLOADS[f"models/{folder}/{name}"] = (url, size, digest)


def checksum(path, git_blob=False):
    h = hashlib.sha1() if git_blob else hashlib.sha256()
    if git_blob:
        h.update(f"blob {path.stat().st_size}\0".encode())
    with path.open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024**2), b""):
            h.update(block)
    return h.hexdigest()


def validate(path, size, digest):
    if path.stat().st_size != size or checksum(path, len(digest) == 40) != digest:
        raise ValueError(f"Wrong length or digest for {path}. Inspect the file before retrying.")


def download(path, url, size, digest):
    print(f"Checking {path.name} ({size:,} bytes)", flush=True)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(path.suffix + ".partial")
        if not part.exists() or part.stat().st_size < size:
            subprocess.run(
                [
                    "curl",
                    "--fail",
                    "--location",
                    "--retry",
                    "5",
                    "--proto",
                    "=https",
                    "--continue-at",
                    "-",
                    "--output",
                    part,
                    url,
                ],
                check=True,
            )
        validate(part, size, digest)
        part.replace(path)
    else:
        validate(path, size, digest)


def packages(dest=None):
    cmd = ["docker", "run", "--rm", "--platform=linux/amd64", "-v", f"{HERE}:/kit:ro"]
    if dest is not None:
        cmd += ["-v", f"{dest}:/out"]
    cmd += [UBUNTU, "bash", "/kit/kit/prepare/packages.sh", "check" if dest is None else "build"]
    subprocess.run(cmd, check=True)


def export_image(folder, name, ref):
    tag = f"ai-usb/{name}:offline"
    target = folder / f"{name}.tar"
    subprocess.run(["docker", "pull", "--platform=linux/amd64", ref], check=True)
    subprocess.run(["docker", "tag", ref, tag], check=True)
    output = subprocess.check_output(
        [
            "docker",
            "image",
            "inspect",
            "--platform=linux/amd64",
            "--format",
            "{{.Os}}/{{.Architecture}} {{.Id}}",
            tag,
        ],
        text=True,
    )
    platform, _ = output.split()
    if platform != "linux/amd64":
        raise ValueError(f"{name} has wrong architecture: {platform}")
    tmp = target.with_suffix(".partial")
    with tmp.open("wb") as out:
        subprocess.run(["docker", "image", "save", "--platform=linux/amd64", tag], stdout=out, check=True)
    # Docker's classic store reports a config digest, containerd can report a
    # manifest digest. Read the config from the exported tar for both stores.
    with tarfile.open(tmp, "r:") as archive:
        records = json.load(archive.extractfile("manifest.json"))
        if len(records) != 1 or not {tag, "docker.io/" + tag}.intersection(records[0].get("RepoTags") or []):
            raise ValueError(f"Unexpected image archive for {tag}")
        raw = archive.extractfile(records[0]["Config"]).read()
        config = json.loads(raw)
        if (config["os"], config["architecture"]) != ("linux", "amd64"):
            raise ValueError(f"Wrong exported platform for {tag}")
        config_id = "sha256:" + hashlib.sha256(raw).hexdigest()
    tmp.replace(target)
    return f"{tag} {ref.split('@')[1]} {config_id}\n"


def package_check(path):
    with tarfile.open(path, "r:") as archive:
        files = [f.name.removeprefix("./") for f in archive if f.isfile()]
    if "Packages" not in files or not any(f.startswith("wheels/python_telegram_bot-") for f in files):
        raise ValueError("Missing APT index or Telegram wheels")
    for package in (HERE / "installer/packages.txt").read_text().splitlines():
        if not any(f.startswith(package + "_") and f.endswith(".deb") for f in files):
            raise ValueError(f"Missing package {package}")


USB_COPIES = {
    Path("README.md"): Path("README.md"),
    Path("kit/prepare/images.json"): Path("prepare/images.json"),
    Path("kit/prepare/models.json"): Path("prepare/models.json"),
}


def extras():
    yield from USB_COPIES.items()
    for folder in ("installer", "docs"):
        root = HERE / folder
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and not path.name.startswith(".") and "__pycache__" not in path.parts:
                relative = path.relative_to(HERE)
                yield relative, relative


def inventory():
    return sorted(
        list(DOWNLOADS)
        + [str(dest) for _, dest in extras()]
        + ["packages.tar", "images/ids.txt"]
        + [f"images/{name}.tar" for name in IMAGES]
    )


def manifest(folder):
    for name in inventory():
        path = folder / name
        if not path.is_file() or path.is_symlink() or not path.stat().st_size:
            raise ValueError(f"Missing or invalid payload {name}")
        yield f"{checksum(path)}  {name}\n"


def build(folder):
    marker = folder / ".building"
    if folder.exists() and not marker.exists() and any(folder.iterdir()):
        raise ValueError(f"{folder} already contains files. Choose a fresh destination.")
    folder.mkdir(exist_ok=True)
    marker.touch()
    (folder / "SHA256SUMS").unlink(missing_ok=True)
    missing = sum(size for name, (_, size, _) in DOWNLOADS.items() if not (folder / name).exists())
    if shutil.disk_usage(folder).free < missing + 43_000_000_000:
        raise ValueError("Insufficient room for payload plus 43 GB package and image allowance.")
    for src, dest in extras():
        (folder / dest).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(HERE / src, folder / dest)
    packages(folder)
    package_check(folder / "packages.tar")
    images = folder / "images"
    images.mkdir(exist_ok=True)
    ids = [export_image(images, name, ref) for name, ref in IMAGES.items()]
    (images / "ids.txt").write_text("".join(ids))
    for name, info in DOWNLOADS.items():
        download(folder / name, *info)
    print("Hashing the finished media. Keep the final hash separately.", flush=True)
    sums = folder / "SHA256SUMS"
    sums.write_text("".join(manifest(folder)))
    marker.unlink()
    print(f"{checksum(sums)}  SHA256SUMS")


def verify(folder):
    if (folder / ".building").exists():
        raise ValueError("Incomplete build")
    sums = folder / "SHA256SUMS"
    if not sums.is_file() or sums.is_symlink():
        raise ValueError("Missing SHA256SUMS")
    if sums.read_text().splitlines(True) != list(manifest(folder)):
        raise ValueError("Checksum mismatch or wrong kit version")
    print(f"Files verified. Compare this with the separately recorded hash: {checksum(sums)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "check-packages", "build", "verify"])
    parser.add_argument("destination", nargs="?", type=Path, help="Existing mounted directory")
    args = parser.parse_args()
    if args.action == "plan":
        total = sum(size for _, size, _ in DOWNLOADS.values())
        print(f"{total / 1e9:.2f} GB for ISO, models and sources, plus packages and containers.")
        print("Recommended media: 128 GB or larger, exFAT, Ventoy installed separately.")
        for name, ref in IMAGES.items():
            print(name, ref)
    elif args.action == "check-packages":
        packages()
    else:
        if not args.destination or not args.destination.is_dir():
            parser.error("Specify an existing mounted destination directory.")
        folder = args.destination.resolve() / USB_NAME
        if folder.is_symlink():
            raise ValueError(f"Refusing to follow an {USB_NAME} symlink")
        if args.action == "verify" and not folder.is_dir():
            raise ValueError(f"Missing kit directory {folder}")
        (build if args.action == "build" else verify)(folder)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, tarfile.TarError) as exc:
        sys.exit(f"Stopped: {exc}")
