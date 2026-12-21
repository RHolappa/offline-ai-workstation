import asyncio
import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from helpers import GATEWAY, install_callback_stubs, load_module


class RequestFilter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.HTTPException = install_callback_stubs()
        cls.log = Path(tempfile.mkdtemp()) / "audit.jsonl"
        cls.callbacks = load_module(
            "custom_callbacks",
            GATEWAY / "custom_callbacks.py",
            {
                "AUDIT_LOG_PATH": str(cls.log),
                "LLAMA_SERVER_API_BASE": "http://127.0.0.1:8081/v1",
            },
        )

    def request(self, body, path="/v1/chat/completions", query="", headers=None):
        return {
            "proxy_server_request": {
                "url": f"http://127.0.0.1:4000{path}{query}",
                "headers": headers or {},
                "body": body,
            }
        }

    def test_accepts_text_chat(self):
        body = {"model": "local-only", "messages": [{"role": "user", "content": "Hello"}]}
        self.assertIsNone(self.callbacks.check_request(self.request(body)))
        parts = {
            "model": "resilient",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "Hello"}]}],
        }
        self.assertIsNone(self.callbacks.check_request(self.request(parts)))

    def test_rejects_routing_images_and_unknown_fields(self):
        cases = [
            self.request({"model": "local-only", "messages": [{"role": "user", "content": "Hi"}]}, query="?x=1"),
            self.request(
                {"model": "local-only", "messages": [{"role": "user", "content": "Hi"}]},
                headers={"X-LiteLLM-Tags": "x"},
            ),
            self.request({"model": "other", "messages": [{"role": "user", "content": "Hi"}]}),
            self.request({"model": "local-only", "messages": []}),
            self.request(
                {
                    "model": "local-only",
                    "messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}],
                }
            ),
            self.request({"model": "local-only", "messages": [{"role": "user", "content": "Hi"}], "api_base": "http://x"}),
        ]
        for data in cases:
            with self.subTest(data=data), self.assertRaises(self.HTTPException):
                self.callbacks.check_request(data)

    def test_allows_trace_identifiers(self):
        body = {
            "model": "local-only",
            "messages": [{"role": "user", "content": "Hi"}],
            "litellm_trace_id": "abcd1234efgh",
        }
        self.assertIsNone(self.callbacks.check_request(self.request(body)))
        body["litellm_trace_id"] = "bad id"
        with self.assertRaises(self.HTTPException):
            self.callbacks.check_request(self.request(body))

    def test_metadata_fails_closed(self):
        def body(metadata):
            return {"model": "local-only", "messages": [{"role": "user", "content": "Hi"}], "metadata": metadata}

        proxy_keys = {"used_client_oauth_token": False, "user_api_key_alias": "open-webui"}
        allowed = [
            {},
            {**proxy_keys, "requester_metadata": {"used_client_oauth_token": False}},
            {**proxy_keys, "requester_metadata": {"session_id": "abcd1234efgh"}},
        ]
        for metadata in allowed:
            with self.subTest(metadata=metadata):
                self.assertIsNone(self.callbacks.check_request(self.request(body(metadata))))
        rejected = [
            "tags",
            ["tags"],
            None,
            proxy_keys,
            {**proxy_keys, "requester_metadata": None},
            {**proxy_keys, "requester_metadata": "x"},
            {**proxy_keys, "requester_metadata": {"tags": ["eu-bedrock"]}},
            {**proxy_keys, "requester_metadata": {"model_group": "eu-opus"}},
            {**proxy_keys, "requester_metadata": {"session_id": "bad id"}},
        ]
        for metadata in rejected:
            with self.subTest(metadata=metadata), self.assertRaises(self.HTTPException):
                self.callbacks.check_request(self.request(body(metadata)))

    def test_audit_log_omits_prompt_and_reply(self):
        logger = self.callbacks.AuditLogger()
        start = datetime.now(UTC)
        end = start + timedelta(seconds=1.25)
        kwargs = {
            "litellm_params": {
                "metadata": {
                    "model_group": "local-only",
                    "original_model_group": "resilient",
                    "user_api_key_alias": "open-webui",
                    "previous_models": [{"model_group": "resilient", "exception_type": "APIConnectionError"}],
                }
            },
            "standard_logging_object": {
                "model": "openai/qwen4",
                "prompt_tokens": 11,
                "completion_tokens": 2,
                "response_cost": 0,
            },
            "litellm_call_id": "12345678-1234-1234-1234-1234567890ab",
            "messages": [{"role": "user", "content": "SECRET_PROMPT"}],
            "response": "SECRET_REPLY",
        }
        logger._write(kwargs, start, end, "success")
        raw = self.log.read_text()
        row = json.loads(raw.splitlines()[-1])
        self.assertEqual(row["requested_route"], "resilient")
        self.assertEqual(row["served_group"], "local-only")
        self.assertTrue(row["fallback"])
        self.assertEqual(row["key_alias"], "open-webui")
        self.assertNotIn("SECRET_PROMPT", raw)
        self.assertNotIn("SECRET_REPLY", raw)
        self.assertNotIn("messages", row)

    def test_pre_call_hook_rejects_other_endpoints(self):
        logger = self.callbacks.AuditLogger()
        with self.assertRaises(self.HTTPException) as raised:
            asyncio.run(logger.async_pre_call_hook({}, None, {}, "embeddings"))
        self.assertEqual(raised.exception.status_code, 403)
