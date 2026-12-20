"""Manage LiteLLM virtual keys from inside the gateway container with the master key.

Examples (from the gateway directory on Ubuntu):
  sudo docker compose exec -T litellm python /app/keys.py list
  sudo docker compose exec -T litellm python /app/keys.py create opencode --budget 20 > key
  sudo docker compose exec -T litellm python /app/keys.py block opencode

A new key is printed once on stdout. Everything else goes to stderr so the key
can be redirected to a file. The master key does not leave the container.
"""
import argparse
import json
import os
import re
import sys
from http.client import HTTPConnection

ROUTES = ("local-only", "eu-bedrock", "eu-opus", "eu-haiku", "resilient")
ALLOWED_ROUTES = ["/v1/chat/completions", "/v1/models"]
CLIENT_ALIAS = "open-webui"
ALIAS = re.compile(r"[a-z][a-z0-9-]{1,30}")
PERIOD = re.compile(r"[1-9][0-9]{0,2}[dh]")


def call(method, path, data=None):
    client = HTTPConnection("127.0.0.1", 4000, timeout=30)
    headers = {
        "Authorization": "Bearer " + os.environ["LITELLM_MASTER_KEY"],
        "Content-Type": "application/json",
    }
    try:
        client.request(method, path, json.dumps(data).encode() if data is not None else None, headers)
        res = client.getresponse()
        body = res.read().decode()
    finally:
        client.close()
    if res.status != 200:
        try:
            message = json.loads(body)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = "unknown error"
        safe = re.sub(r"sk-[A-Za-z0-9_-]+", "sk-[redacted]", str(message))
        raise SystemExit(f"LiteLLM {path} HTTP {res.status}: {safe[:200]}")
    return json.loads(body)


def find(alias):
    keys = call("GET", f"/key/list?return_full_object=true&key_alias={alias}&size=10")["keys"]
    keys = [k for k in keys if k.get("key_alias") == alias]
    return keys[0] if keys else None


def alias_arg(value):
    if not ALIAS.fullmatch(value):
        raise argparse.ArgumentTypeError("alias: lowercase letters, digits, and hyphen, 2-31 characters")
    return value


def models_arg(value):
    models = [m for m in value.split(",") if m]
    if not models or set(models) - set(ROUTES):
        raise argparse.ArgumentTypeError("models: " + ",".join(ROUTES))
    return models


def period_arg(value):
    if not PERIOD.fullmatch(value):
        raise argparse.ArgumentTypeError("period example: 30d or 24h")
    return value


def limits(args):
    data = {}
    if args.models:
        data["models"] = args.models
    if args.budget is not None:
        data["max_budget"] = args.budget
        data["budget_duration"] = args.period
    for field in ("rpm_limit", "max_parallel_requests"):
        if getattr(args, field) is not None:
            data[field] = getattr(args, field)
    return data


def show(key):
    budget = "-" if key.get("max_budget") is None else f"{key['max_budget']:.2f}/{key.get('budget_duration') or '∞'}"
    state = "blocked" if key.get("blocked") else "active"
    return (
        f"{key.get('key_alias') or '(unnamed)':<16} {state:<9} spend {key.get('spend') or 0:8.4f} $  "
        f"budget {budget:<12} rpm {key.get('rpm_limit') or '-':<4} models {','.join(key.get('models') or [])}"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="show keys, spend, and limits")
    for name in ("create", "update"):
        p = sub.add_parser(name, help=f"{'create' if name == 'create' else 'update'} a key")
        p.add_argument("alias", type=alias_arg)
        p.add_argument(
            "--models",
            type=models_arg,
            default=list(ROUTES) if name == "create" else None,
            help="comma-separated routes, default all",
        )
        p.add_argument("--budget", type=float, help="maximum spend in dollars for the period")
        p.add_argument("--period", type=period_arg, default="30d", help="budget period, default 30d")
        p.add_argument("--rpm", dest="rpm_limit", type=int, help="requests per minute")
        p.add_argument("--parallel", dest="max_parallel_requests", type=int, help="concurrent requests")
    for name in ("block", "unblock", "delete"):
        sub.add_parser(
            name,
            help={
                "block": "block the key immediately",
                "unblock": "restore a blocked key",
                "delete": "delete the key permanently",
            }[name],
        ).add_argument("alias", type=alias_arg)
    sub.add_parser("ensure-client", help=f"ensure the Open WebUI key ({CLIENT_ALIAS}) from .env")
    args = parser.parse_args()

    if args.command == "list":
        for key in call("GET", "/key/list?return_full_object=true&size=100")["keys"]:
            print(show(key))
        return
    if args.command == "ensure-client":
        # Open WebUI uses GATEWAY_CLIENT_KEY from .env. Store the same value so
        # the connection does not need to change.
        value = os.environ["GATEWAY_CLIENT_KEY"]
        existing = find(CLIENT_ALIAS)
        data = {"models": list(ROUTES), "allowed_routes": ALLOWED_ROUTES}
        if existing is None:
            call("POST", "/key/generate", {"key": value, "key_alias": CLIENT_ALIAS, **data})
            print(f"{CLIENT_ALIAS}: key added", file=sys.stderr)
        else:
            call("POST", "/key/update", {"key": existing["token"], **data})
            print(f"{CLIENT_ALIAS}: limits updated", file=sys.stderr)
        return
    if args.command == "create":
        if find(args.alias):
            raise SystemExit(f"Key {args.alias} already exists. Use update or delete.")
        result = call(
            "POST",
            "/key/generate",
            {"key_alias": args.alias, "allowed_routes": ALLOWED_ROUTES, **limits(args)},
        )
        print(f"{args.alias}: key created. It is shown only now.", file=sys.stderr)
        print(result["key"])
        return
    key = find(args.alias)
    if key is None:
        raise SystemExit(f"Key {args.alias} was not found.")
    if args.command == "update":
        data = limits(args)
        if not data:
            raise SystemExit("Provide at least one change.")
        call("POST", "/key/update", {"key": key["token"], **data})
    elif args.command == "delete":
        call("POST", "/key/delete", {"key_aliases": [args.alias]})
    else:
        call("POST", f"/key/{args.command}", {"key": key["token"]})
    print(f"{args.alias}: {args.command} done", file=sys.stderr)


if __name__ == "__main__":
    main()
