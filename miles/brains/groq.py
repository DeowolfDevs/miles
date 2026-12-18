"""Voice notes through Groq's free speech-to-text (console.groq.com). Works with any brain."""

from .. import net
from .base import BrainError

URL = "https://api.groq.com/openai/v1"
MODEL = "whisper-large-v3-turbo"


def _error(e):
    if isinstance(e, net.HttpError):
        if e.status == 401:
            return BrainError("Groq rejected the key. Copy it again from console.groq.com/keys.")
        if e.status == 429:
            return BrainError("Groq's free voice limit is used up for now. Try again later.")
    return BrainError(f"Groq error: {e}")


class GroqVoice:
    label = "Groq"

    def __init__(self, key):
        self.key = key

    def transcribe(self, audio_bytes, mime="audio/ogg"):
        body, ctype = net.multipart({"model": MODEL, "response_format": "json"},
                                    {"file": ("voice.ogg", audio_bytes, mime)})
        try:
            r = net.request("POST", f"{URL}/audio/transcriptions", data=body, timeout=120,
                            headers={"Authorization": f"Bearer {self.key}", "Content-Type": ctype})
        except net.HttpError as e:
            raise _error(e) from None
        return (r.get("text") or "").strip()


def check_key(key):
    try:
        r = net.get_json(f"{URL}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    except net.HttpError as e:
        raise _error(e) from None
    ids = {m.get("id") for m in r.get("data", [])}
    if not any("whisper" in (i or "") for i in ids):
        raise BrainError("That Groq key works but has no speech-to-text model available.")
    return True
