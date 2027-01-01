import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Sanitize(unittest.TestCase):
    def test_repository_sanitization_script(self):
        result = subprocess.run(["python3", "scripts/sanitize_check.py"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_config_validation_script(self):
        result = subprocess.run(["python3", "scripts/validate_config.py"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_no_tracked_env_file(self):
        tracked = subprocess.check_output(["git", "ls-files"], cwd=ROOT, text=True).splitlines()
        self.assertNotIn(".env", tracked)
        self.assertNotIn("gateway/.env", tracked)
        self.assertIn("gateway/.env.example", tracked)
        self.assertNotIn(".sanitize-local", tracked)

    def test_personal_data_is_found_without_repeating_it(self):
        scan = runpy.run_path(str(ROOT / "scripts/sanitize_check.py"))["scan"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / "page.md"
            page.write_text("100.64.0.10 /home/operator/x someone@example.com host.<your-tailnet>.ts.net 127.0.0.1\n")
            (root / ".sanitize-local").write_text("# own words\nblue[- ]?heron\n")
            self.assertEqual(scan(root), [])
            # Made-up values, joined here so that the check does not find them in this file.
            for kind, text in {
                "tailnet name": "host.tail" + "0a1b2c.ts.net",
                "Tailscale address": "100.70." + "1.2",
                "home folder": "/Users" + "/someone/x",
                "email address": "someone" + "@mail.test",
                "AWS access key": "AKIA" + "A" * 16,
                "AWS account id": "arn:aws:iam:" + ":" + "1" * 12 + ":user/x",
                "API token": "ghp_" + "a" * 30,
                "word from .sanitize-local": "Blue Heron",
            }.items():
                with self.subTest(kind=kind):
                    page.write_text("first line\n" + text + "\n")
                    (problem,) = scan(root)
                    self.assertTrue(problem.startswith(kind), problem)
                    self.assertNotIn(text, problem)
