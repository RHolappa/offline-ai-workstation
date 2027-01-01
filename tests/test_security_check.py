"""Security check without a network: answers from the workstation are made up."""
import contextlib
import copy
import io
import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from remote import security_check as sec

DAY = sec.DAY
NOW = 1_800_000_000
GOOD = {
    "ss": "LISTEN 0 512 127.0.0.1:8081 0.0.0.0:*\n"
    "LISTEN 0 512 127.0.0.1:4000 0.0.0.0:*\n"
    "LISTEN 0 512 127.0.0.53%lo:53 0.0.0.0:*\n"
    "LISTEN 0 512 [::1]:631 [::]:*\n"
    "LISTEN 0 512 100.64.0.9%tailscale0:443 0.0.0.0:*\n"
    "LISTEN 0 512 100.64.0.9%tailscale0:34709 0.0.0.0:*\n"
    "LISTEN 0 512 [fd7a::9]%tailscale0:39022 [::]:*\n",
    "tailscale": {
        "TailscaleIPs": ["100.64.0.9", "fd7a::9"],
        "PeerAPIURL": ["http://100.64.0.9:34709", "http://[fd7a::9]:39022"],
    },
    "serve": {"Web": {"host.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}},
    "services": {"ufw": "active", "tailscaled": "active", "unattended-upgrades": "active"},
    "ufw": True,
    "http": {"Open WebUI": 401, "LiteLLM": 401, "Qdrant": 401, "llama-server": 401},
    "webui": '{"features": {"auth": true, "enable_signup": false}}',
    "groups": {"sudo": "operator", "docker": "", "lxd": "operator"},
    "authorized": [],
    "loose": [],
    "updated": 3600,
    "reboot": None,
    "security": [],
}


def answer(**changes):
    return {**copy.deepcopy(GOOD), **changes}


class Judge(unittest.TestCase):
    def test_good_machine_has_no_problems(self):
        r = sec.judge_workstation(answer())
        self.assertEqual((r.bad, r.unknown), ({}, []))
        self.assertEqual({key for key in r.seen if "port" in key}, {"workstation.tailnet-port:443"})

    def test_each_weakening_is_found(self):
        for key, change in {
            "workstation.port:3000": {"ss": GOOD["ss"] + "LISTEN 0 1 0.0.0.0:3000 0.0.0.0:*\n"},
            "workstation.port:22": {"ss": GOOD["ss"] + "LISTEN 0 1 [::]:22 [::]:*\n"},
            "workstation.port:81": {"ss": GOOD["ss"] + "LISTEN 0 1 *:81 *:*\n"},
            "workstation.funnel": {"serve": {"AllowFunnel": {"host.ts.net:443": True}}},
            "workstation.ufw": {"ufw": False},
            "workstation.updates": {"updated": 5 * DAY},
            "workstation.reboot": {"reboot": 15 * DAY},
            "workstation.key:llama-server": {"http": {"llama-server": 200}},
            "workstation.webui": {"webui": '{"features": {"auth": true, "enable_signup": true}}'},
            "workstation.permissions:/srv/ai/stack/llama.key": {"loose": ["/srv/ai/stack/llama.key"]},
        }.items():
            with self.subTest(key=key):
                self.assertEqual(list(sec.judge_workstation(answer(**change)).bad), [key])
        services = {**GOOD["services"], "ufw": "inactive"}
        self.assertIn("workstation.ufw", sec.judge_workstation(answer(services=services)).bad)

    def test_funnel_is_found_also_in_a_terminal_session_and_over_tcp(self):
        funnel = {"AllowFunnel": {"host.ts.net:443": True}}
        r = sec.judge_workstation(answer(serve={"Foreground": {"abc": funnel}}))
        self.assertEqual(list(r.bad), ["workstation.funnel"])
        r = sec.judge_workstation(answer(serve={"TCP": {"443": {"HTTPS": True}, "22": {"TCPForward": "127.0.0.1:22"}}}))
        self.assertIn("workstation.serve:22:127.0.0.1:22", r.seen)

    def test_failed_commands_are_unknown_not_good(self):
        groups = {"sudo": "", "docker": "", "lxd": ""}
        for change, word in (
            ({"serve": None}, "Funnel"),
            ({"ufw": None}, "firewall"),
            ({"security": None}, "updates"),
            ({"groups": groups}, "group members"),
            ({"tailscale": None}, "Tailscale status"),
        ):
            with self.subTest(word=word):
                r = sec.judge_workstation(answer(**change))
                self.assertTrue(any(word in text for text in r.unknown), r.unknown)
                self.assertFalse([text for text in r.good if "Funnel" in text and "serve" in change])
        self.assertFalse([t for t in sec.judge_workstation(answer(ufw=None)).good if "firewall" in t])

    def test_key_with_a_copied_comment_or_looser_options_is_new(self):
        lines = (
            "ssh-ed25519 AAAAfirst me@laptop",
            "ssh-ed25519 AAAAsecond me@laptop",
            'from="100.64.0.9" ssh-ed25519 AAAAfirst me@laptop',
        )
        found = sec.key_lines("# comment\n\n" + "\n".join(lines))
        self.assertEqual([comment for _, comment in found], ["me@laptop"] * 3)
        self.assertEqual(len({identity for identity, _ in found}), 3)
        r = sec.judge_workstation(answer(authorized=found))
        self.assertEqual(len([key for key in r.seen if "trusted" in key]), 3)

    def test_unreadable_is_not_reported_as_good(self):
        r = sec.judge_workstation(answer(ss="", webui="", http={"Qdrant": None}))
        self.assertEqual(len(r.unknown), 3)
        self.assertFalse([text for text in r.good if "ports" in text or "WebUI" in text or "Qdrant" in text])

    def test_missing_gateway_is_fine_but_a_silent_one_is_not(self):
        http = {**GOOD["http"], "LiteLLM": None}
        without = GOOD["ss"].replace("LISTEN 0 512 127.0.0.1:4000 0.0.0.0:*\n", "")
        self.assertEqual(sec.judge_workstation(answer(http=http, ss=without)).unknown, [])
        self.assertIn("LiteLLM", sec.judge_workstation(answer(http=http)).unknown[0])


class Flow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.mac, self.data, self.notes = sec.Result(), answer(), []
        for name, value in {
            "STATE": self.root / "state",
            "REPORTS": self.root / "reports",
            "check_mac": lambda: self.mac,
            "ask_workstation": self.ask,
            "notify": self.notes.append,
            "parts": lambda: ("mac", "workstation"),
        }.items():
            patcher = patch.object(sec, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def ask(self):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data

    def check(self, *args):
        with contextlib.redirect_stdout(io.StringIO()):
            return sec.check(*args)

    def hourly(self, start, hours):
        for hour in range(hours):
            self.check(True, False, start + hour * 3600)

    def test_accepted_state_is_quiet_and_new_weakening_notifies_once_a_week(self):
        self.mac.bad["mac.key:id_x"] = "The key has no passphrase."
        self.assertEqual(self.check(False, True, NOW), 0)
        self.hourly(NOW + 3600, 24 * 8)
        self.assertEqual(self.notes, [])
        self.assertIn("The key has no passphrase.", next((self.root / "reports").glob("*.md")).read_text())
        self.data = answer(ufw=False)
        self.hourly(NOW + 14 * DAY + 2 * 3600, 24)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("firewall", self.notes[0])
        # A weakening that is not accepted reminds again the next week.
        self.hourly(NOW + 22 * DAY, 24)
        self.assertEqual(len(self.notes), 2)

    def test_new_device_and_removed_item(self):
        self.mac.seen = {"tailnet.device:a": "device a", "tailnet.device:b": "device b"}
        self.check(False, True, NOW)
        self.mac.seen = {"tailnet.device:a": "device a"}
        self.assertEqual(self.check(False, False, NOW), 0)
        self.mac.seen["tailnet.device:c"] = "device c"
        self.assertEqual(self.check(False, False, NOW), 1)

    def test_waiting_for_confirmation_retries_then_reminds(self):
        self.check(False, True, NOW)
        self.data = sec.Waiting("Tailscale asks for a confirmation.")
        self.hourly(NOW + 7 * DAY, 24 * 3)
        self.assertEqual(self.notes, [])
        self.hourly(NOW + 10 * DAY, 24)
        self.assertEqual(len(self.notes), 1)
        self.data = answer()
        self.check(True, False, NOW + 11 * DAY)
        self.assertEqual(sec.load()["checked"]["workstation"], NOW + 11 * DAY)
        self.assertEqual(len(self.notes), 1)

    def test_accept_without_the_workstation_keeps_its_old_baseline(self):
        self.check(False, True, NOW)
        before = [key for key in sec.load()["accepted"] if key.startswith("workstation.")]
        self.data = sec.Waiting("no connection")
        self.assertEqual(self.check(False, True, NOW + 60), 1)
        self.assertEqual([key for key in sec.load()["accepted"] if key.startswith("workstation.")], before)
        self.assertTrue(before)

    def test_security_package_waiting_over_a_week(self):
        self.data = answer(security=["openssl"])
        self.check(False, True, NOW)
        self.assertEqual(self.check(False, False, NOW + 60), 0)
        self.hourly(NOW + 7 * DAY, 2)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("openssl", self.notes[0])

    def test_unchecked_item_is_not_silent(self):
        self.check(False, True, NOW)
        self.mac.unknown = ["mac_updates: OSError"]
        self.hourly(NOW + 7 * DAY, 24)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("could not be checked", self.notes[0])

    def test_reports_are_private(self):
        self.check(False, True, NOW)
        for path in (next((self.root / "reports").glob("*.md")), self.root / "state/state.json"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)


class Connection(unittest.TestCase):
    def test_tailscale_prompt_is_recognised(self):
        error = subprocess.TimeoutExpired("ssh", 45, stderr=b"# Tailscale SSH requires an additional check.")
        with patch.object(sec.subprocess, "run", side_effect=error):
            with self.assertRaisesRegex(sec.Waiting, "confirmation"):
                sec.ask_workstation()

    def test_host_name_comes_from_the_environment(self):
        done = subprocess.CompletedProcess([], 0, stdout=b"{}", stderr=b"")
        with patch.dict(sec.os.environ, {"TS_HOSTNAME": "lab-ai"}):
            with patch.object(sec.subprocess, "run", return_value=done) as run:
                sec.ask_workstation()
            self.assertEqual(run.call_args.args[0][-2:], ["lab-ai", "python3 -I -"])
        with patch.dict(sec.os.environ, {"TS_HOSTNAME": "-oProxyCommand=x"}), self.assertRaises(SystemExit):
            sec.ask_workstation()

    def test_remote_code_only_reads(self):
        compile(sec.REMOTE, "remote", "exec")
        for word in ("write", "unlink", "rename", "chmod", "shutil"):
            self.assertNotIn(word, sec.REMOTE)
        commands = set(re.findall(r'\b(?:run|ask)\("(\w+)"', sec.REMOTE))
        self.assertEqual(commands, {"ss", "tailscale", "systemctl", "getent", "apt"})

    def test_remote_code_runs_and_its_answer_is_understood(self):
        home = tempfile.TemporaryDirectory()  # the test does not read your own key files
        self.addCleanup(home.cleanup)
        (Path(home.name) / ".ssh").mkdir()
        keys = "# note\nssh-ed25519 AAAAone me@laptop\n"
        (Path(home.name) / ".ssh/authorized_keys").write_text(keys)
        silent = subprocess.CompletedProcess([], 0, stdout="")
        printed = []
        with (
            patch.object(subprocess, "run", return_value=silent),
            patch("http.client.HTTPConnection.request", side_effect=OSError),
            patch.object(Path, "home", return_value=Path(home.name)),
        ):
            exec(compile(sec.REMOTE, "remote", "exec"), {"print": printed.append})
        data = json.loads(printed[0])
        self.assertEqual(set(data), set(GOOD))
        r = sec.judge_workstation(data)
        self.assertIn("Workstation: the open ports could not be read.", r.unknown)
        self.assertEqual((data["serve"], data["tailscale"], data["security"]), (None, None, None))
        # Both ends give the same key the same identity.
        self.assertEqual([tuple(row) for row in data["authorized"]], sec.key_lines(keys))

    def test_missing_tailscale_shares_nothing(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        printed = []
        with (
            patch.object(subprocess, "run", side_effect=FileNotFoundError),
            patch("http.client.HTTPConnection.request", side_effect=OSError),
            patch.object(Path, "home", return_value=Path(home.name)),
        ):
            exec(compile(sec.REMOTE, "remote", "exec"), {"print": printed.append})
        self.assertEqual(json.loads(printed[0])["serve"], {})

    def test_accepting_one_dev_server_does_not_hide_another(self):
        places = (("node", "*:8787"), ("node", "*:3000"), ("node", "127.0.0.1:5000"), ("rapportd", "*:49152"))
        lines = ["COMMAND PID USER FD TYPE DEVICE SIZE/OFF NODE NAME"]
        lines += [f"{name} 1 x 1u IPv4 0x1 0t0 TCP {place} (LISTEN)" for name, place in places]
        r = sec.Result()
        with patch.object(sec, "run", return_value=(0, "\n".join(lines))):
            sec.mac_listeners(r)
        self.assertEqual(set(r.seen), {f"mac.listener:{name}" for name in ("node8787", "node3000", "rapportd")})

    def test_schedule_is_only_for_macos(self):
        with patch.object(sec.sys, "platform", "linux"):
            self.assertEqual(sec.parts(), ("workstation",))
            with self.assertRaisesRegex(SystemExit, "macOS"):
                sec.schedule(True)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(sec.main(["--other"]), 2)
