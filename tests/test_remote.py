import os
import runpy
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "remote/connect.py"
FORBIDDEN = (
    "tail" + "b89854",
    "100.81." + "246",
    "/home/" + "koti",
    "koti" + "-ai",
    "etay" + "hteys",
)


class RemoteAccess(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"TS_HOSTNAME": "workstation", "REMOTE_USER": "operator"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.client = runpy.run_path(str(CLIENT))
        self.peer = {
            "DNSName": "workstation.example.ts.net.",
            "OS": "linux",
            "UserID": 3,
            "Online": True,
            "sshHostKeys": ["example"],
            "TailscaleIPs": ["fd7a:115c:a1e0::1", "100.99.88.77"],
        }
        self.status = {"BackendState": "Running", "Self": {"UserID": 3}, "Peer": {"a": self.peer}}

    def test_selects_own_tailnet_ip(self):
        self.assertEqual(self.client["workstation"](self.status), "100.99.88.77")

    def test_env_overrides_hostname_and_user(self):
        with patch.dict(os.environ, {"TS_HOSTNAME": "lab-ai", "REMOTE_USER": "alice"}):
            client = runpy.run_path(str(CLIENT))
            peer = dict(self.peer, DNSName="lab-ai.example.ts.net.")
            status = dict(self.status, Peer={"a": peer})
            self.assertEqual(client["workstation"](status), "100.99.88.77")
            command = client["connection"]("100.99.88.77", True)
            self.assertEqual(command[2], "alice@100.99.88.77")
            self.assertIn("alice", command[-1])

    def test_rejects_unsafe_env_values(self):
        with patch.dict(os.environ, {"TS_HOSTNAME": "bad host", "REMOTE_USER": "operator"}):
            client = runpy.run_path(str(CLIENT))
            with self.assertRaises(SystemExit):
                client["settings"]()
        with patch.dict(os.environ, {"TS_HOSTNAME": "workstation", "REMOTE_USER": "root;id"}):
            client = runpy.run_path(str(CLIENT))
            with self.assertRaises(SystemExit):
                client["settings"]()

    def test_refuses_unavailable_or_unexpected_device(self):
        for change in (
            {"UserID": 4},
            {"Online": False},
            {"sshHostKeys": []},
            {"DNSName": "workstation-1.example.ts.net."},
            {"OS": "macOS"},
            {"TailscaleIPs": ["192.168.1.1"]},
        ):
            with self.subTest(change=change), self.assertRaises(SystemExit):
                self.client["workstation"](dict(self.status, Peer={"a": {**self.peer, **change}}))
        with self.assertRaises(SystemExit):
            self.client["workstation"](dict(self.status, Peer={"a": self.peer, "b": self.peer}))
        with self.assertRaises(SystemExit):
            self.client["workstation"](dict(self.status, BackendState="Stopped"))

    @unittest.skipUnless(shutil.which("ssh"), "OpenSSH required")
    def test_openssh_parses_tunnel_and_probe_without_connecting(self):
        for test in (False, True):
            command = self.client["connection"]("100.99.88.77", test)
            self.assertEqual(command[:3], ["tailscale", "ssh", "operator@100.99.88.77"])
            result = subprocess.run(["ssh", "-G", *command[2:]], text=True, capture_output=True, check=True)
            config = result.stdout.splitlines()
            self.assertIn("user operator", config)
            self.assertIn("forwardagent no", config)
            forwards = [row for row in config if row.startswith("localforward ")]
            if test:
                self.assertEqual(forwards, [])
                self.assertFalse(any(row.startswith("localcommand ") for row in config))
                self.assertIn("127.0.0.1:3000/health", command[-1])
            else:
                self.assertEqual(forwards, ["localforward [127.0.0.1]:13000 [127.0.0.1]:3000"])
                self.assertIn("gatewayports no", config)
                self.assertIn("exitonforwardfailure yes", config)
                self.assertTrue(
                    any("http://127.0.0.1:13000" in row for row in config if row.startswith("localcommand "))
                )

    def test_templates_use_placeholders_and_overrides(self):
        example = (ROOT / "remote/env.example").read_text()
        for name in ("TS_HOSTNAME", "REMOTE_HOST", "REMOTE_USER", "REMOTE_HOME", "TS_TAILNET"):
            self.assertIn(f"{name}=", example)
        docs = (ROOT / "docs/remote-access.md").read_text()
        self.assertIn("100.64.0.10", docs)
        self.assertIn("<your-host>.<your-tailnet>.ts.net", docs)
        for path in (ROOT / "remote").iterdir():
            if path.is_file():
                text = path.read_text()
                for needle in FORBIDDEN:
                    self.assertNotIn(needle, text.lower())
                if path.suffix in {".sh", ""} or path.name == "opencode":
                    self.assertTrue(
                        "TS_HOSTNAME" in text or path.name == "README.md" or path.name == "env.example"
                    )

    def test_shell_helpers_reject_bad_overrides(self):
        env = os.environ.copy()
        env.update({"TS_TAILNET": "evil.example", "REMOTE_HOST": "100.64.0.10", "TS_HOSTNAME": "workstation"})
        dns = subprocess.run(["bash", "remote/fix-dns.sh"], env=env, capture_output=True, text=True)
        self.assertNotEqual(dns.returncode, 0)
        self.assertIn("TS_TAILNET", dns.stderr)
        env["TS_TAILNET"] = "example.ts.net"
        env["REMOTE_HOST"] = "192.168.1.10"
        service = subprocess.run(["bash", "remote/open-service.sh", "--test"], env=env, capture_output=True, text=True)
        self.assertNotEqual(service.returncode, 0)
        self.assertIn("REMOTE_HOST", service.stderr)
        env = os.environ.copy()
        env.update({"REMOTE_USER": "bad user", "TS_HOSTNAME": "workstation"})
        edit = subprocess.run(["bash", "remote/edit.sh"], env=env, capture_output=True, text=True)
        self.assertNotEqual(edit.returncode, 0)
        env = os.environ.copy()
        env["TS_HOSTNAME"] = "bad host"
        opencode = subprocess.run(["bash", "remote/opencode", "--close"], env=env, capture_output=True, text=True)
        self.assertNotEqual(opencode.returncode, 0)


class OpenCodeKey(unittest.TestCase):
    """The gateway key goes only to a port that your own ssh process listens on."""

    def run_test(self, *listeners):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "bin").mkdir()
        (root / "key").write_text("test-key-1")
        (root / "key").chmod(0o600)
        (root / "listeners").write_text("".join(f"p1\nc{name}\nu{uid}\n" for name, uid in listeners))
        curl = 'printf "%s\\n" "$*" >> "$FAKE/curl"\ncase "$*" in *-K*) cat >> "$FAKE/stdin";; esac\n'
        for name, text in {
            "lsof": 'cat "$FAKE/listeners"\n',
            "curl": curl + 'echo \'{"data": [{"id": "local-only"}], "results": []}\'\n',
            "ssh": 'touch "$FAKE/ssh"\nexit 1\n',
            "pgrep": "exit 1\n",
        }.items():
            (root / "bin" / name).write_text("#!/bin/bash\n" + text)
            (root / "bin" / name).chmod(0o755)
        env = {
            **os.environ,
            "PATH": f"{root / 'bin'}:{os.environ['PATH']}",
            "FAKE": str(root),
            "OPENCODE_GATEWAY_KEY": str(root / "key"),
            "TS_HOSTNAME": "workstation",
        }
        command = ["bash", "remote/opencode", "--test"]
        return root, subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)

    def test_own_tunnel_gets_the_key_outside_the_command_line(self):
        root, done = self.run_test(("ssh", os.getuid()))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("local-only", done.stdout)
        self.assertIn("Bearer test-key-1", (root / "stdin").read_text())
        self.assertNotIn("test-key-1", (root / "curl").read_text())

    def test_other_listener_never_gets_the_key(self):
        own = os.getuid()
        for listeners in ((("python3", own),), (("ssh", own + 1),), (("ssh", own), ("nc", own))):
            with self.subTest(listeners=listeners):
                root, done = self.run_test(*listeners)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("already used", done.stderr)
                self.assertFalse((root / "curl").exists() or (root / "ssh").exists())
