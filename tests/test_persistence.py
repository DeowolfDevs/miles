"""Miles keeps going: conversation summaries, interrupted replies, the watchdog, nightly backups.

Run: python -m unittest discover -s tests
"""

import importlib
import json
import os
import tempfile
import time
import unittest
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import assistant as assistant_mod  # noqa: E402
from miles import continuity, db, family, paths, persona  # noqa: E402

tf = importlib.import_module("test_family")
ALEX, JORDAN = tf.ALEX, tf.JORDAN


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        tf.fresh()

    def test_long_conversation_folds_into_summary(self):
        for i in range(45):
            db.add_message("user", f"message {i} about the camper trip", ALEX)
        db.add_message("user", "jordan's own chat", JORDAN)
        brain = mock.Mock()
        brain.ask.return_value = '{"summary": "Planning a camper trip in June; Alex wants a site near water."}'
        with mock.patch("miles.brains.make", return_value=brain):
            continuity.fold(ALEX)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM messages WHERE who = ?", (ALEX,))[0]["n"],
                         continuity.KEEP_RECENT)
        self.assertEqual([m["text"] for m in db.recent_messages(5, JORDAN)], ["jordan's own chat"])   # untouched
        prompt = brain.ask.call_args[0][0]
        self.assertIn("message 0 about the camper trip", prompt)
        self.assertNotIn("message 44", prompt)                       # recent ones stay raw
        family.set_speaker(ALEX)
        try:
            self.assertIn("Planning a camper trip in June", persona.system_prompt())
        finally:
            family.set_speaker(None)
        family.set_speaker(JORDAN)
        try:
            self.assertNotIn("camper trip", persona.system_prompt())  # each person's own thread
        finally:
            family.set_speaker(None)

    def test_fold_failure_keeps_history(self):
        for i in range(45):
            db.add_message("user", f"m{i}", ALEX)
        brain = mock.Mock()
        brain.ask.side_effect = RuntimeError("offline")
        with mock.patch("miles.brains.make", return_value=brain):
            continuity.fold(ALEX)
        self.assertEqual(db.query("SELECT COUNT(*) AS n FROM messages WHERE who = ?", (ALEX,))[0]["n"], 45)

    def test_interrupted_reply_is_mentioned_after_restart(self):
        db.put(f"working:{JORDAN}", json.dumps({"chat": JORDAN, "ts": time.time() - 60}))
        db.put(f"working:{ALEX}", json.dumps({"chat": ALEX, "ts": time.time() - 3 * 86400}))   # too old to mention
        a = tf.fake_assistant()
        a._resume_interrupted()
        a.flush_outbox()
        self.assertEqual(a.sent, [(JORDAN, "I restarted while I was working on your last message. Could you send it again?")])
        self.assertIsNone(db.get(f"working:{JORDAN}"))

    def test_finished_reply_clears_marker(self):
        a = tf.fake_assistant()
        with mock.patch("miles.brains.make") as make:
            make.return_value.reply.return_value = "Sure."
            a._converse(ALEX, ALEX, "hi")
        self.assertIsNone(db.get(f"working:{ALEX}"))

    def test_watchdog_restarts_when_stuck(self):
        a = assistant_mod.Assistant()
        a.threads = [mock.Mock(is_alive=lambda: True), mock.Mock(is_alive=lambda: True)]
        a.beats = {"telegram": time.time() - 1000, "scheduler": time.time()}
        waits = iter([False, True])
        a.stop = mock.Mock(wait=lambda s: next(waits), is_set=lambda: False)
        with mock.patch("os._exit", side_effect=SystemExit(3)) as ex, mock.patch("logging.shutdown"):
            with self.assertRaises(SystemExit):
                a._watchdog()
        ex.assert_called_with(3)
        self.assertIn("telegram", db.get("last_error"))

    def test_watchdog_quiet_when_healthy(self):
        a = assistant_mod.Assistant()
        a.threads = [mock.Mock(is_alive=lambda: True), mock.Mock(is_alive=lambda: True)]
        waits = iter([False, True])
        a.stop = mock.Mock(wait=lambda s: next(waits), is_set=lambda: False)
        with mock.patch("os._exit") as ex:
            a._watchdog()
        ex.assert_not_called()

    def test_nightly_backup_keeps_two_weeks(self):
        d = paths.home() / "backups"
        d.mkdir(exist_ok=True)
        for day in range(1, 17):
            (d / f"miles-2026-11-{day:02d}.zip").write_bytes(b"old")
        assistant_mod.nightly_backup("2026-12-18")
        kept = sorted(p.name for p in d.glob("miles-*.zip"))
        self.assertEqual(len(kept), assistant_mod.BACKUPS_KEPT)
        self.assertEqual(kept[-1], "miles-2026-12-18.zip")
        import zipfile
        with zipfile.ZipFile(d / "miles-2026-12-18.zip") as z:
            names = z.namelist()
        self.assertIn("config.json", names)
        self.assertNotIn("secrets.json", names)

    def test_rename_fixes_typos_and_keeps_private_notes(self):
        from miles import config, notes, server
        family.set_speaker(ALEX)
        try:
            from miles import tools
            tools.call("remember", {"fact": "Ring size 7", "note": "Gift plans", "private": True})
        finally:
            family.set_speaker(None)
        config.update(owner_name="Alex", setup_complete=True)
        server.rename_member(family.member(ALEX), "Alix")
        self.assertEqual(family.member(ALEX)["name"], "Alix")
        self.assertEqual(config.load()["owner_name"], "Alix")
        family.set_speaker(ALEX)
        try:
            self.assertIn("Ring size 7", tools.call("read_note", {"title": "Gift plans"}))   # still theirs
        finally:
            family.set_speaker(None)
        server.profile({"owner_name": "Alex", "timezone": "America/Chicago"})            # fixed back via the form
        self.assertEqual(family.member(ALEX)["name"], "Alex")

    def test_dashboard_settings_link(self):
        from miles import config, pages
        self.assertTrue(pages.page_data(family.member(ALEX))["can_admin"])
        family.add(303, "Sam", "roommate")
        self.assertFalse(pages.page_data(family.member(303))["can_admin"])

    def test_service_restarts_after_any_exit(self):
        import inspect
        from miles import autostart
        self.assertIn("Restart=always", inspect.getsource(autostart.enable))


if __name__ == "__main__":
    unittest.main()
