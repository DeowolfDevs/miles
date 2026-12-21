"""Google Gemini through an API key. The free key from aistudio.google.com works."""

import re

from .. import net
from .base import Brain, BrainError, MAX_TOOL_ROUNDS

BASE = "https://generativelanguage.googleapis.com/v1beta"


def _schema(s):
    """Gemini accepts a subset of JSON schema; drop what it rejects."""
    out = {k: v for k, v in s.items() if k in ("type", "description", "enum", "properties", "required", "items")}
    if "properties" in out:
        out["properties"] = {k: _schema(v) for k, v in out["properties"].items()}
        if not out["properties"]:
            out.pop("properties")
            out.pop("required", None)
    if not out.get("required"):
        out.pop("required", None)
    return out


def _error(e):
    if isinstance(e, net.HttpError):
        if e.status in (400, 403) and ("API key" in e.body or "API_KEY" in e.body):
            return BrainError("Google rejected the Gemini key. Check it on Miles's settings page.")
        if e.status == 429:
            return BrainError("Gemini's free limit is used up for now. It resets daily; try again later.")
        if e.status >= 500:
            return BrainError("Gemini is having trouble right now. Try again in a minute.")
    return BrainError(f"Gemini error: {e}")


class GeminiApi(Brain):
    type = "gemini"
    label = "Gemini (Google)"

    def __init__(self, key, model):
        self.key, self.model = key, model or "gemini-flash-latest"

    def _call(self, body):
        try:
            return net.post_json(f"{BASE}/models/{self.model}:generateContent", body,
                                 headers={"x-goog-api-key": self.key}, timeout=120)
        except net.HttpError as e:
            raise _error(e) from None

    def reply(self, history, text, audio=None):
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["text"]}]}
                    for m in history]
        parts = [{"text": text}]
        contents.append({"role": "user", "parts": parts})
        decls = [{"name": t["name"], "description": t["description"], **({"parameters": _schema(t["schema"])}
                  if t["schema"].get("properties") else {})} for t in self.tool_list()]
        body = {"systemInstruction": {"parts": [{"text": self.system()}]},
                "contents": contents, "tools": [{"functionDeclarations": decls}]}
        for _ in range(MAX_TOOL_ROUNDS):
            r = self._call(body)
            cand = (r.get("candidates") or [None])[0]
            if not cand or "content" not in cand:
                reason = (r.get("promptFeedback") or {}).get("blockReason") or (cand or {}).get("finishReason")
                raise BrainError(f"Gemini returned nothing ({reason or 'no reason given'}).")
            content = cand["content"]
            calls = [p["functionCall"] for p in content.get("parts", []) if "functionCall" in p]
            if not calls:
                return "".join(p.get("text", "") for p in content.get("parts", []) if not p.get("thought")).strip()
            contents.append(content)  # sent back as-is, including any thought signatures
            contents.append({"role": "user", "parts": [
                {"functionResponse": {"name": c["name"], "response": {"result": self.run_tool(c["name"], c.get("args", {}))}}}
                for c in calls]})
        raise BrainError("I went round in circles using tools. Try asking more simply.")

    def ask(self, prompt):
        r = self._call({"contents": [{"role": "user", "parts": [{"text": prompt}]}],
                        "generationConfig": {"responseMimeType": "application/json"}})
        cand = (r.get("candidates") or [{}])[0]
        return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", [])
                       if not p.get("thought")).strip()

    def write(self, prompt):
        r = self._call({"contents": [{"role": "user", "parts": [{"text": prompt}]}]})
        cand = (r.get("candidates") or [{}])[0]
        return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", [])
                       if not p.get("thought")).strip()

    def see(self, image_bytes, mime, prompt):
        import base64
        body = {"contents": [{"role": "user", "parts": [
            {"text": prompt}, {"inlineData": {"mimeType": mime, "data": base64.b64encode(image_bytes).decode()}}]}]}
        r = self._call(body)
        cand = (r.get("candidates") or [{}])[0]
        return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", [])
                       if not p.get("thought")).strip()

    def transcribe(self, audio_bytes, mime="audio/ogg"):
        import base64
        body = {"contents": [{"role": "user", "parts": [
            {"text": "Transcribe this voice message exactly. Reply with only the words spoken."},
            {"inlineData": {"mimeType": mime, "data": base64.b64encode(audio_bytes).decode()}}]}]}
        r = self._call(body)
        cand = (r.get("candidates") or [{}])[0]
        return "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", [])).strip()


def pick_model(key):
    """Check the key and choose the newest general Flash model it can use."""
    try:
        r = net.get_json(f"{BASE}/models?pageSize=200", headers={"x-goog-api-key": key}, timeout=30)
    except net.HttpError as e:
        raise _error(e) from None
    names = [m["name"].split("/", 1)[1] for m in r.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    if "gemini-flash-latest" in names:
        return "gemini-flash-latest"
    skip = ("lite", "image", "tts", "live", "audio", "exp", "preview", "thinking", "embedding", "vision", "8b")

    def version(n):
        m = re.match(r"gemini-(\d+(?:\.\d+)?)-flash", n)
        return float(m[1]) if m else -1

    flash = sorted((n for n in names if version(n) > 0 and not any(s in n for s in skip)), key=version)
    if flash:
        return flash[-1]
    if names:
        return names[0]
    raise BrainError("That Gemini key works but has no chat models available.")
