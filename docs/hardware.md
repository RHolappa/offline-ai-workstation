# Hardware

## Requirements

The installer expects:

- Ubuntu Desktop 24.04 AMD64, installed locally, with LUKS/LVM encryption
- NVIDIA GPU with Ada compute capability 8.9 and 12 GB VRAM
- 64 GB system RAM
- At least 140 GB free on the Ubuntu SSD after installation, plus room for documents
- A separate 128 GB or larger USB SSD or stick for the offline kit, with an exFAT data partition

The CUDA build targets architecture 89. A different GPU needs a matching `CMAKE_CUDA_ARCHITECTURES` value in `installer/install.sh` and `gateway/llama_upgrade.py`, and a fresh rehearsal.

The scripts have no shared-disk or WSL mode. Use a regular administrator account whose name is not `ai`.

## Reference hardware

The original workstation rehearsal plan used this layout. Treat it as a reference, not a requirement:

- GPU class: NVIDIA GeForce RTX 4070 Super
- Memory: 64 GB RAM
- Kit media: WD My Passport 1 TB USB SSD
- Windows disk left untouched: Samsung 9100 Pro 4 TB
- Ubuntu disk: Crucial T700 1 TB

Confirm models, interfaces, and serial numbers on the actual PC before accepting any disk change. If Windows is on the disk you intended for Ubuntu, stop before erasing anything.

## Disk handling

- Back up important files to a separate drive and test a restore.
- Keep the BitLocker recovery key off the PC and off the install stick.
- If practical, disconnect or disable the Windows drive during Ubuntu setup so its EFI partition stays untouched.
- Use a full Windows shutdown. Keep BIOS updates and memory tuning separate from installation.

## After install

Leave about 140 GB free on Ubuntu for models, containers, and working data. Documents and the vector database grow beyond the model payload. Keep a verified copy of the exact USB media used for the install.
