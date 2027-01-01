#!/usr/bin/env python3
"""Upgrade llama.cpp beside the installed version, measure both, and switch so that going back is one command.

Run on Ubuntu in this order, after qwen_context.sh:

  sudo python3 -I llama_upgrade.py build          fetch and compile the new version (about 4 min, Qwen keeps running)
  sudo python3 -I llama_upgrade.py measure        compare the old and the new version (Qwen is away about 3 min)
  sudo python3 -I llama_upgrade.py switch         use the new version with the current settings
  sudo python3 -I llama_upgrade.py switch --moe   the same, plus the MoE cache with the measured size
  sudo python3 -I llama_upgrade.py revert         go back to the previous version and setting
  python3 -I llama_upgrade.py status              show which version is in use

Only build needs a network. It fetches one pinned commit from GitHub. After a switch the script checks the version,
a chat reply, and free memory. Any error restores the old version. The old version is never deleted.
"""
import hashlib
import http.client
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# b13725 fixed how --moe-cache-fit picks a size. Release v1.2.0 (b13368) does not have the flag.
BUILD = 13725
COMMIT = "3bc92c8914db251f1eab3c01feddd2162ec3a71c"
SOURCE = "https://github.com/ggml-org/llama.cpp"
OLD_BUILD = 13274  # the version pinned in kit/prepare.py
ROOT = 0  # owner of a valid build

AI = Path("/srv/ai")
LINK = AI / "llama"
NEW = AI / f"llama-b{BUILD}"
OLD = AI / f"llama-b{OLD_BUILD}"
SERVER = "build/bin/llama-server"
KEY = AI / "stack/llama.key"
TRIAL_KEY = Path("/run/offline-ai-llama-trial.key")  # random, exists only during one trial
STATE = Path("/var/lib/offline-ai-llama")
CONF = Path("/etc/systemd/system/llama-qwen4.service.d/context.conf")
CUDA = "/usr/local/cuda-13.5"
QWEN, TRIAL = 8081, 8091
UNITS = {QWEN: "llama-qwen4.service", TRIAL: "llama-trial.service"}

SLOT = 32768  # tokens of context per slot that the measurement needs
MARGIN = 1200  # MiB of VRAM that the MoE cache leaves free
MIN_VRAM = 900  # MiB free under load, otherwise the setting is not used
MIN_RAM = 16000  # MiB free: Qwen's prompt cache can grow to 8 GB, and Docling and Open WebUI need room
NOISE = 0.93  # the new version may be this much slower than the old one: repeats differed by 4 %
MOE_GAIN = 1.10  # the MoE cache must speed up generation by at least this much

CODE = " ".join(f"Line {i}: def function_{i}(x): return x * {i} + {i % 7}  # compute the value" for i in range(450))
CODE += "\n\nWhat does function_45 return when x=2? Give only the number first, then explain."
ANSWER = "93"
WARMUP = "Tell me about cities."
PROMPTS = (
    "Write a Python class that reads a CSV file and computes the mean of each column.",
    "Write a story about home automation.",
)


class Stop(Exception):
    """A problem that ends the run. The message is shown to the user."""


def run(*command, check=True, timeout=300):
    command = [str(part) for part in command]
    done = subprocess.run(command, text=True, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    if check and done.returncode:
        raise Stop(f"{' '.join(command[:4])} failed: {(done.stderr or done.stdout).strip()[-400:]}")
    return done.stdout


# --- local HTTP requests ---------------------------------------------------------------------------------------------


def call(port, path, body=None, timeout=60):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {"Content-Type": "application/json"}
    if path != "/health":  # answers without a key, so it is safe to ask before the listener is known
        key = TRIAL_KEY if port == TRIAL else KEY
        headers["Authorization"] = "Bearer " + key.read_text().strip()
    try:
        link.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        reply = link.getresponse()
        data = reply.read()
        if reply.status != 200:
            raise Stop(f"{path} returned HTTP {reply.status}: {data[:200].decode(errors='replace')}")
        return json.loads(data)
    except (OSError, http.client.HTTPException, ValueError) as error:
        raise Stop(f"{path} did not answer: {type(error).__name__}") from error
    finally:
        link.close()


def check_listener(port):
    """Another local program could take the port while the service is down. It must not get a key or a prompt."""
    pid = run("systemctl", "show", UNITS[port], "-p", "MainPID", "--value").strip()
    listeners = run("ss", "-H", "-ltnp", f"sport = :{port}").splitlines()
    if pid in ("", "0") or not listeners or any(f"pid={pid}," not in line for line in listeners):
        raise Stop(f"port {port} does not belong to {UNITS[port]}")


def wait_ready(port, seconds, alive=lambda: True):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            call(port, "/health", timeout=3)
        except Stop:
            if not alive():
                break
        else:
            check_listener(port)
            return
        time.sleep(0.5)
    raise Stop("the server did not start")


def chat(port, prompt, tokens, **extra):
    body = {
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": tokens,
        "temperature": 0,
        "seed": 1,
        "cache_prompt": False,
        "chat_template_kwargs": {"enable_thinking": False},
        **extra,
    }
    return call(port, "/v1/chat/completions", body, 180)


# --- state of the machine --------------------------------------------------------------------------------------------


def resources():
    query = "--query-gpu=memory.used,memory.total,temperature.gpu"
    row = run("nvidia-smi", query, "--format=csv,noheader,nounits").splitlines()[0]
    used, total, heat = (int(float(cell)) for cell in row.split(","))
    ram = int(re.search(r"^MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text(), re.M)[1]) // 1024
    return {"vram": total - used, "ram": ram, "heat": heat}


class Watch:
    """Follow memory and temperature during a measurement and stop it before the machine runs short."""

    def __init__(self, stop):
        self.stop, self.done, self.issue = stop, threading.Event(), None
        self.low = {"vram": 10**9, "ram": 10**9}
        self.thread = threading.Thread(target=self.follow, daemon=True)

    def follow(self):
        blind = 0
        while not self.done.wait(0.5):
            try:
                now = resources()
            except (Stop, ValueError, IndexError, TypeError, OSError, subprocess.SubprocessError):
                blind += 1
                if blind < 5:
                    continue
                self.issue = "memory and temperature could not be followed"
                self.stop()
                return
            blind = 0
            self.low = {key: min(self.low[key], now[key]) for key in self.low}
            if now["vram"] < 250 or now["ram"] < 6000 or now["heat"] >= 85:
                self.issue = f"load limit: {now['vram']} MiB VRAM free, {now['ram']} MiB RAM free, {now['heat']} °C"
                self.stop()
                return

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.done.set()
        self.thread.join(5)


def value(args, flag):
    """The value after a flag that must be there exactly once."""
    if args.count(flag) != 1 or args.index(flag) + 1 >= len(args):
        raise Stop(f"Setting {flag} was not found exactly once. Nothing was changed.")
    return args[args.index(flag) + 1]


def current_args():
    """Arguments of the Qwen start command as systemd uses them now."""
    shown = run("systemctl", "show", "llama-qwen4", "-p", "ExecStart", "--value")
    found = re.findall(r"argv\[\]=(.*?) ; ignore_errors=", shown)
    if len(found) != 1 or found[0].split()[0] != str(LINK / SERVER):
        raise Stop("The Qwen start command is not the expected one. Nothing was changed.")
    args = found[0].split()[1:]
    if "--api-key-file" not in args:
        raise Stop("Qwen runs without an API key. Follow the upgrade steps in docs/ubuntu-install.md first.")
    return args


def check_context(args):
    if int(value(args, "-c")) // int(value(args, "-np")) < SLOT:
        raise Stop(f"The measurement needs {SLOT} tokens of context per slot. Run qwen_context.sh first.")


def swap_pair(args, old, new):
    """Replace the consecutive words old with new. They must be there exactly once."""
    places = [i for i in range(len(args)) if args[i : i + len(old)] == old]
    if len(places) != 1:
        raise Stop(f"Setting {' '.join(old)} was not found exactly once. Nothing was changed.")
    return args[: places[0]] + new + args[places[0] + len(old) :]


def layers(args):
    return ["--n-cpu-moe", value(args, "--n-cpu-moe")]


def fit_args(args):
    # -cmoe is required: without it, -ot makes --moe-cache-fit keep every expert on the GPU, and loading
    # runs out of memory (llama.cpp issue 35042, same model and same setting).
    args = swap_pair(args, layers(args), ["-cmoe", "--moe-cache-fit", "-fitt", str(MARGIN)])
    return swap_pair(args, ["--load-mode", "mmap"], [])


def chosen(log):
    """Read the size and load mode that --moe-cache-fit picked. They are then used as fixed values."""
    found = re.findall(r"same as: .*?--moe-cache-mib (\d+) .*?-lm (\w+)", log)
    if not found or not 256 <= int(found[-1][0]) <= 11000 or found[-1][1] not in ("none", "dio"):
        return None
    return {"mib": int(found[-1][0]), "load": found[-1][1]}


def moe_text(text, args, moe):
    """New content of the settings file. Only two places change."""
    for old, new in (
        (" ".join(layers(args)), f"-cmoe --moe-cache-mib {moe['mib']}"),
        ("--load-mode mmap", f"--load-mode {moe['load']}"),
    ):
        if text.count(old) != 1:
            raise Stop(f"{old} was not found exactly once in {CONF}. Nothing was changed.")
        text = text.replace(old, new)
    return text


def fingerprint(args):
    return hashlib.sha256(" ".join(args).encode()).hexdigest()


def wait_idle(seconds=60):
    check_listener(QWEN)
    end = time.monotonic() + seconds
    while any(slot["is_processing"] for slot in call(QWEN, "/slots", timeout=10)):
        if time.monotonic() > end:
            raise Stop("Qwen is busy. Try again in a moment. Nothing was changed.")
        time.sleep(2)


# --- build -----------------------------------------------------------------------------------------------------------


def as_ai(*command, **options):
    """Run a command as the service account ai: fetched code never runs as root."""
    environment = (
        f"PATH={CUDA}/bin:/usr/bin:/bin",
        "HOME=/nonexistent",
        "LC_ALL=C",
        f"LD_LIBRARY_PATH={CUDA}/lib64",
        "CUDA_CACHE_DISABLE=1",
    )
    return run("runuser", "-u", "ai", "--", "env", "-i", *environment, *command, **options)


def ready():
    """A finished build is owned by root and locked. The account ai owns the folder during the build, so a marker
    file inside it would prove nothing, and a link in it could send a write by root somewhere else."""
    for path in (NEW, NEW / "build", NEW / "build/bin", NEW / SERVER):
        try:
            info = path.lstat()
        except OSError:
            return False
        right_type = stat.S_ISREG if path.name == "llama-server" else stat.S_ISDIR
        if info.st_uid != ROOT or info.st_mode & 0o022 or not right_type(info.st_mode):
            return False
    return True


def check_binary():
    shown = as_ai("sh", "-c", 'exec "$0" --version 2>&1', NEW / SERVER, timeout=60)
    if f"build {BUILD}, commit {COMMIT[:8]}" not in shown:
        raise Stop("The compiled program does not report the expected version.")


def build():
    if ready():
        check_binary()
        print(f"b{BUILD} is already compiled: {NEW}")
        return
    if NEW.is_symlink():
        raise Stop(f"{NEW} is a link. Inspect it first.")
    NEW.mkdir(mode=0o755, exist_ok=True)
    run("chown", "ai:ai", NEW)
    print("Fetching the source code…", flush=True)
    as_ai("git", "init", "-q", NEW)
    as_ai("git", "-C", NEW, "fetch", "-q", "--depth", "1", SOURCE, COMMIT, timeout=600)
    as_ai("git", "-C", NEW, "-c", "advice.detachedHead=false", "checkout", "-q", "--force", COMMIT)
    # Git computes the id from the content, so the right id means the right source code.
    if as_ai("git", "-C", NEW, "rev-parse", "HEAD").strip() != COMMIT:
        raise Stop("The source code has the wrong commit id.")
    jobs = max(4, min(16, resources()["ram"] // 2000))
    print(f"Compiling with {jobs} parallel jobs at background priority. Qwen keeps running.", flush=True)
    start = time.monotonic()
    as_ai(
        *("cmake", "-S", NEW, "-B", NEW / "build", "-DCMAKE_BUILD_TYPE=Release", "-DBUILD_SHARED_LIBS=OFF"),
        *("-DFETCHCONTENT_FULLY_DISCONNECTED=ON", "-DGGML_CUDA=ON", "-DCMAKE_CUDA_ARCHITECTURES=89", "-DGGML_RPC=OFF"),
        *("-DLLAMA_BUILD_UI=OFF", "-DLLAMA_USE_PREBUILT_UI=OFF", "-DLLAMA_BUILD_TESTS=OFF"),
        *(f"-DLLAMA_BUILD_NUMBER={BUILD}", f"-DLLAMA_BUILD_COMMIT={COMMIT[:8]}"),
    )
    background = ("nice", "-n", "19", "ionice", "-c", "3")
    as_ai(*background, "cmake", "--build", NEW / "build", "-j", jobs, "--target", "llama-server", timeout=7200)
    # The service account runs the program but must not change it. Lock the top folder first, then the content
    # without following links.
    run("chown", "--no-dereference", "root:root", NEW)
    run("chown", "-R", "-P", "root:root", NEW)
    run("chmod", "-R", "go-w", NEW)
    if not ready():
        raise Stop("the compiled folder has the wrong owner or permissions")
    check_binary()
    print(f"DONE: {NEW} ({(time.monotonic() - start) / 60:.0f} min). Next: measure")


# --- measure ---------------------------------------------------------------------------------------------------------


def trial_stop():
    run("systemctl", "stop", "llama-trial.service", check=False, timeout=60)


def trial_alive():
    state = run("systemctl", "is-active", "llama-trial.service", check=False).strip()
    return state in ("active", "activating")


def speed(port):
    """Speed under four loads. Temperature is 0, so both versions get the same work."""

    def rate(prompt, tokens):
        return chat(port, prompt, tokens, ignore_eos=True)["timings"]["predicted_per_second"]

    # Speed rose from 37 to 54 tokens/s while cold. Warm up until two results in a row are close to each other.
    last = rate(WARMUP, 128)
    for _ in range(5):
        last, before = rate(WARMUP, 128), last
        if abs(last - before) <= 0.03 * before:
            break
    rounds = [[rate(prompt, 192) for prompt in PROMPTS] for _ in range(2)]
    code, prose = (sum(pair) / 2 for pair in zip(*rounds, strict=True))

    def tokens(topic):
        return chat(port, f"Tell me about {topic}.", 160, ignore_eos=True)["usage"]["completion_tokens"]

    start = time.monotonic()
    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(tokens, ("lakes", "forests")))
    pair = sum(both) / (time.monotonic() - start)
    long = chat(port, CODE, 128, ignore_eos=True)
    return {
        "prompt": long["timings"]["prompt_per_second"],
        "code": code,
        "prose": prose,
        "pair": pair,
        "long": long["timings"]["predicted_per_second"],
        "correct": bool(re.search(rf"\b{ANSWER}\b", long["choices"][0]["message"]["content"])),
    }


def trial_log(since):
    return run(
        *("journalctl", "-u", "llama-trial.service", "-o", "cat", "--no-pager", "--since", f"@{since}"), check=False
    )


def trial_args(args):
    """Same settings on the trial port. The trial service gets a throwaway key, never the real one."""
    args = swap_pair(args, ["--port", str(QWEN)], ["--port", str(TRIAL)])
    credential = "/run/credentials/llama-trial.service/llama.key"
    return swap_pair(args, ["--api-key-file", value(args, "--api-key-file")], ["--api-key-file", credential])


def trial(folder, args):
    since, start = int(time.time()), time.monotonic()
    settings = (
        *("User=ai", "Group=ai", f"WorkingDirectory={AI}", "Environment=CUDA_CACHE_DISABLE=1"),
        *(f"Environment=LD_LIBRARY_PATH={CUDA}/lib64", f"LoadCredential=llama.key:{TRIAL_KEY}", "PrivateTmp=yes"),
        *("NoNewPrivileges=yes", "ProtectHome=yes", "ProtectSystem=strict", "RuntimeMaxSec=300"),
    )
    options = [part for setting in settings for part in ("-p", setting)]
    command = ("systemd-run", "--quiet", "--collect", "--unit=llama-trial", *options, "--", folder / SERVER)
    TRIAL_KEY.unlink(missing_ok=True)
    with open(os.open(TRIAL_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
        out.write(secrets.token_hex(32))
    try:
        run(*command, *trial_args(args))
        with Watch(trial_stop) as watch:
            try:
                wait_ready(TRIAL, 120, trial_alive)
                result = {"load": time.monotonic() - start, **speed(TRIAL)}
            except Stop as error:
                lines = (line.strip()[-160:] for line in trial_log(since).splitlines())
                reason = [line for line in lines if re.search(r"error|failed|out of memory", line, re.I)]
                raise Stop(watch.issue or " · ".join([str(error), *reason[-2:]])) from error
            now = resources()
            result.update({key: min(now[key], watch.low[key]) for key in watch.low})
    finally:
        trial_stop()
        TRIAL_KEY.unlink(missing_ok=True)
    return result, trial_log(since)


def verdict(old, new, moe):
    """Decide by rules what the measurement allows."""

    def rate(row):
        return min(row["code"], row["prose"])

    fine = bool(
        new
        and new["correct"]
        and rate(new) >= NOISE * rate(old)
        and new["prompt"] >= 0.9 * old["prompt"]
        and new["vram"] >= MIN_VRAM
    )
    better = bool(
        fine
        and moe
        and moe["correct"]
        and moe.get("choice")
        and rate(moe) >= MOE_GAIN * rate(new)
        and moe["pair"] >= new["pair"]
        and moe["prompt"] >= 0.8 * new["prompt"]
        and moe["vram"] >= MIN_VRAM
        and moe["ram"] >= MIN_RAM
    )
    return {"new": fine, "moe": better}


def show(rows):
    print(f"\n{'':14}{'prompt':>8}{'code':>8}{'prose':>8}{'two at once':>13}{'long':>8}  correct  free VRAM, RAM")
    for name, row in rows.items():
        if "error" in row:
            print(f"{name:14}{row['error']}")
            continue
        print(
            f"{name:14}{row['prompt']:8.0f}{row['code']:8.1f}{row['prose']:8.1f}{row['pair']:13.1f}{row['long']:8.1f}"
            f"  {'yes' if row['correct'] else 'NO':7}  {row['vram']} MiB, {row['ram']} MiB"
        )


def measure():
    if not ready():
        raise Stop("Compile the new version first: build")
    if LINK.resolve() == NEW:
        raise Stop("The new version is already in use.")
    args = current_args()
    check_context(args)
    plans = {"old": (LINK.resolve(), args), "new": (NEW, args), "new + cache": (NEW, fit_args(args))}
    wait_idle()
    print("Stopping Qwen for about 3 minutes.", flush=True)
    rows = {}
    # If the connection or this program dies badly, a timer still starts Qwen.
    rescue = ("systemd-run", "--quiet", "--collect", "--unit=llama-trial-rescue", "--on-active=15min")
    run(*rescue, "systemctl", "start", "llama-qwen4.service")
    try:
        run("systemctl", "stop", "llama-qwen4")
        for name, (folder, plan) in plans.items():
            print(f"  measuring: {name}", flush=True)
            try:
                rows[name], log = trial(folder, plan)
                if "--moe-cache-fit" in plan:
                    rows[name]["choice"] = chosen(log)
            except Stop as error:
                if name == "old":
                    raise
                rows[name] = {"error": str(error)}
    finally:
        trial_stop()
        run("systemctl", "start", "llama-qwen4", check=False)
        run("systemctl", "stop", "llama-trial-rescue.timer", check=False)
    decision = verdict(*(None if "error" in row else row for row in rows.values()))
    STATE.mkdir(mode=0o755, exist_ok=True)
    saved = {"build": BUILD, "settings": fingerprint(args), "results": rows, "decision": decision}
    (STATE / "measurement.json").write_text(json.dumps(saved, indent=1))
    show(rows)
    if rows["new + cache"].get("choice"):
        print("MoE cache choice: {mib} MiB, load mode {load}".format(**rows["new + cache"]["choice"]))
    wait_ready(QWEN, 150)
    print("Qwen is running again.\n")
    advice = "do not switch, the new version does not meet the limits"
    if decision["new"]:
        advice = "switch --moe" if decision["moe"] else "switch"
    print("RECOMMENDATION:", advice)


# --- switch and revert -----------------------------------------------------------------------------------------------


def check_chat():
    reply = chat(QWEN, "Answer with one word: what is the capital of Finland?", 16)
    if not reply["choices"][0]["message"]["content"].strip():
        raise Stop("Qwen gave an empty reply")


def check_all(moe):
    info = str(call(QWEN, "/props").get("build_info", ""))
    if f"b{BUILD}" not in info:
        raise Stop(f"the wrong version is running ({info or 'unknown'})")
    check_chat()
    now = resources()
    print(f"  free: {now['vram']} MiB VRAM, {now['ram']} MiB RAM")
    if now["vram"] < MIN_VRAM - 200 or (moe and now["ram"] < MIN_RAM - 2000):
        raise Stop("too little free memory was left")


def point(folder):
    """Point /srv/ai/llama at folder. The first time, the old folder gets a name with its version."""
    if not (folder / SERVER).is_file():
        raise Stop(f"{folder / SERVER} is missing")
    fresh = LINK.with_name("llama.new")
    fresh.unlink(missing_ok=True)
    fresh.symlink_to(folder.name)
    if not LINK.is_symlink() and LINK.exists():
        if OLD.exists():
            fresh.unlink()
            raise Stop(f"{OLD} already exists. Inspect it first.")
        LINK.rename(OLD)
    os.replace(fresh, LINK)


def write_conf(text):
    fresh = CONF.with_suffix(".new")  # systemd reads only files that end in .conf
    fresh.write_text(text)
    fresh.chmod(0o644)
    os.replace(fresh, CONF)


def restart():
    run("systemctl", "daemon-reload")
    run("systemctl", "reset-failed", "llama-qwen4", check=False)
    run("systemctl", "restart", "llama-qwen4")
    wait_ready(QWEN, 150)


def go_back():
    saved = json.loads((STATE / "previous.json").read_text())
    folder = AI / saved["folder"]
    if not LINK.exists() or LINK.resolve() != folder:
        point(folder)
    if saved["conf"]:
        write_conf(saved["conf"])
    restart()
    (STATE / "previous.json").unlink()


def switch(moe):
    try:
        data = json.loads((STATE / "measurement.json").read_text())
    except (OSError, ValueError):
        raise Stop("Measure first: measure") from None
    args = current_args()
    if data["build"] != BUILD or data["settings"] != fingerprint(args):
        raise Stop("The Qwen settings changed after the measurement. Measure again.")
    if not data["decision"]["moe" if moe else "new"]:
        raise Stop("The measurement does not support this switch. Nothing was changed.")
    if LINK.resolve() == NEW:
        raise Stop("The new version is already in use.")
    if not ready():
        raise Stop("The build is missing or has wrong permissions: build")
    check_binary()
    conf = CONF.read_text() if moe else None
    fresh = moe_text(conf, args, data["results"]["new + cache"]["choice"]) if moe else None
    wait_idle()
    name = LINK.resolve().name if LINK.is_symlink() else OLD.name
    (STATE / "previous.json").write_text(json.dumps({"folder": name, "conf": conf}))
    print("Switching and restarting Qwen…", flush=True)
    try:
        point(NEW)
        if moe:
            write_conf(fresh)
        restart()
        check_all(moe)
    except BaseException as error:
        print(f"The switch failed: {error}\nRestoring the old version…", file=sys.stderr, flush=True)
        try:
            go_back()
        except Exception as second:
            raise Stop(f"THE RESTORE DID NOT FINISH: {second}. Check: journalctl -u llama-qwen4 -n 50") from error
        raise Stop("The old version is in use again.") from error
    print(f"DONE: b{BUILD} is in use. Go back: sudo python3 -I {Path(__file__).name} revert")


def revert():
    if not (STATE / "previous.json").exists():
        raise Stop("No previous version is saved, so there is nothing to restore.")
    try:
        call(QWEN, "/health", timeout=5)
    except Stop:
        print("Qwen does not answer, so its work is not waited for.")
    else:
        wait_idle()
    go_back()
    check_chat()
    print(f"DONE: {LINK.resolve().name} is in use.")


def status():
    print("In use:", LINK.resolve().name if LINK.is_symlink() else f"{LINK} (original, b{OLD_BUILD})")
    print("Compiled:", f"b{BUILD}" if ready() else "not yet")
    try:
        data = json.loads((STATE / "measurement.json").read_text())
    except (OSError, ValueError):
        print("Measured: not yet")
        return
    show(data["results"])
    names = {"switch": "new", "switch --moe": "moe"}
    allowed = [name for name, key in names.items() if data["decision"][key]]
    print("The measurement allows:", ", ".join(allowed) or "no switch")


def main(argv):
    actions = {
        ("build",): build,
        ("measure",): measure,
        ("switch",): lambda: switch(False),
        ("switch", "--moe"): lambda: switch(True),
        ("revert",): revert,
        ("status",): status,
    }
    action = actions.get(tuple(argv))
    if not action:
        print(__doc__)
        return 2
    if action is not status:
        if os.geteuid() or not Path("/etc/systemd/system/llama-qwen4.service").is_file():
            print("Run with sudo on the workstation after installing the services.", file=sys.stderr)
            return 1
        # A dropped SSH connection or an interrupt takes the same path as an error, so cleanup and restore always run.
        for name in (signal.SIGHUP, signal.SIGTERM):
            signal.signal(name, lambda *_: sys.exit("Interrupted."))
    try:
        action()
        return 0
    except (Stop, subprocess.SubprocessError, OSError) as error:
        print(f"STOPPED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
