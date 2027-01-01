#!/usr/bin/env python3
"""Check whether the security of the workstation or of this Mac has weakened. Only reads settings.

  python3 remote/security_check.py                check now and print a report
  python3 remote/security_check.py --accept       check and accept the current state as the new baseline
  python3 remote/security_check.py --schedule     run in the background on this Mac (tries hourly, checks every 7 days)
  python3 remote/security_check.py --unschedule   remove the schedule

A scheduled check notifies only when something differs from the accepted state or could not be checked.
Set TS_HOSTNAME to the SSH name of the workstation. The workstation check needs a working SSH connection.
Tailscale may ask you to confirm it in a browser. A scheduled check cannot do that, so it waits until you have
used the connection yourself, and reminds you if the wait gets long. On Linux only the workstation is checked.
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HOME = Path.home()
STATE = HOME / ".local/state/offline-ai/security"
REPORTS = STATE / "reports"
LABEL = "org.offline-ai.security-check"
PLIST = HOME / "Library/LaunchAgents" / (LABEL + ".plist")
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:/Applications/Tailscale.app/Contents/MacOS"
HOSTNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,62}")
DAY = 86400
EVERY = 7 * DAY
REMIND = 10 * DAY
KEY_WARNING = 21 * DAY
RUNTIMES = re.compile(r"(?i)(node|python|ruby|java|deno|bun|php|com\.docker)")
# Services that answer only with a key, and the optional ones that are fine to be missing.
OPTIONAL = {"LiteLLM": "4000"}


class Result:
    """bad: a broken rule. seen: a list where only new items matter. Keys stay the same from one run to the next."""

    def __init__(self):
        self.bad, self.seen, self.good, self.unknown = {}, {}, [], []

    def rule(self, key, ok, good, bad):
        if ok:
            self.good.append(good)
        else:
            self.bad[key] = bad

    def open_items(self, accepted):
        """Everything the user has not accepted."""
        return {key: text for key, text in {**self.bad, **self.seen}.items() if key not in accepted}


def key_lines(text):
    """Keys that can sign in: (identity, comment). The comment is free text that anyone can copy, so the identity
    covers the whole line: the key, its options such as from= and command=, and the comment."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
    return [(hashlib.sha256(line.encode()).hexdigest()[:24], line.split()[-1][:60]) for line in lines]


def ssh_host():
    host = os.environ.get("TS_HOSTNAME", "workstation")
    if not HOSTNAME.fullmatch(host):
        raise SystemExit("TS_HOSTNAME must be a short DNS label.")
    return host


def run(*command, timeout=20):
    env = {**os.environ, "PATH": PATH, "LC_ALL": "C"}
    done = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, env=env)
    return done.returncode, done.stdout.decode("utf-8", "replace") + done.stderr.decode("utf-8", "replace")


# --- this Mac --------------------------------------------------------------------------------------------------------


def mac_protection(r):
    firewall = "/usr/libexec/ApplicationFirewall/socketfilterfw"
    for key, command, expected, name in (
        ("mac.filevault", ("fdesetup", "status"), "FileVault is On", "FileVault disk encryption"),
        ("mac.firewall", (firewall, "--getglobalstate"), "enabled", "the firewall"),
        ("mac.sip", ("csrutil", "status"), "status: enabled", "System Integrity Protection"),
        ("mac.gatekeeper", ("spctl", "--status"), "assessments enabled", "Gatekeeper"),
    ):
        r.rule(key, expected in run(*command)[1], f"Mac: {name} is on.", f"Mac: {name} is not on.")
    for port, name in ((22, "SSH remote login"), (5900, "screen sharing")):
        with socket.socket() as probe:
            probe.settimeout(2)
            closed = probe.connect_ex(("127.0.0.1", port)) != 0
        r.rule(f"mac.port{port}", closed, f"Mac: {name} is off.", f"Mac: {name} is on.")


def mac_updates(r):
    with open("/Library/Preferences/com.apple.SoftwareUpdate.plist", "rb") as source:
        data = plistlib.load(source)
    current = platform.mac_ver()[0]
    waiting = [
        update["Display Version"]
        for update in data.get("RecommendedUpdates", [])
        if "macOS" in update.get("Display Name", "") and update.get("Display Version")
    ]
    # A new major version is not a security update when the current one has its own update.
    same = [version for version in waiting if version.split(".")[0] == current.split(".")[0]] or waiting
    for version in same:
        r.bad["mac.update:" + version] = f"Mac: macOS {version} is waiting to be installed, {current} is in use."
    if not same:
        r.good.append(f"Mac: macOS {current} is up to date.")


def mac_listeners(r):
    lines = run("lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "+c", "0")[1].splitlines()
    if not lines or not lines[0].startswith("COMMAND"):
        raise OSError("lsof did not list the listening programs")
    for line in lines[1:]:
        cells = line.split()
        if len(cells) < 9 or cells[8].startswith(("127.0.0.1:", "[::1]:")):
            continue
        name = cells[0].replace("\\x20", " ")
        # Accepting a general runtime covers one port only. Otherwise it would hide the next server.
        port = cells[8].rpartition(":")[2] if RUNTIMES.match(name) else ""
        r.seen["mac.listener:" + name + port] = f"Mac: the program {name} listens on the network ({cells[8]})."


def mac_startup(r):
    for folder in (HOME / "Library/LaunchAgents", Path("/Library/LaunchAgents"), Path("/Library/LaunchDaemons")):
        for path in folder.glob("*.plist"):
            if path != PLIST:
                r.seen[f"mac.startup:{path}"] = f"Mac: {path} starts by itself."


def mac_keys(r):
    loose = []
    for path in [*(HOME / ".ssh").glob("*"), *(HOME / ".config/offline-ai").rglob("*")]:
        if path.is_file() and path.suffix != ".pub" and path.stat().st_mode & 0o077:
            loose.append(path.name)
            r.bad[f"mac.permissions:{path}"] = f"Mac: other users can read the file {path}."
    if not loose:
        r.good.append("Mac: only you can read the key files.")
    for path in (HOME / ".ssh").glob("id_*"):
        if path.suffix != ".pub":
            locked = run("ssh-keygen", "-y", "-P", "", "-f", str(path))[0] != 0
            r.rule(
                f"mac.key:{path.name}",
                locked,
                f"Mac: the SSH key {path.name} has a passphrase.",
                f"Mac: the SSH key {path.name} has no passphrase.",
            )
    for name in ("authorized_keys", "authorized_keys2"):
        trusted = HOME / ".ssh" / name
        for identity, comment in key_lines(trusted.read_text()) if trusted.exists() else []:
            r.seen["mac.trusted:" + identity] = f"Mac: the key {comment} ({identity[:8]}) can sign in to this Mac."


def mac_tailnet(r, now=None):
    tailscale = shutil.which("tailscale", path=PATH) or shutil.which("Tailscale", path=PATH)
    if not tailscale:
        raise OSError("the tailscale command was not found")

    def ask(*words):
        return json.loads(subprocess.run([tailscale, *words], capture_output=True, timeout=15).stdout)

    status = ask("status", "--json")
    names = {}
    for node in [status["Self"], *(status.get("Peer") or {}).values()]:
        name = node["DNSName"].split(".")[0] or node["HostName"]
        names.update({ip: (node["ID"], name) for ip in node.get("TailscaleIPs") or []})
        r.seen["tailnet.device:" + node["ID"]] = f"Tailscale: the device {name} is on your tailnet."
        if node.get("KeyExpiry"):
            expires = dt.datetime.strptime(node["KeyExpiry"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=dt.UTC)
            if expires.timestamp() - (now or time.time()) < KEY_WARNING:
                r.bad["tailnet.expires:" + node["ID"]] = f"Tailscale: the key of {name} expires on {expires:%Y-%m-%d}."
    for source in {s for rule in ask("debug", "netmap").get("PacketFilter") or [] for s in rule.get("Srcs") or []}:
        # A device can be renamed, so the id identifies it.
        identity, name = names.get(source.split("/")[0], (source, source))
        r.seen["tailnet.to-mac:" + identity] = f"Tailscale: {name} can reach this Mac."


def check_mac():
    r = Result()
    for part in (mac_protection, mac_updates, mac_listeners, mac_startup, mac_keys, mac_tailnet):
        try:
            part(r)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            r.unknown.append(f"{part.__name__}: {type(error).__name__}: {str(error)[:120]}")
    return r


# --- workstation -----------------------------------------------------------------------------------------------------

# Travels over SSH as standard input. Nothing is installed on the workstation, and the code does not write there.
REMOTE = r'''
import hashlib, http.client, json, os, pathlib, subprocess, time
def run(*c):
    try: return subprocess.run(c, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError): return ""
def ask(*c):
    # None means that the answer is not known. A missing program can share nothing, so it is an empty answer.
    try: d = subprocess.run(c, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    except FileNotFoundError: return {}
    except (OSError, subprocess.SubprocessError): return None
    try: return json.loads(d.stdout) if d.returncode == 0 else None
    except ValueError: return None
def http_get(port, path):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
    try:
        c.request("GET", path)
        a = c.getresponse(); return a.status, a.read(200000).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException): return None, ""
    finally: c.close()
def age(path):
    try: return time.time() - os.stat(path).st_mtime
    except OSError: return None
home = pathlib.Path.home()
private = [home / ".ssh", home / ".config/offline-ai"]
private += [p for d in private[:] if d.is_dir() for p in d.iterdir() if p.is_file() and p.suffix != ".pub"]
secrets = [p for p in ("/srv/ai/stack/llama.key", "/srv/ai/stack/.env") if os.geteuid() and os.access(p, os.R_OK)]
keys = [l.strip() for n in ("authorized_keys", "authorized_keys2") if (home / ".ssh" / n).exists()
        for l in (home / ".ssh" / n).read_text().splitlines() if l.strip() and not l.strip().startswith("#")]
updates = run("apt", "list", "--upgradable")
try: ufw = "ENABLED=yes" in open("/etc/ufw/ufw.conf").read()
except OSError: ufw = None
print(json.dumps({
    "ss": run("ss", "-tlnH"),
    "tailscale": (lambda s: None if s is None else s.get("Self") or {})(ask("tailscale", "status", "--json")),
    "serve": ask("tailscale", "serve", "status", "--json"),
    "services": {s: run("systemctl", "is-active", s).strip() for s in ("ufw", "tailscaled", "unattended-upgrades")},
    "ufw": ufw,
    "http": {n: http_get(*a)[0] for n, a in {"Open WebUI": (3000, "/api/models"), "LiteLLM": (4000, "/v1/models"),
             "Qdrant": (6333, "/collections"), "llama-server": (8081, "/props")}.items()},
    "webui": http_get(3000, "/api/config")[1],
    "groups": {g: run("getent", "group", g).strip().rpartition(":")[2] for g in ("sudo", "docker", "lxd")},
    "authorized": [[hashlib.sha256(l.encode()).hexdigest()[:24], l.split()[-1][:60]] for l in keys],
    "loose": [str(p) for p in private if p.exists() and p.stat().st_mode & 0o077] + secrets,
    "updated": age("/var/lib/apt/periodic/unattended-upgrades-stamp"),
    "reboot": age("/var/run/reboot-required"),
    "security": sorted(l.split("/")[0] for l in updates.splitlines() if "-security" in l) if updates else None,
}))
'''


class Waiting(Exception):
    """The workstation cannot be reached now. The reason is shown to the user."""


def ask_workstation():
    host = ssh_host()
    command = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "python3 -I -"]
    try:
        done = subprocess.run(command, input=REMOTE.encode(), capture_output=True, timeout=45)
    except subprocess.TimeoutExpired as error:
        if b"additional check" in (error.stderr or b""):
            raise Waiting(f"Tailscale asks for a confirmation. Run ssh {host} true and open the link.") from None
        raise Waiting("The workstation did not answer in time.") from None
    if done.returncode == 255:
        raise Waiting(f"{host} does not answer. Check that the machine and Tailscale are on.")
    if done.returncode:
        raise Waiting("The workstation check failed: " + done.stderr.decode("utf-8", "replace").strip()[-160:])
    return json.loads(done.stdout)


def judge_ports(r, d):
    if d["tailscale"] is None:
        r.unknown.append("Workstation: the Tailscale status could not be read.")
    tailscale = d["tailscale"] or {}
    own = tailscale.get("TailscaleIPs") or []
    peer_api = {url.rpartition(":")[2].strip("/") for url in tailscale.get("PeerAPIURL") or []}
    if not d["ss"].strip():
        r.unknown.append("Workstation: the open ports could not be read.")
        return
    exposed = 0
    for line in d["ss"].splitlines():
        address, _, port = line.split()[3].rpartition(":")
        host = address.split("%")[0].strip("[]")
        if host.startswith("127.") or host == "::1":
            continue
        if host in own:
            if port not in peer_api:  # Tailscale's own port changes at every start.
                r.seen["workstation.tailnet-port:" + port] = f"Workstation: port {port} is visible on the tailnet."
            continue
        exposed += 1
        r.bad["workstation.port:" + port] = f"Workstation: port {port} is open beyond the tailnet ({address})."
    if not exposed:
        r.good.append("Workstation: ports are open only to the machine itself and the tailnet.")


def judge_sharing(r, serve):
    if serve is None:
        r.unknown.append("Workstation: the Tailscale Serve and Funnel settings could not be read.")
        return
    # A share started in a terminal is listed separately, under the id of that session.
    configs = [serve, *(serve.get("Foreground") or {}).values()]
    r.rule(
        "workstation.funnel",
        not any(on for config in configs for on in (config.get("AllowFunnel") or {}).values()),
        "Workstation: Tailscale Funnel shows nothing to the public internet.",
        "Workstation: Tailscale Funnel shows a service to the public internet.",
    )
    shared = []
    for config in configs:
        for site, content in (config.get("Web") or {}).items():
            for path, handler in (content.get("Handlers") or {}).items():
                shared.append((site.rpartition(":")[2] + path, handler.get("Proxy") or handler.get("Path") or "text"))
        for port, handler in (config.get("TCP") or {}).items():
            if handler.get("TCPForward"):
                shared.append((port, handler["TCPForward"]))
    for place, target in shared:
        r.seen[f"workstation.serve:{place}:{target}"] = f"Workstation: Tailscale Serve shares {target} on port {place}."


def judge_services(r, d):
    for name, status in d["http"].items():
        if status is None:
            if name in OPTIONAL and not re.search(rf":{OPTIONAL[name]}\s", d["ss"]):
                continue
            r.unknown.append(f"Workstation: {name} did not answer, so its key requirement could not be checked.")
            continue
        r.rule(
            "workstation.key:" + name,
            status in (401, 403),
            f"Workstation: {name} requires a key.",
            f"Workstation: {name} answers without a key (HTTP {status}).",
        )
    try:
        features = json.loads(d["webui"])["features"]
        r.rule(
            "workstation.webui",
            features["auth"] and not features["enable_signup"],
            "Workstation: Open WebUI requires sign-in, and registration is closed.",
            "Workstation: Open WebUI sign-in is off or registration is open.",
        )
    except (ValueError, KeyError, TypeError):
        r.unknown.append("Workstation: the Open WebUI registration setting could not be read.")


def judge_workstation(d, before=()):
    """before: security packages that were already waiting last time."""
    r = Result()
    judge_ports(r, d)
    judge_sharing(r, d["serve"])
    if d["ufw"] is None and d["services"]["ufw"] == "active":
        r.unknown.append("Workstation: the firewall setting could not be read.")
    else:
        r.rule(
            "workstation.ufw",
            d["ufw"] and d["services"]["ufw"] == "active",
            "Workstation: the firewall is on.",
            "Workstation: the firewall is not on.",
        )
    r.rule(
        "workstation.updates",
        d["services"]["unattended-upgrades"] == "active" and d["updated"] is not None and d["updated"] < 4 * DAY,
        "Workstation: security updates install by themselves.",
        "Workstation: automatic security updates have not worked for four days.",
    )
    if d["security"] is None:
        r.unknown.append("Workstation: the waiting updates could not be listed.")
    for package in sorted(set(d["security"] or ()) & set(before)):
        text = f"Workstation: a security update for {package} has waited for over a week."
        r.bad["workstation.package:" + package] = text
    if d["reboot"] is not None:
        r.rule(
            "workstation.reboot",
            d["reboot"] < 14 * DAY,
            "Workstation: an update has waited for a reboot for less than two weeks.",
            "Workstation: an update has waited for a reboot for over two weeks.",
        )
    judge_services(r, d)
    for group, members in d["groups"].items():
        for user in filter(None, members.split(",")):
            key = f"workstation.group:{group}:{user}"
            r.seen[key] = f"Workstation: the user {user} is in the group {group} (can get root rights)."
    if not d["groups"]["sudo"]:
        r.unknown.append("Workstation: the group members could not be read.")
    for identity, comment in d["authorized"]:
        r.seen["workstation.trusted:" + identity] = f"Workstation: the key {comment} ({identity[:8]}) can sign in."
    for path in d["loose"]:
        r.bad["workstation.permissions:" + path] = f"Workstation: too many users can read {path}."
    if not d["loose"]:
        r.good.append("Workstation: the key files are private.")
    return r


# --- comparison, report and schedule ---------------------------------------------------------------------------------


def load():
    try:
        return json.loads((STATE / "state.json").read_text())
    except FileNotFoundError:
        return {}


def write_private(path, text):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(fd, "w") as out:
        out.write(text)
    os.replace(tmp, path)


def report(results, accepted, waiting):
    lines = ["# Security check", "", time.strftime("%Y-%m-%d %H:%M"), ""]

    def section(title, items):
        if items:
            lines.extend([f"## {title}", "", *(f"- {item}" for item in items), ""])

    section("Differs from the accepted state", [t for r in results for t in r.open_items(accepted).values()])
    section("Known, still not fixed", [t for r in results for k, t in r.bad.items() if k in accepted])
    missing = [f"Workstation: {waiting}"] if waiting else []
    section("Could not be checked", [t for r in results for t in r.unknown] + missing)
    section("In order", [t for r in results for t in r.good])
    return "\n".join(lines)


def notify(text):
    script = 'display notification (item 1 of a) with title "Offline AI workstation" subtitle "Security check"'
    command = ["osascript", "-e", "on run a", "-e", script, "-e", "end run", text]
    subprocess.run(command, capture_output=True, timeout=20)


def parts():
    return ("mac", "workstation") if sys.platform == "darwin" else ("workstation",)


def collect(due, state, now):
    """Return the results by part, why the workstation is missing, and the security packages that still wait."""
    with ThreadPoolExecutor(2) as pool:
        jobs = {part: pool.submit({"mac": check_mac, "workstation": ask_workstation}[part]) for part in due}
    results, waiting, pending = {}, "", None
    if "mac" in jobs:
        results["mac"] = jobs["mac"].result()
    if "workstation" in jobs:
        try:
            data = jobs["workstation"].result()
            # One run must not count a package twice: compare only with a list that is over six days old.
            old = state.get("pending", {})
            before = [package for package, first in old.items() if now - first >= 6 * DAY]
            results["workstation"] = judge_workstation(data, before)
            if data["security"] is not None:
                pending = {package: old.get(package, now) for package in data["security"]}
        except Waiting as error:
            waiting = str(error)
        except (ValueError, KeyError, IndexError) as error:
            waiting = f"the answer could not be understood ({error})"
    return results, waiting, pending


def check(scheduled, accept, now=None):
    now = now or time.time()
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(STATE / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if scheduled:
                return 0
            raise SystemExit("The previous check is still running.") from None
        state = load()
        last = state.setdefault("checked", {})
        due = [part for part in parts() if not scheduled or now - last.get(part, 0) >= EVERY]
        if not due:
            return 0
        results, waiting, pending = collect(due, state, now)
        accepted = set(state.get("accepted", []))
        if accept:
            # Accepting covers only the machines that could be checked.
            scope = {"mac": ("mac.", "tailnet."), "workstation": ("workstation.",)}
            for part, r in results.items():
                accepted = {key for key in accepted if not key.startswith(scope[part])} | set(r.bad) | set(r.seen)
            state["accepted"] = sorted(accepted)
        text = report(results.values(), accepted, waiting)
        path = REPORTS / (time.strftime("%Y-%m-%d", time.localtime(now)) + ".md")
        if results:
            # The machines can come up at different hours. Parts from the same day stay in one report.
            write_private(path, (path.read_text() + "\n" if scheduled and path.exists() else "") + text)
        for part in results:
            last[part] = now
        if pending is not None:
            state["pending"] = pending
        new = [text for r in results.values() for text in r.open_items(accepted).values()]
        remind = (
            scheduled
            and waiting
            and now - last.setdefault("workstation", now - EVERY) >= REMIND
            and now - state.get("reminded", 0) >= DAY
        )
        if remind:
            state["reminded"] = now
        write_private(STATE / "state.json", json.dumps(state, indent=1))
    if scheduled:
        blind = [text for r in results.values() for text in r.unknown]
        if new:
            notify(new[0] if len(new) == 1 else f"{len(new)} changes. {new[0]}")
        elif blind:
            notify(f"{len(blind)} items could not be checked. {blind[0]}")
        elif remind:
            notify("The workstation has not been checked for over 10 days. " + waiting)
        for line in new + blind:
            print(time.strftime("%F %T"), line)
    else:
        print(text)
        if results:
            print(f"Report: {path}")
        if accept:
            left = " The workstation was not accepted." if waiting else ""
            print("The current state is the accepted baseline." + left)
    return 1 if new or (waiting and not scheduled) else 0


def schedule(install):
    if sys.platform != "darwin":
        raise SystemExit("The schedule uses launchd and works only on macOS. On Linux run the check from a timer.")
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{LABEL}"], capture_output=True)
    if not install:
        PLIST.unlink(missing_ok=True)
        print("The schedule was removed.")
        return 0
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    log = str(STATE / "launchd.log")
    job = {
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), "--scheduled"],
        "EnvironmentVariables": {"TS_HOSTNAME": ssh_host()},
        "StartInterval": 3600,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }
    PLIST.write_bytes(plistlib.dumps(job))
    code = subprocess.run(["launchctl", "bootstrap", domain, str(PLIST)]).returncode
    print("The schedule could not be added." if code else "Scheduled: a check every 7 days.")
    return code


def main(args):
    mode = args[0] if args else ""
    if len(args) > 1 or mode not in ("", "--accept", "--scheduled", "--schedule", "--unschedule"):
        print(__doc__)
        return 2
    ssh_host()
    if mode in ("--schedule", "--unschedule"):
        return schedule(mode == "--schedule")
    return check(mode == "--scheduled", mode == "--accept")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
