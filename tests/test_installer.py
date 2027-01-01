import ast
import asyncio
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]


class InstallerFiles(unittest.TestCase):
    def test_systemd_units_bind_loopback(self):
        llama = (ROOT / "installer/llama-qwen4.service").read_text()
        whisper = (ROOT / "installer/whisper-local.service").read_text()
        self.assertIn("--host 127.0.0.1 --port 8081", llama)
        self.assertIn("--host 127.0.0.1 --port 8082", whisper)
        self.assertIn("User=ai", llama)
        self.assertIn("NoNewPrivileges=true", llama)
        self.assertIn("LoadCredential=llama.key:/srv/ai/stack/llama.key", llama)
        self.assertIn("--api-key-file %d/llama.key", llama)
        self.assertIn("ProtectSystem=strict", whisper)
        self.assertNotIn("0.0.0.0", llama + whisper)

    def test_compose_and_packages(self):
        compose = (ROOT / "installer/compose.yaml").read_text()
        self.assertIn('HOST: 127.0.0.1', compose)
        self.assertIn("127.0.0.1:6333:6333", compose)
        self.assertIn("pull_policy: never", compose)
        packages = [line for line in (ROOT / "installer/packages.txt").read_text().splitlines() if line]
        self.assertIn("docker.io", packages)
        self.assertIn("restic", packages)
        self.assertEqual(len(packages), len(set(packages)))

    def test_install_and_backup_safety(self):
        install = (ROOT / "installer/install.sh").read_text()
        backup = (ROOT / "installer/backup.sh").read_text()
        self.assertIn("Use the local console.", install)
        self.assertIn("Type INSTALL", install)
        self.assertIn("ufw default deny incoming", install)
        self.assertIn("docs/*", install)
        self.assertIn("chmod 644 searxng/settings.yml", install)
        self.assertIn("umask 077", install)
        self.assertIn("mountpoint -q", backup)
        self.assertIn("/srv/ai/{data,docs,stack,records,notes,inbox}", backup)
        usage = subprocess.run(["bash", "installer/install.sh"], capture_output=True, text=True)
        self.assertEqual(usage.returncode, 2)
        missing = subprocess.run(["bash", "installer/backup.sh"], capture_output=True, text=True)
        self.assertNotEqual(missing.returncode, 0)

    def test_offline_pdf_contains_identifier(self):
        pdf = (ROOT / "installer/offline-test.pdf").read_bytes()
        self.assertTrue(pdf.startswith(b"%PDF-"))
        self.assertIn(b"OFFLINE-AI-7284", pdf)

    def test_research_prompt_is_english(self):
        text = (ROOT / "installer/research.txt").read_text()
        self.assertIn("research assistant", text)
        self.assertIn("Gaps", text)


class ArchiveTools(unittest.TestCase):
    def setUp(self):
        self.aiohttp = MagicMock()
        self.pydantic = MagicMock()

        class BaseModel:
            pass

        def Field(default="", description=""):
            return default

        self.pydantic.BaseModel = BaseModel
        self.pydantic.Field = Field
        modules = {"aiohttp": self.aiohttp, "pydantic": self.pydantic}
        self.module_patch = patch.dict(sys.modules, modules)
        self.module_patch.start()
        self.addCleanup(self.module_patch.stop)
        sys.modules.pop("archives", None)
        sys.path.insert(0, str(ROOT / "installer"))
        self.addCleanup(lambda: sys.path.remove(str(ROOT / "installer")))
        import archives

        self.archives = archives
        self.tools = archives.Tools()

    def test_source_parses(self):
        ast.parse((ROOT / "installer/archives.py").read_text())

    def test_europeana_requires_key(self):
        result = asyncio.run(self.tools.europeana_search("maps"))
        self.assertIn("missing", result)

    def test_finna_and_europeana_format_results(self):
        class Response:
            def __init__(self, payload, status=200):
                self.payload = payload
                self.status = status

            async def json(self):
                return self.payload

            def raise_for_status(self):
                if self.status >= 400:
                    raise RuntimeError("http")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class Session:
            def __init__(self, payload, status=200):
                self.payload = payload
                self.status = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def get(self, *args, **kwargs):
                return Response(self.payload, self.status)

        self.aiohttp.ClientTimeout = MagicMock()
        self.aiohttp.ClientSession = lambda timeout=None: Session(
            {"records": [{"id": "abc", "title": "Map", "year": "1901"}]}
        )
        finna = json.loads(asyncio.run(self.tools.finna_search("map", limit=99)))
        self.assertEqual(finna[0]["url"], "https://www.finna.fi/Record/abc")

        self.tools.valves.EUROPEANA_KEY = "demo"
        self.aiohttp.ClientSession = lambda timeout=None: Session(
            {"items": [{"title": "Photo", "year": "1910", "guid": "https://example.invalid/1"}]}
        )
        europeana = json.loads(asyncio.run(self.tools.europeana_search("photo")))
        self.assertEqual(europeana[0]["title"], "Photo")

        self.aiohttp.ClientSession = lambda timeout=None: Session({}, status=503)
        failed = asyncio.run(self.tools.europeana_search("photo"))
        self.assertIn("HTTP 503", failed)
