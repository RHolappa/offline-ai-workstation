# Gateway

**If a conversation must stay on the workstation, choose `local-only`.** The `resilient` route also sends the conversation to AWS first. A local reply can mean the cloud already received the request.

This package adds LiteLLM Proxy 1.114.2 at `http://127.0.0.1:4000/v1` on the Ubuntu 24.04 workstation. The existing Open WebUI, llama-server, and USB install stay in place. The first test also runs in Docker on a Mac without AWS credentials or model weights.

**Already installed gateway.** From `gateway/` run `sudo docker compose exec -T litellm python /app/check.py health`. That command does not send model requests.

| Route | First target | On failure |
|---|---|---|
| `local-only` | llama-server, Qwen4-35B-A3B UD-Q4_K_XL, alias `qwen4` | Local error returns to the caller. Timeout 600 s. |
| `eu-bedrock` | Claude Sonnet, EU profile from `AWS_REGION` (default `eu-north-1`) | Error returns to the caller. Timeout 120 s. |
| `eu-opus` | Claude Opus, EU profile | Error returns to the caller. Timeout 300 s. Requires Marketplace model access. |
| `eu-haiku` | Claude Haiku, EU profile | Error returns to the caller. Timeout 120 s. Requires Marketplace model access. |
| `resilient` | Same EU profile as `eu-bedrock` | Bedrock timeout 15 s, no retry. One fallback call to `local-only`. |

**Virtual keys.** Each client has its own LiteLLM virtual key in Postgres (`127.0.0.1:5433`). A key limits models and allows only `/v1/chat/completions` and `/v1/models`. You can set a budget and request limit, and you can block or delete the key immediately. The key name appears in the audit log field `key_alias`. The database stores spend and metadata, not prompts or replies. Open WebUI uses the key named `open-webui`, whose value is `GATEWAY_CLIENT_KEY` in `.env`.

```sh
sudo docker compose exec -T litellm python /app/keys.py list
sudo docker compose exec -T litellm python /app/keys.py create opencode --budget 25 --period 30d --rpm 60 > new-key
sudo docker compose exec -T litellm python /app/keys.py update opencode --models eu-bedrock,eu-haiku
sudo docker compose exec -T litellm python /app/keys.py block opencode     # unblock / delete
```

A new key is printed only once. Redirect it to a file, move it to the client, and delete the file. Request content limits (no images, no routing fields, no `x-litellm-*` headers) are checked in the `async_pre_call_hook` of [custom_callbacks.py](custom_callbacks.py). A rejection names unknown fields, not values. Identifiers derived from OpenCode `traceparent` and `x-*-session-id` headers are allowed.

Fallback also runs on an authorization error. Always use the `eu-bedrock` route to test the cloud connection. The timeout applies to the Bedrock attempt. Qwen queueing and generation take their own time. Streaming was tested for a lost connection before the first token. Seamless continuation of a partially delivered reply has not been verified.

```mermaid
flowchart LR
  subgraph host["Ubuntu 24.04 workstation"]
    UI[Open WebUI]
    GW["LiteLLM · 127.0.0.1:4000"]
    Q["llama-server · qwen4 · 127.0.0.1:8081"]
    L["logs/audit.jsonl"]
    UI -->|current connection| Q
    UI -->|new /v1 connection| GW
    GW -->|local-only| Q
    GW -.->|resilient on failure| Q
    GW -->|call metadata| L
  end
  GW -->|eu-bedrock and resilient| AWS["Bedrock · AWS_REGION · EU profile"]
```

## 1. Test without AWS

Open this directory. If you received a transfer archive, extract it into a clean directory first.

```sh
cd gateway
./test.sh
```

Use `sudo ./test.sh` if Docker requires sudo. You need Python 3.10+, Docker Engine, and Compose v2 or newer. The first run pulls the [LiteLLM image](https://github.com/BerriAI/litellm/releases/tag/v1.114.2) if it is not already present. Compose pins the version with a SHA-256 digest. This package does not include the container image.

The test copies only the configuration template and programs into a temporary directory, creates throwaway keys, and starts two isolated containers in sequence. Both use an internal network. No port is published to the host. The test does not read your `.env` file. A failure stops the run with a non-zero status.

- The first run uses real LiteLLM and two fixture servers. It checks keys, the model list, routing limits, the Qwen alias, the EU profile, and the signing region. Failures include a local 503, a cloud 403, an unresponsive server, and a dropped connection.
- The second run uses `docker-compose.offline.yml`. It checks ordinary and streamed fallback plus audit rows.
- Both 15-second timeout cases take at least 30 seconds together. The test does not measure real Qwen speed and does not verify AWS account access.

## 2. Start on Ubuntu without the cloud first

The service install uses Linux host networking. The project llama-server listens only on `127.0.0.1:8081`. Port 8080 belongs to SearXNG. Open WebUI also uses host networking. The gateway binds only to IPv4 loopback and can reach the host's other local services. Docker port publishing and firewall changes are not required.

```sh
curl -fsS http://127.0.0.1:8081/v1/models
sudo ss -ltnp | grep -E ':(4000|8081)\b'
```

Confirm that the model list shows `qwen4` and that port 4000 is free. If your install differs, check the llama-server alias and port first. `LLAMA_SERVER_API_BASE` accepts only `http://127.0.0.1:PORT/v1`.

```sh
python3 init.py
sudo cat /srv/ai/stack/llama.key | python3 init.py --llama-key-stdin
sudo install -d -o 65532 -g 65532 -m 700 logs
sudo docker compose -f docker-compose.yml -f docker-compose.offline.yml up -d --wait litellm
sudo docker compose exec -T litellm python /app/check.py offline
sudo ss -ltnp 'sport = :4000'
```

The expected listener is only `127.0.0.1:4000`. The check fetches health, confirms that a key is required, lists three models, and calls the real local Qwen. Expect an `eu-bedrock` error and two successful `resilient → local-only` replies. Separate checks:

```sh
sudo docker compose exec -T litellm python /app/check.py health
sudo docker compose exec -T litellm python /app/check.py local
```

`init.py` creates `.env` with mode 0600: master key, Open WebUI key, database salt, and password. On an existing file it adds only missing values and fills empty defaults such as `AWS_REGION`. Do not change `LITELLM_SALT_KEY` after first start. Keep `LITELLM_MASTER_KEY` for administration only. `--llama-key-stdin` copies the llama-server API key into `LLAMA_SERVER_API_KEY` without putting it on the command line. Without it the gateway's local routes get HTTP 401 from llama-server. `activate.sh` starts the database and adds the `open-webui` key with `keys.py ensure-client`.

The offline overlay replaces AWS credentials with test values and sends Bedrock plus container HTTPS through closed local port 9. The rest of the machine network stays unchanged. This simulates a disconnect. Real network isolation is used in `test.sh`.

## 3. Enable AWS only when needed

Confirm the inference profile and processing regions for your account. A profile such as `eu.anthropic.claude-sonnet-5-5` can process a request in more than one EU region. Check the source-region row for your `AWS_REGION` and your account rights before use. Do not use a `global.` profile. CloudTrail `additionalEventData.inferenceRegion` on the source-region event shows the region that actually processed the request.

1. As an administrator, confirm the profile and [model access](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html). The first call can start a Marketplace subscription, accept terms, and incur cost. Complete that activation as an administrator. The gateway does not need subscribe rights. You can inspect the profile from an admin machine:
   ```sh
   aws bedrock get-inference-profile --region "${AWS_REGION:-eu-north-1}" \
     --inference-profile-identifier eu.anthropic.claude-sonnet-5-5 \
     --query '{status:status,models:models[].modelArn}'
   ```
2. Create a separate programmatic IAM identity with no console login. Replace every `<ACCOUNT_ID>` and `<AWS_REGION>` in [the IAM template](bedrock-eu-least-privilege.json). Attach only this policy. It limits ordinary and streaming calls to the source-region profiles and the EU foundation models through the [profile ARN condition](https://docs.aws.amazon.com/bedrock/latest/userguide/geographic-cross-region-inference.html). Profile read access is not part of the runtime policy.
3. Put `AWS_ACCESS_KEY_ID` and `AWS_SECRET_ACCESS_KEY` in the Ubuntu `.env` file, and `AWS_SESSION_TOKEN` for temporary credentials. Keep credentials out of Open WebUI, agents, Git, and transfer archives. Docker administrators can see the container environment. Do not share `docker compose config` or `docker inspect` output, and do not export the whole file into the shell.
4. Switch to normal mode and test. The last command sends two short paid test requests.

```sh
sudo docker compose up -d --wait --force-recreate litellm
sudo docker compose exec -T litellm python /app/check.py local
sudo docker compose exec -T litellm python /app/check.py bedrock
```

Accept the cloud test only when both `eu-bedrock` and `resilient` replied on their own routes and the audit log shows Bedrock. On a 403, check keys, the profile, IAM conditions, organization region limits, and subscription state. If you change models, update both cloud routes, the IAM template, the audit model table, and the tests together.

**Guided first start.** After `.env` exists and AWS credentials are filled in, [activate.sh](activate.sh) combines the Docker commands and tests from steps 2–4. Run `./activate.sh` on the Ubuntu console. The script asks for sudo, pulls the containers, tests the offline overlay first, recreates the container with normal settings, and runs two paid cloud tests. This drops any earlier gateway connections for the duration of the test. If the run stops on the offline check, fix the error and restore normal mode as in section 5.

## 4. Add the Open WebUI connection

The guided install offers sign-in at the end. You can run only the WebUI step with `python3 connect_webui.py`. Enter admin credentials in your own terminal or skip with Enter. The helper uses the local Open WebUI [admin API](https://github.com/open-webui/open-webui/blob/v0.14.3/backend/open_webui/routers/openai.py), keeps connection order, and checks the models. It works only with the tried versions 0.14.0 and 0.14.3. Add a new version to `VERSIONS` only after trying it. It saves the previous connection settings to a protected `.env.webui-backup-*` file before the change. That backup can contain earlier connection keys. Keep it on the workstation. If the connection is already present, you do not need to add it by hand.

Open the admin [Settings → Connections](https://docs.openwebui.com/getting-started/quick-start/connect-a-provider/starting-with-openai-compatible/) page. Add a **new** OpenAI-compatible Chat Completions connection. Leave the direct Qwen connection `http://127.0.0.1:8081/v1` and the default model unchanged.

| Field | Value |
|---|---|
| URL | `http://127.0.0.1:4000/v1` |
| API key | Only `GATEWAY_CLIENT_KEY` from your `.env` file |
| Models | `local-only`, `eu-bedrock`, `resilient` |

Confirm that `qwen4` is still listed. Start a new chat and try each route with a public example. Do not move a private conversation or its history to a cloud model. Check [background task models](https://docs.openwebui.com/features/models/model-settings/) such as title generation and keep them local. Disable external tools and web search in private chats. The gateway routes only the model requests that pass through it.

The package serves text chats at `GET /v1/models` and `POST /v1/chat/completions`. It supports ordinary and SSE replies. Images, files, and client-supplied routing parameters are blocked. On HTTP 400, check the request fields against [custom_callbacks.py](custom_callbacks.py). If Open WebUI runs on a separate Docker bridge network, its loopback is the container itself. This package's connection URL is meant for the project's current host networking.

## 5. Check the log and restore normal mode

```sh
sudo tail -n 8 logs/audit.jsonl
```

The [audit log](custom_callbacks.py) contains per-attempt time, routes, model, fallback and previous error class, call id, key alias, token counts, a dollar cost estimate, and attempt duration. The local model API cost is 0. Electricity cost is not included. An error and the following fallback are two rows with the same `call_id`. Example fields from a successful fallback:

```json
{"status":"success","requested_route":"resilient","served_group":"local-only","deployment":"openai/qwen4","served_by":"local-qwen","fallback":true,"failed_before_fallback":[{"route":"resilient","error":"APIConnectionError"}]}
```

Prompts, replies, error-message text, and keys are not part of an audit row. Persistent Docker console logging is disabled because a provider error can contain input. Check status with `sudo docker compose ps`. If startup fails, check `.env`, log-directory permissions, disk space, and the port first. The log is asynchronous. A crash during a write can lose a row. Watch disk space and log retention.

You can repeat the section 2 offline check at any time by skipping `init.py` and the directory commands. The gateway restarts. Restore the normal network setting after the check even if verification failed.

```sh
sudo docker compose up -d --wait --force-recreate litellm
sudo docker compose exec -T litellm python /app/check.py health
```

To take the gateway out of use, disable only the new Open WebUI connection and run `sudo docker compose down` from this directory. Files and logs remain. Disable the IAM key if use ends.

## Next steps

1. Move the Open WebUI default to the gateway only after acceptance tests. Give other clients their own virtual keys. Longer Qwen context is available through [qwen_context.sh](qwen_context.sh) (`--restore` reverts it), so `local-only` can serve longer documents. [docs/performance.md](../docs/performance.md) covers the larger batch, measurements, and the llama.cpp upgrade.
2. Isolate a coding agent and allow connections only to the gateway. Compare the same task in the cloud, locally, and during a disconnect.

Background on routing: [LiteLLM fallbacks](https://docs.litellm.ai/docs/router/learn/reliability), [Bedrock](https://docs.litellm.ai/docs/providers/bedrock), and [key permissions](https://docs.litellm.ai/docs/proxy/access_management/custom_auth_permissions).
