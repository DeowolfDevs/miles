"""Miles learning and growing with the family: notes, privacy, corrections, the daily log, the Sunday recap.

Run: python -m unittest discover -s tests
"""

import importlib
import os
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import clock, db, family, learning, notes, people, persona, tools  # noqa: E402

tf = importlib.import_module("test_family")
ALEX, JORDAN = tf.ALEX, tf.JORDAN


def as_(uid, name, args):
    family.set_speaker(uid)
    try:
        return tools.call(name, args)
    finally:
        family.set_speaker(None)


class LearningTests(unittest.TestCase):
    def setUp(self):
        tf.fresh()
        notes.ensure_layout()

    def test_layout_and_rules_note(self):
        root = notes.paths.notes_dir()
        for f in ("Home", "Vehicles", "Health", "Road"):
            self.assertTrue((root / f).is_dir())
        self.assertIn("How Miles Behaves", notes.read(notes.RULES))
        notes.write(notes.RULES, "- Call me Z.", mode="append")
        notes.ensure_layout()                                  # never overwrites
        self.assertIn("Call me Z.", notes.read(notes.RULES))
        self.assertIn("Call me Z.", persona.system_prompt())   # Miles follows the family's rules

    def test_remember_shared_goes_to_right_note_and_recap(self):
        out = as_(ALEX, "remember", {"fact": "Alex prefers Love's for fuel", "note": "Alex"})
        self.assertIn("People/Alex", out)
        self.assertIn("Alex prefers Love's for fuel", notes.read("Alex", "People"))
        as_(JORDAN, "remember", {"fact": "Furnace filter is 16x25x1", "note": "Furnace", "folder": "Home"})
        self.assertIn("16x25x1", notes.read("Furnace", "Home"))
        shared, private = learning.recap()
        self.assertIn("• Alex prefers Love's for fuel  (Alex)", shared)
        self.assertIn("• Furnace filter is 16x25x1  (Jordan)", shared)
        self.assertEqual(private, {})
        self.assertEqual(learning.recap(), ("", {}))           # cleared after the recap

    def test_private_notes_stay_private(self):
        out = as_(ALEX, "remember", {"fact": "Getting Jordan a kayak for her birthday", "note": "Gift plans",
                                     "private": True})
        self.assertIn("(private)", out)
        self.assertIn("kayak", as_(ALEX, "search_notes", {"query": "kayak"}))
        self.assertEqual(as_(JORDAN, "search_notes", {"query": "kayak"}), "Nothing found in notes.")
        self.assertIn("There's no note", as_(JORDAN, "read_note", {"title": "Gift plans"}))
        self.assertNotIn("Gift plans", as_(JORDAN, "list_notes", {}))
        family.set_speaker(JORDAN)
        try:
            self.assertNotIn("Gift plans", persona.system_prompt())
        finally:
            family.set_speaker(None)
        shared, private = learning.recap()
        self.assertEqual(shared, "")                           # not in the family recap…
        self.assertIn("kayak", private["Alex"])                # …only in Alex's own
        log = notes.recent_log(1)
        self.assertNotIn("kayak", log)                         # and not in the shared daily log

    def test_corrections_fix_the_note(self):
        as_(JORDAN, "remember", {"fact": "Leo has piano on Tuesdays", "note": "Leo", "folder": "People"})
        out = as_(JORDAN, "correct_note", {"note": "Leo", "old": "Leo has piano on Tuesdays",
                                           "new": "Leo has piano on Wednesdays"})
        self.assertIn("Fixed", out)
        text = notes.read("Leo", "People")
        self.assertIn("Wednesdays", text)
        self.assertNotIn("Tuesdays", text)
        self.assertIn("couldn't find that exact text", as_(JORDAN, "correct_note", {"note": "Leo", "old": "nope", "new": "x"}))
        self.assertIn("Corrected:", learning.recap()[0])

    def test_people_dates_still_work_with_learned_section(self):
        as_(JORDAN, "remember", {"fact": "Loves dinosaurs", "note": "Maya", "folder": "People"})
        people.add_date("Maya", "Birthday", "2014-03-14")
        found = [p for p in people.load()[0] if p["name"] == "Maya"]
        self.assertEqual(found[0]["dates"][0]["label"], "Birthday")

    def test_daily_log_records_changes_not_failures(self):
        when = (clock.now().replace(hour=23, minute=0)).strftime("%Y-%m-%dT%H:%M")
        as_(ALEX, "add_to_list", {"items": ["milk"]})
        as_(ALEX, "set_reminder", {"text": "x", "when": "soonish"})           # fails: not logged
        as_(JORDAN, "add_event", {"title": "Dentist", "start": when})
        log = notes.recent_log(1)
        self.assertIn("Alex: Added to Groceries: milk.", log)
        self.assertIn("Jordan: Added #1", log)
        self.assertNotIn("soonish", log)
        self.assertNotIn("Log", [n["folder"] for n in notes.all_notes(include_log=False)])

    def test_weekly_review_and_recap_on_sunday(self):
        db.add_message("user", "Maya's soccer is every Tuesday and Thursday now", JORDAN)
        prompt = learning.review_prompt()
        self.assertIn("Jordan: Maya's soccer is every Tuesday and Thursday now", prompt)
        self.assertIn("Only use the note tools", prompt)
        tz = clock.tz()
        sunday_5pm = datetime(2026, 12, 20, 17, 5, tzinfo=tz)
        self.assertTrue(learning.due(sunday_5pm, "review"))
        self.assertFalse(learning.due(sunday_5pm, "recap"))
        self.assertFalse(learning.due(datetime(2026, 12, 19, 18, 5, tzinfo=tz), "recap"))   # Saturday
        as_(JORDAN, "remember", {"fact": "Maya's soccer is Tue/Thu", "note": "Maya"})
        as_(ALEX, "remember", {"fact": "Surprise party for Jordan", "note": "Party", "private": True})
        a = tf.fake_assistant()
        brain = mock.Mock()
        brain.task.return_value = "Changed 2 notes."
        with mock.patch("miles.brains.make", return_value=brain), mock.patch.object(clock, "now",
                                                                                   return_value=datetime(2026, 12, 20, 18, 5, tzinfo=tz)):
            a._weekly_learning(clock.now())
            a._weekly_learning(clock.now())                 # only once per week
            time.sleep(0.2)
        a.flush_outbox()
        brain.task.assert_called_once()
        sent = {chat: text for chat, text in a.sent}
        self.assertIn("What I learned this week", sent[JORDAN])
        self.assertNotIn("Surprise", sent[JORDAN])
        self.assertTrue(any("Surprise party" in t and c == ALEX for c, t in a.sent))


if __name__ == "__main__":
    unittest.main()
