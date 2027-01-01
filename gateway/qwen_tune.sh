#!/bin/bash
# Measure Qwen speed with different settings. Does NOT change the permanent setting.
# Stops llama-qwen4 for the measurement (about 6 minutes) and starts it again at the end.
# Run on Ubuntu: sudo bash qwen_tune.sh
set -uo pipefail
test "$(id -u)" = 0 || { echo "Run with sudo." >&2; exit 1; }
cd "$(dirname "$0")" || exit 1
BIN=/srv/ai/llama/build/bin/llama-server
MODEL=/srv/ai/models/qwen/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf
PORT=8091
OUT=/root/qwen-tune.txt
test -x "$BIN" || { echo "Missing $BIN. Install services first." >&2; exit 1; }
# Logs and the benchmark stay in a root-only folder, not under fixed names in /tmp.
WORK=$(mktemp -d) || exit 1
# The trial server gets a throwaway key, so the real key never leaves the root-only stack folder.
KEYS=$(mktemp -d) || exit 1
(umask 077; openssl rand -hex 32 > "$KEYS/trial.key")
chown -R ai:ai "$KEYS"
install -m 600 qwen_bench.py "$WORK/qwen_bench.py"
cleanup() {
    pkill -u ai -f "llama-server.*--port $PORT" 2>/dev/null
    systemctl start llama-qwen4
    rm -rf "$WORK" "$KEYS"
    echo "llama-qwen4 was started again."
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
systemctl stop llama-qwen4
: > "$OUT"
for variant in "32 512" "32 2048" "28 2048" "24 2048" "20 2048" "16 2048"; do
    read -r ncmoe ub <<< "$variant"
    runuser -u ai -- env CUDA_CACHE_DISABLE=1 LD_LIBRARY_PATH=/usr/local/cuda-13.5/lib64 "$BIN" -m "$MODEL" \
        --alias qwen4 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \
        --n-cpu-moe "$ncmoe" -c 65536 -np 2 -fa on -ctk q8_0 -ctv q8_0 -b 2048 -ub "$ub" \
        --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 --no-webui \
        --api-key-file "$KEYS/trial.key" --host 127.0.0.1 --port "$PORT" \
        > "$WORK/llama-$ncmoe-$ub.log" 2>&1 &
    pid=$!
    ok=0
    for _ in $(seq 100); do
        if curl -fsS -m 2 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; then ok=1; break; fi
        kill -0 "$pid" 2>/dev/null || break
        sleep 2
    done
    if [ "$ok" = 1 ]; then
        # -I: the script folder and PYTHON* variables do not affect which modules load.
        result=$(python3 -I "$WORK/qwen_bench.py" --port "$PORT" --key-file "$KEYS/trial.key" 2>&1 | tail -1)
        vram=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1)
        line=$(printf 'n-cpu-moe %2s  ub %4s | %s | VRAM %5s MiB' "$ncmoe" "$ub" "$result" "$vram")
    else
        line=$(printf 'n-cpu-moe %2s  ub %4s | did not start (out of memory?)' "$ncmoe" "$ub")
    fi
    echo "$line" | tee -a "$OUT"
    kill "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
    sleep 3
done
echo "DONE: results are in $OUT"
