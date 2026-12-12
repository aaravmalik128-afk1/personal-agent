"""Permission tiers: owner / trusted / stranger.

Telegram bot ka link kisi ke paas bhi ho sakta hai. Teen tier hain:

  owner    - aap. Sab kuch: model, saare tools, confirmation flow.
  trusted  - bharosa wale log. Model se baat kar sakte hain, par sirf read-only
             tools. Kuch likha nahi jaata, kuch bheja nahi jaata.
  stranger - koi aur. Model call hi nahi hota (token bhi nahi lagta). Ek
             canned jawab, aur owner ko ek line ka notice.

Enforcement code me hai, prompt me nahi: runtime har tool call se pehle yahan
poochta hai, aur job stranger ko model tak pahunchne hi nahi deta. Model ki
request se ye tier badal nahi sakta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

TIER_OWNER = "owner"
TIER_TRUSTED = "trusted"
TIER_STRANGER = "stranger"

# Trusted log inme se koi bhi tool chala sakte hain (sab read-only, local).
DEFAULT_TRUSTED_TOOLS = frozenset({"memory_search", "memory_recent", "file_read", "file_list"})

STRANGER_REPLY = (
    "Ye bot private hai, sirf owner ke liye. Aapka message unhe bhej diya gaya hai."
)

# Jab tak koi owner set nahi hai, bot ko pehla message karne wale ko uska chat id
# batana padta hai - warna .env bharne ka koi rasta hi nahi.
SETUP_REPLY = (
    "Ye bot private hai.\n\n"
    "Aapka chat id: {chat_id}\n\n"
    "Owner: ye id .env me TELEGRAM_ALLOWED_CHAT_IDS={chat_id} daal ke restart karo "
    "(v2 me GitHub secret TELEGRAM_ALLOWED_CHAT_IDS me). "
    "Ya OWNER_AUTOBIND=true (default) rakho - phir bot pe pehla message karne wala "
    "hi owner ban jaata hai."
)


def stranger_reply(owners: Iterable[int], chat_id: int) -> str:
    """Owner set hai to chup rehne wala jawab, warna setup help."""
    return STRANGER_REPLY if list(owners) else SETUP_REPLY.format(chat_id=chat_id)


@dataclass
class Policy:
    owners: set[int] = field(default_factory=set)
    trusted: set[int] = field(default_factory=set)
    trusted_tools: frozenset[str] = DEFAULT_TRUSTED_TOOLS
    open_to_all: bool = False  # sirf tests/dev ke liye

    # ------------------------------------------------------------------ tiers
    def tier(self, chat_id: int) -> str:
        if self.open_to_all:
            return TIER_OWNER
        try:
            chat_id = int(chat_id)
        except (TypeError, ValueError):
            return TIER_STRANGER
        if chat_id in self.owners:
            return TIER_OWNER
        if chat_id in self.trusted:
            return TIER_TRUSTED
        return TIER_STRANGER

    def can_talk(self, chat_id: int) -> bool:
        """Stranger ko model tak nahi jaane dena (token bachao)."""
        return self.tier(chat_id) != TIER_STRANGER

    def can_use_tool(self, chat_id: int, tool_name: str) -> tuple[bool, str]:
        tier = self.tier(chat_id)
        if tier == TIER_OWNER:
            return True, ""
        if tier == TIER_TRUSTED:
            if tool_name in self.trusted_tools:
                return True, ""
            return False, (
                f"'{tool_name}' sirf owner chala sakta hai. Aap trusted user hain, "
                "isliye sirf read-only tools allowed hain."
            )
        return False, "Ye chat is bot ke liye allowed nahi hai."

    def describe(self) -> str:
        return (
            f"owners={sorted(self.owners)} trusted={sorted(self.trusted)} "
            f"trusted_tools={sorted(self.trusted_tools)}"
        )

    @classmethod
    def allow_all(cls) -> "Policy":
        """Tests aur local dev ke liye - sab owner."""
        return cls(open_to_all=True)


def build_policy(
    owners: Iterable[int],
    trusted: Iterable[int] = (),
    trusted_tools: Iterable[str] | None = None,
) -> Policy:
    return Policy(
        owners={int(c) for c in owners},
        trusted={int(c) for c in trusted},
        trusted_tools=frozenset(trusted_tools) if trusted_tools is not None else DEFAULT_TRUSTED_TOOLS,
    )
