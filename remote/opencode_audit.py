#!/usr/bin/env python3
"""Show what OpenCode has done over each model connection. Only reads OpenCode's own database on this computer.

  remote/opencode --audit                the last 30 days: a summary in the terminal and a page in the browser
  remote/opencode --audit --days 7       a shorter or longer period
  remote/opencode --audit --all          the whole history
  remote/opencode --audit --no-browser   write the page but do not open it

Page: ~/.local/state/offline-ai/audit/opencode.html (readable only by you, a new one replaces the old one).
Nothing is sent from this computer.
"""
import datetime as dt
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import tempfile
from collections import Counter
from html import escape
from pathlib import Path

HOME = Path.home()
DB = Path(os.environ.get("OPENCODE_AUDIT_DB") or HOME / ".local/share/opencode/opencode.db")
PAGE = Path(os.environ.get("OPENCODE_AUDIT_PAGE") or HOME / ".local/state/offline-ai/audit/opencode.html")
# The provider id that points to the gateway in opencode.json. See docs/remote-access.md.
PROVIDER = os.environ.get("OPENCODE_PROVIDER") or "workstation"
# Route: (name, where the content goes, level). The routes are in gateway/litellm_config.yaml.
LOCAL, EU, OUTSIDE = "local", "eu", "outside"
ROUTES = {
    f"{PROVIDER}/local-only": ("Qwen · local-only", "Workstation", LOCAL),
    f"{PROVIDER}/eu-bedrock": ("Claude Sonnet · eu-bedrock", "AWS, EU", EU),
    f"{PROVIDER}/eu-opus": ("Claude Opus · eu-opus", "AWS, EU", EU),
    f"{PROVIDER}/eu-haiku": ("Claude Haiku · eu-haiku", "AWS, EU", EU),
    f"{PROVIDER}/resilient": ("Claude Sonnet, Qwen as fallback · resilient", "AWS, EU, or workstation", EU),
}
UNKNOWN = ""  # a failed compaction, for which OpenCode does not save the model
CHANGES = {"write", "edit", "multiedit", "patch", "apply_patch"}
NEEDED = {
    "session_v2": {"id", "parent_id", "directory", "title", "agent"},
    "session_message": {"id", "session_id", "type", "seq", "time_created", "data"},
    "session_part": {"message_id", "ordinal", "type", "data"},
}
SENSITIVE = re.compile(
    r"(?i)(?:^|/)\.env(?!\.(?:example|sample|template))|\.(?:pem|key|p12|pfx)$|(?:^|/)id_(?:rsa|ed25519|ecdsa)|"
    r"credential|secret|password|(?:^|/)\.(?:ssh|aws)/|(?:^|/)\.config/offline-ai/"
)
SECRETS = re.compile(
    "|".join(
        (
            r"\b(?:sk-[\w-]{16,}|tskey-[\w-]{8,}|AK" r"IA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|xox[abp]-[\w-]{10,})",
            r"BEGIN [A-Z ]*PRIVATE KEY",
            r"(?i:bearer)\s+(?=[\w.-]*\d)[\w.-]{20,}",
            # A label and its value: password: `x`, | secret | `x` |, client_secret=x
            r"(?i:password|passwd|secret|api[-_ ]?key|token)[`\"'*]*\s*[:=|]\s*[`\"'*]*"
            r"(?=[^\s`|]*\d)(?=[^\s`|]*[A-Za-z])[^\s`|$(]{8,}",
            r"(?i:password|passwd)[`\"'*]*\s*[:=|]\s*[*]*`[^`\n]+`",
            r"(?i:\b(?:pin|puk)\b)[^.\n]{0,25}?(?<![\w-])\d{4,8}(?![\w-])",
            # A long random string that is not a path, a commit or a hyphenated word
            r"(?<![\w/.-])(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[A-Z])[A-Za-z0-9]{24,}(?![\w/-])",
        )
    )
)
HIDDEN = "[hidden: the line may contain a secret]"
LIMIT = 300  # rows in one list
BAD, NOTE, INFO = "bad", "note", "info"


def tidy(text, limit=300):
    """One line to show. If a row seems to contain a secret, the whole row is hidden, not only the match."""
    rows = []
    for row in str(text or "")[: limit * 10].splitlines():  # only the start of a long request is shown
        if re.search(r"BEGIN [A-Z ]*PRIVATE KEY", row):
            rows.append(HIDDEN)  # the key continues on the next rows
            break
        rows.append(HIDDEN if SECRETS.search(row) else row)
    text = "".join(c if c.isprintable() else " " for c in " ".join(rows))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def web(url):
    """A web address without the query and credentials, which may contain keys."""
    url = re.sub(r"[?#].*", "", str(url or ""), flags=re.S)
    return tidy(re.sub(r"//[^/@]*@", "//", url), 200)


def where(path, folder):
    """A path relative to the project. A path outside the project is shown in full."""
    path = os.path.normpath(os.path.join(folder, str(path or "")))
    if folder and (path == folder or path.startswith(folder.rstrip("/") + "/")):
        return tidy(os.path.relpath(path, folder)), False
    home = str(HOME)
    return tidy("~" + path[len(home) :] if path.startswith(home + "/") else path), True


def route(model):
    model = model if isinstance(model, dict) else {}
    provider, name = model.get("providerID"), model.get("id") or model.get("modelID")
    return f"{provider}/{name}" if provider and name else UNKNOWN


def about(key):
    """(name, where, level). An unknown service or route always counts as outside."""
    if key in ROUTES:
        return ROUTES[key]
    if key == UNKNOWN:
        return "Unknown connection", "Unknown", OUTSIDE
    if key.startswith(PROVIDER + "/"):
        return tidy(key, 80), "Unknown route", OUTSIDE
    return tidy(key, 80), "Another service, not through the gateway", OUTSIDE


class Work:
    """The work of one session over one connection."""

    def __init__(self, session):
        self.session, self.first, self.last = session, 0, 0
        self.calls = self.failed = self.packs = self.sent = self.received = 0
        self.cost, self.agent = 0.0, session["agent"] or ""
        self.tools, self.denied = Counter(), Counter()
        # Dicts keep the order and drop repeats.
        self.asked, self.read, self.changed, self.commands = {}, {}, {}, {}
        self.net, self.other, self.sensitive = {}, {}, {}

    def seen(self, at):
        self.first, self.last = min(self.first or at, at), max(self.last, at)


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else 0


def mapping(value):
    return value if isinstance(value, dict) else {}


def use_tool(work, part, folder):
    name, state = tidy(part.get("name"), 60) or "?", mapping(part.get("state"))
    given, error = mapping(state.get("input")), mapping(state.get("error"))
    done, denied = state.get("status") == "completed", error.get("type") == "permission.rejected"
    work.tools[name] += 1
    mark = "" if done else " (denied)" if denied else " (failed)"
    if denied:
        work.denied[name] += 1
    path = given.get("path") or given.get("filePath") or given.get("file_path")
    if name == "read" or name in CHANGES:
        shown, outside = where(path, folder) if path else ("(path unknown)", False)
        row = shown + (" · outside the project" if outside else "") + mark
        (work.changed if name in CHANGES else work.read)[row] = 1
        if done and path and SENSITIVE.search(str(path)):
            work.sensitive[shown] = 1
    elif name in ("shell", "bash"):
        work.commands[tidy(given.get("command")) + mark] = 1
    elif name == "webfetch":
        work.net["page: " + web(given.get("url")) + mark] = 1
    elif name == "websearch":
        work.net["search: " + tidy(given.get("query"), 200) + mark] = 1
    elif name in ("grep", "glob"):
        place = f" · {where(given['path'], folder)[0]}" if given.get("path") else ""
        work.other[f"{name}: " + tidy(given.get("pattern"), 120) + place + mark] = 1
    elif name in ("subagent", "task"):
        work.other[f"subagent {tidy(given.get('agent'), 40)}: {tidy(given.get('description'), 160)}{mark}"] = 1
    elif name == "execute":
        calls = mapping(state.get("metadata")).get("toolCalls")
        for call in calls if isinstance(calls, list) else []:
            if isinstance(call, dict):
                tool, query = tidy(call.get("tool"), 80), tidy(mapping(call.get("input")).get("query"), 160)
                failed = "" if call.get("status") == "completed" else " (failed)"
                line = (f"{tool}: {query}" if query else tool) + failed
                (work.net if tool.endswith("web_search") else work.other)[line] = 1
    else:
        work.other[name + mark] = 1


def check_schema(db):
    for table, columns in NEEDED.items():
        missing = columns - {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        if missing:
            raise SystemExit(
                f"The OpenCode database has changed: table {table} lacks {', '.join(sorted(missing))}. "
                "Update opencode_audit.py."
            )


def add_message(work, kind, message, at):
    tokens = mapping(message.get("tokens"))
    cache = mapping(tokens.get("cache"))
    work.seen(at)
    work.agent = message.get("agent") or work.agent
    work.sent += number(tokens.get("input")) + number(cache.get("read")) + number(cache.get("write"))
    work.received += number(tokens.get("output")) + number(tokens.get("reasoning"))
    work.cost += number(message.get("cost"))
    work.failed += bool(message.get("error"))
    if kind == "compaction":
        work.packs += 1
    else:
        work.calls += 1


def collect(db, since):
    check_schema(db)
    names = ("id", "parent", "folder", "title", "agent")
    rows = db.execute("SELECT id,parent_id,directory,title,agent FROM session_v2")
    sessions = {row[0]: dict(zip(names, row, strict=True)) for row in rows}
    works, switches, broken = {}, {}, 0
    parts, now, asked = {}, {}, {}
    for uid, data in db.execute(
        "SELECT p.message_id,p.data FROM session_part p JOIN session_message m ON m.id=p.message_id "
        "WHERE p.type='tool' AND m.time_created>=? ORDER BY p.message_id,p.ordinal",
        (since,),
    ):
        parts.setdefault(uid, []).append(data)
    for uid, sid, kind, at, data in db.execute(
        "SELECT id,session_id,type,time_created,data FROM session_message "
        "WHERE type IN ('user','assistant','compaction') ORDER BY session_id,seq"
    ):
        try:
            message = json.loads(data)
            if not isinstance(message, dict):
                raise ValueError
        except ValueError:
            broken += at >= since
            continue
        session = sessions.get(sid) or {"id": sid, "parent": None, "folder": "", "title": "", "agent": ""}
        if kind == "user":
            asked[sid] = tidy(message.get("text"))
            continue
        key = route(message.get("model"))
        if key != UNKNOWN:  # the earlier conversation goes along when the connection changes
            if now.get(sid, key) != key and at >= since:
                switches.setdefault(sid, []).append((now[sid], key))
            now[sid] = key
        if at < since:
            continue
        work = works.setdefault(key, {}).setdefault(sid, Work(session))
        add_message(work, kind, message, at)
        if kind == "compaction":
            continue
        if asked.get(sid):
            work.asked[asked[sid]] = 1
        for part in parts.get(uid, ()):
            try:
                use_tool(work, json.loads(part), session["folder"] or "")
            except (ValueError, TypeError, AttributeError):
                broken += 1
    return works, switches, broken, sessions


def read(path, since):
    """Return (work by connection, connection changes, unreadable rows, sessions)."""
    if not path.is_file():
        raise SystemExit(f"OpenCode database not found: {path}. Start remote/opencode once.")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
    try:
        db.execute("BEGIN")  # the same moment for every query, even while OpenCode is running
        return collect(db, since)
    except sqlite3.DatabaseError as error:
        raise SystemExit(f"The OpenCode database could not be read: {error}") from None
    finally:
        db.close()


def stamp(ms, form="%Y-%m-%d %H:%M"):
    return dt.datetime.fromtimestamp(ms / 1000).strftime(form)


def many(count, one, more=None):
    return f"{count} {one if count == 1 else more or one + 's'}"


def order(works):
    level = {LOCAL: 0, EU: 1, OUTSIDE: 2}

    def rank(key):
        return key == UNKNOWN, level[about(key)[2]], -sum(work.calls for work in works[key].values()), key

    return sorted(works, key=rank)


def total(works):
    """Totals of one connection. A file read in two sessions counts twice, because it was also sent twice."""
    rows = list(works.values())

    def add(name):
        return sum(getattr(row, name) for row in rows)

    def count(name):
        return sum(len(getattr(row, name)) for row in rows)

    result = {"sessions": len(rows), "calls": add("calls") + add("packs")}
    result |= {name: add(name) for name in ("failed", "sent", "received", "cost")}
    result |= {name: count(name) for name in ("read", "changed", "commands", "net")}
    return result | {"denied": sum(sum(row.denied.values()) for row in rows)}


def notices(works, switches, broken, sessions):
    """Things worth a look: (level, text)."""
    out = []

    def title(sid):
        return f'"{tidy(mapping(sessions.get(sid)).get("title"), 80) or "untitled session"}"'

    for key in order(works):
        name, _, level = about(key)
        rows = works[key]
        if key != UNKNOWN and level == OUTSIDE:
            text = (
                f"{name}: {many(len(rows), 'session')} bypassed the gateway. The content went straight to another "
                "service, and the gateway's budget, limits and log do not cover it."
            )
            out.append((BAD, text))
        found = [(sid, path) for sid, work in rows.items() for path in work.sensitive]
        if found and level != LOCAL:
            shown = "; ".join(f"{path} (session {title(sid)})" for sid, path in found[:8])
            more = f" and {len(found) - 8} more" if len(found) > 8 else ""
            text = f"{name}: files whose name suggests a secret were read: {shown}{more}. Check them for keys."
            out.append((BAD, text))
    for sid, pairs in switches.items():
        away = [(old, new) for old, new in pairs if about(new)[2] != LOCAL]
        if not away:
            continue
        kept = [old for old, _ in away if about(old)[2] == LOCAL and sid in works.get(old, {})]
        carried = list(dict.fromkeys(path for old in kept for path in works[old][sid].sensitive))
        steps = "; ".join(f"{about(old)[0]}, then {about(new)[0]}" for old, new in away[:4])
        text = (
            f"Session {title(sid)}: the connection changed midway ({steps}). "
            "The earlier conversation and the files read in it also went to the new connection."
        )
        if carried:
            text += f" It may include secrets: {'; '.join(carried)}."
        out.append((BAD if carried else NOTE, text))
    if f"{PROVIDER}/resilient" in works:
        out.append((INFO, "resilient: if AWS does not answer, the local Qwen does. Only the gateway log tells which."))
    if any(work.net for work in works.get(f"{PROVIDER}/local-only", {}).values()):
        out.append((INFO, "local-only: the model is local, but web searches and opened pages still used the network."))
    if broken:
        out.append((NOTE, f"{many(broken, 'row')} could not be read, so the numbers are incomplete."))
    return sorted(out, key=lambda row: (BAD, NOTE, INFO).index(row[0]))


CSS = """:root{color-scheme:light dark;--bg:light-dark(#fff,#171717);--card:light-dark(#f8f8f8,#202020);
--fg:light-dark(#191919,#f3f3f3);--sub:light-dark(#5c5c5c,#ababab);--line:light-dark(#e2e2e2,#363636);
--accent:light-dark(#2563a8,#8fc0f5);--local:light-dark(#19754f,#6fce9f);--eu:light-dark(#2563a8,#8fc0f5);
--note:light-dark(#8a5700,#f0c060);--outside:light-dark(#b43638,#ff9e9e)}
*{box-sizing:border-box}
body{margin:0 auto;max-width:1180px;padding:32px 20px 80px;background:var(--bg);color:var(--fg);
font:16px/1.5 system-ui,sans-serif}
h1{font-size:28px;margin:0 0 4px}h2{font-size:21px;margin:44px 0 2px}p{margin:4px 0}a{color:var(--accent)}
.sub{color:var(--sub);font-size:14px}.wide{overflow-x:auto;margin-top:20px}
table{border-collapse:collapse;width:100%;font-size:15px}
th,td{text-align:right;padding:9px 10px;border-bottom:1px solid var(--line);white-space:nowrap;
font-variant-numeric:tabular-nums}
th{font-weight:600;color:var(--sub);font-size:13px;vertical-align:bottom}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left;white-space:normal}
.place{font-weight:600}.local{color:var(--local)}.eu{color:var(--eu)}.outside{color:var(--outside)}
.notes{list-style:none;margin:14px 0 0;padding:0}
.notes li{padding:10px 14px;margin:8px 0;background:var(--card);border:1px solid var(--line);border-radius:8px;
overflow-wrap:anywhere}
.notes b{margin-right:6px}.bad b{color:var(--outside)}.note b{color:var(--note)}.info b{color:var(--sub)}
details{border:1px solid var(--line);border-radius:8px;margin:8px 0;background:var(--card)}
summary{cursor:pointer;padding:11px 14px;overflow-wrap:anywhere}
summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
summary small{display:block;color:var(--sub);font-size:14px}.in{padding:0 14px 12px}
h3{font-size:14px;margin:14px 0 4px;color:var(--sub);font-weight:600}
.in ul{margin:0;padding-left:18px;font-size:14px}.in li{overflow-wrap:anywhere;margin:2px 0}
.mono li{font-family:ui-monospace,Menlo,monospace;font-size:13px}
@media print{details{break-inside:avoid}}"""


def listing(title, rows, mono=False):
    if not rows:
        return ""
    rows = list(rows)
    items = "".join(f"<li>{escape(row)}</li>" for row in rows[:LIMIT])
    if len(rows) > LIMIT:
        items += f"<li>and {len(rows) - LIMIT} more</li>"
    return f'<h3>{escape(title)} ({len(rows)})</h3><ul{" class=mono" if mono else ""}>{items}</ul>'


def session_html(work):
    session = work.session
    counts = (
        (work.calls, "call", None),
        (work.packs, "compaction", None),
        (len(work.read), "file read", "files read"),
        (len(work.changed), "file changed", "files changed"),
        (len(work.commands), "command", None),
        (len(work.net), "web search or page", "web searches or pages"),
        (work.failed, "error", None),
        (sum(work.denied.values()), "denied attempt", None),
    )
    facts = [many(count, one, more) for count, one, more in counts if count]
    if work.cost:
        facts.append(f"${work.cost:.2f}")
    project = os.path.basename((session["folder"] or "").rstrip("/")) or "no folder"
    kind = "subagent" if session["parent"] else ""
    line = " · ".join(filter(None, (stamp(work.first), tidy(project, 60), tidy(work.agent, 40), kind)))
    lists = (
        listing("Requests", work.asked),
        listing("Changed files", work.changed, True),
        listing("Commands", work.commands, True),
        listing("Files read", work.read, True),
        listing("To the network", work.net, True),
        listing("Other tools and searches", work.other, True),
        listing("Tool use", [f"{name}: {count}" for name, count in work.tools.most_common()]),
    )
    return (
        f'<details><summary>{escape(tidy(session["title"], 160) or "Untitled session")}<small>{escape(line)}</small>'
        f'<small>{escape(" · ".join(facts))}</small></summary><div class="in">{"".join(lists)}</div></details>'
    )


HEAD = (
    *("Connection", "Where the content goes", "Sessions", "Calls", "Errors", "Tokens in", "Tokens out", "Cost, $"),
    *("Read", "Changed", "Commands", "Network", "Denied"),
)
SOURCE = (
    "From OpenCode's own database on this computer. Deleted sessions are not shown, nor is OpenCode on another "
    "computer or in a container. Costs are OpenCode's estimate. A command may have changed files that are not listed "
    "as changed. File contents and model replies are not shown, and rows that look like secrets are hidden. The "
    "filter does not find everything, so read the page before you share it. The gateway keeps its own log of every "
    "call (logs/audit.jsonl)."
)


def connection_html(anchor, key, works):
    name, place, level = about(key)
    t = total(works)
    cells = (
        *(t["sessions"], t["calls"], t["failed"], f"{int(t['sent']):,}", f"{int(t['received']):,}", f"{t['cost']:.2f}"),
        *(t["read"], t["changed"], t["commands"], t["net"], t["denied"]),
    )
    row = f'<tr><td><a href="#c{anchor}">{escape(name)}</a></td><td class="place {level}">{escape(place)}</td>'
    row += "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"
    done = sorted(works.values(), key=lambda work: -work.last)
    start = stamp(min(work.first for work in done), "%Y-%m-%d")
    end = stamp(max(work.last for work in done), "%Y-%m-%d")
    period = start if start == end else f"{start} to {end}"
    section = f'<h2 id="c{anchor}">{escape(name)}</h2><p class="sub"><span class="place {level}">{escape(place)}</span>'
    return row, section + f" · {period}</p>" + "".join(map(session_html, done))


def page(works, switches, broken, sessions, period):
    found = [connection_html(anchor, key, works[key]) for anchor, key in enumerate(order(works))]
    words = {BAD: "Check", NOTE: "Note", INFO: "Info"}
    notes = "".join(
        f'<li class="{level}"><b>{words[level]}</b>{escape(text)}</li>'
        for level, text in notices(works, switches, broken, sessions)
    )
    table = "<p>OpenCode was not used in this period.</p>"
    if found:
        head = "".join(f"<th>{escape(cell)}</th>" for cell in HEAD)
        rows = "".join(row for row, _ in found)
        table = f'<div class="wide"><table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table></div>'
    created = stamp(dt.datetime.now().timestamp() * 1000)
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        f'<meta name="referrer" content="no-referrer"><title>OpenCode audit</title><style>{CSS}</style></head><body>'
        f'<h1>What OpenCode has done</h1><p class="sub">{escape(period)} · created {created} · '
        f"{escape(platform.node().split('.')[0])}</p>{table}"
        + (f"<h2>Worth a look</h2><ul class=notes>{notes}</ul>" if notes else "")
        + "".join(section for _, section in found)
        + f'<h2>Where this comes from</h2><p class="sub">{escape(SOURCE)}</p></body></html>'
    )


def summary(works, switches, broken, sessions, period):
    lines = [f"What OpenCode has done · {period}", ""]
    if not works:
        return "\n".join([*lines, "OpenCode was not used in this period."])
    wide = max(len(about(key)[0]) for key in works)
    place = max(len(about(key)[1]) for key in works)
    lines.append(f"{'Connection':{wide}}  {'Where':{place}}  Sessions  Calls  Read  Changed  Commands   Cost $")
    for key in order(works):
        t = total(works[key])
        lines.append(
            f"{about(key)[0]:{wide}}  {about(key)[1]:{place}}  {t['sessions']:8}  {t['calls']:5}  {t['read']:4}  "
            f"{t['changed']:7}  {t['commands']:8}  {t['cost']:7.2f}"
        )
    words = {BAD: "CHECK", NOTE: "NOTE", INFO: "INFO"}
    notes = [f"{words[level]}: {text}" for level, text in notices(works, switches, broken, sessions)]
    return "\n".join([*lines, "", *notes])


def save(path, text):
    """Replace the page in one step and keep it readable only by its owner."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=".audit-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.replace(name, path)
    except BaseException:
        os.unlink(name)
        raise


def main(args):
    days, show = 30, True
    args = list(args)
    while args:
        word = args.pop(0)
        if word == "--all":
            days = 0
        elif word == "--no-browser":
            show = False
        elif word == "--days" and args and re.fullmatch(r"[1-9]\d{0,3}", args[0]):
            days = int(args.pop(0))
        else:
            print(__doc__)
            return 2
    since = int((dt.datetime.now() - dt.timedelta(days=days)).timestamp() * 1000) if days else 0
    period = f"the last {many(days, 'day')}" if days else "the whole history"
    found = read(DB, since)
    try:
        save(PAGE, page(*found, period))
    except OSError as error:
        raise SystemExit(f"The page could not be written: {error}") from None
    print(summary(*found, period))
    print(f"\nPage: {PAGE}")
    if show and sys.stdout.isatty():
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(PAGE)], check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
