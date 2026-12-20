#!/bin/sh
# Make a clean copy so even a local .env file is not read.
set -eu
cd "$(dirname "$0")"
work=$(mktemp -d)
project="offline-gateway-test-$$"
cleanup() {
    (cd "$work" && docker compose -p "$project" -f docker-compose.yml -f test.yml down -v --remove-orphans >/dev/null 2>&1) || true
    rm -rf "$work"
}
trap cleanup EXIT
cp .env.example init.py docker-compose.yml docker-compose.offline.yml litellm_config.yaml \
    custom_callbacks.py check.py keys.py acceptance.py "$work/"
cd "$work"
python3 init.py
mkdir logs
chmod 777 logs
cat > test.yml <<'YAML'
# Throwaway database on an internal network with no outbound route. LiteLLM shares
# that network namespace, so the fixture servers and database appear on 127.0.0.1.
networks:
  isolated:
    internal: true
volumes:
  pgdata: {}
services:
  db:
    ports: !reset []
    networks: [isolated]
  litellm:
    network_mode: service:db
    entrypoint: ["python", "-u", "/app/acceptance.py"]
    environment:
      AUDIT_LOG_PATH: /tmp/audit.jsonl
      DATABASE_URL: postgresql://litellm:${POSTGRES_PASSWORD}@127.0.0.1:5432/litellm
      AWS_ACCESS_KEY_ID: fixture
      AWS_SECRET_ACCESS_KEY: fixture-secret
      AWS_REGION: ${AWS_REGION:-eu-north-1}
      AWS_BEDROCK_RUNTIME_ENDPOINT: http://127.0.0.1:8082
    volumes:
      - ./acceptance.py:/app/acceptance.py:ro
YAML
run_gateway_test() {
    docker compose -p "$project" -f docker-compose.yml -f test.yml "$@" run --rm -T litellm
}
run_gateway_test
# Second run with a clean database.
docker compose -p "$project" -f docker-compose.yml -f test.yml down -v >/dev/null 2>&1
run_gateway_test -f docker-compose.offline.yml
