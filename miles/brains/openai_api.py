"""OpenAI through an API key (pay per use, platform.openai.com)."""

import json
import re

from .. import net
from .base import Brain, BrainError, MAX_TOOL_ROUNDS

URL = "https://api.openai.com/v1"


def _error(e):
    if isinstance(e, net.HttpError):
        if e.status == 401:
            return BrainError("OpenAI rejected the API key. Check it on Miles's settings page.")
        if e.status == 429 and "insufficient_quota" in e.body:
            return BrainError("The OpenAI account is out of credit. Top up at platform.openai.com/settings/organization/billing.")
        if e.status == 429:
            return BrainError("OpenAI's rate limit was hit. Try again in a minute.")
        if e.status >= 500:
            return BrainError("OpenAI is having trouble right now. Try again in a minute.")
    return BrainError(f"OpenAI error: {e}")


class OpenAiApi(Brain):
    type = "openai"
    label = "OpenAI (API key)"

    def __init__(self, key, model, base_url=URL):
        self.key, self.model, self.base_url = key, model or "gpt-4.1-mini", base_url

    # [2026-12-18] The pieces below are the seams the "other OpenAI-compatible provider" brain
    # (custom_api.py) overrides. For OpenAI itself they behave exactly as before.
    def _headers(self):
        return {"Authorization": f"Bearer {self.key}"}

    def _fail(self, e):
        return _error(e)

    def _run(self, fn, *args, **kw):
        try:
            return fn(*args, **kw)
        except net.HttpError as e:
            raise self._fail(e) from None

    def _post(self, path, body, timeout=120):
        return self._run(net.post_json, f"{self.base_url}{path}", body, headers=self._headers(), timeout=timeout)

    def _chat(self, msgs, tools):
        return self._post("/chat/completions", {"model": self.model, "messages": msgs, "tools": tools})

    def reply(self, history, text):
        msgs = [{"role": "system", "content": self.system()}]
        msgs += [{"role": m["role"], "content": m["text"]} for m in history]
        msgs.append({"role": "user", "content": text})
        tools = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                   "parameters": t["schema"]}} for t in self.tool_list()]
        for _ in range(MAX_TOOL_ROUNDS):
            r = self._chat(msgs, tools)
            msg = r["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not calls:
                return (msg.get("content") or "").strip()
            msgs.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
            for c in calls:
                fn = c["function"]
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                msgs.append({"role": "tool", "tool_call_id": c["id"], "content": self.run_tool(fn["name"], args)})
        raise BrainError("I went round in circles using tools. Try asking more simply.")

    def ask(self, prompt):
        r = self._post("/chat/completions", {"model": self.model, "response_format": {"type": "json_object"},
                                             "messages": [{"role": "user", "content": prompt}]})
        return (r["choices"][0]["message"].get("content") or "").strip()

    def see(self, image_bytes, mime, prompt):
        import base64
        url = f"data:{mime};base64,{base64.b64encode(image_bytes).decode()}"
        r = self._post("/chat/completions", {"model": self.model, "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt}, {"type": "image_url", "image_url": {"url": url}}]}]})
        return (r["choices"][0]["message"].get("content") or "").strip()

    def transcribe(self, audio_bytes, mime="audio/ogg"):
        body, ctype = net.multipart({"model": "whisper-1"}, {"file": ("voice.ogg", audio_bytes, mime)})
        r = self._run(net.request, "POST", f"{self.base_url}/audio/transcriptions", data=body, timeout=120,
                      headers=dict(self._headers(), **{"Content-Type": ctype}))
        return (r.get("text") or "").strip()


def pick_model(key):
    try:
        r = net.get_json(f"{URL}/models", headers={"Authorization": f"Bearer {key}"}, timeout=30)
    except net.HttpError as e:
        raise _error(e) from None
    ids = {m["id"] for m in r.get("data", [])}

    def version(i, suffix):
        m = re.fullmatch(r"gpt-(\d+(?:\.\d+)?)" + suffix, i)
        return float(m[1]) if m else -1

    for suffix in ("-mini", ""):
        best = sorted((i for i in ids if version(i, suffix) > 0), key=lambda i: version(i, suffix))
        if best:
            return best[-1]
    if "gpt-4o-mini" in ids:
        return "gpt-4o-mini"
    raise BrainError("That OpenAI key works but has no chat models available.")
