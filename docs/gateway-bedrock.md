# Gateway and Bedrock

The optional gateway adds LiteLLM Proxy on `http://127.0.0.1:4000/v1`. Open WebUI can keep its direct connection to local Qwen and add the gateway as a second OpenAI-compatible endpoint.

**If a conversation must stay on the workstation, choose `local-only`.** The `resilient` route sends the request to AWS first. A local fallback reply can still mean the cloud already received the request.

| Route | First target | On failure |
| --- | --- | --- |
| `local-only` | llama-server, alias `qwen4` | Error returns to the caller. Timeout 600 s. |
| `eu-bedrock` | Claude Sonnet, EU inference profile | Error returns to the caller. Timeout 120 s. |
| `eu-opus` | Claude Opus, EU inference profile | Error returns to the caller. Timeout 300 s. Requires Marketplace model access. |
| `eu-haiku` | Claude Haiku, EU inference profile | Error returns to the caller. Timeout 120 s. Requires Marketplace model access. |
| `resilient` | Same EU profile as `eu-bedrock` | Bedrock timeout 15 s, no retry. One fallback call to `local-only`. |

`AWS_REGION` defaults to `eu-north-1`. Confirm the inference profile and processing regions for your account before sending private content. Do not use a `global.` profile.

## Isolated tests without AWS

From `gateway/`:

```sh
./test.sh
```

The test copies configuration into a temporary directory, creates throwaway keys, and starts containers with no outbound network. It does not read your `.env` file.

## Start offline on Ubuntu

```sh
cd gateway
python3 init.py
sudo cat /srv/ai/stack/llama.key | python3 init.py --llama-key-stdin
sudo install -d -o 65532 -g 65532 -m 700 logs
sudo docker compose -f docker-compose.yml -f docker-compose.offline.yml up -d --wait litellm
sudo docker compose exec -T litellm python /app/check.py offline
sudo ss -ltnp 'sport = :4000'
```

The expected listener is only `127.0.0.1:4000`. `init.py` creates `.env` with mode 0600 and fills `GATEWAY_CLIENT_KEY` plus the other generated secrets. The second command copies the llama-server API key into `LLAMA_SERVER_API_KEY`. Do not change `LITELLM_SALT_KEY` after first start.

## Enable AWS only when needed

1. Confirm model access in the Bedrock console as an administrator. The gateway identity does not need subscribe rights.
2. Create a programmatic IAM user with no console login. Edit `gateway/bedrock-eu-least-privilege.json`, replace every `<ACCOUNT_ID>` with the 12-digit account id and every `<AWS_REGION>` with the source region, then attach only that policy.
3. Put `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in `.env`. Keep those values out of Open WebUI, Git, and client machines.
4. Recreate the gateway without the offline overlay and run the paid checks:

```sh
sudo docker compose up -d --wait --force-recreate litellm
sudo docker compose exec -T litellm python /app/check.py local
sudo docker compose exec -T litellm python /app/check.py bedrock
```

`./activate.sh` runs the guided first start on the local Ubuntu console.

## Connect Open WebUI

```sh
python3 connect_webui.py
```

Or add a new OpenAI-compatible connection:

| Field | Value |
| --- | --- |
| URL | `http://127.0.0.1:4000/v1` |
| API key | `GATEWAY_CLIENT_KEY` from `.env` |
| Models | `local-only`, `eu-bedrock`, `resilient` |

Keep the direct `qwen4` connection. Keep background tasks such as title generation on a local model. Disable external tools in private chats.

## Virtual keys and audit log

```sh
sudo docker compose exec -T litellm python /app/keys.py list
sudo docker compose exec -T litellm python /app/keys.py create opencode --budget 25 --period 30d --rpm 60 > new-key
sudo tail -n 8 logs/audit.jsonl
```

A new key is printed once. The audit log records route metadata, token counts, and cost. It does not record prompts or replies.

See [gateway/README.md](../gateway/README.md) for the full gateway procedure.
