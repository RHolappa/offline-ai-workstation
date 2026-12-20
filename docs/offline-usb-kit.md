# Offline USB kit

Build the payload on a connected computer, then keep the workstation disconnected from the start of Ubuntu installation through the first document search.

## Build machine

Use a Mac or Linux machine with Python 3.10+, curl, Docker Engine 29+ with Compose v2 or newer, and working Linux AMD64 containers. On Apple Silicon, enable x86-64 emulation in Docker Desktop and allow access to the project and USB volume. Reserve at least 35 GB of additional Docker storage. Keep the computer powered and awake.

The builder writes a new `AI-USB` folder. It never partitions a device, flashes firmware, or selects an OS disk. Installing Ventoy and installing Ubuntu are separate manual operations that can erase data.

## Payload size

| Payload | Approximate size in decimal GB |
| --- | ---: |
| Ubuntu Desktop 24.04.5.1 AMD64 | 6.25 |
| Qwen4-35B-A3B UD-Q4_K_XL, both shards | 36.24 |
| BGE-M3, BGE reranker, optional vision projector, and Whisper source archives | 7.16 |
| Offline APT pool including spare Desktop dependencies | 5.55 |
| Four compressed registry images | 6.43 |

These total about 61.6 GB before Docker export differences, wheels, filesystem overhead, and temporary files. The builder checks for about 93 GB free on the first run.

Model pins live in `kit/prepare/models.json`. Image pins live in `kit/prepare/images.json`. Change those files only together with the matching hashes and a new rehearsal.

## Prepare the USB

1. Back up the USB device. Use the [official Ventoy installer](https://www.ventoy.net/en/doc_start.html) on Windows or Linux, selecting the USB by capacity and model. This **erases the USB**. The first large partition should be exFAT. FAT32 cannot store the model shards. Leave the small EFI partition alone.
2. Mount the large partition. The commands below use `/path/to/mounted/ventoy` as that mount point.
3. From the repository root:

```sh
python3 kit/prepare.py plan
python3 kit/prepare.py check-packages
python3 kit/prepare.py build "/path/to/mounted/ventoy"
```

The first command is read-only. The second runs a temporary container to check dependency resolution. The third downloads the payload and creates a checksum manifest. It also uses Docker image tags under `ai-usb/`.

4. Save the final **SHA256SUMS hash** somewhere separate from the stick. Eject and remount the USB, then verify:

```sh
python3 kit/prepare.py verify "/path/to/mounted/ventoy"
```

5. Keep the ISO inside the folder. Ventoy discovers it there. Test that the PC can boot it in UEFI mode and enter **Try Ubuntu** without touching a disk. Secure Boot can require [Ventoy key enrollment](https://www.ventoy.net/en/doc_secure.html). If firmware rejects Ventoy, use a second USB flashed with the verified Ubuntu ISO for boot and keep this one for data. Do not bypass firmware protections to solve a media problem.

If a build stops, rerun `build` with the same destination. It rechecks completed downloads and resumes partial transfers when the server supports ranges. An existing finished kit is protected from overwrite. If a pinned hash fails, investigate that file and the publisher before retrying. Never edit the expected hash to silence an error.

For current Ubuntu archive availability and independent verification see [Ubuntu releases](https://releases.ubuntu.com/24.04/) and [Ubuntu image verification](https://ubuntu.com/tutorials/how-to-verify-ubuntu).

## Paths

`kit/prepare.py` resolves the repository root from its own location. You can override the repository root with `AI_KIT_ROOT` and the USB folder name with `AI_USB_NAME` (default `AI-USB`). The finished `AI-USB` folder includes `README.md`, `docs/`, and `installer/` so the offline install can follow the same guides without a network.
