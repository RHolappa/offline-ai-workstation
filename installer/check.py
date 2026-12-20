"""Acceptance checks that make only loopback requests, including one real chat."""
import json
import subprocess
import time
from pathlib import Path
from urllib import error, request

LOCAL = request.build_opener(request.ProxyHandler({}))
TEST_ID = "OFFLINE-AI-7284"


def probe(port, path, headers=None, data=None, timeout=5):
    url = f"http://127.0.0.1:{port}{path}"
    payload = None if data is None else json.dumps(data).encode()
    req = request.Request(url, data=payload, headers=headers or {})
    with LOCAL.open(req, timeout=timeout) as response:
        return response.read()


def check_bindings(output):
    watched = {"3000", "8081", "6333", "5001", "8080", "8082", "4000", "5433"}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 4 or ":" not in parts[3]:
            continue
        address = parts[3]
        host, port = address.rsplit(":", 1)
        if port in watched and host not in {"127.0.0.1", "[::1]"}:
            raise SystemExit(f"Unexpected network exposure: {address}. Stop the service and inspect.")


def main():
    env_path = Path("/srv/ai/stack/.env")
    try:
        key = next(
            x.split("=", 1)[1]
            for x in env_path.read_text().splitlines()
            if x.startswith("QDRANT_API_KEY=")
        )
    except (OSError, StopIteration) as exc:
        raise SystemExit("QDRANT_API_KEY is missing from /srv/ai/stack/.env") from exc
    if not key:
        raise SystemExit("QDRANT_API_KEY is empty in /srv/ai/stack/.env")
    pending = {3000: "/health", 6333: "/collections", 5001: "/health", 8081: "/v1/models"}
    start = time.monotonic()
    while pending:
        check_bindings(subprocess.check_output(["ss", "-H", "-ltn"], text=True))
        for port, path in list(pending.items()):
            try:
                reply = probe(port, path, {"api-key": key} if port == 6333 else {})
            except (error.URLError, TimeoutError, ConnectionError):
                continue
            if port == 8081 and "qwen4" not in [m["id"] for m in json.loads(reply)["data"]]:
                continue
            print(f"OK 127.0.0.1:{port}{path}", flush=True)
            del pending[port]
        if pending and time.monotonic() - start > 360:
            raise SystemExit(f"Services not ready: {pending}. Check journalctl and docker compose logs.")
        if pending:
            time.sleep(4)
    response = probe(
        8081,
        "/v1/chat/completions",
        {"Content-Type": "application/json"},
        {
            "model": "qwen4",
            "messages": [{"role": "user", "content": "Reply with only the word OK."}],
            "max_tokens": 256,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        300,
    )
    content = json.loads(response)["choices"][0]["message"]["content"]
    if not content or not content.strip():
        raise SystemExit("Model gave an empty reply. Check the llama-qwen4 log.")
    print("Local chat reply:", content[:120])
    pdf = Path(__file__).resolve().parent / "offline-test.pdf"
    if not pdf.is_file():
        raise SystemExit(f"Missing offline test PDF: {pdf}")
    conversion = subprocess.check_output(
        [
            "curl",
            "--noproxy",
            "*",
            "--fail",
            "--silent",
            "--show-error",
            "--max-time",
            "300",
            "-F",
            f"files=@{pdf};type=application/pdf",
            "-F",
            "to_formats=md",
            "http://127.0.0.1:5001/v1/convert/file",
        ]
    )
    text = json.loads(conversion)["document"]["md_content"]
    if TEST_ID not in text:
        raise SystemExit("Docling did not extract the test identifier from the PDF.")
    print("Local PDF extraction passed.")
    print("Open http://127.0.0.1:3000 and complete the offline PDF test in README.md or docs/ubuntu-install.md.")


if __name__ == "__main__":
    main()
