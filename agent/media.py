"""Photo aur voice note handling.

Telegram se file aati hai (file_id), hum use download karte hain aur model ko
dete hain. Free route: Gemini audio aur image dono samajhta hai, isliye wahi
use hota hai - koi paid transcription service nahi.

Do limits saaf-saaf:
  * sirf Gemini (ya koi provider jo `generate_with_media` deta hai) media
    samajhta hai. OpenRouter ke free text models nahi - wahan saaf jawab jaata
    hai "abhi support nahi".
  * file 20 MB se badi ho to mana.
"""

from __future__ import annotations

import base64
from typing import Any

MAX_MEDIA_BYTES = 20 * 1024 * 1024

VOICE_PROMPT = (
    "Ye ek voice note hai. Ise jaisa bola gaya hai waisa hi transcribe karo "
    "(Hinglish ho to Hinglish, Hindi ho to Hindi). Sirf transcript do, koi "
    "commentary nahi, koi 'the audio says' nahi. Agar audio me bolne layak kuch "
    "nahi hai to sirf likho: [khaali]"
)

PHOTO_PROMPT = (
    "User ne ye photo bheji hai. Caption: {caption}\n\n"
    "Pehle photo me jo hai wo ek line me batao, phir caption me jo poochha gaya "
    "hai uska jawab do. Hinglish me, chhota. Agar photo me text hai to use padho "
    "aur zarurat ho to quote karo."
)


class MediaUnsupported(RuntimeError):
    """Is provider se media samajh nahi aata."""


class MediaTooBig(RuntimeError):
    """File bahut badi hai."""


def provider_supports_media(provider: Any) -> bool:
    return callable(getattr(provider, "generate_with_media", None))


def _read(provider: Any, mime_type: str, data: bytes, prompt: str) -> str:
    if not provider_supports_media(provider):
        raise MediaUnsupported(
            "Is model se photo/voice samajh nahi aata. MODEL_PROVIDER=gemini rakho."
        )
    return str(provider.generate_with_media(mime_type, data, prompt) or "").strip()


def transcribe_voice(provider: Any, data: bytes, mime_type: str = "audio/ogg") -> str:
    if len(data) > MAX_MEDIA_BYTES:
        raise MediaTooBig("voice note 20 MB se badi hai")
    text = _read(provider, mime_type, data, VOICE_PROMPT)
    return "" if text.strip().lower() in {"[khaali]", "khaali", "(khaali)"} else text


def describe_photo(provider: Any, data: bytes, mime_type: str = "image/jpeg", caption: str = "") -> str:
    if len(data) > MAX_MEDIA_BYTES:
        raise MediaTooBig("photo 20 MB se badi hai")
    prompt = PHOTO_PROMPT.format(caption=(caption or "(koi caption nahi)").strip())
    return _read(provider, mime_type, data, prompt)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


__all__ = [
    "MAX_MEDIA_BYTES",
    "MediaTooBig",
    "MediaUnsupported",
    "VOICE_PROMPT",
    "PHOTO_PROMPT",
    "b64",
    "describe_photo",
    "provider_supports_media",
    "transcribe_voice",
]
