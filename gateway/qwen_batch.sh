#!/bin/bash
# Larger prompt-processing batch for llama-qwen4: -b 2048 -ub 2048.
# Measured on the reference workstation: 801 -> 1842 tokens/s, +0.4 GB VRAM.
# Run on Ubuntu after qwen_context.sh: sudo bash qwen_batch.sh
# Restore: sudo bash qwen_batch.sh --restore
# A failed restart or too little free VRAM restores the previous setting.
set -euo pipefail
test "$(id -u)" = 0 || { echo "Run with sudo." >&2; exit 1; }
DROP=/etc/systemd/system/llama-qwen4.service.d/context.conf
KEY_FILE=/srv/ai/stack/llama.key
OLD="-c 65536 -np 2 -fa on"
NEW="-c 65536 -np 2 -b 2048 -ub 2048 -fa on"
SLOT=32768
MIN_FREE_MIB=1500
test -f "$DROP" || { echo "Missing $DROP. Run qwen_context.sh first." >&2; exit 1; }
test -s "$KEY_FILE" || { echo "Missing $KEY_FILE. Install services first." >&2; exit 1; }
# Pass the key in a private header file so it never appears in the process list.
AUTH=$(mktemp)
PREVIOUS=$(mktemp)
trap 'rm -f "$AUTH" "$PREVIOUS"' EXIT
printf 'Authorization: Bearer %s\n' "$(cat "$KEY_FILE")" > "$AUTH"
cp "$DROP" "$PREVIOUS"

# Another local program could take the port during a restart. It must not get the key.
own_port() {
    local pid
    pid=$(systemctl show llama-qwen4 -p MainPID --value)
    [[ $pid != 0 && $(ss -H -ltnp 'sport = :8081') == *"pid=$pid,"* ]]
}

restart_and_wait() {
    systemctl daemon-reload
    systemctl restart llama-qwen4 || return 1
    for _ in $(seq 120); do
        if curl -fsS -m 3 http://127.0.0.1:8081/health >/dev/null 2>&1; then own_port; return; fi
        systemctl is-failed --quiet llama-qwen4 && return 1
        sleep 3
    done
    return 1
}

undo() {
    echo "Restoring the previous setting."
    cat "$PREVIOUS" > "$DROP"
    if restart_and_wait; then
        echo "Qwen is running with the previous setting."
    else
        echo "CHECK: Qwen did not start: journalctl -u llama-qwen4 -n 50"
    fi
    exit 1
}

if [ "${1:-}" = --restore ]; then
    if ! grep -qF -- "$NEW" "$DROP"; then echo "The larger batch is not in use."; exit 0; fi
    sed "s/$NEW/$OLD/" "$PREVIOUS" > "$DROP"
    restart_and_wait || undo
    echo "DONE: Qwen runs with the default batch size."
    exit 0
fi

if grep -qF -- "$NEW" "$DROP"; then echo "Batch size is already 2048."; exit 0; fi
grep -qF -- "$OLD" "$DROP" || { echo "Unexpected setting in $DROP. Nothing was changed." >&2; exit 1; }
before=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits | head -1)
sed "s/$OLD/$NEW/" "$PREVIOUS" > "$DROP"
echo "Restarting Qwen ($NEW). In-flight Qwen requests will drop."
restart_and_wait || { echo "Qwen did not start with the new setting."; undo; }
ctx=$(curl -fsS -H @"$AUTH" http://127.0.0.1:8081/props | python3 -I -c 'import json,sys; print(json.load(sys.stdin)["default_generation_settings"]["n_ctx"])') || undo
read -r used total < <(nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits | head -1 | tr -d ',')
free=$((total - used))
echo "VRAM: before ${before} MiB, now ${used}/${total} MiB, free ${free} MiB. Context/slot: $ctx."
if [ "$ctx" != "$SLOT" ] || [ "$free" -lt "$MIN_FREE_MIB" ]; then
    echo "Result does not meet the limits (context $SLOT, at least $MIN_FREE_MIB MiB free)."
    undo
fi
curl -fsS -m 120 http://127.0.0.1:8081/v1/chat/completions -H @"$AUTH" -H 'Content-Type: application/json' \
    -d '{"model":"qwen4","max_tokens":8,"messages":[{"role":"user","content":"Reply: OK"}]}' >/dev/null \
    || { echo "Smoke test failed."; undo; }
echo "DONE: Qwen uses -ub 2048. Restore: sudo bash $0 --restore"
