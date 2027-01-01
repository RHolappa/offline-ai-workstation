"""Switch and restore logic without a machine: folders are temporary and systemctl is replaced."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gateway import llama_upgrade as up

KEY_PATH = "/run/credentials/llama-qwen4.service/llama.key"
ARGS = (
    "-m model.gguf --alias qwen4 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --n-cpu-moe 32 "
    f"-c 65536 -np 2 -b 2048 -ub 2048 --api-key-file {KEY_PATH} --host 127.0.0.1 --port 8081"
).split()
CONF = """[Service]
ExecStart=
ExecStart=/srv/ai/llama/build/bin/llama-server \\
    -m model.gguf \\
    --alias qwen4 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \\
    --n-cpu-moe 32 -c 65536 -np 2 -b 2048 -ub 2048 \\
    --api-key-file %d/llama.key --host 127.0.0.1 --port 8081
"""
LOG = (
    "0.01 I common_moe_cache_fit:   --moe-cache-mib        : 5012 (10000 free)\n"
    "0.01 I common_moe_cache_fit: same as: --moe-cache-mib 5012 --moe-cache-cpu-share 0.00 -lm dio -t 16 -ub 2048\n"
)
CHOICE = {"mib": 5012, "load": "dio"}


def row(**change):
    usual = {"prompt": 1800, "code": 54, "prose": 53, "pair": 80, "long": 50, "correct": True}
    return usual | {"vram": 1400, "ram": 30000} | change


class Settings(unittest.TestCase):
    def test_trial_setting_for_the_cache(self):
        args = " ".join(up.fit_args(ARGS))
        self.assertIn("-cmoe --moe-cache-fit -fitt 1200", args)  # loading fails without -cmoe (issue 35042)
        self.assertNotIn("--n-cpu-moe", args)
        self.assertNotIn("--load-mode", args)
        self.assertIn("--lazy-mode on -ot per_layer_token_embd=CPU", args)

    def test_trial_uses_its_own_port_and_key_copy(self):
        args = up.trial_args(ARGS)
        self.assertEqual(up.value(args, "--port"), "8091")
        self.assertEqual(up.value(args, "--api-key-file"), "/run/credentials/llama-trial.service/llama.key")
        self.assertEqual(up.value(args, "--host"), "127.0.0.1")

    def test_fixed_size_from_the_log(self):
        self.assertEqual(up.chosen(LOG), CHOICE)
        for bad in ("", "nothing", LOG.replace("5012 --", "12 --"), LOG.replace("-lm dio", "-lm mmap")):
            self.assertIsNone(up.chosen(bad))

    def test_two_places_change_in_the_file(self):
        text = up.moe_text(CONF, ARGS, CHOICE)
        expected = CONF.replace("--n-cpu-moe 32", "-cmoe --moe-cache-mib 5012")
        self.assertEqual(text, expected.replace("--load-mode mmap", "--load-mode dio"))

    def test_settings_match_the_kit(self):
        script = (Path(up.__file__).parent / "qwen_context.sh").read_text()
        drop_in = script.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0]
        args = drop_in.replace("\\\n", " ").split("llama-server", 1)[1].split()
        self.assertEqual(up.value(up.trial_args(args), "--port"), "8091")
        self.assertIn("--moe-cache-fit", up.fit_args(args))
        self.assertIn("--moe-cache-mib 5012", up.moe_text(drop_in, args, CHOICE))
        up.check_context(args)
        unit = (Path(up.__file__).parents[1] / "installer/llama-qwen4.service").read_text()
        args = unit.replace("\\\n", " ").split("llama-server", 1)[1].split("\n", 1)[0].split()
        with self.assertRaisesRegex(up.Stop, "qwen_context.sh"):
            up.check_context(args)

    def test_odd_settings_do_not_change(self):
        for args in (ARGS + ["--n-cpu-moe", "30"], [a for a in ARGS if a not in ("--n-cpu-moe", "32")]):
            with self.assertRaises(up.Stop):
                up.fit_args(args)
        with self.assertRaises(up.Stop):
            up.moe_text(CONF + CONF, ARGS, CHOICE)

    def test_command_from_systemd(self):
        line = "{{ path={0} ; argv[]={0} {1} ; ignore_errors=no ; pid=0 }}"
        server = up.LINK / up.SERVER
        with patch.object(up, "run", return_value=line.format(server, "-m a --api-key-file /k")):
            self.assertEqual(up.current_args(), ["-m", "a", "--api-key-file", "/k"])
        for program, args in (("/other/llama-server", "--api-key-file /k"), (server, "-m a")):
            with patch.object(up, "run", return_value=line.format(program, args)), self.assertRaises(up.Stop):
                up.current_args()


class Decision(unittest.TestCase):
    def test_rules(self):
        moe = row(code=90, prose=70, pair=100, choice=CHOICE)
        self.assertEqual(up.verdict(row(), row(), moe), {"new": True, "moe": True})
        for change in ({"code": 40}, {"prompt": 1000}, {"correct": False}, {"vram": 500}):
            self.assertEqual(up.verdict(row(), row(**change), moe), {"new": False, "moe": False}, change)
        for change in (
            {"prose": 55},
            {"pair": 60},
            {"ram": 9000},
            {"vram": 500},
            {"choice": None},
            {"correct": False},
            {"prompt": 900},
        ):
            self.assertEqual(up.verdict(row(), row(), moe | change), {"new": True, "moe": False}, change)
        self.assertEqual(up.verdict(row(), None, None), {"new": False, "moe": False})
        self.assertEqual(up.verdict(row(), row(), None), {"new": True, "moe": False})


class Switch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.ai = Path(folder.name).resolve()
        self.new = f"llama-b{up.BUILD}"
        for name in ("llama", self.new):
            (self.ai / name / "build/bin").mkdir(parents=True)
            (self.ai / name / up.SERVER).write_text(name)
        (self.ai / "state").mkdir()
        self.conf = self.ai / "context.conf"
        self.conf.write_text(CONF)
        self.events = []
        for name, value in {
            "ROOT": up.os.getuid(),
            "AI": self.ai,
            "LINK": self.ai / "llama",
            "NEW": self.ai / self.new,
            "OLD": self.ai / f"llama-b{up.OLD_BUILD}",
            "STATE": self.ai / "state",
            "CONF": self.conf,
            "current_args": lambda: ARGS,
            "check_binary": lambda: None,
            "wait_idle": lambda *_: None,
            "wait_ready": lambda *_: None,
            "check_all": lambda *_: None,
            "check_chat": lambda *_: None,
            "call": lambda *_, **__: {},
            "run": self.fake_run,
        }.items():
            patcher = patch.object(up, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.save(new=True, moe=True)

    def fake_run(self, *command, **_):
        # Record which program and setting was in force at each restart.
        if command[:2] == ("systemctl", "restart"):
            self.events.append((self.used(), "moe-cache" in self.conf.read_text()))
        return ""

    def save(self, args=ARGS, **decision):
        results = {"new + cache": {"choice": CHOICE}}
        data = {"build": up.BUILD, "settings": up.fingerprint(args), "results": results, "decision": decision}
        (self.ai / "state/measurement.json").write_text(json.dumps(data))

    def quiet(self, action, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return action(*args)

    def used(self):
        return (self.ai / "llama" / up.SERVER).read_text()

    def test_switch_and_revert(self):
        self.quiet(up.switch, True)
        self.assertEqual(self.used(), self.new)
        self.assertIn("--moe-cache-mib 5012", self.conf.read_text())
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o644)
        self.assertEqual(self.events, [(self.new, True)])
        self.quiet(up.revert)
        self.assertEqual((self.used(), self.conf.read_text()), ("llama", CONF))
        with self.assertRaises(up.Stop):
            self.quiet(up.revert)
        self.quiet(up.switch, False)  # again, now that /srv/ai/llama is a link
        self.assertEqual((self.used(), self.conf.read_text()), (self.new, CONF))
        self.quiet(up.revert)
        self.assertEqual(self.used(), "llama")

    def test_every_error_restores(self):
        for error in (up.Stop("wrong version"), KeyboardInterrupt(), SystemExit("connection lost")):
            with self.subTest(error=error), patch.object(up, "check_all", side_effect=error):
                with self.assertRaises(up.Stop):
                    self.quiet(up.switch, True)
            self.assertEqual((self.used(), self.conf.read_text()), ("llama", CONF))
            self.assertFalse((self.ai / "state/previous.json").exists())

    def test_break_in_the_middle_of_renaming(self):
        real, calls = up.os.replace, []

        def once(source, target):
            calls.append(target)
            if len(calls) == 1:  # the old folder has its new name, but the link is not there yet
                raise OSError("disk")
            real(source, target)

        with patch.object(up.os, "replace", once), self.assertRaises(up.Stop):
            self.quiet(up.switch, False)
        self.assertEqual(self.used(), "llama")

    def test_revert_when_qwen_does_not_answer(self):
        self.quiet(up.switch, False)
        dead = up.Stop("no answer")
        with patch.object(up, "call", side_effect=dead), patch.object(up, "wait_idle", side_effect=dead):
            self.quiet(up.revert)
        self.assertEqual(self.used(), "llama")

    def test_only_a_locked_build_is_accepted(self):
        program = self.ai / self.new / up.SERVER
        self.assertTrue(up.ready())
        for path in (program, program.parent, self.ai / self.new):
            path.chmod(0o777)
            self.assertFalse(up.ready())
            path.chmod(0o755)
        with patch.object(up, "ROOT", up.os.getuid() + 1):
            self.assertFalse(up.ready())
        program.unlink()
        self.assertFalse(up.ready())
        program.symlink_to(self.ai / "llama" / up.SERVER)
        self.assertFalse(up.ready())
        with self.assertRaises(up.Stop):
            self.quiet(up.switch, False)
        self.assertEqual((self.used(), self.events), ("llama", []))

    def test_no_switch_without_a_valid_measurement(self):
        for change in (
            {"new": False, "moe": False},
            {"new": True, "moe": False},
            {"new": True, "moe": True, "args": ARGS + ["-t", "8"]},
        ):
            self.save(**change)
            with self.assertRaises(up.Stop):
                self.quiet(up.switch, True)
        (self.ai / "state/measurement.json").unlink()
        with self.assertRaises(up.Stop):
            self.quiet(up.switch, False)
        self.assertEqual((self.used(), self.conf.read_text(), self.events), ("llama", CONF, []))
        self.assertFalse((self.ai / "llama").is_symlink())


class Measuring(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "state"
        self.commands, self.plans, self.keys = [], [], []
        for name, value in {
            "STATE": self.state,
            "LINK": Path(folder.name) / "llama",
            "ready": lambda: True,
            "current_args": lambda: ARGS,
            "wait_idle": lambda *_: None,
            "wait_ready": lambda *_: None,
            "run": self.fake_run,
            "TRIAL_KEY": Path(folder.name) / "trial.key",
        }.items():
            patcher = patch.object(up, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_run(self, *command, **_):
        if command[0] == "systemd-run" and up.TRIAL_KEY.exists():
            self.keys.append((up.TRIAL_KEY.read_text(), up.TRIAL_KEY.stat().st_mode & 0o777))
        self.commands.append(" ".join(map(str, command)))
        return ""

    def measure(self, *results):
        answers = iter(results)

        def trial(folder, args):
            self.plans.append((folder, args))
            answer = next(answers)
            if isinstance(answer, BaseException):
                raise answer
            return answer, LOG

        out = io.StringIO()
        with patch.object(up, "trial", trial), contextlib.redirect_stdout(out):
            up.measure()
        return out.getvalue(), json.loads((self.state / "measurement.json").read_text())

    def check_qwen_is_back(self):
        stopped, started = (self.commands.index(f"systemctl {verb} llama-qwen4") for verb in ("stop", "start"))
        rescue = next(i for i, command in enumerate(self.commands) if "--on-active=15min" in command)
        self.assertTrue(rescue < stopped < started)
        self.assertEqual(self.commands[-1], "systemctl stop llama-trial-rescue.timer")

    def test_result_and_recommendation_are_saved(self):
        text, saved = self.measure(row(), row(), row(code=90, prose=70, pair=100))
        self.assertIn("RECOMMENDATION: switch --moe", text)
        self.assertEqual(saved["decision"], {"new": True, "moe": True})
        self.assertEqual(saved["results"]["new + cache"]["choice"], CHOICE)
        self.assertEqual(saved["settings"], up.fingerprint(ARGS))
        self.assertEqual([folder for folder, _ in self.plans], [up.LINK.resolve(), up.NEW, up.NEW])
        self.assertIn("--moe-cache-fit", self.plans[2][1])
        self.check_qwen_is_back()

    def test_new_version_that_fails_is_not_recommended(self):
        text, saved = self.measure(row(), up.Stop("out of memory"), up.Stop("out of memory"))
        self.assertIn("do not switch", text)
        self.assertEqual(saved["decision"], {"new": False, "moe": False})
        self.check_qwen_is_back()

    def test_qwen_starts_again_after_any_error(self):
        for error in (up.Stop("old version failed"), KeyboardInterrupt()):
            self.commands.clear()
            with self.assertRaises(type(error)):
                self.measure(error)
            self.check_qwen_is_back()
        self.assertFalse(self.state.exists())

    def test_trial_runs_as_a_locked_service_with_its_own_key(self):
        free = {"vram": 1500, "ram": 30000, "heat": 50}
        with patch.object(up, "speed", return_value={"code": 1}), patch.object(up, "resources", return_value=free):
            result, _ = up.trial(up.NEW, ARGS)
            up.trial(up.NEW, ARGS)
        self.assertEqual((result["code"], result["vram"]), (1, 1500))
        (first, mode), (second, _) = self.keys
        self.assertEqual((len(first), mode), (64, 0o600))
        self.assertNotEqual(first, second)
        self.assertFalse(up.TRIAL_KEY.exists())
        command = self.commands[0]
        for part in ("User=ai", f"LoadCredential=llama.key:{up.TRIAL_KEY}", "NoNewPrivileges=yes"):
            self.assertIn(part, command)
        self.assertIn("--host 127.0.0.1 --port 8091", command)
        self.assertIn("systemctl stop llama-trial.service", self.commands)

    def test_speed_reads_the_server_timings(self):
        def call(port, path, body, timeout):
            self.assertEqual((port, path, body["temperature"]), (up.TRIAL, "/v1/chat/completions", 0))
            timings = {"prompt_per_second": 1800, "predicted_per_second": 50}
            message = {"content": "93. It adds 3 to 90."}
            usage = {"completion_tokens": body["max_tokens"]}
            return {"timings": timings, "choices": [{"message": message}], "usage": usage}

        with patch.object(up, "call", call):
            result = up.speed(up.TRIAL)
        self.assertEqual((result["prompt"], result["code"], result["correct"]), (1800, 50, True))


class Keys(unittest.TestCase):
    def test_each_server_gets_its_own_key_and_health_gets_none(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(up.http.client, "HTTPConnection") as connection:
            real, throwaway = Path(tmp) / "real", Path(tmp) / "trial"
            real.write_text("real-key")
            throwaway.write_text("trial-key")
            reply = connection.return_value.getresponse.return_value
            reply.status, reply.read.return_value = 200, b"{}"
            with patch.object(up, "KEY", real), patch.object(up, "TRIAL_KEY", throwaway):
                for port, path, expected in (
                    (up.QWEN, "/props", "Bearer real-key"),
                    (up.TRIAL, "/props", "Bearer trial-key"),
                    (up.QWEN, "/health", None),
                    (up.TRIAL, "/health", None),
                ):
                    up.call(port, path)
                    headers = connection.return_value.request.call_args.args[3]
                    self.assertEqual(headers.get("Authorization"), expected)

    def test_only_the_service_itself_may_listen(self):
        line = 'LISTEN 0 512 127.0.0.1:8081 0.0.0.0:* users:(("llama-server",pid={},fd=5))\n'
        for pid, listeners, accepted in (
            ("42", line.format(42), True),
            ("42", line.format(421), False),
            ("42", line.format(42) + line.format(7), False),
            ("42", "", False),
            ("0", line.format(0), False),
        ):
            answers = {"systemctl": pid + "\n", "ss": listeners}
            with (
                self.subTest(pid=pid, listeners=listeners),
                patch.object(up, "run", lambda *command, answers=answers: answers[command[0]]),
                patch.object(up, "call", return_value={}),
            ):
                if accepted:
                    up.wait_ready(up.QWEN, 5)
                else:
                    with self.assertRaisesRegex(up.Stop, "does not belong"):
                        up.wait_ready(up.QWEN, 5)


class Watching(unittest.TestCase):
    def test_temperature_with_decimals(self):
        meminfo = "MemTotal: 9 kB\nMemAvailable:   40960000 kB\n"
        with (
            patch.object(up, "run", return_value="10841, 12282, 31.29\n"),
            patch.object(up.Path, "read_text", return_value=meminfo),
        ):
            self.assertEqual(up.resources(), {"vram": 1441, "ram": 40000, "heat": 31})

    def test_stops(self):
        usual = {"vram": 2000, "ram": 40000, "heat": 40}
        for source, reason in (
            ({"return_value": usual | {"vram": 100}}, "load limit"),
            ({"return_value": usual | {"ram": 5000}}, "load limit"),
            ({"return_value": usual | {"heat": 90}}, "load limit"),
            ({"side_effect": ValueError}, "could not be followed"),
        ):
            stopped = []
            watch = up.Watch(lambda stopped=stopped: stopped.append(1))
            with patch.object(up, "resources", **source), patch.object(watch.done, "wait", lambda *_: False):
                watch.follow()
            self.assertEqual(stopped, [1])
            self.assertIn(reason, watch.issue)


class CommandLine(unittest.TestCase):
    def test_usage_and_root(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(up.main([]), 2)
            self.assertEqual(up.main(["switch", "--other"]), 2)
            with patch.object(up.os, "geteuid", return_value=501):
                self.assertEqual(up.main(["build"]), 1)
        self.assertIn("Run with sudo", err.getvalue())
