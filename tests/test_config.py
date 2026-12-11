"""Config tests: dotenv parsing, defaults, validation messages."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ConfigError, parse_dotenv


class DotenvTest(unittest.TestCase):
    def test_comments_quotes_and_export(self) -> None:
        text = """
# comment
export MODEL_PROVIDER=openrouter
GEMINI_API_KEY="quoted-key"
OPENROUTER_MODEL='meta/llama:free'

TELEGRAM_BOT_TOKEN=123:abc
"""
        values = parse_dotenv(text)
        self.assertEqual(values["MODEL_PROVIDER"], "openrouter")
        self.assertEqual(values["GEMINI_API_KEY"], "quoted-key")
        self.assertEqual(values["OPENROUTER_MODEL"], "meta/llama:free")
        self.assertEqual(values["TELEGRAM_BOT_TOKEN"], "123:abc")

    def test_junk_lines_ignored(self) -> None:
        values = parse_dotenv("not a pair\n\n#x\nA=1")
        self.assertEqual(values, {"A": "1"})


class ConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        config = Config.from_mapping({"TELEGRAM_BOT_TOKEN": "t"})
        self.assertEqual(config.model_provider, "gemini")
        self.assertEqual(config.max_steps, 6)
        self.assertEqual(config.workspace_dir.name, "workspace")
        self.assertEqual(config.memory_file.name, "MEMORY.md")

    def test_bad_provider(self) -> None:
        with self.assertRaises(ConfigError):
            Config.from_mapping({"MODEL_PROVIDER": "gpt5"})

    def test_chat_ids_parsing(self) -> None:
        config = Config.from_mapping({"TELEGRAM_ALLOWED_CHAT_IDS": "111, 222"})
        self.assertEqual(config.allowed_chat_ids, [111, 222])
        with self.assertRaises(ConfigError):
            Config.from_mapping({"TELEGRAM_ALLOWED_CHAT_IDS": "111,abc"})

    def test_validate_lists_problems(self) -> None:
        config = Config.from_mapping({"MODEL_PROVIDER": "gemini"})
        with self.assertRaises(ConfigError) as ctx:
            config.validate()
        message = str(ctx.exception)
        self.assertIn("TELEGRAM_BOT_TOKEN", message)
        self.assertIn("GEMINI_API_KEY", message)

    def test_validate_ok_for_mock(self) -> None:
        config = Config.from_mapping({"MODEL_PROVIDER": "mock", "TELEGRAM_BOT_TOKEN": "t"})
        config.validate()

    def test_memory_path_defaults_to_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = Config.from_mapping({"WORKSPACE_DIR": "data"}, base_dir=tmp)
            self.assertEqual(config.memory_file, Path(tmp) / "data" / "MEMORY.md")

    def test_summary_has_no_secrets(self) -> None:
        config = Config.from_mapping(
            {"MODEL_PROVIDER": "gemini", "GEMINI_API_KEY": "super-secret", "TELEGRAM_BOT_TOKEN": "t"}
        )
        dumped = str(config.summary())
        self.assertNotIn("super-secret", dumped)


if __name__ == "__main__":
    unittest.main()
