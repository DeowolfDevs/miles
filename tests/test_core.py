"""Core tests. No network: brains and Telegram are faked.

Run: python -m unittest discover -s tests
"""

import json
import os
import shutil
import tempfile
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

HOME = tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import bills, cal, clock, config, db, expenses, family, lists, notes, people, tools  # noqa: E402
from miles import assistant as assistant_mod  # noqa: E402
from miles.brains import gemini_api, anthropic_api, openai_api  # noqa: E402


def fresh():
    db.reset_for_tests()
    shutil.rmtree(HOME, ignore_errors=True)
    os.makedirs(HOME, exist_ok=True)
    config.update(timezone="America/New_York", owner_name="Alex")


class PeopleTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_parse_formats(self):
        self.assertEqual(people.parse_date("1974-03-14"), (1974, 3, 14))
        self.assertEqual(people.parse_date("03-14"), (None, 3, 14))
        self.assertEqual(people.parse_date("3/14/1974"), (1974, 3, 14))
        self.assertEqual(people.parse_date("March 14"), (None, 3, 14))
        self.assertEqual(people.parse_date("Mar 14th, 1974"), (1974, 3, 14))
        self.assertEqual(people.parse_date("02-29"), (None, 2, 29))
        self.assertIsNone(people.parse_date("02-30"))
        self.assertIsNone(people.parse_date("someday"))

    def test_upcoming_and_leap_day(self):
        people.add_date("Maya", "Birthday", "1990-10-26")
        people.add_date("Leap Kid", "Birthday", "2004-02-29")
        rows = people.upcoming(date(2026, 10, 19), 7)
        self.assertEqual(len(rows), 1)
        self.assertIn("Maya's birthday (turns 36) — in 7 days", people.describe(rows[0]))
        rows = people.upcoming(date(2027, 2, 27), 3)
        self.assertEqual(rows[0]["when"], date(2027, 2, 28))

    def test_section_append_keeps_other_text(self):
        p = notes.person_path("Ann")
        p.write_text("# Ann\n\nLikes tea.\n\n## Dates\n- Birthday: 05-01\n\n## Notes\n- x\n", encoding="utf-8")
        people.add_date("Ann", "Anniversary", "06-02")
        text = p.read_text(encoding="utf-8")
        self.assertIn("- Birthday: 05-01\n- Anniversary: 06-02\n\n## Notes", text)


class ReminderTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_set_list_cancel(self):
        when = (clock.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        self.assertIn("Reminder #1 set", tools.call("set_reminder", {"text": "Call Mom", "when": when}))
        self.assertIn("Call Mom", tools.call("list_reminders", {}))
        self.assertIn("cancelled", tools.call("cancel_reminder", {"id": 1}))
        self.assertIn("No reminders", tools.call("list_reminders", {}))

    def test_rejects_past_and_garbage(self):
        self.assertIn("already passed", tools.call("set_reminder", {"text": "x", "when": "2020-01-01T09:00"}))
        self.assertIn("isn't a date-time", tools.call("set_reminder", {"text": "x", "when": "soonish"}))

    def test_repeat_math(self):
        tz = clock.tz()
        start = datetime(2026, 1, 31, 9, 0, tzinfo=tz)
        nxt = clock.next_after(start, "monthly", datetime(2026, 2, 1, tzinfo=tz))
        self.assertEqual((nxt.month, nxt.day), (2, 28))
        fri = datetime(2026, 10, 23, 8, 0, tzinfo=tz)   # a Friday
        nxt = clock.next_after(fri, "weekdays", fri)
        self.assertEqual(nxt.weekday(), 0)
        # daylight saving: 8:00 stays 8:00 local across Nov 1 2026
        d = datetime(2026, 10, 31, 8, 0, tzinfo=tz)
        nxt = clock.next_after(d, "daily", d)
        self.assertEqual((nxt.day, nxt.hour), (1, 8))

    def test_dst_policy(self):
        tz = clock.tz()
        # spring forward: 2:30 doesn't exist on 2026-03-08 in New York -> moves to 3:30
        gap = clock.parse_local("2026-03-08T02:30")
        self.assertEqual(datetime.fromtimestamp(gap.timestamp(), tz).strftime("%H:%M"), "03:30")
        # fall back: 1:30 happens twice on 2026-11-01 -> the first one (still daylight time)
        twice = clock.parse_local("2026-11-01T01:30")
        self.assertEqual(datetime.fromtimestamp(twice.timestamp(), tz).utcoffset(), timedelta(hours=-4))


def _assistant(send_ok=True):
    a = assistant_mod.Assistant()
    a.tg = mock.Mock()
    a.sent = []

    def send(chat, text):
        if not send_ok:
            raise OSError("network down")
        a.sent.append(text)
    a.tg.send.side_effect = send
    return a


class DeliveryTests(unittest.TestCase):
    """Review finding: a failed send must never lose a reminder or notice."""

    def setUp(self):
        fresh()
        family.add(1, "Alex", "driver")
        config.update(briefing={"enabled": False}, people={"time": "23:59"}, bills={"time": "23:59"})

    def _add(self, repeat="none", action="remind", text="Stretch"):
        past = clock.now() - timedelta(minutes=1)
        db.execute("INSERT INTO reminders (created, due, text, action, repeat, local_time) VALUES (?,?,?,?,?,?)",
                   (0, past.timestamp(), text, action, repeat, past.isoformat()))

    def test_fires_once_and_reschedules(self):
        self._add(repeat="daily")
        a = _assistant()
        a.run_due(); a.flush_outbox(); a.run_due(); a.flush_outbox()
        self.assertEqual(a.sent, ["⏰ Stretch"])
        row = db.query("SELECT due, active FROM reminders")[0]
        self.assertTrue(row["active"])
        self.assertGreater(row["due"], clock.now().timestamp())

    def test_failed_send_is_kept_and_retried(self):
        self._add()
        down = _assistant(send_ok=False)
        down.run_due(); down.flush_outbox()
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM outbox")[0]["n"], 1)
        row = db.query("SELECT attempts, next_try FROM outbox")[0]
        self.assertEqual(row["attempts"], 1)
        self.assertGreater(row["next_try"], clock.now().timestamp())
        db.execute("UPDATE outbox SET next_try = 0")
        up = _assistant()
        up.run_due(); up.flush_outbox()
        self.assertEqual(up.sent, ["⏰ Stretch"])
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM outbox")[0]["n"], 0)

    def test_late_message_says_delayed(self):
        db.enqueue("Call Mom")
        db.execute("UPDATE outbox SET created = created - 3600")
        a = _assistant()
        a.flush_outbox()
        self.assertTrue(a.sent[0].startswith("(Delayed"))
        self.assertTrue(a.sent[0].endswith("Call Mom"))

    def test_scheduled_task_runs_at_most_once(self):
        self._add(action="run", text="summarize")
        a = _assistant()
        calls = []
        with mock.patch("miles.brains.make") as make:
            make.return_value.task.side_effect = lambda t: calls.append(t) or "done"
            with mock.patch("threading.Thread") as T:   # run the task inline
                T.side_effect = lambda target, args=(), daemon=None: mock.Mock(start=lambda: target(*args))
                a.run_due(); a.run_due()
        self.assertEqual(calls, ["summarize"])
        self.assertEqual(a.sent, ["done"])

    def test_birthday_notice_survives_outage(self):
        people.add_date("Maya", "Birthday", (clock.now().date() + timedelta(days=7)).strftime("%m-%d"))
        config.update(people={"time": "00:00", "remind_days": [7, 1, 0]})
        down = _assistant(send_ok=False)
        down.run_due(); down.flush_outbox()
        db.execute("UPDATE outbox SET next_try = 0")
        up = _assistant()
        up.run_due(); up.flush_outbox()
        self.assertEqual(len(up.sent), 1)
        self.assertIn("Maya's birthday", up.sent[0])


class PollTests(unittest.TestCase):
    """Review finding: updates must be acknowledged one by one and never replayed."""

    def setUp(self):
        fresh()
        family.add(1, "Alex", "driver")

    def test_ack_before_handling_and_errors_dont_skip(self):
        from miles.telegram import Telegram
        a = assistant_mod.Assistant()
        a.tg = Telegram("t")
        batches = [[{"update_id": 10, "message": {"from": {"id": 1}, "chat": {"id": 1}, "text": "boom"}},
                    {"update_id": 11, "message": {"from": {"id": 1}, "chat": {"id": 1}, "text": "fine"}}]]
        seen, offsets = [], []

        def updates(wait):
            if batches:
                return batches.pop(0)
            a.stop.set()
            return []

        def handle(m):
            offsets.append(db.get("tg_offset"))
            seen.append(m["text"])
            if m["text"] == "boom":
                raise RuntimeError("bad")
        a.tg.updates = updates
        a._handle = handle
        a.say = lambda chat, text: None
        a._poll_loop()
        self.assertEqual(seen, ["boom", "fine"])            # the error didn't skip the next one
        self.assertEqual(offsets, ["11", "12"])             # saved before each was acted on
        self.assertEqual(db.get("tg_offset"), "12")


class ToolTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_notes_roundtrip_and_search(self):
        tools.call("save_note", {"title": "About Me", "content": "- Allergic to penicillin"})
        tools.call("save_note", {"title": "About Me", "content": "- Drives a Ford"})
        text = tools.call("read_note", {"title": "About Me"})
        self.assertIn("penicillin", text)
        self.assertIn("Ford", text)
        self.assertIn("About Me", tools.call("search_notes", {"query": "penicillin"}))

    def test_bad_inputs_dont_crash(self):
        self.assertIn("Unknown tool", tools.call("nope", {}))
        self.assertIn("wrong inputs", tools.call("save_note", {"content": "no title"}))

    def test_cli_brains_skip_builtin_web(self):
        names = {t["name"] for t in tools.available("claude_code")}
        self.assertNotIn("web_search", names)
        self.assertIn("web_search", {t["name"] for t in tools.available("gemini")})


def _fake_post(responses):
    calls = []

    def post(url, body, **kw):
        calls.append(json.loads(json.dumps(body)))
        return responses.pop(0)
    return post, calls


class BrainLoopTests(unittest.TestCase):
    """Each API brain runs a tool, feeds the result back and returns the final text."""

    def setUp(self):
        fresh()

    def test_gemini(self):
        post, calls = _fake_post([
            {"candidates": [{"content": {"role": "model", "parts": [
                {"functionCall": {"name": "add_gift_idea", "args": {"person": "Maya", "idea": "Tea"}}}]}}]},
            {"candidates": [{"content": {"role": "model", "parts": [{"text": "Noted."}]}}]}])
        with mock.patch("miles.net.post_json", post):
            out = gemini_api.GeminiApi("k", "m").reply([], "Maya likes tea")
        self.assertEqual(out, "Noted.")
        resp = calls[1]["contents"][-1]["parts"][0]["functionResponse"]
        self.assertIn("Noted for Maya", resp["response"]["result"])

    def test_anthropic(self):
        post, calls = _fake_post([
            {"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": "t1", "name": "current_time", "input": {}}]},
            {"stop_reason": "end_turn", "content": [{"type": "text", "text": "It's late."}]}])
        with mock.patch("miles.net.post_json", post):
            out = anthropic_api.AnthropicApi("k", "m").reply(
                [{"role": "assistant", "text": "hi"}, {"role": "user", "text": "a"}, {"role": "user", "text": "b"}], "time?")
        self.assertEqual(out, "It's late.")
        self.assertEqual(calls[0]["messages"][0]["role"], "user")     # leading assistant turn dropped
        self.assertEqual(calls[1]["messages"][-1]["content"][0]["tool_use_id"], "t1")

    def test_openai(self):
        post, calls = _fake_post([
            {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "list_reminders", "arguments": "{}"}}]}}]},
            {"choices": [{"message": {"content": "Nothing scheduled."}}]}])
        with mock.patch("miles.net.post_json", post):
            out = openai_api.OpenAiApi("k", "m").reply([], "reminders?")
        self.assertEqual(out, "Nothing scheduled.")
        self.assertEqual(calls[1]["messages"][-1]["role"], "tool")


class VoiceTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_groq_preferred_and_used(self):
        from miles import brains
        self.assertIsNone(brains.transcriber())
        config.set_secret("gemini_key", "g")
        self.assertEqual(brains.voice_source(), "Gemini")
        config.set_secret("groq_key", "q")
        t = brains.transcriber()
        self.assertEqual(brains.voice_source(), "Groq")
        seen = {}

        def fake(method, url, data=None, headers=None, **kw):
            seen.update(url=url, auth=headers["Authorization"], body=data)
            return {"text": " hello there "}
        with mock.patch("miles.net.request", fake):
            self.assertEqual(t.transcribe(b"OGGDATA"), "hello there")
        self.assertTrue(seen["url"].endswith("/openai/v1/audio/transcriptions"))
        self.assertEqual(seen["auth"], "Bearer q")
        self.assertIn(b"whisper-large-v3-turbo", seen["body"])
        self.assertIn(b"OGGDATA", seen["body"])


class PairingTests(unittest.TestCase):
    def test_code_required(self):
        from miles import telegram
        code = telegram.new_pairing_code()
        self.assertEqual(len(code), 6)
        self.assertTrue(telegram._code_in(f"/start {code}", code))
        self.assertTrue(telegram._code_in(code.lower(), code))
        self.assertFalse(telegram._code_in("/start", code))
        self.assertFalse(telegram._code_in("/start setup", code))

    def test_stranger_without_code_is_ignored(self):
        from miles import telegram
        tg = telegram.Telegram("t")
        msgs = [[{"update_id": 1, "message": {"from": {"id": 666}, "chat": {"id": 666}, "text": "/start"}}],
                [{"update_id": 2, "message": {"from": {"id": 7}, "chat": {"id": 7}, "text": "/start ABC234"}}]]
        tg.updates = lambda wait: msgs.pop(0) if msgs else []
        tg.call = lambda *a, **k: []
        user, chat = telegram.wait_for_code(tg, "ABC234", seconds=5)
        self.assertEqual(user["id"], 7)


class WebGuardTests(unittest.TestCase):
    def test_local_addresses_refused(self):
        from miles import web
        for url in ("http://127.0.0.1:47825/api/state", "http://localhost/", "http://192.168.1.1/",
                    "http://10.0.0.1/", "http://169.254.169.254/", "http://[::1]/", "file:///etc/passwd"):
            out = web.fetch(url)
            self.assertTrue("not allowed" in out or "Only http" in out, url)


class ServerTests(unittest.TestCase):
    """Review finding: the settings page needs this install's key."""

    @classmethod
    def setUpClass(cls):
        import threading as th
        from miles import server
        fresh()
        cls.port = 47999
        cls.app, cls.httpd = server.serve(cls.port, install=False)
        th.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _req(self, method, path, headers=None, body=None):
        import http.client
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        c.request(method, path, body=body, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        return r.status, dict(r.getheaders()), data

    def test_locked_without_key(self):
        st, _, body = self._req("GET", "/")
        self.assertIn(b"Use your private link", body)
        self.assertEqual(self._req("GET", "/api/state")[0], 401)
        self.assertEqual(self._req("GET", "/api/backup")[0], 401)
        st, _, _ = self._req("POST", "/api/profile", {"X-Miles": "1", "Content-Type": "application/json"}, b"{}")
        self.assertEqual(st, 403)
        self.assertEqual(self._req("GET", "/api/version")[0], 200)

    def test_key_link_sets_cookie(self):
        st, h, _ = self._req("GET", f"/?k={self.app.key}")
        self.assertEqual(st, 303)
        cookie = h["Set-Cookie"].split(";")[0]
        self.assertIn("HttpOnly", h["Set-Cookie"])
        self.assertEqual(self._req("GET", "/api/state", {"Cookie": cookie})[0], 200)
        self.assertEqual(self._req("GET", "/?k=wrong")[2][:20], self._req("GET", "/")[2][:20])

    def test_post_needs_header_key_and_origin(self):
        ok = {"X-Miles": "1", "X-Miles-Key": self.app.key, "Content-Type": "application/json"}
        body = json.dumps({"browser_tz": "America/Chicago"}).encode()
        self.assertEqual(self._req("POST", "/api/profile", dict(ok, Origin="https://evil.example"), body)[0], 403)
        self.assertEqual(self._req("POST", "/api/profile", {k: v for k, v in ok.items() if k != "X-Miles"}, body)[0], 403)
        st, _, data = self._req("POST", "/api/profile", dict(ok, Origin=f"http://127.0.0.1:{self.port}"), body)
        self.assertEqual(json.loads(data)["timezone"], "America/Chicago")   # browser's zone used when no city

    def test_timezone_required_before_finish(self):
        config.update(timezone="UTC", timezone_confirmed=False)
        ok = {"X-Miles": "1", "X-Miles-Key": self.app.key, "Content-Type": "application/json"}
        st, _, data = self._req("POST", "/api/profile", ok, json.dumps({"browser_tz": "Not/AZone"}).encode())
        self.assertFalse(json.loads(data)["ok"])
        st, _, data = self._req("POST", "/api/finish", ok, b"{}")
        self.assertIn("time zone", json.loads(data)["error"])


class GuardTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_strangers_are_ignored(self):
        family.add(1, "Alex", "driver")
        a = assistant_mod.Assistant()
        a.tg = mock.Mock()
        with mock.patch("miles.brains.make") as make:
            a._handle({"from": {"id": 2}, "chat": {"id": 2}, "text": "hi"})
            a._handle({"from": {"id": 2}, "chat": {"id": 2}, "text": "hi again"})
            make.assert_not_called()
        self.assertEqual(a.tg.send.call_count, 1)   # one polite refusal, then silence

    def test_secrets_file_is_private(self):
        config.set_secret("gemini_key", "abc")
        if os.name != "nt":
            self.assertEqual(os.stat(config.paths.secrets_file()).st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
