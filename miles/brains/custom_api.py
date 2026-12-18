"""Any AI provider that speaks the OpenAI chat format (OpenRouter, Groq, Together, Alibaba DashScope's
compatible mode, a local Ollama and so on). The owner types the address, the key and the model name.

What a provider may not offer is handled in plain words instead of a crash:
  * /models           optional (only used to suggest names when the model box is empty)
  * tool calling      if rejected, Miles keeps chatting but says it can't save anything
  * photos            if rejected, the owner is told to pick a model that can see (or add a Gemini key)
  * /audio/...        if missing, voice notes fall back to a Groq key
"""

import http.client
import ipaddress
import logging
import re
import urllib.error
import urllib.parse

from .. import net
from .base import BrainError
from .openai_api import OpenAiApi

log = logging.getLogger("miles.brain")

TYPE = "custom"
LABEL = "Other (OpenAI-compatible)"

# What the owner is told, in one place so the wizard, doctor and chat all say the same thing.
PRIVACY_NOTE = ("Everything Miles sees (your calendar, bills, receipts and email) is sent to whichever "
                "provider you pick here.")
LIMITS_NOTE = ("Works best with a model that supports tools (function calling) and photos. If the model can't "
               "do one of those, Miles says so and carries on without it. Voice notes need a free Groq key unless "
               "the provider offers speech to text. There is no live web search.")
# Examples only: addresses change, so the provider's own page is the one to trust.
EXAMPLES = [
    {"name": "OpenRouter", "url": "https://openrouter.ai/api/v1"},
    {"name": "Alibaba DashScope (compatible mode)", "url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"},
    {"name": "Groq", "url": "https://api.groq.com/openai/v1"},
    {"name": "Ollama on this computer", "url": "http://localhost:11434/v1"},
]
NO_TOOLS_NOTE = ("This AI model doesn't support tools, so I can't save reminders, bills or notes with it. "
                 "Pick a model that supports tool calling on my settings page.")
NO_TOOLS_PROMPT = ("\n\nIMPORTANT: you have no tools in this chat. You cannot save, set, change or look up anything. "
                   "Never say you did. If asked to, say you can't with this model.")
NO_PHOTOS_NOTE = ("This AI model didn't accept the photo (it probably can't read pictures). Pick a model that can "
                  "see, or add a free Gemini key on my settings page and I'll use that just for photos.")
NO_VOICE_NOTE = ("This AI provider doesn't offer voice-note transcription. Add a free Groq key on my settings "
                 "page (the Voice notes box) and I'll be able to listen.")

# HTTP statuses a provider uses to say "I don't have that endpoint or feature".
NOT_OFFERED = (400, 404, 405, 415, 422, 501)
NOT_JSON = -1   # status used when the answer wasn't JSON at all
TEST_PROMPT = "Reply with exactly the word READY."
TEST_TOOL = {"type": "function", "function": {"name": "noop", "description": "Does nothing.",
                                              "parameters": {"type": "object", "properties": {}}}}
IMAGE_WORDS = ("image", "vision", "multimodal", "modal", "visual", "content")
MAX_DETAIL = 200
MODEL_HINTS = 6
MODELS_TIMEOUT = 15
TEST_TIMEOUT = 60

# Per-process memory of what a provider refused, so each chat doesn't retry what can't work.
_NO_TOOLS, _NO_AUDIO, _NO_IMAGES = set(), set(), set()


def forget_limits():
    """Testing and settings changes: start from a clean slate."""
    _NO_TOOLS.clear(), _NO_AUDIO.clear(), _NO_IMAGES.clear()


class ProviderError(BrainError):
    """The provider answered with an error. Carries the status and its own words for the callers that care."""

    def __init__(self, message, status=0, detail=""):
        super().__init__(message)
        self.status, self.detail = status, detail


def _is_private_host(host):
    """May this host be reached over plain http? Only machines on the owner's own network."""
    host = host.lower().rstrip(".")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return (host == "localhost" or "." not in host
                or host.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa")))
    return ip.is_loopback or ip.is_private or ip.is_link_local


def normalize_base_url(raw):
    """Clean up what the owner typed. Returns 'https://host/v1' style text or raises BrainError."""
    url = (raw or "").strip()
    if not url:
        raise BrainError("Type the provider's address first, for example https://openrouter.ai/api/v1")
    if "://" not in url:
        raise BrainError("The address must start with https:// (or http:// for a machine on your own network).")
    try:
        parts = urllib.parse.urlsplit(url)
        host, _port = parts.hostname, parts.port
    except ValueError:
        raise BrainError("That address doesn't look right. Copy it again from the provider's page.") from None
    if parts.scheme not in ("http", "https"):
        raise BrainError("The address must start with https:// (or http:// for a machine on your own network).")
    if not host:
        raise BrainError("That address has no host name in it.")
    if parts.username is not None or parts.password is not None:
        raise BrainError("Leave the name and password out of the address. Put the key in the key box.")
    if parts.query or parts.fragment:
        raise BrainError("The address shouldn't have a ? or # part. Use the base address, like https://host/v1")
    if parts.scheme == "http" and not _is_private_host(host):
        raise BrainError(f"{host} is on the internet, and http:// would send your key and family data unprotected. "
                         "Use the https:// address. (http:// is only accepted for this computer or your own network.)")
    path = parts.path.rstrip("/")
    for tail in ("/chat/completions", "/completions"):   # people paste the full endpoint
        if path.lower().endswith(tail):
            path = path[: -len(tail)].rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def host_of(base_url):
    return urllib.parse.urlsplit(base_url).hostname or base_url


def _detail(body):
    """The provider's own explanation, short and plain."""
    body = body or ""
    text = body
    try:
        import json
        data = json.loads(body)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, dict):
            text = err.get("message") or err.get("detail") or body
        elif isinstance(err, str):
            text = err
    except ValueError:
        pass
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(text))).strip()[:MAX_DETAIL]


def _mentions(text, words):
    t = (text or "").lower()
    return any(w in t for w in words)


class CustomApi(OpenAiApi):
    type = TYPE
    label = LABEL
    voice_name = "Your AI provider (if it supports it)"

    def __init__(self, key, model, base_url):
        super().__init__((key or "").strip(), (model or "").strip(), normalize_base_url(base_url))
        self.model = (model or "").strip()   # no invented default: the owner types it
        self._id = (self.base_url, self.model)

    # --- plumbing -----------------------------------------------------------

    def _headers(self):
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def _clean(self, text):
        return text.replace(self.key, "[key]") if self.key else text

    def _fail(self, e):
        host = host_of(self.base_url)
        detail = self._clean(_detail(e.body))
        if e.status in (401, 403):
            return ProviderError(f"{host} rejected the API key. Check it on Miles's settings page.", e.status, detail)
        if e.status == 402:
            return ProviderError(f"{host} says the account is out of credit. Top it up with them.", e.status, detail)
        if e.status == 404:
            return ProviderError(f"{host} said not found. Check that the address ends the way the provider says "
                                 f"(usually /v1) and that the model name is spelled exactly right. {detail}".strip(),
                                 e.status, detail)
        if e.status == 429:
            return ProviderError(f"{host}'s rate limit or credit was hit. Try again in a minute. {detail}".strip(),
                                 e.status, detail)
        if e.status >= 500:
            return ProviderError(f"{host} is having trouble right now. Try again in a minute.", e.status, detail)
        return ProviderError(f"{host} said: {detail or 'HTTP ' + str(e.status)}", e.status, detail)

    def _run(self, fn, *args, **kw):
        try:
            return super()._run(fn, *args, **kw)
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            why = self._clean(str(getattr(e, "reason", None) or e) or type(e).__name__)
            raise BrainError(f"Couldn't reach {host_of(self.base_url)} ({why[:MAX_DETAIL]}). "
                             "Check the address and your internet connection.") from None
        except ValueError:   # not JSON: usually a web page, so the address is wrong
            raise ProviderError(f"{host_of(self.base_url)} didn't answer in the OpenAI format. "
                                "Check the address (it usually ends in /v1).", NOT_JSON) from None

    def _post(self, path, body, timeout=120):
        if not self.model and path == "/chat/completions":
            raise BrainError("No model name is set. Type one on Miles's settings page.")
        r = super()._post(path, body, timeout)
        if path == "/chat/completions" and not (isinstance(r, dict) and isinstance(r.get("choices"), list)
                                                and r["choices"] and isinstance(r["choices"][0].get("message"), dict)):
            raise BrainError(f"{host_of(self.base_url)} answered, but not in the OpenAI chat format. "
                             "Check the address and model name.")
        return r

    # --- chat, with the features a provider may not have ---------------------

    def _chat(self, msgs, tools):
        body = {"model": self.model, "messages": msgs}
        if tools and self._id not in _NO_TOOLS:
            body["tools"] = tools
            try:
                return self._post("/chat/completions", body)
            except ProviderError as e:
                if e.status not in NOT_OFFERED or not _mentions(e.detail, ("tool", "function")):
                    raise
                log.info("%s doesn't take tools; carrying on without", host_of(self.base_url))
                _NO_TOOLS.add(self._id)
                del body["tools"]
        if tools and msgs and msgs[0].get("role") == "system" and NO_TOOLS_PROMPT not in msgs[0]["content"]:
            msgs[0] = dict(msgs[0], content=msgs[0]["content"] + NO_TOOLS_PROMPT)   # don't let it pretend
        return self._post("/chat/completions", body)

    def reply(self, history, text):
        out = super().reply(history, text)
        return f"{out}\n\n({NO_TOOLS_NOTE})" if self._id in _NO_TOOLS else out

    def ask(self, prompt):
        try:
            return super().ask(prompt)
        except ProviderError as e:   # JSON mode isn't universal: ask again without it
            if e.status not in NOT_OFFERED:
                raise
        r = self._post("/chat/completions", {"model": self.model, "messages": [{"role": "user", "content": prompt}]})
        return (r["choices"][0]["message"].get("content") or "").strip()

    def see(self, image_bytes, mime, prompt):
        try:
            return super().see(image_bytes, mime, prompt)
        except ProviderError as e:
            if e.status in NOT_OFFERED and _mentions(e.detail, IMAGE_WORDS):
                _NO_IMAGES.add(self._id)   # other 400s may just be one bad photo: don't give up on photos for those
                raise BrainError(NO_PHOTOS_NOTE) from None
            raise

    def transcribe(self, audio_bytes, mime="audio/ogg"):
        if self.base_url in _NO_AUDIO:
            raise BrainError(NO_VOICE_NOTE)
        try:
            return super().transcribe(audio_bytes, mime)
        except ProviderError as e:
            if e.status in NOT_OFFERED + (NOT_JSON,):
                _NO_AUDIO.add(self.base_url)
                raise BrainError(NO_VOICE_NOTE) from None
            raise

    def ping(self):
        """One tiny chat call (with a dummy tool, to learn whether tools work). Returns (reply, tools_ok)."""
        r = self._chat([{"role": "user", "content": TEST_PROMPT}], [TEST_TOOL])
        text = (r["choices"][0]["message"].get("content") or "").strip()
        return text, self._id not in _NO_TOOLS


def can_hear(base_url):
    return base_url not in _NO_AUDIO


def can_see(base_url, model):
    return (base_url, model) not in _NO_IMAGES


def list_models(base_url, key):
    """Model names the provider lists, or None if it has no /models or it fails. Never raises."""
    try:
        base = normalize_base_url(base_url)
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        r = net.get_json(f"{base}/models", headers=headers, timeout=MODELS_TIMEOUT)
    except (BrainError, net.HttpError, OSError, http.client.HTTPException, ValueError) as e:
        log.info("model list not available from %s: %s", base_url, type(e).__name__)
        return None
    rows = r.get("data") if isinstance(r, dict) else r
    if not isinstance(rows, list):
        return None
    ids = [m["id"] if isinstance(m, dict) and "id" in m else m for m in rows]
    return sorted(i for i in ids if isinstance(i, str))


def check(base_url, key, model, saved_key="", saved_base=""):
    """The wizard's Test button. Makes one tiny chat call. Returns {'model', 'tools', 'models_listed'}.
    Raises BrainError with a plain message if anything is wrong. Saves nothing."""
    url = normalize_base_url(base_url)
    key = (key or "").strip()
    if not key and saved_key and url == saved_base:   # never send a saved key to a different address
        key = saved_key
    if not key and not _is_private_host(host_of(url)):
        raise BrainError("Paste the API key first. (A key can be left empty only for a machine on your own network.)")
    model = (model or "").strip()
    if not model:
        ids = list_models(url, key)
        hint = f" The provider lists models like: {', '.join(ids[:MODEL_HINTS])}." if ids else ""
        raise BrainError("Type the model name the provider gave you." + hint)
    brain = CustomApi(key, model, url)
    reply, tools_ok = brain.ping()
    if not reply:
        raise BrainError(f"{host_of(url)} answered with an empty reply. Check the model name.")
    return {"model": model, "tools": tools_ok, "base_url": url, "key": key}
