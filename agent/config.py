"""Config: .env file + environment variables -> one Config object.

Koi extra library nahi, sirf stdlib. `.env` ko simple text ki tarah padha
jaata hai, aur asli environment variables usse zyada priority rakhte hain
(taaki systemd / Docker se override kar sako).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

PROVIDERS = ("auto", "gemini", "openrouter", "nvidia", "mock")

# MODEL_PROVIDER=auto ka matlab: jo key mili hai wahi chalao, is order me.
AUTO_ORDER = ("nvidia", "gemini", "openrouter")


class ConfigError(RuntimeError):
    """Config galat ya adhoora hai."""


def parse_dotenv(text: str) -> dict[str, str]:
    """`KEY=value` lines ko dict me. Comments aur blank lines skip."""
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_dotenv(path: str | os.PathLike[str]) -> dict[str, str]:
    p = Path(path)
    if not p.is_file():
        return {}
    return parse_dotenv(p.read_text(encoding="utf-8"))


def _as_int(raw: str | None, default: int, name: str) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        raise ConfigError(f"{name} ek number hona chahiye, mila: {raw!r}") from None


def _as_bool(raw: str | None, default: bool = False) -> bool:
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "on", "haan", "ha"}


def _as_int_list(raw: str | None, name: str) -> list[int]:
    out: list[int] = []
    for part in str(raw or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(int(part))
        except ValueError:
            raise ConfigError(f"{name} me {part!r} number nahi hai (comma se alag karo)") from None
    return out


def _as_list(raw: str | None) -> list[str]:
    return [p.strip() for p in str(raw or "").replace(";", ",").split(",") if p.strip()]


@dataclass
class Config:
    # Telegram
    telegram_bot_token: str = ""
    allowed_chat_ids: list[int] = field(default_factory=list)  # owner (purana naam)
    trusted_chat_ids: list[int] = field(default_factory=list)
    trusted_tools: list[str] = field(default_factory=list)
    poll_timeout: int = 50

    # Model
    model_provider: str = "gemini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.8-flash"
    openrouter_api_key: str = ""
    openrouter_model: str = ""
    nvidia_api_key: str = ""
    nvidia_model: str = "nvidia/nemotron-3.5-bolt-e4b"
    model_timeout: int = 60

    # Agent
    workspace_dir: Path = Path("workspace")
    memory_file: Path = Path("workspace/MEMORY.md")
    system_prompt_file: Path | None = None
    max_steps: int = 6
    history_limit: int = 40
    memory_in_prompt: int = 5
    extra_confirm_tools: list[str] = field(default_factory=list)
    # Koi owner set na ho to pehla message karne wale ko owner banao (state me
    # save hoke, dobara kabhi nahi badalta).
    owner_autobind: bool = True

    # Logs
    log_level: str = "INFO"
    log_format: str = "json"

    # Meta (not from env)
    base_dir: Path = Path(".")

    # ---------------------------------------------------------------- loading
    @classmethod
    def from_mapping(cls, env: Mapping[str, Any], base_dir: str | os.PathLike[str] = ".") -> "Config":
        base = Path(base_dir)

        def get(key: str, default: str = "") -> str:
            value = env.get(key, default)
            return "" if value is None else str(value)

        provider = get("MODEL_PROVIDER", "gemini").strip().lower() or "gemini"
        if provider not in PROVIDERS:
            raise ConfigError(
                f"MODEL_PROVIDER {provider!r} samajh nahi aaya. Ye chalein: {', '.join(PROVIDERS)}"
            )

        workspace = Path(get("WORKSPACE_DIR", "./workspace").strip() or "./workspace")
        if not workspace.is_absolute():
            workspace = base / workspace
        memory_raw = get("MEMORY_FILE").strip()
        memory = Path(memory_raw) if memory_raw else workspace / "MEMORY.md"
        if not memory.is_absolute():
            memory = base / memory
        prompt_raw = get("SYSTEM_PROMPT_FILE").strip()
        prompt_file = None
        if prompt_raw:
            prompt_file = Path(prompt_raw)
            if not prompt_file.is_absolute():
                prompt_file = base / prompt_file

        return cls(
            telegram_bot_token=get("TELEGRAM_BOT_TOKEN").strip(),
            allowed_chat_ids=_as_int_list(get("TELEGRAM_ALLOWED_CHAT_IDS"), "TELEGRAM_ALLOWED_CHAT_IDS"),
            trusted_chat_ids=_as_int_list(get("TELEGRAM_TRUSTED_CHAT_IDS"), "TELEGRAM_TRUSTED_CHAT_IDS"),
            trusted_tools=_as_list(get("TRUSTED_TOOLS")),
            poll_timeout=_as_int(get("POLL_TIMEOUT"), 50, "POLL_TIMEOUT"),
            model_provider=provider,
            gemini_api_key=get("GEMINI_API_KEY").strip(),
            gemini_model=get("GEMINI_MODEL", "gemini-3.8-flash").strip() or "gemini-3.8-flash",
            openrouter_api_key=get("OPENROUTER_API_KEY").strip(),
            openrouter_model=get("OPENROUTER_MODEL").strip(),
            nvidia_api_key=get("NVIDIA_API_KEY").strip(),
            nvidia_model=get("NVIDIA_MODEL").strip() or "nvidia/nemotron-3.5-bolt-e4b",
            model_timeout=_as_int(get("MODEL_TIMEOUT"), 60, "MODEL_TIMEOUT"),
            workspace_dir=workspace,
            memory_file=memory,
            system_prompt_file=prompt_file,
            max_steps=_as_int(get("MAX_STEPS"), 6, "MAX_STEPS"),
            history_limit=_as_int(get("HISTORY_LIMIT"), 40, "HISTORY_LIMIT"),
            memory_in_prompt=_as_int(get("MEMORY_IN_PROMPT"), 5, "MEMORY_IN_PROMPT"),
            extra_confirm_tools=_as_list(get("EXTRA_CONFIRM_TOOLS")),
            owner_autobind=_as_bool(get("OWNER_AUTOBIND"), True),
            log_level=get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            log_format=get("LOG_FORMAT", "json").strip().lower() or "json",
            base_dir=base,
        )

    @classmethod
    def load(cls, env_path: str | os.PathLike[str] = ".env", environ: Mapping[str, str] | None = None) -> "Config":
        """`.env` padho, phir process environment se override karo."""
        path = Path(env_path)
        values: dict[str, str] = load_dotenv(path)
        values.update({k: v for k, v in dict(environ if environ is not None else os.environ).items()})
        base = path.resolve().parent if path.exists() else Path.cwd()
        return cls.from_mapping(values, base_dir=base)

    # ------------------------------------------------------------- validation
    def validate(self, require_telegram: bool = True) -> None:
        problems: list[str] = []
        if require_telegram and not self.telegram_bot_token:
            problems.append("TELEGRAM_BOT_TOKEN khaali hai (BotFather se token lo)")
        if self.model_provider == "gemini" and not self.gemini_api_key:
            problems.append("MODEL_PROVIDER=gemini hai par GEMINI_API_KEY khaali hai (aistudio.google.com se free key)")
        if self.model_provider == "nvidia" and not self.nvidia_api_key:
            problems.append(
                "MODEL_PROVIDER=nvidia hai par NVIDIA_API_KEY khaali hai "
                "(build.nvidia.com/settings se free key lo)"
            )
        if self.model_provider == "auto" and not self.resolved_provider:
            problems.append(
                "MODEL_PROVIDER=auto hai par koi model key nahi mili "
                "(NVIDIA_API_KEY, GEMINI_API_KEY ya OPENROUTER_API_KEY me se ek)"
            )
        if self.model_provider == "openrouter":
            if not self.openrouter_api_key:
                problems.append("MODEL_PROVIDER=openrouter hai par OPENROUTER_API_KEY khaali hai")
            if not self.openrouter_model:
                problems.append(
                    "OPENROUTER_MODEL khaali hai - openrouter.ai/models se koi ':free' model id daalo"
                )
        if self.max_steps < 1:
            problems.append("MAX_STEPS kam se kam 1 hona chahiye")
        if self.history_limit < 4:
            problems.append("HISTORY_LIMIT kam se kam 4 rakho")
        if problems:
            raise ConfigError("Config me dikkat:\n  - " + "\n  - ".join(problems))

    def prepare(self) -> None:
        """Folders banao. Startup pe ek baar."""
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.memory_file.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ misc
    @property
    def resolved_provider(self) -> str:
        """`auto` ko chhod ke asli provider ka naam. Koi key na ho to khaali."""
        name = (self.model_provider or "auto").strip().lower()
        if name != "auto":
            return name
        for candidate in AUTO_ORDER:
            if str(getattr(self, f"{candidate}_api_key", "") or "").strip():
                return candidate
        return ""

    @property
    def state_file(self) -> Path:
        return self.workspace_dir / ".state.json"

    def summary(self) -> dict[str, Any]:
        """Logs/`--check` ke liye - koi secret nahi."""
        resolved = self.resolved_provider or self.model_provider
        return {
            "provider": resolved,
            "model": {
                "gemini": self.gemini_model,
                "openrouter": self.openrouter_model,
                "nvidia": self.nvidia_model,
            }.get(resolved, ""),
            "workspace": str(self.workspace_dir),
            "memory_file": str(self.memory_file),
            "allowed_chat_ids": self.allowed_chat_ids,
            "trusted_chat_ids": self.trusted_chat_ids,
            "max_steps": self.max_steps,
            "history_limit": self.history_limit,
            "extra_confirm_tools": self.extra_confirm_tools,
            "log_format": self.log_format,
        }


def first_missing(keys: Iterable[str], env: Mapping[str, str]) -> list[str]:
    """Chhoti helper: kaun kaun si keys khaali hain."""
    return [k for k in keys if not str(env.get(k, "")).strip()]
