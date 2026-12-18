"""MILES features: family members, calendar, bills, lists, expenses, photos and the family page.

No network: Telegram, brains and the outside world are faked.
Run: python -m unittest discover -s tests
"""

import json
import os
import shutil
import socket
import tempfile
import unittest
import urllib.request
from datetime import date, timedelta
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import bills, brains, cal, clock, config, db, expenses, family, lists, pages, tools  # noqa: E402
from miles import assistant as assistant_mod  # noqa: E402

ALEX, JORDAN, STRANGER = 101, 202, 999


def fresh():
    db.reset_for_tests()
    shutil.rmtree(HOME, ignore_errors=True)
    os.makedirs(HOME, exist_ok=True)
    config.update(timezone="America/Chicago", owner_name="Alex", briefing={"enabled": False},
                  people={"time": "23:59"}, bills={"time": "23:59"})
    family.add(ALEX, "Alex", "driver", "alex_t")
    family.add(JORDAN, "Jordan", "spouse")


def outbox():
    return db.query("SELECT * FROM outbox ORDER BY id")


def fake_assistant():
    a = assistant_mod.Assistant()
    a.tg = mock.Mock()
    a.sent, a.docs = [], []
    a.tg.send.side_effect = lambda chat, text: a.sent.append((chat, text))
    a.tg.send_document.side_effect = lambda chat, name, content, caption="": a.docs.append((chat, name, content))
    return a


def msg(sender, text="", chat=None, chat_type="private", **extra):
    m = {"from": {"id": sender}, "chat": {"id": chat or sender, "type": chat_type}, "text": text}
    m.update(extra)
    return m


class FamilyTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_reminder_targets(self):
        when = (clock.now() + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        family.set_speaker(ALEX)
        try:
            self.assertIn("for you", tools.call("set_reminder", {"text": "a", "when": when}))
            self.assertIn("for everyone", tools.call("set_reminder", {"text": "b", "when": when, "for_whom": "both"}))
            self.assertIn("for Jordan", tools.call("set_reminder", {"text": "c", "when": when, "for_whom": "my wife"}))
            self.assertIn("don't know", tools.call("set_reminder", {"text": "d", "when": when, "for_whom": "Bob"}))
        finally:
            family.set_speaker(None)
        who = {r["text"]: r["who"] for r in db.query("SELECT * FROM reminders")}
        self.assertEqual(who, {"a": ALEX, "b": 0, "c": JORDAN})

    def test_reminder_delivered_to_right_people(self):
        past = clock.now() - timedelta(minutes=1)
        for text, who in (("mine", ALEX), ("ours", 0)):
            db.execute("INSERT INTO reminders (created, due, text, local_time, who) VALUES (?,?,?,?,?)",
                       (past.timestamp(), past.timestamp(), text, past.isoformat(), who))
        a = fake_assistant()
        a.run_due()
        a.flush_outbox()
        self.assertEqual(sorted(a.sent), sorted([(ALEX, "⏰ mine"), (ALEX, "⏰ ours"), (JORDAN, "⏰ ours")]))

    def test_strangers_and_groups(self):
        a = fake_assistant()
        a._converse = mock.Mock()
        a._handle(msg(STRANGER, "hi"))
        a._handle(msg(STRANGER, "hi again"))
        self.assertEqual(len(a.sent), 1)                       # one polite reply, then silence
        a._handle(msg(STRANGER, "hey", chat=-50, chat_type="group"))
        self.assertEqual(len(a.sent), 1)                       # strangers in groups: silence
        a._handle(msg(JORDAN, "/familychat@MilesBot", chat=-50, chat_type="group"))
        self.assertEqual(family.group_chat(), -50)
        db.enqueue("family news", to="family")
        self.assertEqual([r["chat"] for r in outbox()], [-50])

    def test_history_is_per_person(self):
        db.add_message("user", "alex says", ALEX)
        db.add_message("user", "jordan says", JORDAN)
        self.assertEqual([m["text"] for m in db.recent_messages(10, ALEX)], ["alex says"])
        db.clear_messages(JORDAN)
        self.assertEqual(db.recent_messages(10, JORDAN), [])
        self.assertEqual(len(db.recent_messages(10, ALEX)), 1)

    def test_speaker_reaches_cli_tools(self):
        from miles.brains import cli
        family.set_speaker(JORDAN)
        try:
            self.assertEqual(cli.mcp_server_spec()["env"]["MILES_SPEAKER"], str(JORDAN))
        finally:
            family.set_speaker(None)
        with mock.patch.dict(os.environ, {"MILES_SPEAKER": str(ALEX)}):
            self.assertEqual(family.speaker_name(), "Alex")

    def test_message_family(self):
        family.set_speaker(ALEX)
        try:
            self.assertIn("Jordan", tools.call("message_family", {"text": "Home Friday", "to": "wife"}))
        finally:
            family.set_speaker(None)
        self.assertEqual([(r["chat"], r["text"]) for r in outbox()], [(JORDAN, "💬 From Alex: Home Friday")])

    def test_removed_member_messages_dropped(self):
        db.enqueue("for jordan", JORDAN)
        family.remove(JORDAN)
        a = fake_assistant()
        a.flush_outbox()
        self.assertEqual(a.sent, [])
        self.assertEqual(outbox(), [])


class TelegramRequestTests(unittest.TestCase):
    """The real Telegram class (not a fake): long-polling sends Telegram's own timeout and waits longer itself."""

    def test_get_updates_and_pairing_wait(self):
        from miles import telegram
        seen = []

        def post(url, body, timeout=None, **kw):
            seen.append((url.rsplit("/", 1)[1], body, timeout))
            return {"ok": True, "result": []}
        with mock.patch("miles.net.post_json", side_effect=post):
            tg = telegram.Telegram("123:abc")
            tg.offset = 5
            self.assertEqual(tg.updates(wait=25), [])
            tg.skip_backlog()
            tg.typing(1)
            self.assertEqual(telegram.wait_for_code(tg, "K7PX2M", seconds=1), (None, None))
        method, body, http_wait = seen[0]
        self.assertEqual((method, body["timeout"], body["offset"], http_wait), ("getUpdates", 25, 5, 40))
        self.assertEqual(seen[1][1], {"offset": -1})
        self.assertNotIn("timeout", seen[2][1])          # sendChatAction gets no stray field


class CalendarTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_weekly_until(self):
        ev = cal.add("Piano", "2026-12-01T16:00", who="Maya", repeat="weekly", until="2026-12-22")
        days = [d.isoformat() for d, _ in cal.between(date(2026, 12, 1), date(2027, 1, 31))]
        self.assertEqual(days, ["2026-12-01", "2026-12-08", "2026-12-15", "2026-12-22"])
        self.assertIn("RRULE:FREQ=WEEKLY;UNTIL=20261222T235959Z", cal.event_file(ev))

    def test_event_file_and_tool(self):
        family.set_speaker(JORDAN)
        try:
            out = tools.call("add_event", {"title": "Soccer game, finals; bring snacks", "start": "2026-12-19T10:00",
                                           "who": "Leo", "place": "Riverside Park", "remind_minutes_before": 60})
        finally:
            family.set_speaker(None)
        self.assertIn("Added #1", out)
        self.assertIn("Reminder", out)
        docs = [r for r in outbox() if r["filename"]]
        self.assertEqual(sorted(r["chat"] for r in docs), [ALEX, JORDAN])
        ics = docs[0]["text"]
        self.assertIn("DTSTART:20261219T160000Z", ics)          # 10:00 Chicago = 16:00 UTC
        self.assertIn("SUMMARY:Soccer game\\, finals\\; bring snacks (Leo)", ics)
        self.assertIn("BEGIN:VALARM", ics)

    def test_feed_has_events_bills_birthdays_and_folds(self):
        cal.add("A very long event title " * 6, "2026-12-20")
        bills.add("Electric", "2026-12-28", 142.37, pay_url="ameren.com")
        from miles import people
        people.add_date("Maya", "Birthday", "2012-03-14")
        feed = cal.feed("The Carters")
        self.assertIn("X-WR-CALNAME:The Carters", feed)
        self.assertIn("SUMMARY:💵 Electric due $142.37", feed)
        self.assertIn("DESCRIPTION:Pay: https://ameren.com", feed)
        self.assertIn("RRULE:FREQ=YEARLY", feed)
        self.assertIn("DTSTART;VALUE=DATE:20261220", feed)
        for line in feed.split("\r\n"):
            self.assertLessEqual(len(line.encode("utf-8")), 75)

    def test_cancel_and_update(self):
        ev = cal.add("Dentist", "2026-12-21T09:00", who="Ruby")
        ev2 = cal.update(ev["id"], start="2026-12-22T09:30")
        self.assertEqual((ev2["start"], ev2["seq"]), ("2026-12-22T09:30", 1))
        self.assertTrue(cal.cancel(ev["id"]))
        self.assertEqual(cal.between(date(2026, 12, 1), date(2026, 12, 31)), [])
        self.assertIn("STATUS:CANCELLED", cal.feed())      # recently cancelled events tell phones to drop them


class BillTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_month_end_day_is_kept(self):
        b = bills.add("Rent", "2027-01-31", 1200)
        _, nxt = bills.mark_paid(b["id"], who="Jordan")
        self.assertEqual(nxt, date(2027, 2, 28))
        _, nxt = bills.mark_paid(b["id"])
        self.assertEqual(nxt, date(2027, 3, 31))
        self.assertEqual(len(bills.paid_between(date(2000, 1, 1), date(2100, 1, 1))), 2)

    def test_one_off_bill_closes(self):
        b = bills.add("Dentist bill", "2026-12-30", 80, repeat="none")
        _, nxt = bills.mark_paid(b["id"])
        self.assertIsNone(nxt)
        self.assertEqual(bills.active(), [])

    def test_notices_once_to_everyone(self):
        today = clock.now().date()
        bills.add("Phone", (today + timedelta(days=1)).isoformat(), 210, pay_url="https://example.com/pay")
        bills.add("Mortgage", (today + timedelta(days=1)).isoformat(), 1684, autopay=True)
        bills.add("Water", (today - timedelta(days=1)).isoformat(), 64)
        a = fake_assistant()
        config.update(bills={"time": "00:00"})
        a.run_due()
        a.run_due()
        a.flush_outbox()
        self.assertEqual(sorted(c for c, _ in a.sent), [ALEX, JORDAN])
        text = a.sent[0][1]
        self.assertIn("Phone $210.00 — due tomorrow", text)
        self.assertIn("https://example.com/pay", text)
        self.assertIn("Autopay tomorrow", text)
        self.assertIn("Overdue", text)

    def test_tool_finds_by_name(self):
        bills.add("Electric", "2026-12-28", 140)
        bills.add("Electric co-op", "2026-12-29", 30)
        self.assertIn("More than one", tools.call("mark_bill_paid", {"bill": "electric"}))
        self.assertIn("marked paid", tools.call("mark_bill_paid", {"bill": "co-op"}))


class ListAndExpenseTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_lists(self):
        family.set_speaker(JORDAN)
        try:
            self.assertIn("milk, eggs", tools.call("add_to_list", {"items": ["milk", "eggs", "Milk"]}))
            self.assertIn("already", tools.call("add_to_list", {"items": ["milk"], "list": "groceries"}))
            tools.call("add_to_list", {"items": ["oil change"], "list": "errands"})
            self.assertIn("eggs", tools.call("check_off", {"items": ["egg"]}))
        finally:
            family.set_speaker(None)
        shown = lists.show()
        self.assertIn("☐ milk  (Jordan)", shown)
        self.assertNotIn("eggs", shown)
        self.assertIn("Errands", shown)

    def test_expenses_and_export(self):
        family.set_speaker(ALEX)
        try:
            tools.call("log_expense", {"date": "2026-12-03", "category": "fuel", "amount": 612.40,
                                       "vendor": "Love's #412", "gallons": 150.2, "receipt": "2026-12/x.jpg"})
            tools.call("log_expense", {"date": "2026-12-03", "category": "food", "amount": 14.25})
            self.assertIn("5 days marked full", tools.call("log_per_diem", {"from_date": "2026-12-01",
                                                                             "to_date": "2026-12-05"}))
            tools.call("log_per_diem", {"from_date": "2026-12-06", "kind": "partial"})
            out = tools.call("export_expenses", {"month": "2026-12"})
        finally:
            family.set_speaker(None)
        self.assertIn("Sent", out)
        summary = expenses.summary("2026-12")
        self.assertIn("fuel: $612.40", summary)
        self.assertIn("other: $14.25", summary)             # unknown category -> other
        self.assertIn("5 full + 1 partial days ≈ $460.00", summary)   # 5*80 + 0.75*80
        doc = [r for r in outbox() if r["filename"] == "expenses-2026-12.csv"]
        self.assertEqual([d["chat"] for d in doc], [ALEX])  # only to the person asking
        self.assertIn("TOTAL,626.65", doc[0]["text"])


class PhotoTests(unittest.TestCase):
    def setUp(self):
        fresh()

    def test_receipt_photo_reaches_brain_with_file_name(self):
        a = fake_assistant()
        a.tg.download.return_value = b"\xff\xd8fakejpeg"
        seen = mock.Mock()
        seen.see.return_value = "A fuel receipt. Love's #412, Amarillo TX, 2026-12-03, total $612.40, 150.2 gal."
        a._converse = mock.Mock()
        with mock.patch.object(brains, "eyes", return_value=seen):
            a._handle(msg(ALEX, photo=[{"file_id": "small"}, {"file_id": "big"}]))
        a.tg.download.assert_called_with("big")
        chat, sender, text = a._converse.call_args[0]
        self.assertEqual((chat, sender), (ALEX, ALEX))
        self.assertIn("Love's #412", text)
        self.assertIn("saved as file '", text)
        saved = text.split("saved as file '")[1].split("'")[0]
        self.assertTrue((family.config.paths.receipts_dir() / saved).exists())

    def test_no_eyes_says_how_to_fix(self):
        a = fake_assistant()
        a.tg.download.return_value = b"x"
        a._converse = mock.Mock()
        with mock.patch.object(brains, "eyes", return_value=None):
            a._handle(msg(JORDAN, photo=[{"file_id": "p"}]))
        a._converse.assert_not_called()
        self.assertIn("Gemini key", a.sent[0][1])


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class PageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fresh()
        cls.port = _free_port()
        pages._bind("127.0.0.1", cls.port)     # tests stand in 127.0.0.1 for the Tailscale address

    @classmethod
    def tearDownClass(cls):
        pages.stop()

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def get(self, path, headers=None):
        req = urllib.request.Request(self.url(path), headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def post(self, path, body, headers=None):
        h = {"Content-Type": "application/json", "X-Miles": "1"}
        h.update(headers or {})
        req = urllib.request.Request(self.url(path), data=json.dumps(body).encode(), headers=h, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, {}

    def test_token_required(self):
        self.assertEqual(self.get("/")[0], 404)
        self.assertEqual(self.get("/f/wrong-token/")[0], 404)
        t = family.page_token(JORDAN)
        code, body = self.get(f"/f/{t}/")
        self.assertEqual(code, 200)
        self.assertIn(b"<title>Miles</title>", body)
        code, body = self.get(f"/f/{t}/calendar.ics")
        self.assertTrue(body.startswith(b"BEGIN:VCALENDAR"))

    def test_bad_host_refused(self):
        t = family.page_token(ALEX)
        self.assertEqual(self.get(f"/f/{t}/api/data", {"Host": "evil.example:80"})[0], 403)

    def test_post_needs_header(self):
        t = family.page_token(JORDAN)
        req = urllib.request.Request(self.url(f"/f/{t}/api/list/add"), data=b'{"text":"x"}',
                                     headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 403)

    def test_page_actions(self):
        t = family.page_token(JORDAN)
        self.assertTrue(self.post(f"/f/{t}/api/list/add", {"list": "Groceries", "text": "bread"})[1]["ok"])
        b = bills.add("Internet", clock.now().date().isoformat(), 79.99)
        db.execute("DELETE FROM outbox")
        self.assertTrue(self.post(f"/f/{t}/api/bill/paid", {"id": b["id"]})[1]["ok"])
        self.assertEqual([(r["chat"], r["text"]) for r in outbox()], [(ALEX, "✅ Jordan marked Internet paid.")])
        code, body = self.get(f"/f/{t}/api/data")
        data = json.loads(body)
        self.assertEqual(data["me"]["name"], "Jordan")
        self.assertEqual(data["lists"]["Groceries"][0]["text"], "bread")
        self.assertEqual(data["paid"][0]["who"], "Jordan")


if __name__ == "__main__":
    unittest.main()
