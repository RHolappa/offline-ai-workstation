"""Add a gateway connection through the Open WebUI admin API on the Ubuntu host."""
import copy
import getpass
import http.client
import json
import sys
import tempfile
from pathlib import Path

URL = "http://127.0.0.1:4000/v1"
DIRECT = "http://127.0.0.1:8081/v1"
ROOT = Path(__file__).resolve().parent
# The admin API can change. Add a version only after adding a connection has been tried with it.
VERSIONS = ("0.14.0", "0.14.3")


def call(path, token=None, data=None):
    connection = http.client.HTTPConnection("127.0.0.1", 3000, timeout=45)
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        body = json.dumps(data).encode() if data is not None else None
        connection.request("POST" if body else "GET", path, body, headers)
        response = connection.getresponse()
        if response.status != 200:
            raise SystemExit(f"Open WebUI {path} HTTP {response.status}")
        return json.load(response)
    finally:
        connection.close()


def updated(old, key):
    new = copy.deepcopy(old)
    urls = new["OPENAI_API_BASE_URLS"]
    keys = new["OPENAI_API_KEYS"]
    configs = new.get("OPENAI_API_CONFIGS") or {}
    if not new.get("ENABLE_OPENAI_API") or DIRECT not in urls or len(keys) != len(urls):
        raise SystemExit("Check the current direct Open WebUI connection. Settings were not changed.")
    if not set(configs).issubset({str(i) for i in range(len(urls))}):
        raise SystemExit("Unknown connection shape. Settings were not changed.")
    if URL in urls:
        if keys[urls.index(URL)] != key:
            raise SystemExit("The connection already exists with a different key. Settings were not changed.")
        return new
    configs[str(len(urls))] = {"enable": True, "connection_type": "external", "auth_type": "bearer"}
    new["OPENAI_API_CONFIGS"] = configs
    urls.append(URL)
    keys.append(key)
    return new


def main():
    if not sys.stdin.isatty():
        raise SystemExit("Run this in your own terminal. It asks for the admin password.")
    version = call("/api/version").get("version")
    if version not in VERSIONS:
        raise SystemExit(
            f"Open WebUI {version} has not been tried. Supported versions: {', '.join(VERSIONS)}. "
            "Settings were not changed."
        )
    print("Add a parallel connection. Press Enter to skip this step.", file=sys.stderr)
    print("Open WebUI admin email: ", end="", flush=True, file=sys.stderr)
    email = input().strip()
    if not email:
        print("Open WebUI skipped. Add the connection later with python3 connect_webui.py.")
        return
    login = call("/api/v1/auths/signin", data={"email": email, "password": getpass.getpass("Open WebUI password: ")})
    if login.get("role") != "admin" or not login.get("token"):
        raise SystemExit("Admin sign-in is missing.")
    token = login["token"]
    try:
        key = next(
            line.split("=", 1)[1]
            for line in (ROOT / ".env").read_text().splitlines()
            if line.startswith("GATEWAY_CLIENT_KEY=")
        )
    except (OSError, StopIteration) as exc:
        raise SystemExit("GATEWAY_CLIENT_KEY is missing from gateway/.env") from exc
    if not key:
        raise SystemExit("GATEWAY_CLIENT_KEY is empty in gateway/.env")
    old = call("/openai/config", token)
    new = updated(old, key)
    if new != old:
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, prefix=".env.webui-backup-", delete=False) as backup:
            json.dump(old, backup)
            backup_path = Path(backup.name)
        backup_path.chmod(0o600)
        if old != call("/openai/config", token):
            raise SystemExit("Settings changed during the check. Stopped.")
        call("/openai/config/update", token, new)
    current = call("/openai/config", token)
    if any(current.get(k) != new.get(k) for k in ("OPENAI_API_BASE_URLS", "OPENAI_API_CONFIGS", "OPENAI_API_KEYS")):
        raise SystemExit("Connection save was not confirmed.")
    models = {model["id"] for model in call("/openai/models", token)["data"]}
    if not {"qwen4", "local-only", "eu-bedrock", "eu-opus", "eu-haiku", "resilient"} <= models:
        raise SystemExit("Connection saved. Check the Open WebUI model list.")
    print("OK  Open WebUI, direct qwen4, and all five gateway routes.")


if __name__ == "__main__":
    main()
