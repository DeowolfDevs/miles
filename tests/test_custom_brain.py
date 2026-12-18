"""The "Other (OpenAI-compatible)" brain, tested against a small fake provider on localhost.
Standard library only; nothing leaves this computer.

Run: python -m unittest discover -s tests
"""

import contextlib
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import assistant as assistant_mod  # noqa: E402
from miles import brains, config, db, server  # noqa: E402
from miles.brains import custom_api, openai_api  # noqa: E402
from miles.brains.base import BrainError  # noqa: E402

KEY = "sk-test-SECRET-1234567890"


class FakeProvider(ThreadingHTTPServer):
    """Speaks the OpenAI chat format. full=True also has /models, tools, photos and /audio/transcriptions.
    full=False is the bare kind: no /models, no audio, and it refuses tools, photos and JSON mode."""

    daemon_threads = True

    def __init__(self, full=True, key=KEY, html=False):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.full, self.key, self.html, self.seen = full, key, html, []
        self.tool_script = []   # full mode: replies to hand out in order instead of plain text
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_address[1]}/v1"

    def stop(self):
        self.shutdown()
        self.server_close()


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _err(self, status, message):
        self._send(status, {"error": {"message": message, "type": "invalid_request_error"}})

    def _handle(self, method):
        srv = self.server
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        srv.seen.append({"method": method, "path": self.path, "auth": self.headers.get("Authorization"),
                         "raw": raw})
        if srv.html:
            return self._send(200, b"<html><body>Welcome to my website</body></html>", "text/html")
        if srv.key and self.headers.get("Authorization") != f"Bearer {srv.key}":
            return self._err(401, "Incorrect API key provided")
        path = self.path.split("?")[0]
        if path == "/v1/models" and method == "GET":
            if not srv.full:
                return self._err(404, "no such route")
            return self._send(200, {"data": [{"id": "model-b"}, {"id": "model-a"}]})
        if path == "/v1/audio/transcriptions":
            if not srv.full:
                return self._err(404, "no such route")
            return self._send(200, {"text": " hello from the fake "})
        if path == "/v1/chat/completions" and method == "POST":
            return self._chat(json.loads(raw))
        return self._err(404, "no such route")

    def _chat(self, body):
        srv = self.server
        if body.get("model") != "good-model":
            return self._err(404, f"The model `{body.get('model')}` does not exist")
        flat = json.dumps(body["messages"])
        if not srv.full:
            if "tools" in body:
                return self._err(400, "tools are not supported by this model")
            if "image_url" in flat:
                return self._err(400, "image input is not supported by this model")
            if "response_format" in body:
                return self._err(400, "response_format is not supported")
        if srv.tool_script:
            return self._send(200, srv.tool_script.pop(0))
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": "READY"}}]})

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")


def fresh():
    db.reset_for_tests()
    shutil.rmtree(HOME, ignore_errors=True)
    os.makedirs(HOME, exist_ok=True)
    config.update(timezone="America/New_York", owner_name="Alex")
    custom_api.forget_limits()


class ProviderCase(unittest.TestCase):
    def setUp(self):
        fresh()
        self.addCleanup(custom_api.forget_limits)

    def provider(self, **kw):
        p = FakeProvider(**kw)
        self.addCleanup(p.stop)
        return p

    def brain(self, p, model="good-model", key=KEY):
        return custom_api.CustomApi(key, model, p.url)


class AddressTests(unittest.TestCase):
    def test_cleans_up_what_people_type(self):
        n = custom_api.normalize_base_url
        self.assertEqual(n("  https://openrouter.ai/api/v1/  "), "https://openrouter.ai/api/v1")
        self.assertEqual(n("https://api.groq.com/openai/v1///"), "https://api.groq.com/openai/v1")
        self.assertEqual(n("https://host.example/v1/chat/completions"), "https://host.example/v1")
        self.assertEqual(n("HTTPS://Host.Example/v1"), "https://Host.Example/v1")

    def test_only_http_and_https(self):
        for bad in ("", "openrouter.ai/api/v1", "ftp://x.example/v1", "file:///etc/passwd", "javascript:alert(1)"):
            with self.assertRaises(BrainError, msg=bad):
                custom_api.normalize_base_url(bad)

    def test_no_secrets_or_odd_parts_in_the_address(self):
        for bad in ("https://user:pass@host.example/v1", "https://host.example/v1?key=abc", "https://host.example/v1#x",
                    "https:///v1", "https://host.example:notaport/v1"):
            with self.assertRaises(BrainError, msg=bad):
                custom_api.normalize_base_url(bad)

    def test_http_only_on_your_own_network(self):
        n = custom_api.normalize_base_url
        for ok in ("http://localhost:11434/v1", "http://127.0.0.1:8080/v1", "http://192.168.1.20:1234/v1",
                   "http://10.0.0.5/v1", "http://[::1]:11434/v1", "http://ollama:11434/v1", "http://box.local/v1"):
            self.assertTrue(n(ok).startswith("http://"), ok)
        for bad in ("http://openrouter.ai/api/v1", "http://8.8.8.8/v1", "http://api.example.com/v1"):
            with self.assertRaises(BrainError, msg=bad) as cm:
                n(bad)
            self.assertIn("https://", str(cm.exception))

    def test_openai_itself_is_unchanged(self):
        self.assertEqual(openai_api.URL, "https://api.openai.com/v1")
        seen = {}

        def post(url, body, **kw):
            seen.update(url=url, auth=kw["headers"]["Authorization"])
            return {"choices": [{"message": {"content": "hi"}}]}
        with mock.patch("miles.net.post_json", post):
            openai_api.OpenAiApi("k", "m").reply([], "hello")
        self.assertEqual(seen["url"], "https://api.openai.com/v1/chat/completions")
        self.assertEqual(seen["auth"], "Bearer k")


class TestButtonTests(ProviderCase):
    def test_full_provider_works(self):
        p = self.provider()
        r = custom_api.check(p.url + "/", KEY, "good-model")
        self.assertEqual((r["model"], r["tools"], r["base_url"]), ("good-model", True, p.url))
        chat = [s for s in p.seen if s["path"].endswith("/chat/completions")]
        self.assertEqual(len(chat), 1)                      # one tiny call
        self.assertEqual(chat[0]["auth"], f"Bearer {KEY}")

    def test_bare_provider_works_but_says_no_tools(self):
        p = self.provider(full=False)
        r = custom_api.check(p.url, KEY, "good-model")
        self.assertFalse(r["tools"])
        self.assertEqual([s["path"] for s in p.seen if s["method"] == "GET"], [])   # never needed /models

    def test_typed_model_accepted_when_provider_has_no_models_endpoint(self):
        p = self.provider(full=False)
        self.assertIsNone(custom_api.list_models(p.url, KEY))      # 404: None, not an exception
        self.assertEqual(custom_api.check(p.url, KEY, "good-model")["model"], "good-model")

    def test_empty_model_name_gets_a_hint_when_models_exist(self):
        p = self.provider()
        with self.assertRaises(BrainError) as cm:
            custom_api.check(p.url, KEY, "")
        self.assertIn("model-a, model-b", str(cm.exception))
        p2 = self.provider(full=False)
        with self.assertRaises(BrainError) as cm:
            custom_api.check(p2.url, KEY, "")
        self.assertIn("Type the model name", str(cm.exception))

    def test_clear_errors(self):
        p = self.provider()
        with self.assertRaises(BrainError) as cm:
            custom_api.check(p.url, "wrong-key", "good-model")
        self.assertIn("rejected the API key", str(cm.exception))
        self.assertNotIn("wrong-key", str(cm.exception))
        with self.assertRaises(BrainError) as cm:
            custom_api.check(p.url, KEY, "typo-model")
        self.assertIn("model name is spelled exactly right", str(cm.exception))
        self.assertIn("typo-model", str(cm.exception))      # the provider's own words are shown
        p.stop()
        with self.assertRaises(BrainError) as cm:
            custom_api.check(p.url, KEY, "good-model")
        self.assertIn("Couldn't reach 127.0.0.1", str(cm.exception))
        self.assertNotIn(KEY, str(cm.exception))

    def test_a_web_page_instead_of_an_api(self):
        p = self.provider(html=True)
        with self.assertRaises(BrainError) as cm:
            custom_api.check(p.url, KEY, "good-model")
        self.assertIn("OpenAI format", str(cm.exception))

    def test_key_needed_unless_on_your_own_network(self):
        with self.assertRaises(BrainError) as cm:
            custom_api.check("https://api.example.com/v1", "", "m")
        self.assertIn("Paste the API key", str(cm.exception))
        p = self.provider(key="")                           # a local Ollama has no key
        self.assertEqual(custom_api.check(p.url, "", "good-model")["model"], "good-model")
        self.assertIsNone([s for s in p.seen if s["path"].endswith("/chat/completions")][0]["auth"])

    def test_saved_key_is_never_sent_to_a_different_address(self):
        a, b = self.provider(), self.provider(key="")
        custom_api.check(a.url, "", "good-model", saved_key=KEY, saved_base=a.url)
        self.assertEqual(a.seen[-1]["auth"], f"Bearer {KEY}")
        custom_api.check(b.url, "", "good-model", saved_key=KEY, saved_base=a.url)
        self.assertIsNone(b.seen[-1]["auth"])


class ChatTests(ProviderCase):
    def test_tool_calling_loop(self):
        p = self.provider()
        p.tool_script = [
            {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "list_reminders", "arguments": "{}"}}]}}]},
            {"choices": [{"message": {"content": "Nothing scheduled."}}]}]
        self.assertEqual(self.brain(p).reply([], "reminders?"), "Nothing scheduled.")
        sent = [json.loads(s["raw"]) for s in p.seen if s["path"].endswith("/chat/completions")]
        self.assertEqual(sent[1]["messages"][-1]["role"], "tool")
        self.assertIn("tools", sent[0])

    def test_provider_without_tools_gets_a_plain_answer_and_a_note(self):
        p = self.provider(full=False)
        out = self.brain(p).reply([], "hello")
        self.assertIn("READY", out)
        self.assertIn("doesn't support tools", out)
        posts = [json.loads(s["raw"]) for s in p.seen if s["path"].endswith("/chat/completions")]
        self.assertIn("tools", posts[0])
        self.assertNotIn("tools", posts[1])
        self.assertIn("no tools in this chat", posts[1]["messages"][0]["content"])
        before = len(p.seen)
        self.brain(p).reply([], "again")                    # remembered: no second failed attempt
        self.assertEqual(len(p.seen) - before, 1)

    def test_json_mode_refused_then_retried_plain(self):
        p = self.provider(full=False)
        self.assertEqual(self.brain(p).ask("give me json"), "READY")

    def test_photo_refused_is_a_readable_message(self):
        p = self.provider(full=False)
        with self.assertRaises(BrainError) as cm:
            self.brain(p).see(b"\xff\xd8jpeg", "image/jpeg", "what is this")
        self.assertIn("can't read pictures", str(cm.exception))
        self.assertFalse(custom_api.can_see(p.url, "good-model"))

    def test_photo_works_on_a_full_provider(self):
        p = self.provider()
        self.assertEqual(self.brain(p).see(b"\xff\xd8jpeg", "image/jpeg", "what is this"), "READY")

    def test_no_model_name_is_a_message_not_a_crash(self):
        p = self.provider()
        with self.assertRaises(BrainError) as cm:
            self.brain(p, model="").reply([], "hi")
        self.assertIn("No model name", str(cm.exception))

    def test_unexpected_answer_shape(self):
        p = self.provider()
        p.tool_script = [{"id": "x", "object": "something else"}]
        with self.assertRaises(BrainError) as cm:
            self.brain(p).reply([], "hi")
        self.assertIn("not in the OpenAI chat format", str(cm.exception))


class VoiceTests(ProviderCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: config.update(brain={"type": ""}))

    def test_provider_with_audio_endpoint(self):
        p = self.provider()
        self.assertEqual(self.brain(p).transcribe(b"OGG"), "hello from the fake")

    def test_provider_without_audio_points_to_groq(self):
        p = self.provider(full=False)
        for _ in range(2):
            with self.assertRaises(BrainError) as cm:
                self.brain(p).transcribe(b"OGG")
            self.assertIn("Groq", str(cm.exception))
        self.assertEqual(len([s for s in p.seen if "audio" in s["path"]]), 1)   # asked once, then remembered
        self.assertFalse(custom_api.can_hear(p.url))

    def test_groq_key_wins_over_the_provider(self):
        p = self.provider(full=False)
        brains.check_custom(p.url, KEY, "good-model")
        config.update(brain={"type": "custom"})
        self.assertEqual(brains.voice_source(), "Your AI provider (if it supports it)")
        config.set_secret("groq_key", "gq")
        self.assertIsInstance(brains.transcriber(), brains.groq.GroqVoice)
        self.assertEqual(brains.voice_source(), "Groq")

    def test_voice_note_never_crashes_the_bot(self):
        p = self.provider(full=False)
        brains.check_custom(p.url, KEY, "good-model")
        config.update(brain={"type": "custom"})
        a = assistant_mod.Assistant()
        a.tg = mock.Mock()
        a.tg.download.return_value = b"OGG"
        said = []
        a.say = lambda chat, text: said.append(text)
        self.assertEqual(a._transcribe(1, {"file_id": "f"}), "")
        self.assertTrue(any("Groq" in s for s in said), said)

    def test_photo_falls_back_to_another_saved_key(self):
        p = self.provider(full=False)
        brains.check_custom(p.url, KEY, "good-model")
        config.update(brain={"type": "custom"})
        self.assertEqual(brains.eyes().type, "custom")
        with self.assertRaises(BrainError):
            brains.eyes().see(b"x", "image/jpeg", "?")
        self.assertIsNone(brains.eyes())                    # custom gave up on photos, nothing else saved
        config.set_secret("gemini_key", "g")
        self.assertEqual(brains.eyes().type, "gemini")


class SetupTests(ProviderCase):
    def test_saves_only_after_a_working_test(self):
        p = self.provider()
        with self.assertRaises(BrainError):
            brains.check_custom(p.url, "wrong", "good-model")
        self.assertEqual(config.secret("custom_key"), "")
        self.assertEqual(config.load()["custom"]["base_url"], "")
        r = brains.check_custom(p.url + "/", KEY, "good-model")
        self.assertTrue(r["tools"])
        self.assertNotIn("key", r)
        self.assertEqual(config.secret("custom_key"), KEY)
        self.assertEqual(config.load()["custom"]["base_url"], p.url)
        self.assertEqual(config.load()["models"]["custom"], "good-model")
        with open(config.paths.config_file(), encoding="utf-8") as f:
            self.assertNotIn(KEY, f.read())                 # key only in secrets.json
        if os.name != "nt":
            self.assertEqual(os.stat(config.paths.secrets_file()).st_mode & 0o777, 0o600)

    def test_page_routes_and_no_key_leaks(self):
        p = self.provider()
        r = server.route(None, "/api/brain/custom", {"base_url": p.url, "key": KEY, "model": "good-model"})
        self.assertEqual((r["ok"], r["model"]), (True, "good-model"))
        self.assertEqual(config.load()["brain"]["type"], "custom")
        self.assertEqual(brains.make().label, "Other (OpenAI-compatible)")
        shown = json.dumps(server._safe_config(config.load()))
        self.assertNotIn(KEY, shown)
        self.assertEqual(json.loads(shown)["custom"]["base_url"], p.url)
        choice = [c for c in brains.CHOICES if c["type"] == "custom"][0]
        self.assertIn("calendar, bills, receipts and email", choice["privacy"])
        self.assertIn("tools", choice["limits"])

    def test_cannot_switch_to_it_before_it_is_set_up(self):
        self.assertFalse(server.route(None, "/api/brain/use", {"type": "custom"})["ok"])
        with self.assertRaises(BrainError):
            brains.make("custom")

    def test_hand_edited_bad_address_is_refused(self):
        config.update(custom={"base_url": "http://api.example.com/v1"}, brain={"type": "custom"})
        with self.assertRaises(BrainError):
            brains.make()
        self.assertIsNone(brains.eyes())


class DoctorTests(ProviderCase):
    def run_doctor(self):
        from miles import __main__ as cli
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.cmd_doctor(None)
        return out.getvalue()

    def test_reports_address_and_result_never_the_key(self):
        p = self.provider()
        brains.check_custom(p.url, KEY, "good-model")
        config.update(brain={"type": "custom"})
        text = self.run_doctor()
        self.assertIn(f"Brain: Other (OpenAI-compatible) at {p.url}, model good-model", text)
        self.assertIn(f"✓ Test call to {p.url} worked", text)
        self.assertNotIn(KEY, text)

    def test_reports_a_failing_provider(self):
        p = self.provider()
        brains.check_custom(p.url, KEY, "good-model")
        config.update(brain={"type": "custom"})
        config.set_secret("custom_key", "now-wrong")
        text = self.run_doctor()
        self.assertIn(f"✗ Test call to {p.url} worked", text)
        self.assertIn("rejected the API key", text)
        self.assertNotIn("now-wrong", text)


if __name__ == "__main__":
    unittest.main()
