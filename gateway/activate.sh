#!/bin/bash
# First start and update on Ubuntu. Passwords are requested only in the user's own terminal.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
test -t 0 || { echo "Open a local terminal." >&2; exit 1; }
python3 init.py
if ! test -f .env || ! test "$(stat -c %a .env)" = 600; then
    echo "Check .env and mode 0600."
    exit 1
fi
if ! grep -q '^AWS_ACCESS_KEY_ID=.' .env || ! grep -q '^AWS_SECRET_ACCESS_KEY=.' .env; then
    echo 'AWS credentials are missing.'
    exit 1
fi
test ! -L logs
status=$(mktemp .activation.XXXXXXXX)
echo "Startup checks are saved to $status."
report() { echo "$1" | tee -a "$status"; }
gateway() { sudo docker compose exec -T litellm python "$@" 2>&1 | tee -a "$status"; }
trap 'report "Install stopped at line $LINENO."' ERR
sudo -v
sudo install -d -o 65532 -g 65532 -m 700 logs
report "Pulling the pinned LiteLLM and PostgreSQL images."
sudo docker compose pull litellm db
report "Starting the key database."
sudo docker compose up -d --wait --wait-timeout 120 db
report "Testing a simulated disconnect and local Qwen."
sudo docker compose -f docker-compose.yml -f docker-compose.offline.yml up -d --wait --wait-timeout 300 litellm
gateway /app/keys.py ensure-client
gateway /app/check.py offline
report "Switching to the normal connection."
sudo docker compose up -d --wait --wait-timeout 180 --force-recreate litellm
gateway /app/check.py local
gateway /app/check.py bedrock
gateway /app/check.py models || report "Opus or Haiku is not responding yet. Accept the model terms in Bedrock and run: sudo docker compose exec -T litellm python /app/check.py models"
test "$(ss -Hltn 'sport = :4000' | awk '{print $4}')" = "127.0.0.1:4000"
test "$(ss -Hltn 'sport = :5433' | awk '{print $4}')" = "127.0.0.1:5433"
report "Gateway checked. Only 127.0.0.1:4000 and database 127.0.0.1:5433."
gateway /app/keys.py list
python3 connect_webui.py | tee -a "$status"
