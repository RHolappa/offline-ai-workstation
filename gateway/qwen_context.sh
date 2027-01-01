#!/bin/bash
# Raise llama-qwen4 context from 8192 tokens to 2 x 32768 tokens for long documents.
# Run on Ubuntu: sudo bash qwen_context.sh
# Restore: sudo bash qwen_context.sh --restore
# A failed restart or too little free VRAM restores the previous setting.
set -euo pipefail
test "$(id -u)" = 0 || { echo "Run with sudo." >&2; exit 1; }
UNIT=/etc/systemd/system/llama-qwen4.service
DROP_DIR=/etc/systemd/system/llama-qwen4.service.d
DROP="$DROP_DIR/context.conf"
BACKUP=/etc/offline-ai-qwen-context.backup
SLOT=32768
MIN_FREE_MIB=700
KEY_FILE=/srv/ai/stack/llama.key
# Pass the key in a private header file so it never appears in the process list.
AUTH=$(mktemp)
trap 'rm -f "$AUTH"' EXIT

# Another local program could take the port during a restart. It must not get the key.
own_port() {
    local pid
    pid=$(systemctl show llama-qwen4 -p MainPID --value)
    [[ $pid != 0 && $(ss -H -ltnp 'sport = :8081') == *"pid=$pid,"* ]]
}

restart_and_wait() {
    systemctl daemon-reload
    systemctl restart llama-qwen4
    for _ in $(seq 120); do
        if curl -fsS -m 3 http://127.0.0.1:8081/health >/dev/null 2>&1; then own_port; return; fi
        systemctl is-failed --quiet llama-qwen4 && return 1
        sleep 3
    done
    return 1
}

restore() {
    echo "Restoring the previous setting."
    # A backup from before the API key change would start llama-server without a key.
    if [ -f "$BACKUP" ] && grep -qF -- "--api-key-file %d/llama.key" "$BACKUP"; then
        mkdir -p "$DROP_DIR"
        cp -p "$BACKUP" "$DROP"
    else
        rm -f "$DROP"
    fi
    if restart_and_wait; then
        echo "Qwen is running with the previous setting."
        return 0
    fi
    echo "CHECK: Qwen did not start: journalctl -u llama-qwen4 -n 50"
    return 1
}

if [ "${1:-}" = --restore ]; then
    restore
    exit $?
fi

test -f "$UNIT" || { echo "Missing $UNIT. Install services first."; exit 1; }
test -s "$KEY_FILE" || { echo "Missing $KEY_FILE. Install services first."; exit 1; }
printf 'Authorization: Bearer %s\n' "$(cat "$KEY_FILE")" > "$AUTH"
if [ -f "$DROP" ] && grep -qF -- "-c 65536 -np 2" "$DROP" && grep -qF -- "--api-key-file %d/llama.key" "$DROP"; then
    echo "Context is already $SLOT tokens per slot."
    exit 0
fi
before=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1)
mkdir -p "$DROP_DIR"
if [ -f "$DROP" ]; then cp -p "$DROP" "$BACKUP"; else rm -f "$BACKUP"; fi
# Override ExecStart with a larger context while keeping the loopback bind.
cat > "$DROP" <<'EOF'
[Service]
ExecStart=
ExecStart=/srv/ai/llama/build/bin/llama-server \
    -m /srv/ai/models/qwen/UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf \
    --alias qwen4 --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU \
    --n-cpu-moe 32 -c 65536 -np 2 -fa on -ctk q8_0 -ctv q8_0 \
    --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 \
    --no-webui --api-key-file %d/llama.key --host 127.0.0.1 --port 8081
EOF
echo "Restarting Qwen with a larger context. In-flight Qwen requests will drop."
if ! restart_and_wait; then
    echo "Qwen did not start with the new setting."
    restore
    exit 1
fi
ctx=$(curl -fsS -H @"$AUTH" http://127.0.0.1:8081/props | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["default_generation_settings"]["n_ctx"])')
read -r used total < <(nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits | head -1 | tr -d ',')
free=$((total - used))
echo "VRAM: before ${before} MiB, now ${used}/${total} MiB, free ${free} MiB. Context/slot: $ctx."
if [ "$ctx" != "$SLOT" ] || [ "$free" -lt "$MIN_FREE_MIB" ]; then
    echo "Result does not meet the limits (context $SLOT, at least $MIN_FREE_MIB MiB free)."
    restore
    exit 1
fi
curl -fsS -m 120 http://127.0.0.1:8081/v1/chat/completions -H @"$AUTH" -H 'Content-Type: application/json' \
    -d '{"model":"qwen4","max_tokens":8,"messages":[{"role":"user","content":"Reply: OK"}]}' >/dev/null \
    || { echo "Smoke test failed."; restore; exit 1; }
echo "DONE: Qwen 2 x $SLOT tokens. Restore: sudo bash $0 --restore"
