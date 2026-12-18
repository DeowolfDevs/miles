"""Paperless-ngx filing and finding. Paperless is faked; nothing leaves the machine.

Run: python -m unittest discover -s tests
"""

import json
import os
import tempfile
import unittest
from unittest import mock

HOME = os.environ.get("MILES_HOME") or tempfile.mkdtemp(prefix="miles-test-")
os.environ["MILES_HOME"] = HOME

import importlib  # noqa: E402

from miles import config, db, expenses, family, net, paperless, tools  # noqa: E402

tf = importlib.import_module("test_family")


class FakePaperless:
    def __init__(self, up=True):
        self.up, self.uploads, self.tags = up, [], {"miles": 1}

    def __call__(self, method, url, json_body=None, data=None, headers=None, raw=False, timeout=None):
        if not self.up:
            raise OSError("connection refused")
        if headers.get("Authorization") != "Token good":
            raise net.HttpError(401, "Invalid token")
        path = url.split("/api", 1)[1]
        if path.startswith("/documents/?page_size=1"):
            return {"count": 42, "results": []}
        if path.startswith("/tags/?"):
            name = url.split("name__iexact=", 1)[1].split("&")[0].replace("+", " ").lower()
            return {"results": [{"id": self.tags[name], "name": name}] if name in self.tags else []}
        if path == "/tags/" and method == "POST":
            self.tags[json_body["name"].lower()] = len(self.tags) + 1
            return {"id": self.tags[json_body["name"].lower()]}
        if path == "/documents/post_document/":
            self.uploads.append((data, headers["Content-Type"]))
            return "task-uuid"
        if path.startswith("/documents/?query="):
            return {"count": 1, "results": [{"id": 7, "title": "Truck insurance card", "created": "2026-03-01T00:00:00",
                                             "__search_hit__": {"highlights": "Policy <span class=\"match\">TRK-118</span>"}}]}
        if path.startswith("/documents/7/download/"):
            return b"%PDF-1.4 fake", {"Content-Disposition": 'attachment; filename="insurance card.pdf"'}
        raise AssertionError(f"{method} {url}")


class PaperlessTests(unittest.TestCase):
    def setUp(self):
        tf.fresh()
        paperless._tag_ids.clear()
        self.fake = FakePaperless()
        self.patch = mock.patch("miles.net.request", side_effect=self.fake)
        self.patch.start()
        self.nokick = mock.patch.object(paperless, "_kick", lambda: None)   # flush explicitly, no background race
        self.nokick.start()

    def tearDown(self):
        self.patch.stop()
        self.nokick.stop()

    def connect(self):
        self.assertEqual(paperless.connect("localhost:8000/api", "good"), 42)

    def receipt(self):
        return expenses.save_receipt(b"\xff\xd8 jpeg", "jpg", "2026-12-03")

    def test_connect_checks_token(self):
        with self.assertRaisesRegex(paperless.PaperlessError, "didn't accept"):
            paperless.connect("http://localhost:8000", "bad")
        self.connect()
        self.assertEqual(paperless.settings()["url"], "http://localhost:8000")
        self.assertNotIn("good", config.paths.config_file().read_text())

    def test_receipt_filed_with_tags_once(self):
        self.connect()
        name = self.receipt()
        family.set_speaker(tf.ALEX)
        try:
            out = tools.call("log_expense", {"date": "2026-12-03", "category": "fuel", "amount": 612.4,
                                             "vendor": "Love's #412", "receipt": name})
        finally:
            family.set_speaker(None)
        self.assertIn("Filed in Paperless", out)
        paperless.flush()
        self.assertEqual(len(self.fake.uploads), 1)
        body = self.fake.uploads[0][0]
        self.assertIn(b'name="title"\r\n\r\nReceipt Love\'s #412 $612.40', body)
        self.assertIn(b'name="created"\r\n\r\n2026-12-03', body)
        self.assertEqual(body.count(b'name="tags"'), 4)          # Miles, Receipt, Fuel (category), Fuel (extra)
        self.assertIn(b"\xff\xd8 jpeg", body)
        self.assertIn("already filed", tools.call("file_document", {"file": name, "title": "again"}))

    def test_queue_survives_paperless_being_down(self):
        self.connect()
        self.fake.up = False
        paperless.queue_bytes(b"%PDF", "statement.pdf", "Metro statement", "2026-12-17", ["Bill"])
        self.assertEqual(paperless.flush(), 0)
        self.assertEqual(paperless.waiting(), 1)
        self.assertIn("Couldn't reach Paperless", db.get("paperless_error"))
        self.fake.up = True
        db.execute("UPDATE paperless_queue SET next_try = 0")
        self.assertEqual(paperless.flush(), 1)
        self.assertEqual(paperless.waiting(), 0)
        self.assertEqual(list(paperless.outbox_dir().iterdir()), [])     # temporary copy cleaned up

    def test_only_miles_files_can_be_filed(self):
        self.connect()
        self.assertIn("can't find", tools.call("file_document", {"file": "../../secrets.json", "title": "x"}))
        self.assertIsNone(paperless.receipt_path("../config.json"))

    def test_find_and_send_document(self):
        self.connect()
        found = tools.call("find_document", {"query": "truck insurance"})
        self.assertIn("#7 Truck insurance card (2026-03-01) — …Policy TRK-118…", found)
        family.set_speaker(tf.JORDAN)
        try:
            self.assertIn("Sending insurance card.pdf", tools.call("send_document", {"id": 7}))
        finally:
            family.set_speaker(None)
        a = tf.fake_assistant()
        a.flush_outbox()
        self.assertEqual([(c, n, d) for c, n, d in a.docs], [(tf.JORDAN, "insurance card.pdf", b"%PDF-1.4 fake")])

    def test_leftover_photo_and_not_connected(self):
        name = self.receipt()
        self.assertIn("isn't connected", tools.call("file_document", {"file": name, "title": "Flyer"}))
        self.connect()
        a = tf.fake_assistant()
        family.set_speaker(tf.JORDAN)
        try:
            a._file_leftover_photo(name)
        finally:
            family.set_speaker(None)
        paperless.flush()
        self.assertIn(b"Photo from Jordan", self.fake.uploads[0][0])

    def test_bill_pdf_from_email_filed(self):
        from miles import mail
        self.connect()
        item = {"from": "billing@metropower.com", "from_name": "Metro", "subject": "Your bill", "date": "2026-12-17 09:00",
                "body": "", "links": [], "uid": 1, "pdfs": [("Dec-statement.pdf", b"%PDF-1.7 bill")]}
        brain = mock.Mock()
        brain.ask.return_value = json.dumps({"items": [{"email": 1, "kind": "bill", "tag": "bill", "importance": 2,
                                                         "bill": {"name": "Metro Electric", "amount": 142.37, "due": "2099-01-05"}}]})
        with mock.patch.object(mail, "fetch_new", return_value=[item]), mock.patch("miles.brains.make", return_value=brain):
            text = mail.check(tf.JORDAN)
        self.assertIn("Filed Dec-statement.pdf in Paperless", text)
        paperless.flush()
        self.assertIn(b"Metro Electric statement 2099-01-05", self.fake.uploads[0][0])
        self.assertIn(b"%PDF-1.7 bill", self.fake.uploads[0][0])


if __name__ == "__main__":
    unittest.main()
