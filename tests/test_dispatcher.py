"""Dispatcher tests: secret check, inbox write, dispatch, aur kya NAHI jaata."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from dispatcher.main import (
    Dispatcher,
    DispatcherConfig,
    DispatcherError,
    GithubDispatcher,
    extract_update,
)
from tests.helpers import FakeGithub, FakeSupabase

SECRET = "s3cret-token-1234567890"
CHAT = 424242


def message_update(text: str = "bhai kya haal", update_id: int = 10, chat_id: int = CHAT) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": 1,
            "date": 0,
            "text": text,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id},
        },
    }


def callback_update(data: str = "confirm:yes", update_id: int = 11, chat_id: int = CHAT) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": "cb1",
            "data": data,
            "from": {"id": chat_id},
            "message": {"message_id": 2, "chat": {"id": chat_id}, "text": "?"},
        },
    }


def photo_update(update_id: int = 12) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": 3,
            "chat": {"id": CHAT, "type": "private"},
            "photo": [{"file_id": "abc"}],
        },
    }


class ConfigTest(unittest.TestCase):
    def test_validate_requires_everything(self) -> None:
        config = DispatcherConfig.from_env({})
        with self.assertRaises(DispatcherError) as ctx:
            config.validate()
        message = str(ctx.exception)
        for key in ("TELEGRAM_WEBHOOK_SECRET", "GITHUB_TOKEN", "GITHUB_REPO", "SUPABASE_ANON_KEY"):
            self.assertIn(key, message)

    def test_validate_rejects_bad_repo_and_short_secret(self) -> None:
        config = DispatcherConfig(
            telegram_webhook_secret="short",
            github_token="t",
            github_repo="no-slash",
            supabase_url="https://x",
            supabase_anon_key="a",
        )
        with self.assertRaises(DispatcherError):
            config.validate()

    def test_from_env_defaults(self) -> None:
        config = DispatcherConfig.from_env(
            {
                "TELEGRAM_WEBHOOK_SECRET": SECRET,
                "GITHUB_TOKEN": "t",
                "GITHUB_REPO": "owner/repo",
                "SUPABASE_URL": "https://x",
                "SUPABASE_ANON_KEY": "a",
            }
        )
        config.validate()
        self.assertEqual(config.event_type, "agent-turn")
        self.assertEqual(config.port, 8080)


class ExtractUpdateTest(unittest.TestCase):
    def test_text_message(self) -> None:
        row = extract_update(message_update("hello"))
        self.assertEqual(row["chat_id"], CHAT)
        self.assertEqual(row["kind"], "message")
        self.assertEqual(row["text"], "hello")

    def test_callback(self) -> None:
        row = extract_update(callback_update("confirm:no"))
        self.assertEqual(row["kind"], "callback")
        self.assertEqual(row["callback_data"], "confirm:no")
        self.assertIsNone(row["text"])

    def test_photo_is_recognised(self) -> None:
        row = extract_update(photo_update())
        self.assertEqual(row["kind"], "photo")
        self.assertEqual(row["file_id"], "abc")
        self.assertEqual(row["mime_type"], "image/jpeg")

    def test_photo_caption_is_kept(self) -> None:
        update = photo_update()
        update["message"]["caption"] = "ye error kya hai"
        row = extract_update(update)
        self.assertEqual(row["caption"], "ye error kya hai")

    def test_sticker_still_ignored(self) -> None:
        update = {"update_id": 13, "message": {"chat": {"id": CHAT}, "sticker": {"file_id": "s"}}}
        self.assertIsNone(extract_update(update))

    def test_garbage_ignored(self) -> None:
        self.assertIsNone(extract_update({"foo": "bar"}))
        self.assertIsNone(extract_update({"update_id": "abc"}))


class WebhookTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = DispatcherConfig(
            telegram_webhook_secret=SECRET,
            github_token="t",
            github_repo="owner/repo",
            supabase_url="https://x",
            supabase_anon_key="anon",
        )
        self.supabase = FakeSupabase()
        self.github = FakeGithub()
        self.dispatcher = Dispatcher(self.config, supabase=self.supabase, github=self.github)

    def post(self, update: dict, secret: str | None = SECRET) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        if secret is not None:
            headers["X-Telegram-Bot-Api-Secret-Token"] = secret
        return self.dispatcher.handle_webhook(headers, json.dumps(update).encode())

    def test_valid_message_is_stored_and_dispatched(self) -> None:
        status, payload = self.post(message_update("bhai test"))
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        rows = self.supabase.tables["inbox"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "bhai test")
        self.assertEqual(rows[0]["chat_id"], CHAT)
        self.assertEqual(self.github.calls, [(CHAT, 10)])

    def test_wrong_secret_is_rejected(self) -> None:
        status, _ = self.post(message_update(), secret="wrong-secret-value")
        self.assertEqual(status, 401)
        self.assertEqual(self.supabase.tables["inbox"], [])
        self.assertEqual(self.github.calls, [])

    def test_missing_secret_header_is_rejected(self) -> None:
        status, _ = self.post(message_update(), secret=None)
        self.assertEqual(status, 401)
        self.assertEqual(self.github.calls, [])

    def test_duplicate_update_id_stored_once(self) -> None:
        self.post(message_update(update_id=77))
        self.post(message_update(update_id=77))
        self.assertEqual(len(self.supabase.tables["inbox"]), 1)

    def test_photo_is_stored_for_the_worker(self) -> None:
        status, _ = self.post(photo_update())
        self.assertEqual(status, 200)
        rows = self.supabase.tables["inbox"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "photo")
        self.assertEqual(rows[0]["file_id"], "abc")

    def test_bad_json(self) -> None:
        status, _ = self.dispatcher.handle_webhook(
            {"X-Telegram-Bot-Api-Secret-Token": SECRET}, b"{not json"
        )
        self.assertEqual(status, 400)

    def test_github_failure_returns_5xx_but_keeps_row(self) -> None:
        self.github.fail = True
        status, _ = self.post(message_update())
        self.assertEqual(status, 502)
        self.assertEqual(len(self.supabase.tables["inbox"]), 1)

    def test_inbox_failure_returns_5xx(self) -> None:
        self.supabase.fail_on = "insert"
        status, _ = self.post(message_update())
        self.assertEqual(status, 502)
        self.assertEqual(self.github.calls, [])

    def test_callback_stored_as_callback(self) -> None:
        status, _ = self.post(callback_update("confirm:no"))
        self.assertEqual(status, 200)
        row = self.supabase.tables["inbox"][0]
        self.assertEqual(row["kind"], "callback")
        self.assertEqual(row["callback_data"], "confirm:no")


class DispatchPayloadTest(unittest.TestCase):
    """Public repo me message text GitHub ke paas nahi jaana chahiye."""

    def test_payload_has_only_routing_ids(self) -> None:
        captured: dict = {}

        class FakeResponse:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data.decode())
            captured["headers"] = dict(request.headers)
            return FakeResponse()

        dispatcher = GithubDispatcher("gh-token", "owner/repo", "agent-turn")
        with mock.patch("urllib.request.urlopen", fake_urlopen):
            dispatcher.dispatch(CHAT, 10)

        self.assertEqual(captured["url"], "https://api.github.com/repos/owner/repo/dispatches")
        self.assertEqual(captured["body"]["event_type"], "agent-turn")
        self.assertEqual(set(captured["body"]["client_payload"]), {"chat_id", "update_id"})
        self.assertIn("Bearer gh-token", captured["headers"]["Authorization"])


if __name__ == "__main__":
    unittest.main()
