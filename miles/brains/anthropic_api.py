"""Claude through an Anthropic API key (pay per use, console.anthropic.com)."""

import re

from .. import net
from .base import Brain, BrainError, MAX_TOOL_ROUNDS

URL = "https://api.anthropic.com/v1"


def _headers(key):
    return {"x-api-key": key, "anthropic-version": "2023-06-01"}


def _error(e):
    if isinstance(e, net.HttpError):
        if e.status == 401:
            return BrainError("Anthropic rejected the Claude API key. Check it on Miles's settings page.")
        if e.status == 400 and "credit balance" in e.body:
            return BrainError("The Claude API account is out of credit. Top up at console.anthropic.com.")
        if e.status == 429:
            return BrainError("Claude's rate limit was hit. Try again in a minute.")
        if e.status >= 500:
            return BrainError("Claude is having trouble right now. Try again in a minute.")
    return BrainError(f"Claude error: {e}")


class AnthropicApi(Brain):
    type = "anthropic"
    label = "Claude (API key)"

    def __init__(self, key, model):
        self.key, self.model = key, model or "claude-sonnet-4-5"

    def reply(self, history, text):
        msgs = [{"role": m["role"], "content": m["text"]} for m in history]
        msgs.append({"role": "user", "content": text})
        # the API wants alternating roles, starting with the user
        merged = []
        for m in msgs:
            if merged and merged[-1]["role"] == m["role"]:
                merged[-1]["content"] += "\n\n" + m["content"]
            else:
                merged.append(dict(m))
        while merged and merged[0]["role"] != "user":
            merged.pop(0)
        tools = [{"name": t["name"], "description": t["description"], "input_schema": t["schema"]}
                 for t in self.tool_list()]
        for _ in range(MAX_TOOL_ROUNDS):
            body = {"model": self.model, "max_tokens": 2000, "system": self.system(),
                    "messages": merged, "tools": tools}
            try:
                r = net.post_json(f"{URL}/messages", body, headers=_headers(self.key), timeout=120)
            except net.HttpError as e:
                raise _error(e) from None
            content = r.get("content", [])
            uses = [b for b in content if b.get("type") == "tool_use"]
            if r.get("stop_reason") != "tool_use" or not uses:
                return "".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
            merged.append({"role": "assistant", "content": content})
            merged.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": u["id"], "content": self.run_tool(u["name"], u.get("input", {}))}
                for u in uses]})
        raise BrainError("I went round in circles using tools. Try asking more simply.")

    def ask(self, prompt):
        body = {"model": self.model, "max_tokens": 4000, "messages": [{"role": "user", "content": prompt}]}
        try:
            r = net.post_json(f"{URL}/messages", body, headers=_headers(self.key), timeout=180)
        except net.HttpError as e:
            raise _error(e) from None
        return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text").strip()

    def see(self, image_bytes, mime, prompt):
        import base64
        body = {"model": self.model, "max_tokens": 1500, "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": mime,
                                         "data": base64.b64encode(image_bytes).decode()}},
            {"type": "text", "text": prompt}]}]}
        try:
            r = net.post_json(f"{URL}/messages", body, headers=_headers(self.key), timeout=120)
        except net.HttpError as e:
            raise _error(e) from None
        return "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text").strip()


def pick_model(key):
    try:
        r = net.get_json(f"{URL}/models?limit=100", headers=_headers(key), timeout=30)
    except net.HttpError as e:
        raise _error(e) from None
    ids = [m["id"] for m in r.get("data", [])]   # newest first

    for family in ("sonnet", "opus", "haiku"):
        for i in ids:
            if family in i:
                return i
    if ids:
        return ids[0]
    raise BrainError("That Claude key works but lists no models.")
