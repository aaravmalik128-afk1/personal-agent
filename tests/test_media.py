"""Photo / voice tests: normalise, download, transcribe, and the reply path."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.jobs import turn as job
from agent.media import MediaTooBig, MediaUnsupported, describe_photo, transcribe_voice
from agent.models.mock import MockProvider
from agent.runtime import AgentRuntime
from agent.store import ConversationStore, SupabaseMemory
from agent.telegram import TelegramClient, TelegramError, normalise_update
from agent.tools import build_default_registry
from tests.helpers import FakeSupabase, FakeTelegram

CHAT = 424242


class MediaProvider:
    """Gemini jaisa: generate_with_media deta hai."""

    name = "fake-media"

    def __init__(self, reply: str = "theek hai", fail: Exception | None = None):
        self.reply = reply
        self.fail = fail
        self.calls: list[tuple[str, bytes, str]] = []

    def generate_with_media(self, mime_type: str, data: bytes, prompt: str) -> str:
        if self.fail:
            raise self.fail
        self.calls.append((mime_type, data, prompt))
        return self.reply

    def complete(self, *_args, **_kwargs):
        from agent.models.base import ModelReply

        return ModelReply(text="text jawab")


class MediaHelpersTest(unittest.TestCase):
    def test_transcribe_voice(self) -> None:
        provider = MediaProvider("kal 5 baje call hai")
        text = transcribe_voice(provider, b"audio-bytes", "audio/ogg")
        self.assertEqual(text, "kal 5 baje call hai")
        self.assertEqual(provider.calls[0][0], "audio/ogg")
        self.assertIn("transcribe", provider.calls[0][2])

    def test_empty_transcript_is_empty_string(self) -> None:
        self.assertEqual(transcribe_voice(MediaProvider("[khaali]"), b"x"), "")

    def test_describe_photo_includes_caption(self) -> None:
        provider = MediaProvider("ye ek error message hai")
        text = describe_photo(provider, b"image-bytes", "image/jpeg", "ye kya hai")
        self.assertEqual(text, "ye ek error message hai")
        self.assertIn("ye kya hai", provider.calls[0][2])

    def test_unsupported_provider(self) -> None:
        with self.assertRaises(MediaUnsupported):
            transcribe_voice(MockProvider([]), b"x")

    def test_too_big(self) -> None:
        with mock.patch("agent.media.MAX_MEDIA_BYTES", 10):
            with self.assertRaises(MediaTooBig):
                transcribe_voice(MediaProvider(), b"x" * 50)


class NormaliseMediaTest(unittest.TestCase):
    def test_voice_note(self) -> None:
        update = {
            "update_id": 5,
            "message": {
                "chat": {"id": CHAT},
                "voice": {"file_id": "v1", "duration": 3, "mime_type": "audio/ogg"},
            },
        }
        row = normalise_update(update)
        self.assertEqual(row["kind"], "voice")
        self.assertEqual(row["file_id"], "v1")
        self.assertEqual(row["mime_type"], "audio/ogg")

    def test_photo_picks_largest(self) -> None:
        update = {
            "update_id": 6,
            "message": {
                "chat": {"id": CHAT},
                "caption": "dekho",
                "photo": [
                    {"file_id": "small", "file_size": 100},
                    {"file_id": "big", "file_size": 9000},
                    {"file_id": "mid", "file_size": 500},
                ],
            },
        }
        row = normalise_update(update)
        self.assertEqual(row["kind"], "photo")
        self.assertEqual(row["file_id"], "big")
        self.assertEqual(row["caption"], "dekho")

    def test_document_is_ignored(self) -> None:
        update = {"update_id": 7, "message": {"chat": {"id": CHAT}, "document": {"file_id": "d"}}}
        self.assertIsNone(normalise_update(update))


class DownloadTest(unittest.TestCase):
    def test_download_url_and_limit(self) -> None:
        client = TelegramClient("TOKEN", base_url="https://api.telegram.org")
        captured = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self, limit=None):
                return b"file-bytes"

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            return Response()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            data = client.download_file("voice/file_1.oga")
        self.assertEqual(data, b"file-bytes")
        self.assertEqual(captured["url"], "https://api.telegram.org/file/botTOKEN/voice/file_1.oga")

    def test_too_big_download_raises(self) -> None:
        client = TelegramClient("TOKEN")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

            def read(self, limit=None):
                return b"x" * 100

        with mock.patch("urllib.request.urlopen", lambda *_a, **_k: Response()):
            with self.assertRaises(TelegramError):
                client.download_file("big.bin", limit=10)


class TurnMediaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake = FakeSupabase()

    def make_ctx(self, provider, telegram=None):
        config = Config.from_mapping(
            {
                "MODEL_PROVIDER": "mock",
                "TELEGRAM_BOT_TOKEN": "t",
                "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT),
                "WORKSPACE_DIR": str(self.root / "ws"),
            },
            base_dir=self.root,
        )
        config.prepare()
        memory = SupabaseMemory(self.fake)
        runtime = AgentRuntime(
            provider=provider,
            registry=build_default_registry(config.workspace_dir, memory),  # type: ignore[arg-type]
            memory=memory,  # type: ignore[arg-type]
            max_steps=3,
        )
        ctx = job.JobContext(
            config=config,
            supabase=self.fake,
            conversations=ConversationStore(self.fake),
            memory=memory,
            telegram=telegram or FakeTelegram(),
            runtime=runtime,
            logger=logging.getLogger("test.media"),
        )
        return ctx

    def test_voice_note_becomes_text_turn(self) -> None:
        provider = MediaProvider("kal 5 baje call hai")
        telegram = FakeTelegram()
        telegram.files = {"v1": b"audio"}
        ctx = self.make_ctx(provider, telegram)

        row = {"update_id": 1, "chat_id": CHAT, "kind": "voice", "file_id": "v1", "mime_type": "audio/ogg"}
        status = job.process_update(ctx, row)

        self.assertEqual(status, "ok")
        # transcript runtime ko text ban ke gaya, aur model ne jawab diya
        self.assertIn("text jawab", telegram.last_text)
        history = ctx.runtime.history(CHAT)
        self.assertTrue(any("kal 5 baje call hai" in m.text for m in history))

    def test_photo_gets_direct_answer(self) -> None:
        provider = MediaProvider("Is photo me ek error hai: 404.")
        telegram = FakeTelegram()
        telegram.files = {"p1": b"image"}
        ctx = self.make_ctx(provider, telegram)

        row = {
            "update_id": 2,
            "chat_id": CHAT,
            "kind": "photo",
            "file_id": "p1",
            "caption": "ye kya hai",
            "mime_type": "image/jpeg",
        }
        status = job.process_update(ctx, row)

        self.assertEqual(status, "ok")
        self.assertIn("404", telegram.last_text)
        self.assertIn("ye kya hai", provider.calls[0][2])

    def test_voice_without_media_support(self) -> None:
        telegram = FakeTelegram()
        ctx = self.make_ctx(MockProvider([]), telegram)
        row = {"update_id": 3, "chat_id": CHAT, "kind": "voice", "file_id": "v1"}
        status = job.process_update(ctx, row)
        self.assertEqual(status, "ok")
        self.assertIn("support nahi", telegram.last_text)

    def test_download_failure_is_reported(self) -> None:
        provider = MediaProvider("x")
        telegram = FakeTelegram()
        telegram.fail_files = True
        ctx = self.make_ctx(provider, telegram)
        row = {"update_id": 4, "chat_id": CHAT, "kind": "photo", "file_id": "p1"}
        status = job.process_update(ctx, row)
        self.assertEqual(status, "ok")
        self.assertIn("download nahi hui", telegram.last_text)

    def test_model_error_during_media(self) -> None:
        provider = MediaProvider(fail=RuntimeError("boom"))
        telegram = FakeTelegram()
        telegram.files = {"v1": b"audio"}
        ctx = self.make_ctx(provider, telegram)
        row = {"update_id": 5, "chat_id": CHAT, "kind": "voice", "file_id": "v1"}
        status = job.process_update(ctx, row)
        self.assertEqual(status, "ok")
        self.assertIn("Model se baat nahi bani", telegram.last_text)


if __name__ == "__main__":
    unittest.main()
