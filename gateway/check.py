"""Runtime checks from inside the LiteLLM container. Does not print keys, prompts, or replies."""
import argparse
import json
import os
import time
from http.client import HTTPConnection
from pathlib import Path

KEY = os.environ["GATEWAY_CLIENT_KEY"]
LOG = Path(os.environ["AUDIT_LOG_PATH"])
PROMPT = "Reply with only the word OK."
ROUTES = {"local-only", "eu-bedrock", "eu-opus", "eu-haiku", "resilient"}
PROVIDERS = {
    "local-only": "local-qwen",
    "eu-bedrock": "bedrock-eu-sonnet",
    "eu-opus": "bedrock-eu-opus",
    "eu-haiku": "bedrock-eu-haiku",
    "resilient": "bedrock-eu-sonnet",
}


def require(condition, error):
    if not condition:
        raise RuntimeError(error)


def request(path, data=None, key=KEY):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    client = HTTPConnection("127.0.0.1", 4000, timeout=640)
    try:
        if data is None:
            client.request("GET", path, headers=headers)
        else:
            client.request("POST", path, json.dumps(data).encode(), headers)
        res = client.getresponse()
        return res.status, res.headers, res.read().decode()
    finally:
        client.close()


def chat(route, **kw):
    return request(
        "/v1/chat/completions",
        {
            "model": route,
            "max_tokens": 256,
            "messages": [{"role": "user", "content": PROMPT}],
            **kw,
        },
    )


def health():
    require(request("/health/liveliness", key=None)[0] == 200, "Health check failed")
    require(request("/v1/models", key=None)[0] in (401, 403), "Models are visible without a key")
    status, _, body = request("/v1/models")
    require(status == 200, f"Model list HTTP {status}")
    require({m["id"] for m in json.loads(body)["data"]} == ROUTES, "Model list differs from the expected routes")
    print(f"OK  /health/liveliness, authentication, and {len(ROUTES)} routes")


def audit(call_id, offset, status):
    require(call_id, "Response is missing a call id")
    # LiteLLM writes events asynchronously. Read only new lines.
    for _ in range(100):
        with LOG.open("rb") as log:
            log.seek(offset)
            for line in log:
                if line.endswith(b"\n"):
                    row = json.loads(line)
                    if row["call_id"] == call_id and row["status"] == status:
                        return row
        time.sleep(0.1)
    raise RuntimeError("Call was not found in the audit log")


def verify(route, expected, *, stream=False):
    """expected=None means the call must fail with no fallback route."""
    offset = LOG.stat().st_size
    status, headers, body = chat(route, stream=stream)
    fallback = expected == "local-only" and route == "resilient"
    if expected is None:
        require(400 <= status < 600, f"{route} unexpectedly replied HTTP {status}")
    else:
        require(status == 200, f"{route} HTTP {status}")
        require(headers.get("x-litellm-model-group") == expected, f"{route} replied from the wrong route")
        require(headers.get("x-litellm-attempted-fallbacks") == str(int(fallback)), "Wrong fallback count")
        require(headers.get("x-litellm-attempted-retries") == "0", "Unexpected retry")
        if stream:
            frames = [line[6:] for line in body.splitlines() if line.startswith("data: ")]
            require(frames and frames[-1] == "[DONE]", "Incomplete stream")
            text = "".join(
                choice["delta"].get("content") or ""
                for frame in frames[:-1]
                for choice in json.loads(frame)["choices"]
            )
        else:
            message = json.loads(body)["choices"][0]["message"]
            require(message["role"] == "assistant", "Reply is missing")
            text = message.get("content") or ""
        require(text.strip(), "Model reply text is empty")
    row = audit(headers.get("x-litellm-call-id"), offset, "success" if expected else "failure")
    group = expected or route
    require(row["requested_route"] == route and row["served_group"] == group, "Audit log route mismatch")
    provider = PROVIDERS[group]
    require(row["served_by"] == provider and row["fallback"] is fallback, "Audit log model mismatch")
    require(row["key_alias"] == "open-webui", "Key alias is missing from the audit log")
    previous = row["failed_before_fallback"]
    if fallback:
        require(
            len(previous) == 1
            and previous[0]["route"] == "resilient"
            and previous[0]["error"] not in (None, "UnknownError"),
            "Fallback reason is missing",
        )
    elif not expected:
        require(row.get("error"), "Error class is missing")
    reason = previous[0]["error"] if fallback else row.get("error", "")
    print(f"OK  {route}{' SSE' if stream else ''} → {expected or 'expected error'} (HTTP {status}) {reason}".rstrip())
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode",
        choices=("health", "local", "offline", "bedrock", "models"),
        nargs="?",
        default="health",
    )
    mode = parser.parse_args().mode
    health()
    if mode in ("local", "offline"):
        verify("local-only", "local-only")
    if mode == "offline":
        require(
            os.getenv("AWS_BEDROCK_RUNTIME_ENDPOINT") == "https://127.0.0.1:9"
            and os.getenv("AWS_ACCESS_KEY_ID") == "offline",
            "Start with the offline overlay first",
        )
        verify("eu-bedrock", None)
        verify("resilient", "local-only")
        verify("resilient", "local-only", stream=True)
    if mode == "bedrock":
        require(
            os.getenv("AWS_ACCESS_KEY_ID")
            and os.getenv("AWS_SECRET_ACCESS_KEY")
            and not os.getenv("AWS_BEDROCK_RUNTIME_ENDPOINT"),
            "Check AWS settings and leave offline mode",
        )
        verify("eu-bedrock", "eu-bedrock")
        verify("resilient", "resilient")
    if mode == "models":
        # Opus and Haiku need administrator-accepted Bedrock model terms.
        for route in ("eu-opus", "eu-haiku"):
            verify(route, route)


if __name__ == "__main__":
    main()
