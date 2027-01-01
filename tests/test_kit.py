import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from installer import check
from installer.check import check_bindings

import prepare


class OfflineKit(unittest.TestCase):
    def test_pins(self):
        for _, (url, size, digest) in prepare.DOWNLOADS.items():
            self.assertTrue(url.startswith("https://"))
            self.assertNotIn("/main/", url)
            self.assertGreater(size, 0)
            self.assertRegex(digest, r"^(?:[a-f0-9]{64}|[a-f0-9]{40})$")
        shards = sorted(p for p in prepare.DOWNLOADS if "/UD-Q4_K_XL/" in p)
        self.assertEqual(len(shards), 2)
        self.assertEqual(sum(prepare.DOWNLOADS[p][1] for p in shards), 36239364384)
        self.assertIn(shards[0], Path("installer/llama-qwen4.service").read_text())
        for ref in prepare.IMAGES.values():
            self.assertRegex(ref, "@sha256:[a-f0-9]{64}$")

    def test_manifest_sources(self):
        models = json.loads(Path("kit/prepare/models.json").read_text())
        images = json.loads(Path("kit/prepare/images.json").read_text())
        self.assertEqual(set(models), {"qwen", "bge-m3", "bge-reranker-v2-m3", "speech"})
        self.assertEqual(set(images), {"webui", "qdrant", "docling", "searxng"})
        extras = {str(dest) for _, dest in prepare.extras()}
        self.assertIn("README.md", extras)
        self.assertIn("docs/ubuntu-install.md", extras)
        self.assertIn("installer/offline-test.pdf", extras)
        self.assertIn("prepare/models.json", extras)
        inventory = prepare.inventory()
        self.assertIn("packages.tar", inventory)
        self.assertIn("images/webui.tar", inventory)

    def test_hash_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "config.json"
            p.write_bytes(b"{}")
            prepare.validate(p, 2, hashlib.sha1(b"blob 2\0{}").hexdigest())
            prepare.validate(p, 2, hashlib.sha256(b"{}").hexdigest())
            with self.assertRaises(ValueError):
                prepare.validate(p, 2, "0" * 64)
            with self.assertRaises(ValueError):
                prepare.validate(p, 3, hashlib.sha256(b"{}").hexdigest())

    def test_plan_and_cli_errors(self):
        result = subprocess.run(
            ["python3", "kit/prepare.py", "plan"], check=True, capture_output=True, text=True
        )
        self.assertIn("GB for ISO, models and sources", result.stdout)
        self.assertIn("webui", result.stdout)
        missing = subprocess.run(["python3", "kit/prepare.py", "build"], capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("mounted destination", missing.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            missing_kit = subprocess.run(
                ["python3", "kit/prepare.py", "verify", tmp], capture_output=True, text=True
            )
            self.assertNotEqual(missing_kit.returncode, 0)
            self.assertIn("Missing kit directory", missing_kit.stderr + missing_kit.stdout)

    def test_download_reuses_valid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "blob.bin"
            path.write_bytes(b"abcd")
            digest = hashlib.sha256(b"abcd").hexdigest()
            with patch("subprocess.run") as run:
                prepare.download(path, "https://example.invalid/blob.bin", 4, digest)
                run.assert_not_called()
            path.write_bytes(b"abce")
            with self.assertRaises(ValueError):
                prepare.download(path, "https://example.invalid/blob.bin", 4, digest)

    def test_package_check_detects_missing_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "packages.tar"
            with tarfile.open(archive, "w") as tar:
                entry = tarfile.TarInfo("Packages")
                entry.size = 1
                tar.addfile(entry, io.BytesIO(b"-"))
            with self.assertRaises(ValueError):
                prepare.package_check(archive)

    def test_build_and_verify_with_fixtures(self):
        def fake_download(path, *_):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"model or ISO")

        def fake_image(path, name, _):
            (path / f"{name}.tar").write_bytes(b"image")
            return f"ai-usb/{name}:offline sha256:mock\n"

        def fake_packages(path):
            with tarfile.open(path / "packages.tar", "w") as archive:
                files = ["Packages"]
                for pkg in Path("installer/packages.txt").read_text().splitlines():
                    files.append("./" + pkg + "_1_amd64.deb")
                for file in files:
                    entry = tarfile.TarInfo(file)
                    entry.size = 1
                    archive.addfile(entry, io.BytesIO(b"-"))

        with tempfile.TemporaryDirectory() as tmp, patch.object(prepare, "download", fake_download), patch.object(
            prepare, "export_image", fake_image
        ), patch.object(prepare, "packages", fake_packages), patch("shutil.disk_usage") as usage:
            usage.return_value.free = 128 * 10**9
            folder = Path(tmp) / "AI-USB"
            prepare.build(folder)
            prepare.verify(folder)
            self.assertTrue((folder / "installer/offline-test.pdf").is_file())
            self.assertTrue((folder / "docs/ubuntu-install.md").is_file())
            self.assertTrue((folder / "prepare/models.json").is_file())
            with self.assertRaises(ValueError):
                prepare.build(folder)
            (folder / "images/docling.tar").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                prepare.verify(folder)
            (folder / ".building").touch()
            with self.assertRaises(ValueError):
                prepare.verify(folder)
            (folder / "SHA256SUMS").unlink()
            (folder / ".building").unlink()
            with self.assertRaises(ValueError):
                prepare.verify(folder)

        with tempfile.TemporaryDirectory() as tmp, patch("shutil.disk_usage") as usage:
            usage.return_value.free = 10
            with self.assertRaises(ValueError):
                prepare.build(Path(tmp) / "AI-USB")

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI required")
    def test_compose(self):
        for online in (True, False):
            cmd = ["docker", "compose", "-f", "installer/compose.yaml"]
            if online:
                cmd += ["--profile", "online"]
            result = subprocess.check_output(
                cmd + ["config", "--format", "json"],
                env=dict(os.environ, WEBUI_SECRET_KEY="demo", QDRANT_API_KEY="demo", LLAMA_API_KEY="demo"),
            )
            services = json.loads(result)["services"]
            self.assertEqual("searxng" in services, online)
            self.assertEqual(len(services), 4 if online else 3)
            for service in services.values():
                self.assertEqual(service["pull_policy"], "never")
                # Compose accepts a badly quoted value, but Docker then refuses to create the container.
                self.assertEqual(service["security_opt"], ["no-new-privileges:true"])
                for port in service.get("ports", []):
                    self.assertEqual(port["host_ip"], "127.0.0.1")
            env = services["open-webui"]["environment"]
            self.assertEqual(env["HOST"], "127.0.0.1")
            self.assertEqual(env["OFFLINE_MODE"], "true")
            self.assertEqual(env["ENABLE_WEB_SEARCH"], "false")
            self.assertEqual(env["EMBEDDING_MODEL"], "/models/bge-m3")

    def test_listener_guard(self):
        check_bindings("LISTEN 0 128 127.0.0.1:8081 0.0.0.0:*")
        check_bindings("LISTEN 0 128 [::1]:3000 [::]:*")
        check_bindings("short")
        for host in ["0.0.0.0", "192.168.1.1", "*", "[::]"]:
            with self.assertRaises(SystemExit):
                check_bindings(f"LISTEN 0 128 {host}:3000 *:*")
        with self.assertRaises(SystemExit):
            check_bindings("LISTEN 0 128 0.0.0.0:4000 0.0.0.0:*")

    def test_local_acceptance_requires_pdf_text(self):
        responses = {
            "/v1/models": {"data": [{"id": "qwen4"}]},
            "/v1/chat/completions": {"choices": [{"message": {"content": "OK"}}]},
        }

        open_llama = False
        props = {"error": None}

        def fake_probe(port, path, headers=None, *args):
            self.assertIn(port, [8081, 5001, 6333, 3000])
            if path == "/props" and props["error"]:
                raise props["error"]
            if port == 8081 and (headers or {}).get("Authorization") != "Bearer llama-demo" and not open_llama:
                raise check.error.HTTPError("http://127.0.0.1:8081" + path, 401, "Unauthorized", {}, None)
            return json.dumps(responses.get(path, {})).encode()

        env = "QDRANT_API_KEY=demo\nLLAMA_API_KEY=llama-demo"
        with patch.object(check, "probe", fake_probe), patch.object(
            Path, "read_text", return_value=env
        ), patch.object(subprocess, "check_output") as output:
            output.side_effect = ["", b'{"document":{"md_content":"OFFLINE-AI-7284"}}']
            check.main()
            output.side_effect = ["", b'{"document":{"md_content":"no identifier"}}']
            with self.assertRaises(SystemExit):
                check.main()
            open_llama = True
            output.side_effect = [""]
            with self.assertRaisesRegex(SystemExit, "without an API key"):
                check.main()
            for error, message in (
                (check.error.URLError("refused"), "stopped answering"),
                (check.error.HTTPError("http://127.0.0.1:8081/props", 404, "Not Found", {}, None), "Expected 401"),
            ):
                props["error"] = error
                output.side_effect = [""]
                with self.subTest(message=message), self.assertRaisesRegex(SystemExit, message):
                    check.main()

        with patch.object(Path, "read_text", return_value="QDRANT_API_KEY=demo"):
            with self.assertRaisesRegex(SystemExit, "LLAMA_API_KEY"):
                check.main()

        with patch.object(Path, "read_text", return_value="WEBUI_SECRET_KEY=demo"):
            with self.assertRaises(SystemExit):
                check.main()

    def test_shell_syntax(self):
        for file in [
            "kit/prepare/packages.sh",
            "installer/install.sh",
            "installer/backup.sh",
            "gateway/activate.sh",
            "gateway/test.sh",
            "gateway/qwen_context.sh",
            "remote/edit.sh",
            "remote/opencode",
            "remote/open-service.sh",
            "remote/fix-dns.sh",
        ]:
            subprocess.run(["bash", "-n", file], check=True)

    def test_layout(self):
        self.assertTrue(Path("kit/prepare.py").is_file())
        self.assertTrue(Path("kit/prepare/models.json").is_file())
        self.assertEqual(prepare.HERE, Path(__file__).resolve().parents[1])
        self.assertEqual(prepare.USB_NAME, "AI-USB")


if __name__ == "__main__":
    unittest.main()
