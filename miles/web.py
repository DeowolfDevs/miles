"""Web search, page reading and weather.

Free search sites block automated use, so search goes through whichever AI
provider key the owner has: Google Search via Gemini (free tier included),
Claude's web search, or OpenAI's. CLI brains bring their own search.
"""

import html
import re

from . import config, net

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def search(query: str) -> str:
    s = config.secrets()
    models = config.load().get("models", {})
    errors = []
    if s.get("gemini_key"):
        try:
            return _gemini_search(query, s["gemini_key"], models.get("gemini") or "gemini-flash-latest")
        except Exception as e:  # fall through to the next provider
            errors.append("Gemini: " + ("the free plan doesn't include Google Search"
                                        if isinstance(e, net.HttpError) and e.status == 429 else str(e)[:120]))
    if s.get("anthropic_key"):
        try:
            return _anthropic_search(query, s["anthropic_key"], models.get("anthropic") or "claude-sonnet-4-5")
        except Exception as e:
            errors.append(f"Claude: {str(e)[:120]}")
    if s.get("openai_key"):
        try:
            return _openai_search(query, s["openai_key"], models.get("openai") or "gpt-4.1-mini")
        except Exception as e:
            errors.append(f"OpenAI: {str(e)[:120]}")
    backup = _keyless_search(query)
    note = ("Live web search isn't available right now" + (f" ({'; '.join(errors)})" if errors else "")
            + ". Tell the owner you couldn't search the live web, so anything recent may be missing.")
    if backup:
        return note + "\n\nBackground from Wikipedia / DuckDuckGo:\n" + backup
    return note


def _keyless_search(query):
    """Free official APIs that need no key: facts and background, not breaking news."""
    out = []
    try:
        r = net.get_json("https://api.duckduckgo.com/?" + net.qs({"q": query, "format": "json", "no_html": 1,
                                                                   "skip_disambig": 1}), timeout=15)
        if r.get("AbstractText"):
            out.append(f"{r.get('Heading', '')}: {r['AbstractText']}\n  {r.get('AbstractURL', '')}")
        elif r.get("Answer"):
            out.append(str(r["Answer"]))
    except Exception:
        pass
    try:
        r = net.get_json("https://en.wikipedia.org/w/api.php?" + net.qs(
            {"action": "query", "list": "search", "srsearch": query, "format": "json", "srlimit": 3}), timeout=15)
        for hit in r.get("query", {}).get("search", []):
            snippet = html.unescape(re.sub(r"<[^>]+>", "", hit.get("snippet", "")))
            url = "https://en.wikipedia.org/wiki/" + hit["title"].replace(" ", "_")
            out.append(f"{hit['title']}: {snippet}…\n  {url}")
    except Exception:
        pass
    return "\n".join(out)


def _gemini_search(query, key, model):
    body = {"contents": [{"role": "user", "parts": [{"text": query}]}],
            "tools": [{"google_search": {}}]}
    r = net.post_json(GEMINI_URL.format(model=model), body, headers={"x-goog-api-key": key}, timeout=60)
    cand = (r.get("candidates") or [{}])[0]
    text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
    chunks = cand.get("groundingMetadata", {}).get("groundingChunks", [])
    sources = [f"- {c['web'].get('title', '')}: {c['web'].get('uri', '')}" for c in chunks if c.get("web")]
    return text.strip() + ("\n\nSources:\n" + "\n".join(sources[:6]) if sources else "")


def _anthropic_search(query, key, model):
    body = {"model": model, "max_tokens": 1500,
            "messages": [{"role": "user", "content": query}],
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 3}]}
    r = net.post_json("https://api.anthropic.com/v1/messages", body, timeout=90,
                      headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    text, sources = [], []
    for b in r.get("content", []):
        if b.get("type") == "text":
            text.append(b.get("text", ""))
            for c in b.get("citations") or []:
                if c.get("url") and c["url"] not in sources:
                    sources.append(c["url"])
    return "".join(text).strip() + ("\n\nSources:\n" + "\n".join(f"- {u}" for u in sources[:6]) if sources else "")


def _openai_search(query, key, model):
    body = {"model": model, "input": query, "tools": [{"type": "web_search"}]}
    r = net.post_json("https://api.openai.com/v1/responses", body, timeout=90,
                      headers={"Authorization": f"Bearer {key}"})
    out = []
    for item in r.get("output", []):
        for c in item.get("content", []) or []:
            if c.get("type") == "output_text":
                out.append(c.get("text", ""))
    return "".join(out).strip() or "No results."


def _public_address(host):
    """True only if every address the host resolves to is on the public internet."""
    import ipaddress
    import socket
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                or ip.is_reserved or ip.is_unspecified or not ip.is_global):
            return False
    return True


def _check_url(url):
    import urllib.parse
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError("Only http(s) links can be read.")
    if not _public_address(u.hostname):
        raise ValueError("That link points at this computer or the home network, which I'm not allowed to open.")


def fetch(url: str, limit=8000) -> str:
    """Read a public web page. Links to this computer or the local network are refused,
    including when a public page redirects there."""
    import urllib.request

    class Guard(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            _check_url(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    try:
        _check_url(url)
    except ValueError as e:
        return str(e)
    opener = urllib.request.build_opener(Guard, urllib.request.HTTPSHandler(context=net._context()))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; Miles-Assistant)"})
    try:
        with opener.open(req, timeout=30) as resp:
            ctype = resp.headers.get("Content-Type", "")
            content = resp.read(2_000_000)
    except ValueError as e:
        return str(e)
    text = content.decode("utf-8", errors="replace")
    if "html" in ctype or "<html" in text[:500].lower():
        text = re.sub(r"(?is)<(script|style|noscript|svg|head).*?</\1>", " ", text)
        text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h\d>|</li>", "\n", text)
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text[:limit] + ("\n…(cut)" if len(text) > limit else "")


WEATHER_CODES = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
                 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
                 65: "heavy rain", 66: "freezing rain", 67: "freezing rain", 71: "light snow", 73: "snow",
                 75: "heavy snow", 77: "snow grains", 80: "showers", 81: "showers", 82: "heavy showers",
                 85: "snow showers", 86: "snow showers", 95: "thunderstorms", 96: "thunderstorms with hail",
                 99: "thunderstorms with hail"}


def geocode(place):
    r = net.get_json("https://geocoding-api.open-meteo.com/v1/search?" + net.qs({"name": place, "count": 1}))
    res = (r.get("results") or [None])[0]
    if not res:
        return None
    label = ", ".join(x for x in (res.get("name"), res.get("admin1"), res.get("country_code")) if x)
    return {"name": label, "lat": res["latitude"], "lon": res["longitude"], "timezone": res.get("timezone")}


def weather(place=None, days=3) -> str:
    cfg = config.load()
    loc = cfg.get("location") or {}
    if place:
        loc = geocode(place)
        if not loc:
            return f"I couldn't find a place called {place}."
    if loc.get("lat") is None:
        return "I don't know where you are yet. Tell me your city."
    imperial = (cfg.get("units") or "imperial") == "imperial"
    params = {"latitude": loc["lat"], "longitude": loc["lon"], "timezone": "auto", "forecast_days": days,
              "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
              "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
              "temperature_unit": "fahrenheit" if imperial else "celsius",
              "wind_speed_unit": "mph" if imperial else "kmh"}
    r = net.get_json("https://api.open-meteo.com/v1/forecast?" + net.qs(params))
    u = "°F" if imperial else "°C"
    cur = r.get("current", {})
    lines = [f"{loc.get('name') or 'Here'}: now {round(cur.get('temperature_2m', 0))}{u} "
             f"(feels {round(cur.get('apparent_temperature', 0))}{u}), "
             f"{WEATHER_CODES.get(cur.get('weather_code'), 'mixed')}"]
    d = r.get("daily", {})
    for i, day in enumerate(d.get("time", [])):
        lines.append(f"{day}: {WEATHER_CODES.get(d['weather_code'][i], 'mixed')}, "
                     f"{round(d['temperature_2m_min'][i])}–{round(d['temperature_2m_max'][i])}{u}, "
                     f"{d['precipitation_probability_max'][i]}% rain")
    return "\n".join(lines)
