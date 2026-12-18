"""Choosing and checking brains."""

from .. import config
from .base import Brain, BrainError
from . import anthropic_api, cli, custom_api, gemini_api, groq, openai_api

# What the setup page offers, in order. key: which secret it needs.
CHOICES = [
    {"type": "gemini", "name": "Gemini — free (limited abilities)", "key": "gemini_key", "recommended": True,
     "group": "Free",
     "blurb": "Free with any Google account. Get a key in one click, paste it here. No live web search. "
              "Turning on billing for the same key makes it a private, paid plan (higher limits, emails not used by Google).",
     "key_url": "https://aistudio.google.com/apikey"},
    {"type": "claude_code", "name": "Claude — my Pro/Max subscription", "key": None,
     "group": "Use a subscription you pay for (sign in, no key)",
     "blurb": "Uses your Claude subscription through Claude Code. Needs Claude Code installed and signed in.",
     "install": {"win": 'powershell -c "irm https://claude.ai/install.ps1 | iex"',
                 "unix": "curl -fsSL https://claude.ai/install.sh | bash"}},
    {"type": "anthropic", "name": "Claude — API key", "key": "anthropic_key",
     "group": "Pay as you go (API key)",
     "blurb": "Pay per use. Create a key at console.anthropic.com.",
     "key_url": "https://console.anthropic.com/settings/keys"},
    {"type": "openai", "name": "OpenAI — API key", "key": "openai_key",
     "group": "Pay as you go (API key)",
     "blurb": "Pay per use. Create a key at platform.openai.com.",
     "key_url": "https://platform.openai.com/api-keys"},
    {"type": "custom", "name": custom_api.LABEL, "key": "custom_key",
     "group": "Pay as you go (API key)", "custom": True,
     "blurb": "OpenRouter, Groq, Together, Alibaba, a local Ollama or any other provider that works like OpenAI. "
              "You type its address, key and model name.",
     "privacy": custom_api.PRIVACY_NOTE, "limits": custom_api.LIMITS_NOTE,
     "examples": custom_api.EXAMPLES},
]

# Not offered on the setup page yet: Gemini CLI hasn't been tested end to end (see brains/cli.py).
HIDDEN_CHOICES = [
    {"type": "gemini_cli", "name": "Gemini — Google sign-in (advanced)", "key": None,
     "blurb": "Uses Gemini CLI signed in with your Google account. Needs Node.js and Gemini CLI.",
     "install": {"win": "npm install -g @google/gemini-cli", "unix": "npm install -g @google/gemini-cli"}},
]

PICKERS = {"gemini": gemini_api.pick_model, "anthropic": anthropic_api.pick_model, "openai": openai_api.pick_model}
SECRET_FOR = {"gemini": "gemini_key", "anthropic": "anthropic_key", "openai": "openai_key"}


def make(brain_type=None):
    cfg = config.load()
    t = brain_type or cfg["brain"].get("type")
    models = cfg.get("models", {})
    s = config.secrets()
    if t == "gemini":
        return gemini_api.GeminiApi(s.get("gemini_key", ""), models.get("gemini"))
    if t == "anthropic":
        return anthropic_api.AnthropicApi(s.get("anthropic_key", ""), models.get("anthropic"))
    if t == "openai":
        return openai_api.OpenAiApi(s.get("openai_key", ""), models.get("openai"))
    if t == "custom":
        base = (cfg.get("custom") or {}).get("base_url", "")
        if not base:
            raise BrainError("The other AI provider isn't set up yet. Open Miles's settings page and enter its address.")
        return custom_api.CustomApi(s.get("custom_key", ""), models.get("custom"), base)
    if t == "claude_code":
        return cli.ClaudeCode(models.get("claude_code", ""))
    if t == "gemini_cli":
        return cli.GeminiCli(models.get("gemini_cli", ""))
    raise BrainError("No brain is chosen yet. Open Miles's settings page to pick one.")


def check_key(provider, key):
    """Validate a key, save it and the chosen model. Returns the model name."""
    model = PICKERS[provider](key.strip())
    config.set_secret(SECRET_FOR[provider], key.strip())
    config.update(models={provider: model})
    return model


def check_custom(base_url, key, model):
    """Test an OpenAI-compatible provider with one tiny chat call; only a working setup is saved.
    Returns {'model', 'tools', 'base_url'}."""
    saved = (config.load().get("custom") or {}).get("base_url", "")
    r = custom_api.check(base_url, key, model, config.secret("custom_key"), saved)
    config.set_secret("custom_key", r.pop("key"))
    config.update(custom={"base_url": r["base_url"]}, models={"custom": r["model"]})
    custom_api.forget_limits()
    return r


def check_cli(brain_type):
    """Is the CLI installed and signed in? Returns (ok, message)."""
    b = make(brain_type)
    if not b.bin:
        return False, "not installed"
    try:
        out = b.reply([], "Reply with exactly the word READY.")
    except BrainError as e:
        return False, str(e)
    return ("READY" in out.upper()), out[:200]


def check_voice_key(key):
    groq.check_key(key.strip())
    config.set_secret("groq_key", key.strip())


def voice_source():
    t = transcriber()
    return "" if t is None else getattr(t, "voice_name", "") or getattr(t, "label", "").split(" ")[0]


def eyes():
    """Something that can read a photo (receipt, school flyer, bill), or None.
    The chosen brain is used when it can see; otherwise any saved key."""
    cfg = config.load()
    s = config.secrets()
    models = cfg.get("models", {})
    makers = {"gemini": lambda: gemini_api.GeminiApi(s["gemini_key"], models.get("gemini")),
              "openai": lambda: openai_api.OpenAiApi(s["openai_key"], models.get("openai")),
              "anthropic": lambda: anthropic_api.AnthropicApi(s["anthropic_key"], models.get("anthropic"))}
    base = (cfg.get("custom") or {}).get("base_url", "")
    order = [cfg["brain"].get("type")] + ["gemini", "openai", "anthropic"]
    for t in order:
        if t == "custom":   # skipped once it has refused a photo, so a saved Gemini/OpenAI key can take over
            if base and custom_api.can_see(base, models.get("custom") or ""):
                try:
                    return custom_api.CustomApi(s.get("custom_key", ""), models.get("custom"), base)
                except BrainError:
                    continue
        elif t in makers and s.get(SECRET_FOR[t]):
            return makers[t]()
    return None


def transcriber():
    """Something that can turn a voice note into text, or None."""
    s = config.secrets()
    models = config.load().get("models", {})
    if s.get("groq_key"):
        return groq.GroqVoice(s["groq_key"])
    if s.get("gemini_key"):
        return gemini_api.GeminiApi(s["gemini_key"], models.get("gemini"))
    if s.get("openai_key"):
        return openai_api.OpenAiApi(s["openai_key"], models.get("openai"))
    cfg = config.load()
    base = (cfg.get("custom") or {}).get("base_url", "")
    if cfg["brain"].get("type") == "custom" and base and custom_api.can_hear(base):
        try:   # last resort: some providers do offer /audio/transcriptions; if not, the chat message says Groq
            return custom_api.CustomApi(s.get("custom_key", ""), models.get("custom"), base)
        except BrainError:
            return None
    return None


__all__ = ["Brain", "BrainError", "CHOICES", "make", "check_key", "check_custom", "check_cli", "check_voice_key", "transcriber",
           "voice_source", "eyes"]
