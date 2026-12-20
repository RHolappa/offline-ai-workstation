import subprocess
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
