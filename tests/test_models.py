"""Model layer tests: payload building + response parsing, bina network."""

from __future__ import annotations

import unittest

from agent.config import Config
from agent.models import build_provider
from agent.models.base import Message, ModelError, ToolCall
from agent.models.gemini import (
    build_payload as gemini_payload,
    build_url as gemini_url,
    parse_response as parse_gemini,
    to_contents,
)
from agent.models.mock import MockProvider
from agent.models.openrouter import (
    build_payload as or_payload,
    parse_response as parse_openrouter,
    to_openai_messages,
)

TOOL = {
    "name": "web_fetch",
    "description": "fetch",
    "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
}


class ProviderFactoryTest(unittest.TestCase):
    def test_gemini_without_key_raises_clear_error(self) -> None:
        config = Config.from_mapping({"MODEL_PROVIDER": "gemini", "GEMINI_API_KEY": ""})
        with self.assertRaises(ModelError) as ctx:
            build_provider(config)
        self.assertIn("GEMINI_API_KEY", str(ctx.exception))

    def test_openrouter_without_key_raises(self) -> None:
        config = Config.from_mapping({"MODEL_PROVIDER": "openrouter", "OPENROUTER_MODEL": "x:free"})
        with self.assertRaises(ModelError):
            build_provider(config)

    def test_openrouter_without_model_raises(self) -> None:
        config = Config.from_mapping({"MODEL_PROVIDER": "openrouter", "OPENROUTER_API_KEY": "k"})
        with self.assertRaises(ModelError):
            build_provider(config)

    def test_mock_provider(self) -> None:
        config = Config.from_mapping({"MODEL_PROVIDER": "mock"})
        provider = build_provider(config)
        self.assertIsInstance(provider, MockProvider)
        reply = provider.complete("sys", [Message.user("hi")], [])
        self.assertIn("mock", reply.text)


class GeminiPayloadTest(unittest.TestCase):
    def test_contents_roles_and_tools(self) -> None:
        messages = [
            Message.user("hello"),
            Message.assistant("", [ToolCall(id="c1", name="web_fetch", arguments={"url": "https://a.com"})]),
            Message.tool_result(ToolCall(id="c1", name="web_fetch", arguments={}), "page text"),
        ]
        contents = to_contents(messages)
        self.assertEqual(contents[0], {"role": "user", "parts": [{"text": "hello"}]})
        self.assertEqual(contents[1]["role"], "model")
        self.assertEqual(contents[1]["parts"][0]["functionCall"]["name"], "web_fetch")
        self.assertEqual(contents[2]["role"], "user")
        self.assertEqual(contents[2]["parts"][0]["functionResponse"]["name"], "web_fetch")

    def test_payload_has_system_and_declarations(self) -> None:
        payload = gemini_payload("you are agent", [Message.user("hi")], [TOOL])
        self.assertEqual(payload["systemInstruction"]["parts"][0]["text"], "you are agent")
        self.assertEqual(payload["tools"][0]["functionDeclarations"][0]["name"], "web_fetch")

    def test_parse_text_and_tool_call(self) -> None:
        data = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"text": "Ek second "},
                            {"functionCall": {"name": "web_fetch", "args": {"url": "https://x.com"}}},
                        ]
                    }
                }
            ]
        }
        reply = parse_gemini(data)
        self.assertEqual(reply.text, "Ek second")
        self.assertEqual(len(reply.tool_calls), 1)
        self.assertEqual(reply.tool_calls[0].name, "web_fetch")
        self.assertEqual(reply.tool_calls[0].arguments["url"], "https://x.com")
        self.assertTrue(reply.tool_calls[0].id)

    def test_url_uses_documented_v1beta_endpoint_and_key_param(self) -> None:
        url = gemini_url("gemini-3.8-flash", "abc-123")
        self.assertEqual(
            url,
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent?key=abc-123",
        )

    def test_parse_blocked_response_raises(self) -> None:
        with self.assertRaises(ModelError):
            parse_gemini({"promptFeedback": {"blockReason": "SAFETY"}})


class OpenRouterPayloadTest(unittest.TestCase):
    def test_messages_shape(self) -> None:
        messages = [
            Message.user("hello"),
            Message.assistant("", [ToolCall(id="c1", name="web_fetch", arguments={"url": "https://a.com"})]),
            Message.tool_result(ToolCall(id="c1", name="web_fetch", arguments={}), "page text"),
        ]
        out = to_openai_messages("sys", messages)
        self.assertEqual(out[0], {"role": "system", "content": "sys"})
        self.assertEqual(out[1], {"role": "user", "content": "hello"})
        self.assertEqual(out[2]["tool_calls"][0]["function"]["name"], "web_fetch")
        self.assertIn('"url"', out[2]["tool_calls"][0]["function"]["arguments"])
        self.assertEqual(out[3]["tool_call_id"], "c1")
        self.assertEqual(out[3]["content"], "page text")

    def test_payload_wraps_tools(self) -> None:
        payload = or_payload("model:free", "sys", [Message.user("hi")], [TOOL])
        self.assertEqual(payload["model"], "model:free")
        self.assertEqual(payload["tools"][0]["type"], "function")
        self.assertEqual(payload["tools"][0]["function"]["name"], "web_fetch")

    def test_parse_tool_call_with_json_string_args(self) -> None:
        data = {
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "abc",
                                "type": "function",
                                "function": {"name": "web_fetch", "arguments": '{"url": "https://x.com"}'},
                            }
                        ],
                    }
                }
            ]
        }
        reply = parse_openrouter(data)
        self.assertEqual(reply.text, "")
        self.assertEqual(reply.tool_calls[0].arguments, {"url": "https://x.com"})

    def test_parse_bad_json_args_does_not_crash(self) -> None:
        data = {
            "choices": [
                {"message": {"content": "", "tool_calls": [{"id": "a", "function": {"name": "t", "arguments": "{oops"}}]}}
            ]
        }
        reply = parse_openrouter(data)
        self.assertIn("_raw", reply.tool_calls[0].arguments)

    def test_parse_error_payload(self) -> None:
        with self.assertRaises(ModelError):
            parse_openrouter({"error": {"message": "no credits"}})

    def test_parse_plain_text(self) -> None:
        data = {"choices": [{"message": {"content": "  namaste  "}}]}
        reply = parse_openrouter(data)
        self.assertEqual(reply.text, "namaste")
        self.assertEqual(reply.tool_calls, [])


if __name__ == "__main__":
    unittest.main()
