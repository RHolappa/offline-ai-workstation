"""Measure llama-server prompt processing and generation speed.

Needs 32768 tokens of context per slot (qwen_context.sh) with the default number of lines.
    sudo python3 -I qwen_bench.py
"""
import argparse
import json
import urllib.request
from pathlib import Path

LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def code_prompt(lines):
    rows = (f"Line {i}: def function_{i}(x): return x * {i} + {i % 7}  # compute the value" for i in range(lines))
    return " ".join(rows) + "\n\nWhat does function_45 return when x=2? Answer briefly."


def run(port, key, prompt, tokens):
    body = {
        "model": "qwen4",
        "max_tokens": tokens,
        "temperature": 0.7,
        "cache_prompt": False,
        "messages": [{"role": "user", "content": prompt}],
    }
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/chat/completions",
        json.dumps(body).encode(),
        {"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    with LOCAL.open(request, timeout=900) as response:
        reply = json.load(response)
    timings = reply["timings"]
    return reply["usage"]["prompt_tokens"], timings["prompt_per_second"], timings["predicted_per_second"]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8081)
    parser.add_argument("--lines", type=int, default=450, help="length of the code prompt")
    parser.add_argument("--key-file", type=Path, default=Path("/srv/ai/stack/llama.key"))
    args = parser.parse_args()
    key = args.key_file.read_text().strip()
    _, _, generation = run(args.port, key, "Write a short paragraph about home automation.", 256)
    count, prompt, _ = run(args.port, key, code_prompt(args.lines), 32)
    print(f"prompt {prompt:7.1f} t/s ({count} tokens) | generation {generation:5.1f} t/s")


if __name__ == "__main__":
    main()
