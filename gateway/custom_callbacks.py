"""Request limits and a content-free audit log for the local gateway.

Keys are LiteLLM virtual keys in Postgres. A key limits models and endpoints.
This hook also blocks routing overrides, attachments, and unknown fields before
the request is sent to a model.
"""
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException
from litellm.integrations.custom_logger import CustomLogger

ROUTES = ("local-only", "eu-bedrock", "eu-opus", "eu-haiku", "resilient")
DEPLOYMENTS = {
    "openai/qwen4": "local-qwen",
    "bedrock/eu.anthropic.claude-sonnet-5-5": "bedrock-eu-sonnet",
    "bedrock/eu.anthropic.claude-opus-5-5": "bedrock-eu-opus",
    "bedrock/eu.anthropic.claude-haiku-5-5": "bedrock-eu-haiku",
}
CHAT_FIELDS = frozenset("""
    model messages stream stream_options max_tokens max_completion_tokens
    temperature top_p stop frequency_penalty presence_penalty seed n logprobs
    top_logprobs logit_bias response_format user tools tool_choice parallel_tool_calls
    reasoning_effort
""".split())
# LiteLLM adds these itself. Client metadata appears under other keys.
OWN_REQUESTER_METADATA = frozenset({"headers", "used_client_oauth_token"})
# LiteLLM derives these from headers (traceparent, x-<client>-session-id, x-session-id).
# OpenCode sends them. The values are identifiers, not routing controls.
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{8,128}")
TRACE_FIELDS = dict.fromkeys(("trace_id", "litellm_trace_id", "session_id", "litellm_session_id"), _IDENTIFIER)
CHAT_PATHS = ("/v1/chat/completions",)
ALIAS = re.compile(r"[a-z][a-z0-9-]{1,30}")
LOG_PATH = Path(os.environ["AUDIT_LOG_PATH"])
if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/v1", os.environ["LLAMA_SERVER_API_BASE"]):
    raise RuntimeError("The local model must be at http://127.0.0.1:PORT/v1.")


def _reject(message, status=400):
    raise HTTPException(status, message)


def _names(names):
    # Field names only, never values. Long or odd names are shortened.
    return ", ".join(sorted(re.sub(r"[^A-Za-z0-9_-]", "?", str(n))[:40] for n in names)[:8])


def _trace_ids_ok(values, names):
    return all(isinstance(values[n], str) and TRACE_FIELDS[n].fullmatch(values[n]) for n in names)


def check_request(data):
    """Validate LiteLLM's snapshot of the client request. Returns None or raises HTTPException."""
    server_request = data.get("proxy_server_request") or {}
    url = urlsplit(server_request.get("url") or "")
    if url.path not in CHAT_PATHS or url.query:
        _reject("Routing overrides are blocked")
    headers = server_request.get("headers") or {}
    if any(str(h).lower().startswith("x-litellm-") for h in headers):
        _reject("Routing overrides are blocked")
    body = server_request.get("body")
    if not isinstance(body, dict) or body.get("model") not in ROUTES:
        _reject("Unknown route or parameter")
    extra = body.keys() - CHAT_FIELDS - {"metadata"}
    if extra - TRACE_FIELDS.keys() or not _trace_ids_ok(body, extra):
        _reject("Unknown parameter: " + _names(extra))
    # LiteLLM parses client metadata, strips proxy-owned keys, adds its own keys,
    # and copies what the client sent into requester_metadata. Fail closed if that
    # copy is missing or malformed, for example after a LiteLLM upgrade.
    metadata = body.get("metadata", {})
    if not isinstance(metadata, dict):
        _reject("Unknown route or parameter")
    requester = metadata.get("requester_metadata", {} if not metadata else None)
    if not isinstance(requester, dict):
        _reject("Unknown route or parameter")
    extra = requester.keys() - OWN_REQUESTER_METADATA
    if extra - TRACE_FIELDS.keys() or not _trace_ids_ok(requester, extra):
        _reject("Unknown metadata: " + _names(extra))
    # Text parts only. The proxy must not fetch images or other attachments.
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        _reject("Messages are missing")
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else {}
        if content is None or isinstance(content, str):
            continue
        if not isinstance(content, list) or not all(
            isinstance(p, dict) and p.get("type") == "text" and isinstance(p.get("text"), str)
            for p in content
        ):
            _reject("Only text messages are enabled")


def _route(value):
    return value if value in ROUTES else None


def _alias(value):
    # The master key has no alias. Virtual keys are always created with keys.py.
    if value is None:
        return "master"
    return value if isinstance(value, str) and ALIAS.fullmatch(value) else "unknown"


def _error_name(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z_]{1,80}", value) else "UnknownError"


class AuditLogger(CustomLogger):
    def __init__(self):
        super().__init__()
        self.write_failed = False
        # Bad directory permissions stop startup.
        LOG_PATH.touch(mode=0o600, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8"):
            pass

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        if call_type not in ("completion", "acompletion"):
            _reject("This endpoint is not enabled", 403)
        check_request(data)
        if self.write_failed:
            _reject("Fix the audit-log write error and restart the service", 503)
        try:
            with LOG_PATH.open("a", encoding="utf-8"):
                pass
        except OSError:
            _reject("The audit log cannot be opened", 503)
        return data

    def _write(self, kwargs, start_time, end_time, status):
        params = kwargs.get("litellm_params") or {}
        meta = params.get("metadata") or {}
        info = kwargs.get("standard_logging_object") or {}
        served = _route(meta.get("model_group") or info.get("model_group"))
        requested = _route(meta.get("original_model_group")) or served
        deployment = info.get("model") or kwargs.get("model")
        if deployment not in DEPLOYMENTS:
            deployment = None
        call_id = kwargs.get("litellm_call_id")
        previous = meta.get("previous_models") or []
        row = {
            "time": datetime.now(UTC).isoformat(),
            "status": status,
            "requested_route": requested,
            "served_group": served,
            "deployment": deployment,
            "served_by": DEPLOYMENTS.get(deployment, "unknown"),
            "fallback": requested == "resilient" and served == "local-only",
            "failed_before_fallback": [
                {"route": _route(p.get("model_group")), "error": _error_name(p.get("exception_type"))}
                for p in previous if isinstance(p, dict)
            ],
            "call_id": call_id if re.fullmatch(r"[a-f0-9-]{36}", str(call_id)) else None,
            "key_alias": _alias(meta.get("user_api_key_alias")),
            "prompt_tokens": info.get("prompt_tokens"),
            "completion_tokens": info.get("completion_tokens"),
            "cost_usd": info.get("response_cost"),
            "duration_s": round((end_time - start_time).total_seconds(), 3),
        }
        if status == "failure":
            row["error"] = _error_name(type(kwargs.get("exception")).__name__)
        try:
            with LOG_PATH.open("a", encoding="utf-8") as log:
                log.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            self.write_failed = True
            print("Audit log write failed", file=sys.stderr, flush=True)

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._write(kwargs, start_time, end_time, "success")

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        self._write(kwargs, start_time, end_time, "failure")


audit_logger = AuditLogger()
