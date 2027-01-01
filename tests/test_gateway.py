"""Static and unit checks for the LiteLLM gateway. No AWS or live LiteLLM required."""
import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "gateway"
PROFILES = ("eu.anthropic.claude-sonnet-5-5", "eu.anthropic.claude-opus-5-5", "eu.anthropic.claude-haiku-5-5")
DEFAULT_REGION = "eu-north-1"


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OpenWebUI(unittest.TestCase):
    def setUp(self):
        self.ui = load("connect_webui")
        self.original = {
            "ENABLE_OPENAI_API": True,
            "OPENAI_API_BASE_URLS": [self.ui.DIRECT],
            "OPENAI_API_KEYS": ["local-only"],
            "OPENAI_API_CONFIGS": {"0": {"connection_type": "local", "enable": True}},
        }

    def test_append_once_and_keep_original(self):
        result = self.ui.updated(self.original, "test-client")
        self.assertEqual(self.original["OPENAI_API_BASE_URLS"], [self.ui.DIRECT])
        self.assertEqual(result["OPENAI_API_BASE_URLS"], [self.ui.DIRECT, self.ui.URL])
        self.assertEqual(result["OPENAI_API_KEYS"], ["local-only", "test-client"])
        self.assertEqual(self.original["OPENAI_API_CONFIGS"]["0"], result["OPENAI_API_CONFIGS"]["0"])
        self.assertEqual(self.ui.updated(result, "test-client"), result)
        with self.assertRaises(SystemExit):
            self.ui.updated(result, "different")

    def test_do_not_modify_unexpected_configuration(self):
        for changes in (
            {"OPENAI_API_BASE_URLS": ["http://localhost:5000/v1"]},
            {"OPENAI_API_KEYS": []},
            {"OPENAI_API_CONFIGS": {"other": {}}},
            {"ENABLE_OPENAI_API": False},
        ):
            with self.assertRaises(SystemExit):
                self.ui.updated({**self.original, **changes}, "test-client")

    def test_only_tried_versions_reach_sign_in(self):
        for version, tried in (("0.14.0", True), ("0.14.3", True), ("0.14.4", False), (None, False)):
            with (
                self.subTest(version=version),
                patch.object(self.ui, "call", return_value={"version": version}) as call,
                patch.object(self.ui.sys, "stdin") as stdin,
                patch("builtins.input", return_value="") as ask,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                stdin.isatty.return_value = True
                if tried:
                    self.ui.main()
                else:
                    with self.assertRaisesRegex(SystemExit, "has not been tried"):
                        self.ui.main()
                self.assertEqual(ask.called, tried)
                call.assert_called_once_with("/api/version")


class LargerBatch(unittest.TestCase):
    """Runs qwen_batch.sh with fake system commands in a temporary folder."""

    OLD, NEW = "-c 65536 -np 2 -fa on", "-c 65536 -np 2 -b 2048 -ub 2048 -fa on"

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "bin").mkdir()
        (self.root / "llama.key").write_text("test-key-1")
        self.conf = self.root / "context.conf"
        script = (ROOT / "qwen_context.sh").read_text()
        self.original = script.split("<<'EOF'\n", 1)[1].split("\nEOF", 1)[0] + "\n"
        self.conf.write_text(self.original)
        for name, text in {
            "id": "echo 0",
            "systemctl": 'if [ "$1" = show ]; then echo 42; exit; fi; '
            'echo "$*" >> "$FAKE/calls"; [ "$1" != is-failed ]',
            "ss": 'echo "LISTEN 0 512 127.0.0.1:8081 0.0.0.0:* users:((\\"x\\",pid=$FAKE_PID,fd=5))"',
            "nvidia-smi": 'case "$*" in *memory.total*) echo "$FAKE_USED, 12282";; *) echo 10000;; esac',
            "curl": 'echo "$*" >> "$FAKE/curl"; case "$*" in *props*) '
            'echo \'{"default_generation_settings": {"n_ctx": 32768}}\';; esac',
        }.items():
            (self.root / "bin" / name).write_text(f"#!/bin/bash\n{text}\n")
            (self.root / "bin" / name).chmod(0o755)
        script = (ROOT / "qwen_batch.sh").read_text()
        for old, new in (
            ("/etc/systemd/system/llama-qwen4.service.d/context.conf", str(self.conf)),
            ("/srv/ai/stack/llama.key", str(self.root / "llama.key")),
        ):
            self.assertIn(old, script)
            script = script.replace(old, new)
        (self.root / "batch.sh").write_text(script)

    def run_batch(self, *args, used=10300, pid=42):
        env = {"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}", "FAKE": str(self.root)}
        env |= {"FAKE_USED": str(used), "FAKE_PID": str(pid)}
        command = ["bash", self.root / "batch.sh", *args]
        return subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)

    def test_apply_repeat_and_restore(self):
        self.assertEqual(self.run_batch("--restore").returncode, 0)
        self.assertFalse((self.root / "calls").exists())  # nothing to restore, so no restart
        done = self.run_batch()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.conf.read_text(), self.original.replace(self.OLD, self.NEW))
        self.assertNotIn("test-key-1", (self.root / "curl").read_text())
        self.assertIn("already", self.run_batch().stdout)
        self.assertEqual(self.run_batch("--restore").returncode, 0)
        self.assertEqual(self.conf.read_text(), self.original)

    def test_too_little_memory_restores(self):
        done = self.run_batch(used=11500)
        self.assertEqual(done.returncode, 1)
        self.assertIn("running with the previous setting", done.stdout)
        self.assertEqual(self.conf.read_text(), self.original)

    def test_other_program_on_the_port_gets_no_key(self):
        self.assertEqual(self.run_batch(pid=7).returncode, 1)
        self.assertNotIn("Authorization", (self.root / "curl").read_text())
        self.assertNotIn(" -H ", (self.root / "curl").read_text())
        self.assertEqual(self.conf.read_text(), self.original)

    def test_unexpected_setting_is_left_alone(self):
        self.conf.write_text("[Service]\n")
        self.assertEqual(self.run_batch().returncode, 1)
        self.assertEqual(self.conf.read_text(), "[Service]\n")
        self.assertFalse((self.root / "calls").exists())


class Gateway(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        for file in ("init.py", ".env.example", "docker-compose.yml", "docker-compose.offline.yml", "keys.py"):
            shutil.copyfile(ROOT / file, self.work / file)
        self.init = [sys.executable, "init.py"]
        subprocess.run(self.init, cwd=self.work, check=True, capture_output=True)

    def test_secret_generation(self):
        env = self.work / ".env"
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        before = env.read_text()
        values = dict(line.split("=", 1) for line in before.splitlines() if line and not line.startswith("#"))
        self.assertEqual(values["AWS_ACCESS_KEY_ID"], "")
        self.assertEqual(values["AWS_SECRET_ACCESS_KEY"], "")
        self.assertEqual(values["AWS_REGION"], DEFAULT_REGION)
        keys = ("GATEWAY_CLIENT_KEY", "LITELLM_MASTER_KEY", "LITELLM_SALT_KEY")
        self.assertEqual(len({values[name] for name in keys}), 3)
        for name in keys:
            self.assertRegex(values[name], r"^sk-[a-f0-9]{64}$")
        self.assertRegex(values["POSTGRES_PASSWORD"], r"^[a-f0-9]{48}$")
        example = (ROOT / ".env.example").read_text()
        for line in example.splitlines():
            if "=" in line and not line.startswith("#"):
                self.assertTrue(line.endswith("="), line)
        result = subprocess.run(self.init, cwd=self.work, check=True, capture_output=True, text=True)
        self.assertEqual(before, env.read_text())
        self.assertNotIn("sk-", result.stdout + result.stderr)

    def test_upgrade_adds_only_missing_values(self):
        env = self.work / ".env"
        old = "".join(
            line + "\n"
            for line in env.read_text().splitlines()
            if not line.startswith(("LITELLM_SALT_KEY=", "POSTGRES_PASSWORD="))
        )
        env.write_text(old)
        env.chmod(0o600)
        result = subprocess.run(self.init, cwd=self.work, check=True, capture_output=True, text=True)
        self.assertIn("LITELLM_SALT_KEY, POSTGRES_PASSWORD", result.stdout)
        new = env.read_text()
        self.assertTrue(new.startswith(old))
        self.assertNotIn("sk-", result.stdout + result.stderr)
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        env.chmod(0o644)
        self.assertNotEqual(subprocess.run(self.init, cwd=self.work, capture_output=True).returncode, 0)

    def test_init_reads_llama_key_from_stdin(self):
        env = self.work / ".env"
        run = [*self.init, "--llama-key-stdin"]
        result = subprocess.run(run, cwd=self.work, input="a" * 64 + "\n", check=True, capture_output=True, text=True)
        self.assertNotIn("a" * 64, result.stdout + result.stderr)
        lines = env.read_text().splitlines()
        found = [x for x in lines if x.startswith("LLAMA_SERVER_API_KEY=")]
        self.assertEqual(found, ["LLAMA_SERVER_API_KEY=" + "a" * 64])
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        for bad in ("", "short", "a" * 20 + "\nX=1", "a b" * 10):
            with self.subTest(bad=bad):
                failed = subprocess.run(run, cwd=self.work, input=bad, capture_output=True, text=True)
                self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(lines, env.read_text().splitlines())
        self.assertNotEqual(subprocess.run([*self.init, "--other"], cwd=self.work, capture_output=True).returncode, 0)

    def test_init_fills_empty_defaults_and_rejects_symlink(self):
        env = self.work / ".env"
        text = env.read_text().replace("AWS_REGION=eu-north-1", "AWS_REGION=")
        env.write_text(text)
        env.chmod(0o600)
        result = subprocess.run(self.init, cwd=self.work, check=True, capture_output=True, text=True)
        self.assertIn("AWS_REGION", result.stdout)
        self.assertIn("AWS_REGION=eu-north-1", env.read_text())
        env.unlink()
        env.symlink_to(self.work / ".env.example")
        failed = subprocess.run(self.init, cwd=self.work, capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)

    def test_policy(self):
        policy = json.loads((ROOT / "bedrock-eu-least-privilege.json").read_text())
        profile, model = policy["Statement"]
        arns = [f"arn:aws:bedrock:<AWS_REGION>:<ACCOUNT_ID>:inference-profile/{p}" for p in PROFILES]
        self.assertEqual(profile["Resource"], arns)
        self.assertEqual(model["Condition"], {"StringEquals": {"bedrock:InferenceProfileArn": arns}})
        self.assertEqual(
            model["Resource"],
            [f"arn:aws:bedrock:eu-*::foundation-model/{p.removeprefix('eu.')}" for p in PROFILES],
        )
        compact = (
            json.dumps(policy, separators=(",", ":"))
            .replace("<ACCOUNT_ID>", "123456789012")
            .replace("<AWS_REGION>", DEFAULT_REGION)
        )
        self.assertLess(len(compact), 2048)
        for item in (profile, model):
            self.assertEqual(item["Effect"], "Allow")
            self.assertCountEqual(item["Action"], ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"])
        config = (ROOT / "litellm_config.yaml").read_text()
        self.assertEqual(config.count("model: bedrock/"), 4)
        self.assertEqual(config.count(f"model: bedrock/{PROFILES[0]}"), 2)
        for p in PROFILES[1:]:
            self.assertEqual(config.count(f"model: bedrock/{p}"), 1)
        self.assertEqual(config.count("aws_region_name: os.environ/AWS_REGION"), 4)
        self.assertNotIn("global.", config)
        self.assertNotIn("custom_auth", config)
        self.assertIn("database_url: os.environ/DATABASE_URL", config)
        self.assertIn("store_prompts_in_spend_logs: false", config)
        self.assertIn("turn_off_message_logging: true", config)
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertIn("${AWS_REGION:-eu-north-1}", compose)
        self.assertIn("driver: none", compose)
        self.assertIn('user: "65532:65532"', compose)
        offline = (ROOT / "docker-compose.offline.yml").read_text()
        self.assertIn("https://127.0.0.1:9", offline)
        self.assertIn("AWS_ACCESS_KEY_ID: offline", offline)

    def test_routes_match_everywhere(self):
        keys = load("keys")
        config = (ROOT / "litellm_config.yaml").read_text()
        names = [line.split(":", 1)[1].strip() for line in config.splitlines() if "- model_name:" in line]
        source = (ROOT / "custom_callbacks.py").read_text()
        self.assertEqual(tuple(names), keys.ROUTES)
        declared = next(line for line in source.splitlines() if line.startswith("ROUTES = "))
        self.assertEqual(ast.literal_eval(declared.split("=", 1)[1]), keys.ROUTES)
        self.assertEqual(keys.ALLOWED_ROUTES, ["/v1/chat/completions", "/v1/models"])
        self.assertEqual(keys.alias_arg("open-webui"), "open-webui")
        with self.assertRaises(argparse.ArgumentTypeError):
            keys.alias_arg("Open WebUI")
        self.assertEqual(keys.models_arg("local-only,resilient"), ["local-only", "resilient"])
        with self.assertRaises(argparse.ArgumentTypeError):
            keys.models_arg("gpt-4")
        self.assertEqual(keys.period_arg("30d"), "30d")
        with self.assertRaises(argparse.ArgumentTypeError):
            keys.period_arg("week")
        shown = keys.show({"key_alias": "open-webui", "blocked": False, "spend": 1.5, "models": ["local-only"]})
        self.assertIn("open-webui", shown)
        self.assertNotIn("sk-", shown)

    def test_keys_redacts_secrets_in_errors(self):
        keys = load("keys")

        class FakeResponse:
            status = 400

            def read(self):
                return b'{"error":{"message":"bad key sk-abc123XYZ"}}'

        class FakeConn:
            def request(self, *args, **kwargs):
                return None

            def getresponse(self):
                return FakeResponse()

            def close(self):
                return None

        with patch.dict(os.environ, {"LITELLM_MASTER_KEY": "sk-master"}), patch.object(
            keys, "HTTPConnection", return_value=FakeConn()
        ):
            with self.assertRaises(SystemExit) as raised:
                keys.call("GET", "/key/list")
        self.assertIn("sk-[redacted]", str(raised.exception))
        self.assertNotIn("sk-abc123XYZ", str(raised.exception))

    def test_gateway_check_helpers(self):
        env = {
            "GATEWAY_CLIENT_KEY": "sk-client",
            "AUDIT_LOG_PATH": str(Path(tempfile.mkdtemp()) / "audit.jsonl"),
        }
        Path(env["AUDIT_LOG_PATH"]).write_text("")
        with patch.dict(os.environ, env):
            check = load("check")
        self.assertEqual(check.PROMPT, "Reply with only the word OK.")
        with self.assertRaises(RuntimeError):
            check.require(False, "nope")
        source = (ROOT / "check.py").read_text()
        self.assertNotIn("print(text", source)
        self.assertIn("Does not print keys, prompts, or replies.", source)

    def test_acceptance_helpers(self):
        source = (ROOT / "acceptance.py").read_text()
        ast.parse(source)
        self.assertIn("REPLY_FIXTURE_0795", source)
        self.assertIn("Test requires network isolation", source)
        self.assertIn("Audit log contains no prompt, reply, or keys", source)
        compile(source, "acceptance.py", "exec")

    @unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI required")
    def test_compose(self):
        for offline in (False, True):
            cmd = ["docker", "compose", "-f", "docker-compose.yml"]
            if offline:
                cmd += ["-f", "docker-compose.offline.yml"]
            result = subprocess.check_output(
                cmd + ["config", "--format", "json"],
                cwd=self.work,
                env={"PATH": os.environ["PATH"], "AWS_ACCESS_KEY_ID": "host"},
            )
            services = json.loads(result)["services"]
            self.assertEqual(set(services), {"litellm", "db"})
            service = services["litellm"]
            self.assertEqual(service["network_mode"], "host")
            self.assertFalse(service.get("ports"))
            self.assertEqual(service["command"][-4:], ["--host", "127.0.0.1", "--port", "4000"])
            self.assertEqual(service["user"], "65532:65532")
            env = service["environment"]
            self.assertEqual(env["LLAMA_SERVER_API_BASE"], "http://127.0.0.1:8081/v1")
            self.assertEqual(env["AWS_ACCESS_KEY_ID"], "offline" if offline else "")
            self.assertEqual(env["AWS_EC2_METADATA_DISABLED"], "true")
            self.assertEqual(env["AWS_REGION"], DEFAULT_REGION)
            self.assertRegex(env["DATABASE_URL"], r"^postgresql://litellm:[a-f0-9]{48}@127\.0\.0\.1:5433/litellm$")
            self.assertEqual(service["depends_on"]["db"]["condition"], "service_healthy")
            db = services["db"]
            self.assertEqual([(p["host_ip"], p["published"]) for p in db["ports"]], [("127.0.0.1", "5433")])
            self.assertEqual(set(db["environment"]), {"POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD"})
            self.assertIn("@sha256:", db["image"])
            if offline:
                self.assertEqual(env["AWS_BEDROCK_RUNTIME_ENDPOINT"], "https://127.0.0.1:9")
            else:
                self.assertNotIn("AWS_BEDROCK_RUNTIME_ENDPOINT", env)
