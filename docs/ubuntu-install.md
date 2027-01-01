# Ubuntu install

Keep the workstation disconnected. Confirm disk models and serial numbers before any change that can erase data. See [hardware.md](hardware.md).

## Install Ubuntu locally

1. Back up important files. In Windows PowerShell, record the physical drive for C: and both serial numbers if Windows is present.

```powershell
Get-Partition -DriveLetter C | Get-Disk | Format-List Number,FriendlyName,SerialNumber,Size
Get-Disk | Format-Table Number,FriendlyName,SerialNumber,Size,PartitionStyle
```

2. Disconnect Ethernet and Wi-Fi. Boot the Ventoy Ubuntu ISO. In the live environment run `lsblk -d -o NAME,MODEL,SERIAL,SIZE`. Confirm the spare disk again. Follow [Ubuntu's interactive installer](https://ubuntu.com/tutorials/install-ubuntu-desktop). Use the default desktop selection, skip updates and third-party downloads, select only the verified spare disk, and choose LVM with passphrase encryption. Record the passphrase separately. Read the final list of partitions being modified before proceeding.
3. Boot the encrypted Ubuntu installation without the USB. Confirm that each OS boots using the firmware menu if Windows remains on another disk. Use a regular administrator account with a name other than `ai`.

## Two-pass offline install

Reinsert the USB and open Terminal in its `AI-USB` directory. Compare the entire `SHA256SUMS` hash against the value saved on the build computer. Stop on any difference.

```sh
sha256sum SHA256SUMS
```

Verify the installer before granting it privileges:

```sh
grep -F '  installer/install.sh' SHA256SUMS | sha256sum --strict -c - &&
  sudo bash installer/install.sh packages
```

The installer verifies all files, stages a local package index, and simulates the install without allowing package removals. Review it at the console. Type `INSTALL` only if the plan is correct. The script installs the matching kernel and driver packages, enables UFW with incoming connections denied, creates the restricted `ai` account, copies models to `/srv/ai`, and imports all four images. It uses only the local file repository for these APT commands.

Eject the USB when instructed. Reboot into Ubuntu and unlock the disk. Then run the second pass:

```sh
sudo bash /var/lib/ai-offline/installer/install.sh services
```

This checks the driver and container GPU access, restarts Docker, compiles llama.cpp for Ada compute capability 8.9, creates local secrets, and starts the stack. It copies Open WebUI's bundled caches before mounting persistent storage and runs an isolated embedding and reranking test with networking disabled.

The driver comes from Ubuntu's [precompiled NVIDIA modules](https://documentation.ubuntu.com/server/how-to/graphics/install-nvidia-drivers/). Docker administration stays with sudo. The `ai` user has no Docker privileges.

## Prove it works while still disconnected

- Repeat the service checks with `sudo bash /var/lib/ai-offline/installer/install.sh test`.
- Open **http://127.0.0.1:3000**. Create the first admin immediately, close registration, choose **qwen4**, and verify a reply. Check Documents settings for Docling, hybrid search, and both local BGE directories. Some WebUI settings persist after first boot. The [offline setting](https://docs.openwebui.com/reference/env-configuration/) requires local model files and does not enforce network isolation.
- In Workspace → Knowledge, create a collection and upload `/var/lib/ai-offline/installer/offline-test.pdf`. Start a new chat, select the collection with **#**, and ask **What is the installation card test identifier?** Expect **OFFLINE-AI-7284** and an openable citation. Test a scanned, non-sensitive receipt separately. A text PDF alone cannot prove OCR quality. Use `installer/research.txt` as an optional research prompt.
- Reboot once more without the stick or network and repeat the query. Verify `sudo ss -ltnp`, `sudo ufw status verbose`, and `sudo docker compose -f /srv/ai/stack/compose.yaml ps`. Only loopback should serve the stack. [Docker's port publishing](https://docs.docker.com/engine/network/port-publishing/) needs explicit loopback bindings even with UFW enabled.

| Local endpoint | Expected service |
| --- | --- |
| 127.0.0.1:3000 | Open WebUI v0.14.3 (v0.14.0 on media built before this version was pinned) |
| 127.0.0.1:8081 | llama.cpp, local Qwen4, with generated API key |
| 127.0.0.1:6333 | Qdrant with generated API key |
| 127.0.0.1:5001 | Docling Serve with bundled models |
| 127.0.0.1:8082 | Optional Whisper, disabled initially |
| 127.0.0.1:8080 | Optional SearXNG, disabled initially |

## Optional features

- **Speech:** `sudo bash /var/lib/ai-offline/installer/install.sh speech` builds the CPU Whisper service. Test audio in the languages you need before relying on it.
- **Backups:** initialize restic on a separate external volume, then run `sudo bash /var/lib/ai-offline/installer/backup.sh "/media/$USER/BACKUP"`. The script pauses running stack containers and restarts them on exit. It includes data, documents, application secrets, and inbox, and excludes downloadable models.
- **SearXNG:** only if the workstation will be connected later, run `sudo docker compose -f /srv/ai/stack/compose.yaml --profile online up -d --pull never searxng`, enable Web Search in Open WebUI, and review the query destination.
- **Archive queries:** inspect `installer/archives.py` before pasting it into Workspace → Tools. It sends search terms to Finna or Europeana. Do not enable external tools in private chats. These integrations have not been tested live.
- **Updates:** require new media or an independently verified update bundle. Avoid `docker compose pull` with this offline configuration. Open WebUI has its own update script, described below. For llama.cpp see [performance.md](performance.md).

## Updating only Open WebUI

On a connected computer with Docker, from a checkout of this repository, export the pinned image:

```sh
version=0.14.3
ref=$(python3 -c 'import json; print(json.load(open("kit/prepare/images.json"))["webui"])')
docker pull --platform=linux/amd64 "$ref"
docker tag "$ref" "ai-usb/webui:$version"
docker image save --platform=linux/amd64 "ai-usb/webui:$version" -o webui.tar
shasum -a 256 webui.tar
```

Write the hash down separately and move `webui.tar` to the workstation. Then run there, from a checkout of this repository:

```sh
sudo bash installer/update-webui.sh webui.tar SHA256 0.14.3
```

The script checks the archive, keeps the old image as `ai-usb/webui:before-0.14.3`, and backs up `/srv/ai/data/webui` to `/srv/ai/backup`. If the new version does not come up, it restores both. The failed version's data then stays in `/srv/ai/data/webui.failed-*` until you delete it. The backup contains chats and password hashes, so keep it private.

## Upgrading an install made before the llama-server API key

Installs from before this change run `llama-server` without a key. With the network unplugged, from a checkout of this repository:

```sh
sudo sh -c 'umask 077; openssl rand -hex 32 > /srv/ai/stack/llama.key'
sudo sh -c 'printf "LLAMA_API_KEY=%s\n" "$(cat /srv/ai/stack/llama.key)" >> /srv/ai/stack/.env'
sudo install -m 644 installer/llama-qwen4.service installer/compose.yaml /var/lib/ai-offline/installer/
sudo install -m 644 installer/llama-qwen4.service /etc/systemd/system/
sudo install -m 600 installer/compose.yaml /srv/ai/stack/
sudo systemctl daemon-reload
sudo systemctl restart llama-qwen4
sudo docker compose -f /srv/ai/stack/compose.yaml up -d --pull never
```

Open WebUI keeps connection settings in its own database after first start. In **Admin Settings → Connections**, set the key of the `http://127.0.0.1:8081/v1` connection to the value of `/srv/ai/stack/llama.key`. If you use the gateway, run `sudo cat /srv/ai/stack/llama.key | python3 init.py --llama-key-stdin` in `gateway/` and restart it. If you applied `qwen_context.sh`, run it again so the larger-context setting also uses the key. It rewrites an override without the key and ignores backups from before this change.
