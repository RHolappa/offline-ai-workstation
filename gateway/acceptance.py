"""Network-isolated acceptance test. Run with test.sh, which starts a throwaway container and database."""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import check
from check import request, require, verify

REPLY = "REPLY_FIXTURE_0795"
CLOUD = "/model/eu.anthropic.claude-{}-5-5/converse"
CLOUD_PATH = CLOUD.format("sonnet")
CLOUD_PATHS = {CLOUD.format(m) + s for m in ("sonnet", "opus", "haiku") for s in ("", "-stream")}
LOCAL_PATH = "/v1/chat/completions"
AWS_REGION = os.environ.get("AWS_REGION", "eu-north-1")
calls = []


def local_response(stream):
    result = {
        "id": "chatcmpl-fixture",
        "object": "chat.completion",
        "created": 1730000000,
        "model": "qwen4",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": REPLY}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 2, "total_tokens": 13},
    }
    if not stream:
        return "application/json", json.dumps(result)
    result["object"] = "chat.completion.chunk"
    result["choices"] = [{"index": 0, "delta": {"role": "assistant", "content": REPLY}, "finish_reason": None}]
    first = json.dumps(result)
    result["choices"] = [{"index": 0, "delta": {}, "finish_reason": "stop"}]
    return "text/event-stream", f"data: {first}\n\ndata: {json.dumps(result)}\n\ndata: [DONE]\n\n"


class Provider(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        auth = self.headers.get("Authorization", "")
        calls.append(self.path)
        require(check.PROMPT in json.dumps(body), "Test prompt is missing")
        status = 200
        if self.server.server_port == 8082:
            require(
                self.path in CLOUD_PATHS and f"/{AWS_REGION}/bedrock/aws4_request" in auth,
                "Wrong EU profile or signing region",
            )
            mime = "application/json"
            if self.server.mode == "slow":
                time.sleep(35)
                return
            if self.server.mode == "denied":
                status = 403
                payload = json.dumps({"message": "AccessDeniedException " + check.PROMPT})
            else:
                payload = json.dumps(
                    {
                        "output": {"message": {"role": "assistant", "content": [{"text": REPLY}]}},
                        "stopReason": "end_turn",
                        "usage": {"inputTokens": 12, "outputTokens": 3, "totalTokens": 15},
                        "metrics": {"latencyMs": 1},
                    }
                )
        else:
            require(
                self.path == LOCAL_PATH and auth == "Bearer none" and body["model"] == "qwen4",
                "Local request mismatch",
            )
            if self.server.mode == "down":
                self.send_error(503)
                return
            mime, payload = local_response(body.get("stream"))
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(payload.encode())))
        self.end_headers()
        self.wfile.write(payload.encode())


def start_server(port):
    server = ThreadingHTTPServer(("127.0.0.1", port), Provider)
    server.mode = "ok"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def keys(*args):
    return subprocess.run(
        [sys.executable, "/app/keys.py", *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def request_with(path, data, headers):
    from http.client import HTTPConnection

    client = HTTPConnection("127.0.0.1", 4000, timeout=60)
    try:
        client.request(
            "POST",
            path,
            json.dumps(data).encode(),
            {"Content-Type": "application/json", "Authorization": "Bearer " + check.KEY, **headers},
        )
        res = client.getresponse()
        body = res.read().decode()
        if res.status != 200:
            print(f"    HTTP {res.status}: {body[:200]}")
        return res.status, body
    finally:
        client.close()


def virtual_keys():
    """Limited key: one model and two endpoints. Block and delete take effect immediately."""
    key = keys("create", "test-agent", "--models", "local-only", "--budget", "1", "--rpm", "30")
    require(key.startswith("sk-") and key != check.KEY, "New key is missing")
    status, _, body = request("/v1/models", key=key)
    require(status == 200 and [m["id"] for m in json.loads(body)["data"]] == ["local-only"], "Key model limit")
    body = {"model": "eu-opus", "messages": [{"role": "user", "content": check.PROMPT}]}
    require(request("/v1/chat/completions", body, key=key)[0] in (401, 403), "Limited model was accepted")
    for path in ("/key/generate", "/key/list", "/v1/embeddings", "/model/info"):
        require(400 <= request(path, {}, key=key)[0] < 500, f"{path} was accepted with a limited key")
    offset = check.LOG.stat().st_size
    status, headers, _ = request("/v1/chat/completions", {**body, "model": "local-only"}, key=key)
    require(status == 200, f"Limited key HTTP {status}")
    row = check.audit(headers.get("x-litellm-call-id"), offset, "success")
    require(row["key_alias"] == "test-agent", "Key alias is missing from the audit log")
    listing = keys("list")
    require("test-agent" in listing and "open-webui" in listing and "sk-" not in listing, "Key list")
    keys("block", "test-agent")
    require(request("/v1/models", key=key)[0] in (401, 403), "Blocked key still works")
    keys("unblock", "test-agent")
    require(request("/v1/models", key=key)[0] == 200, "Unblock failed")
    keys("delete", "test-agent")
    require(request("/v1/models", key=key)[0] in (401, 403), "Deleted key still works")
    calls.clear()
    print("OK  Virtual keys: model limit, endpoints, audit name, block, and delete")


def exercise(proxy, local, bedrock):
    for _ in range(120):
        require(proxy.poll() is None, "LiteLLM did not start")
        try:
            if request("/health/liveliness", key=None)[0] == 200:
                break
        except ConnectionError:
            pass
        time.sleep(0.5)
    else:
        raise RuntimeError("Proxy is not responding")
    # In the Linux TCP table, 0A is LISTEN and the IPv4 address is little-endian.
    listeners = []
    for table in Path("/proc/net").glob("tcp*"):
        for line in table.read_text().splitlines()[1:]:
            _, address, _, state, *_ = line.split()
            if state == "0A" and address.endswith(f":{4000:04X}"):
                listeners.append(address)
    require(listeners == ["0100007F:0FA0"], "Proxy is not listening only on 127.0.0.1:4000")
    if os.environ["AWS_ACCESS_KEY_ID"] == "offline":
        print("Offline overlay check with the same fixture Qwen")
        keys("ensure-client")
        subprocess.run([sys.executable, "/app/check.py", "offline"], check=True)
        require(calls == [LOCAL_PATH] * 3, "Offline mode used the wrong server")
        return
    keys("ensure-client")
    check.health()
    require(request("/v1/models", key="sk-wrong")[0] in (401, 403), "Wrong key was accepted")
    require(request("/v1/models", key=os.environ["LITELLM_MASTER_KEY"])[0] == 200, "Master key was rejected")
    virtual_keys()
    body = {"model": "local-only", "messages": [{"role": "user", "content": check.PROMPT}]}
    require(400 <= request("/v1/chat/completions?model=eu-opus", body)[0] < 500, "Query parameter was accepted")
    require(
        400 <= request_with("/v1/chat/completions", body, {"x-litellm-tags": "x"})[0] < 500,
        "x-litellm header was accepted",
    )
    # OpenCode 2.5 sends these headers on every request.
    trace = {
        "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
        "x-opencode-session-id": "ses_4f1c2d3e5a6b7c8d9e0f1a2b3c",
        "x-session-id": "ses_4f1c2d3e5a6b7c8d9e0f1a2b3c",
        "x-session-affinity": "ses_4f1c2d3e5a6b7c8d9e0f1a2b3c",
        "b3": "0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-1",
    }
    calls.clear()
    require(request_with("/v1/chat/completions", body, trace)[0] == 200, "OpenCode trace headers were rejected")
    require(calls == [LOCAL_PATH], "traceparent request did not reach the model")
    calls.clear()
    require(
        400 <= request("/v1/chat/completions", {**body, "litellm_trace_id": "x y/../z"})[0] < 500,
        "Invalid trace id was accepted",
    )
    require(
        400 <= request("/v1/chat/completions", {**body, "litellm_session_id": "a b"})[0] < 500,
        "Invalid session id was accepted",
    )
    image = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "http://127.0.0.1:8082/x.png"}}]}
    require(400 <= request("/v1/chat/completions", {**body, "messages": [image]})[0] < 500, "Image was accepted")
    for path in ("/v1/embeddings", "/v1/messages", "/v1/responses", "/key/generate", "/bedrock/model/x/converse"):
        require(400 <= request(path, body)[0] < 500, f"{path} is available with a client key")
    for route, fields in [
        ("other", {}),
        ("local-only", {"fallbacks": ["eu-bedrock"]}),
        ("local-only", {"api_base": "http://127.0.0.1:8082"}),
        ("resilient", {"aws_region_name": "us-east-1"}),
        ("local-only", {"metadata": {"tags": ["eu-bedrock"]}}),
        ("local-only", {"metadata": {"model_group": "eu-opus"}}),
    ]:
        status = check.chat(route, **fields)[0]
        require(400 <= status < 500, f"Routing override was accepted: {route} {fields} HTTP {status}")
    require(not calls, "A rejected request reached a model")
    # LiteLLM 1.114 strips a client previous_models field and drops metadata that
    # is not a JSON object. The final log check confirms the prompt does not reach
    # the audit row through those paths.
    for metadata in ({"previous_models": [{"error": check.PROMPT}]}, "not-an-object"):
        status = check.chat("local-only", metadata=metadata)[0]
        require(status == 200 or 400 <= status < 500, f"Client metadata HTTP {status}")
    calls.clear()
    print("OK  Keys and routing-override blocks")

    row = verify("local-only", "local-only")
    require(
        row["prompt_tokens"] == 11 and row["completion_tokens"] == 2 and row["cost_usd"] == 0,
        "Local tokens or cost",
    )
    for route in ("eu-bedrock", "eu-opus", "eu-haiku"):
        row = verify(route, route)
        require(
            row["prompt_tokens"] == 12 and row["completion_tokens"] == 3 and row["cost_usd"] > 0,
            "Bedrock tokens or cost",
        )
    verify("resilient", "resilient")
    require(
        calls == [LOCAL_PATH, CLOUD_PATH, CLOUD.format("opus"), CLOUD.format("haiku"), CLOUD_PATH],
        "Normal routing mismatch",
    )

    calls.clear()
    local.mode = "down"
    verify("local-only", None)
    require(calls == [LOCAL_PATH], "Local failure triggered a cloud call")
    local.mode = "ok"

    calls.clear()
    bedrock.mode = "denied"
    verify("eu-bedrock", None)
    verify("resilient", "local-only")
    require(calls == [CLOUD_PATH, CLOUD_PATH, LOCAL_PATH], "Access-denied routing mismatch")

    bedrock.mode = "slow"
    for stream in (False, True):
        calls.clear()
        start = time.monotonic()
        verify("resilient", "local-only", stream=stream)
        elapsed = time.monotonic() - start
        path = CLOUD_PATH + ("-stream" if stream else "")
        require(14 < elapsed < 22 and calls == [path, LOCAL_PATH], f"Timeout {elapsed:.1f} s, {calls}")
        print(f"OK  Slow Bedrock, one attempt, fallback reply {elapsed:.1f} s")

    calls.clear()
    bedrock.shutdown()
    bedrock.server_close()
    verify("eu-bedrock", None)
    verify("resilient", "local-only")
    verify("resilient", "local-only", stream=True)
    require(calls == [LOCAL_PATH, LOCAL_PATH], "Disconnect routing mismatch")

    raw = check.LOG.read_text()
    for secret in (check.PROMPT, REPLY, check.KEY, os.environ["LITELLM_MASTER_KEY"], "fixture-secret"):
        require(secret not in raw, "Content or credential found in the audit log")
    print("OK  Audit log contains no prompt, reply, or keys")


if __name__ == "__main__":
    # The container shares the test database network namespace, which has no default route.
    routes = Path("/proc/net/route").read_text().splitlines()[1:]
    require(not any(line.split()[1] == "00000000" for line in routes), "Test requires network isolation")
    local = start_server(8081)
    bedrock = start_server(8082)
    proxy = subprocess.Popen(["litellm", *sys.argv[1:]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        exercise(proxy, local, bedrock)
    finally:
        proxy.terminate()
        proxy.wait(15)
