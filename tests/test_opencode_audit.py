"""OpenCode audit: connections, limits and hiding with a made-up OpenCode database."""
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from remote import opencode_audit as audit

ROOT = Path(__file__).resolve().parents[1]
NOW = int(time.time() * 1000)
DAY = 86_400_000
HOSTILE = '"><script>alert(1)</script>'
LOCAL, CLOUD = "workstation/local-only", "workstation/eu-bedrock"


def tool(name, status="completed", error=None, meta=None, **given):
    content = [{"type": "text", "text": "OUTPUT-X"}]
    state = {"status": status, "input": given, "metadata": meta or {}, "content": content}
    if error:
        state["error"] = {"type": error, "message": "x"}
    return {"type": "tool", "name": name, "state": state}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path, self.count = Path(tmp.name) / "opencode.db", 0
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(
            "PRAGMA journal_mode=WAL;"
            "CREATE TABLE session_v2(id TEXT PRIMARY KEY,parent_id TEXT,directory TEXT,title TEXT,agent TEXT);"
            "CREATE TABLE session_message(id TEXT PRIMARY KEY,session_id TEXT,type TEXT,seq INTEGER,"
            "time_created INTEGER,data TEXT);"
            "CREATE TABLE session_part(message_id TEXT,session_id TEXT,ordinal INTEGER,type TEXT,data TEXT);"
        )

    def session(self, uid, title="Session", folder="/work/project", agent="build", parent=None):
        self.db.execute("INSERT INTO session_v2 VALUES(?,?,?,?,?)", (uid, parent, folder, title, agent))

    def add(self, sid, kind, data, *parts, at=NOW):
        self.count += 1
        uid = f"m{self.count}"
        data = data if isinstance(data, str) else json.dumps(data)
        self.db.execute("INSERT INTO session_message VALUES(?,?,?,?,?,?)", (uid, sid, kind, self.count, at, data))
        for n, part in enumerate(parts):
            part = part if isinstance(part, str) else json.dumps(part)
            self.db.execute("INSERT INTO session_part VALUES(?,?,?,'tool',?)", (uid, sid, n, part))
        self.db.commit()

    def step(self, sid, model, *parts, at=NOW, cost=0.5, kind="assistant", **more):
        provider, _, name = model.partition("/")
        tokens = {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 10, "write": 1}}
        data = {"agent": "build"} | more
        data |= {"model": {"providerID": provider, "id": name}, "cost": cost, "tokens": tokens}
        self.add(sid, kind, data, *parts, at=at)

    def found(self, since=0):
        return audit.read(self.path, since)

    def page(self, since=0):
        return audit.page(*self.found(since), "test")

    def notes(self):
        return [text for _, text in audit.notices(*self.found())]


class Connections(Base):
    def test_each_step_counts_for_the_connection_that_made_it(self):
        self.session("a")
        self.add("a", "user", {"text": "Read the file"})
        self.step("a", LOCAL, tool("read", path="/work/project/a.py"), tool("read", path="a.py"), cost=0)
        self.add("a", "user", {"text": "Fix it"})
        edit, shell = tool("edit", path="/work/project/a.py"), tool("shell", command="git diff")
        self.step("a", CLOUD, edit, shell, error={"type": "provider.internal"})
        self.step("a", CLOUD, kind="compaction")
        works = self.found()[0]
        home, cloud = works[LOCAL]["a"], works[CLOUD]["a"]
        self.assertEqual((list(home.read), list(home.changed), list(home.asked)), (["a.py"], [], ["Read the file"]))
        self.assertEqual((list(cloud.read), list(cloud.changed)), ([], ["a.py"]))
        self.assertEqual((list(cloud.commands), list(cloud.asked)), (["git diff"], ["Fix it"]))
        expected = {"sessions": 1, "calls": 2, "failed": 1, "sent": 222, "received": 50, "cost": 1.0}
        expected |= {"read": 0, "changed": 1, "commands": 1, "net": 0, "denied": 0}
        self.assertEqual(audit.total(works[CLOUD]), expected)
        self.assertEqual(audit.order(works), [LOCAL, CLOUD])

    def test_period_leaves_older_steps_out_but_remembers_the_earlier_connection(self):
        self.session("a")
        self.step("a", LOCAL, tool("read", path="old.py"), at=NOW - 10 * DAY)
        self.step("a", "workstation/eu-opus", tool("read", path="new.py"))
        works, switches, *_ = self.found(NOW - DAY)
        self.assertEqual(list(works), ["workstation/eu-opus"])
        self.assertEqual(switches, {"a": [(LOCAL, "workstation/eu-opus")]})
        self.assertNotIn("old.py", self.page(NOW - DAY))

    def test_warns_when_content_goes_further_than_expected(self):
        for n, model in enumerate(("opencode/free", "workstation/new-route", "workstation/resilient")):
            self.session(str(n))
            self.step(str(n), model)
        self.session("v", "Moved")
        self.step("v", LOCAL)
        self.step("v", CLOUD)
        self.session("k", "Homeward")
        self.step("k", CLOUD)
        self.step("k", LOCAL)
        notes = "\n".join(self.notes())
        for part in (
            "opencode/free: 1 session bypassed",
            "workstation/new-route: 1 session bypassed",
            "Only the gateway log",
            'Session "Moved": the connection changed',
        ):
            self.assertIn(part, notes)
        self.assertNotIn('"Homeward"', notes)
        self.assertEqual(audit.about("workstation/new-route")[2], audit.OUTSIDE)

    def test_sensitive_files_are_flagged_only_when_they_left_home(self):
        denied = tool("read", "error", "permission.rejected", path="/home/operator/.ssh/id_ed25519")
        for sid, model in (("a", LOCAL), ("b", CLOUD)):
            self.session(sid, "Session " + sid)
            self.step(sid, model, tool("read", path=".env"), tool("read", path=".env.example"), denied)
        notes = [text for text in self.notes() if "suggests a secret" in text]
        self.assertEqual(len(notes), 1)
        self.assertIn('.env (session "Session b")', notes[0])
        self.assertNotIn("example", notes[0])
        self.assertNotIn("id_ed25519", notes[0])

    def test_sensitive_file_read_at_home_is_flagged_when_the_session_moves_to_the_cloud(self):
        self.session("a", "Mover")
        self.step("a", LOCAL, tool("read", path="config/secrets.yml"))
        self.assertEqual(self.notes(), [])
        self.step("a", CLOUD)
        level, text = audit.notices(*self.found())[0]  # the most important first
        self.assertEqual(level, audit.BAD)
        self.assertIn("It may include secrets: config/secrets.yml.", text)

    def test_failed_and_denied_work_is_marked(self):
        self.session("a")
        calls = [
            {"tool": "search.web_search", "status": "completed", "input": {"query": "weather"}},
            {"tool": "notes.search", "status": "error", "input": {}},
            "x",
        ]
        self.step(
            "a",
            CLOUD,
            tool("shell", "error", "permission.rejected", command="git push"),
            tool("read", "error", "tool.execution", path="missing.py"),
            tool("read", path="/elsewhere/x.py"),
            tool("grep", pattern="TODO", path="/work/project/src"),
            tool("webfetch", url="https://u:p@example.com/page?key=1#x"),
            tool("execute", code="CODE-X", meta={"toolCalls": calls}),
        )
        work = self.found()[0][CLOUD]["a"]
        self.assertEqual(list(work.commands), ["git push (denied)"])
        self.assertEqual(list(work.read), ["missing.py (failed)", "/elsewhere/x.py · outside the project"])
        self.assertEqual(list(work.net), ["page: https://example.com/page", "search.web_search: weather"])
        self.assertEqual(list(work.other), ["grep: TODO · src", "notes.search (failed)"])
        self.assertEqual(audit.total({"a": work})["denied"], 1)


class Privacy(Base):
    def test_secrets_are_hidden_and_content_is_never_shown(self):
        key = "sk-" + "a1B2" * 6
        self.session("a", "Key " + key)
        request = (
            "Use this\npassword: hunter2hunter2 and more\n"
            "-----BEGIN RSA PRIVATE KEY-----\nMIIabc/def+ghi\nthe end"
        )
        self.add("a", "user", {"text": request})
        self.step(
            "a",
            CLOUD,
            tool("shell", command=f"curl -H 'Authorization: Bearer {key}' https://example.com"),
            tool("write", path="a.py", content="CONTENT-X"),
            tool("websearch", query=key),
        )
        text = self.page() + audit.summary(*self.found(), "test")
        for secret in (key, "hunter2", "and more", "MIIabc", "the end", "OUTPUT-X", "CONTENT-X"):
            self.assertNotIn(secret, text)
        self.assertIn("Use this [hidden", text)

    def test_page_is_inert(self):
        self.session("a" + HOSTILE, HOSTILE, folder="/work/" + HOSTILE, agent=HOSTILE)
        self.add("a" + HOSTILE, "user", {"text": HOSTILE})
        hostile = tool(HOSTILE), tool("read", path=HOSTILE), tool("shell", command=HOSTILE)
        self.step("a" + HOSTILE, "bad/" + HOSTILE, *hostile)
        text = self.page()
        self.assertNotIn("<script", text)
        self.assertIn("default-src 'none'", text)

    def test_page_belongs_to_the_owner_and_the_database_stays_untouched(self):
        self.session("a")
        self.step("a", CLOUD)
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.close()
        before, target = hashlib.sha256(self.path.read_bytes()).hexdigest(), self.path.parent / "new/page.html"
        link = self.path.parent / "opencode"
        link.symlink_to(ROOT / "remote/opencode")
        env = {**os.environ, "OPENCODE_AUDIT_DB": str(self.path), "OPENCODE_AUDIT_PAGE": str(target)}
        env["TS_HOSTNAME"] = "workstation"

        def run(*args):
            return subprocess.run([str(link), "--audit", *args], capture_output=True, text=True, timeout=30, env=env)

        done = run("--days", "7")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertIn("the last 7 days", done.stdout)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
        self.assertEqual([path.name for path in target.parent.iterdir()], ["page.html"])
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(), before)
        for bad in (("--days",), ("--days", "0"), ("--days", "x"), ("--other",)):
            self.assertEqual(run(*bad).returncode, 2)


class Faults(Base):
    def test_unreadable_rows_are_counted_not_hidden(self):
        self.session("a")
        self.add("a", "assistant", "{broken")
        self.add("a", "assistant", "[]")
        odd = json.dumps({"type": "tool", "name": "read", "state": "x"})
        self.step("a", CLOUD, "{broken", "[]", odd, tool("read", path=5))
        self.add("a", "compaction", {"status": "failed", "cost": None, "tokens": "x"})
        self.step("deleted", LOCAL)
        works, _, broken, _ = self.found()
        self.assertEqual((broken, set(works)), (4, {CLOUD, LOCAL, ""}))
        self.assertIn("4 rows could not be read", "\n".join(self.notes()))
        self.assertIn("Unknown connection", self.page())

    def test_missing_or_changed_database_is_explained(self):
        with self.assertRaisesRegex(SystemExit, "not found"):
            audit.read(self.path.parent / "no.db", 0)
        self.assertIn("was not used", self.page())
        self.db.execute("ALTER TABLE session_v2 RENAME COLUMN title TO name")
        self.db.commit()
        with self.assertRaisesRegex(SystemExit, "session_v2 lacks title"):
            self.found()
        other = self.path.parent / "junk.db"
        other.write_bytes(b"not a database" * 100)
        with self.assertRaisesRegex(SystemExit, "could not be read"):
            audit.read(other, 0)

    def test_routes_match_the_gateway(self):
        config = (ROOT / "gateway/litellm_config.yaml").read_text()
        names = {line.split(":", 1)[1].strip() for line in config.splitlines() if "- model_name:" in line}
        self.assertEqual({f"workstation/{name}" for name in names}, set(audit.ROUTES))
