"""Story mode: starting, playing, the sheet, folding old turns into the summary, undo/retry, commands.

No network: the brain and Telegram are faked.
Run: python -m unittest discover -s tests
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

from miles import brains, config, db, family, stories  # noqa: E402
from miles import assistant as assistant_mod  # noqa: E402

ALEX, JORDAN = 101, 202


def fresh():
    db.reset_for_tests()
    shutil.rmtree(HOME, ignore_errors=True)
    os.makedirs(HOME, exist_ok=True)
    config.update(timezone="America/Chicago", owner_name="Alex", briefing={"enabled": False},
                  people={"time": "23:59"}, bills={"time": "23:59"})
    family.add(ALEX, "Alex", "driver", "alex_t")
    family.add(JORDAN, "Jordan", "spouse")


class FakeBrain(brains.Brain):
    """Answers like a narrator and remembers every prompt it was given."""
    type = "fake"

    def __init__(self):
        self.prompts = []
        self.n = 0

    def write(self, prompt):
        self.prompts.append(prompt)
        if prompt.startswith("You keep the running summary"):
            return "SUMMARY: the hero crossed the desert."
        self.n += 1
        if "very start of the story" in prompt:
            return ("You wake in a sand-choked caravan.\n<sheet>\nName: Kade\nHP: 10\nItems: knife\n</sheet>\n"
                    "<title>Dunes of Ash</title>")
        if "drink" in prompt.split("Write your narration now")[0].rsplit("Alex:", 1)[-1]:
            return f"Narration {self.n}.\n<sheet>\nName: Kade\nHP: 10\nItems: knife, waterskin\n</sheet>"
        return f"Narration {self.n}."


def msg(sender, text="", chat=None, chat_type="private"):
    return {"from": {"id": sender}, "chat": {"id": chat or sender, "type": chat_type}, "text": text}


def fake_assistant():
    a = assistant_mod.Assistant()
    a.tg = mock.Mock()
    a.sent = []
    a.tg.send.side_effect = lambda chat, text: a.sent.append((chat, text))
    return a


class EngineTests(unittest.TestCase):
    def setUp(self):
        fresh()
        self.brain = FakeBrain()

    def test_parse_strips_tags(self):
        text, sheet, title = stories.parse("Hello there.\n<sheet>\nHP: 3\n</sheet>\n<title>A Tale</title>")
        self.assertEqual((text, sheet, title), ("Hello there.", "HP: 3", "A Tale"))
        text, sheet, _ = stories.parse("Story.\n<sheet>\nHP: 2")      # unclosed tag
        self.assertEqual((text, sheet), ("Story.", "HP: 2"))
        self.assertEqual(stories.parse("Just prose.")[1:], (None, None))

    def test_dice_are_real_and_in_range(self):
        for _ in range(200):
            d = stories.roll_dice()
            self.assertTrue(all(1 <= x <= 20 for x in d["d20"]))
            self.assertTrue(all(1 <= x <= 6 for x in d["d6"]))
            self.assertTrue(1 <= d["d100"] <= 100)

    def test_begin_and_play(self):
        sid, opening = stories.begin(ALEX, "Alex", "Desert survival. I'm a scavenger.", self.brain)
        self.assertEqual(opening, "You wake in a sand-choked caravan.")
        s = stories.get(sid)
        self.assertEqual(s["title"], "Dunes of Ash")
        self.assertIn("HP: 10", s["sheet"])
        self.assertEqual(stories.active(ALEX)["id"], sid)
        self.assertIsNone(stories.active(JORDAN))           # stories are per person

        out = stories.play(sid, "Alex", "I drink from the well", self.brain)
        self.assertEqual(out, "Narration 2.")
        self.assertIn("waterskin", stories.get(sid)["sheet"])
        prompt = self.brain.prompts[-1]
        self.assertIn("Desert survival", prompt)
        self.assertIn("HP: 10", prompt)                     # the sheet goes in
        self.assertIn("You wake in a sand-choked caravan.", prompt)   # so do recent turns
        self.assertIn("This turn's dice", prompt)
        stories.play(sid, "Alex", "I look around", self.brain)
        self.assertIn("waterskin", stories.get(sid)["sheet"])   # no new sheet: the old one stays

    def test_failed_turn_saves_nothing(self):
        sid, _ = stories.begin(ALEX, "Alex", "Heist", self.brain)
        broken = FakeBrain()
        broken.write = mock.Mock(side_effect=brains.BrainError("limit reached"))
        with self.assertRaises(brains.BrainError):
            stories.play(sid, "Alex", "I pick the lock", broken)
        self.assertEqual(len(stories.turns(sid)), 1)
        with self.assertRaises(brains.BrainError):
            stories.begin(ALEX, "Alex", "Another", broken)
        self.assertEqual(len(stories.mine(ALEX)), 1)        # the failed start left no empty story

    def test_long_story_folds_into_summary(self):
        sid, _ = stories.begin(ALEX, "Alex", "Epic quest", self.brain)
        for i in range(60):
            stories.play(sid, "Alex", f"move {i}", self.brain)
            if stories.needs_fold(sid):
                self.assertTrue(stories.fold(sid, "Alex", self.brain))
        s = stories.get(sid)
        self.assertEqual(s["summary"], "SUMMARY: the hero crossed the desert.")
        self.assertGreater(s["summarized_upto"], 0)
        self.assertEqual(len(stories.turns(sid)), 121)      # every turn is still kept
        unsummarized = stories.turns(sid, s["summarized_upto"])
        self.assertLessEqual(len(unsummarized), stories.FOLD_AT)
        # what the narrator reads stays bounded however long the story gets
        last = self.brain.prompts[-1] if "Write your narration" in self.brain.prompts[-1] else self.brain.prompts[-2]
        self.assertIn("SUMMARY: the hero crossed the desert.", last)
        self.assertNotIn("Alex: move 0\n", last)
        self.assertIn("move 59", last)

    def test_undo_and_retry(self):
        sid, _ = stories.begin(ALEX, "Alex", "Mystery", self.brain)
        stories.play(sid, "Alex", "I open the door", self.brain)
        self.assertEqual(stories.retry(sid, "Alex", self.brain), "Narration 3.")
        texts = [t["text"] for t in stories.turns(sid)]
        self.assertEqual(texts[-2:], ["I open the door", "Narration 3."])
        self.assertEqual(len(texts), 3)
        self.assertEqual(stories.undo(sid), "I open the door")
        self.assertEqual(len(stories.turns(sid)), 1)
        self.assertIsNone(stories.undo(sid))                # can't undo the opening
        self.assertIsNotNone(stories.retry(sid, "Alex", self.brain))   # but it can be rewritten
        self.assertEqual(len(stories.turns(sid)), 1)

    def test_pick_and_list(self):
        a, _ = stories.begin(ALEX, "Alex", "Space opera", self.brain)
        b, _ = stories.begin(ALEX, "Alex", "Cozy farm", self.brain)
        self.assertEqual(stories.pick(ALEX, "1")["id"], b)  # most recent first
        self.assertEqual(stories.pick(ALEX, "2")["id"], a)
        self.assertIsNone(stories.pick(JORDAN, "1"))
        self.assertIn("playing", stories.list_text(ALEX))

    def test_rating_reaches_narrator(self):
        config.update(story_rating="family")
        sid, _ = stories.begin(ALEX, "Alex", "Pirates", self.brain)
        self.assertIn("Suitable for all ages", self.brain.prompts[-1])


class ChatTests(unittest.TestCase):
    def setUp(self):
        fresh()
        self.brain = FakeBrain()
        patcher = mock.patch.object(brains, "make", return_value=self.brain)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.a = fake_assistant()

    def texts(self):
        return [t for _, t in self.a.sent]

    def test_story_flow_in_telegram(self):
        self.a._handle(msg(ALEX, "/newstory"))
        self.assertIn("What should the story be", self.texts()[-1])
        self.a._handle(msg(ALEX, "Desert survival"))
        self.assertTrue(any("Dunes of Ash" in t for t in self.texts()))
        with mock.patch.object(self.brain, "reply") as normal:
            self.a._handle(msg(ALEX, "I climb the dune"))
            normal.assert_not_called()                      # in a story, the narrator answers
        self.assertEqual(self.texts()[-1], "Narration 2.")
        self.assertEqual(db.recent_messages(10, ALEX), [])  # story turns stay out of Miles's chat history

        self.a._handle(msg(ALEX, "/sheet"))
        self.assertIn("HP: 10", self.texts()[-1])
        self.a._handle(msg(ALEX, "/done"))
        self.assertIn("Paused", self.texts()[-1])
        with mock.patch.object(self.brain, "reply", return_value="Normal Miles here.") as normal:
            self.a._handle(msg(ALEX, "what's for dinner"))
            normal.assert_called_once()
        self.a._handle(msg(ALEX, "/story 1"))
        self.assertIn("Back in the story", self.texts()[-1])
        self.a._handle(msg(ALEX, "/story delete 1"))
        self.assertIn("Deleted", self.texts()[-1])
        self.assertEqual(stories.mine(ALEX), [])

    def test_partner_is_not_pulled_into_my_story(self):
        self.a._handle(msg(ALEX, "/newstory Pirates"))
        with mock.patch.object(self.brain, "reply", return_value="Hi Jordan.") as normal:
            self.a._handle(msg(JORDAN, "hello"))
            normal.assert_called_once()

    def test_group_chat_stays_out_of_stories(self):
        family.set_group_chat(-500)
        self.a._handle(msg(ALEX, "/newstory Pirates", chat=-500, chat_type="group"))
        self.assertIn("one-on-one", self.texts()[-1])
        self.assertEqual(stories.mine(ALEX), [])

    def test_brain_error_is_reported(self):
        self.a._handle(msg(ALEX, "/newstory Pirates"))
        self.brain.write = mock.Mock(side_effect=brains.BrainError("Gemini's free limit is used up for now."))
        self.a._handle(msg(ALEX, "I raise the sails"))
        self.assertIn("free limit", self.texts()[-1])
        self.assertEqual(len(stories.turns(stories.active(ALEX)["id"])), 1)


if __name__ == "__main__":
    unittest.main()
