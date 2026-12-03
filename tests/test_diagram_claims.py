"""The diagram text and its alt text must not overstate review delivery, trust levels or the kill switch (PR 64 review)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "docs/images/src/build.py"
DOCS = [ROOT / "README.md", ROOT / "docs/how-it-works.md"]


def flat(text):
    return re.sub(r"\s+", " ", text)


def fn_source(name):
    src = BUILD.read_text()
    m = re.search(r"^def " + name + r"\(\):\n(.*?)(?=^def |^if __name__)", src, re.M | re.S)
    assert m, name
    return flat(m.group(1))


def alt(doc, image):
    text = doc.read_text()
    if doc.name == "README.md":
        m = re.search(r'<img src="docs/images/' + re.escape(image) + r'"[^>]*alt="([^"]*)"', text)
    else:
        m = re.search(r"!\[([^\]]*)\]\(images/" + re.escape(image) + r"\)", text)
    assert m, (doc, image)
    return m.group(1)


class ReviewLoop(unittest.TestCase):
    def test_diagram_shows_bot_answering_the_task(self):
        s = fn_source("review_loop")
        for bad in ("no waiting for a poll", "right away", "straight back"):
            self.assertNotIn(bad, s)
        self.assertIn("poll bot", s)
        self.assertIn("answered list", s)
        self.assertIn("does not restart a task", s)
        self.assertIn("The bot answers", s)

    def test_decisions_diagram_does_not_promise_instant_delivery(self):
        s = fn_source("decisions_and_goals")
        for bad in ("right away", "Work resumes", "straight to the bot that filed it, at once",
                    "the answer puts it back in the queue"):
            self.assertNotIn(bad, s)
        self.assertIn("at its next check-in", s)
        self.assertIn("answers the task waiting on you", s)

    def test_alt_text_and_prose(self):
        for doc in DOCS:
            a = alt(doc, "review-loop.png")
            self.assertNotIn("straight to that bot", a)
            self.assertIn("poll bot", a)
            self.assertIn("answers the task", a)
            self.assertNotIn("gets the answer at once", flat(doc.read_text()))
        readme = flat(DOCS[0].read_text())
        self.assertNotIn("filed the card at once", readme)
        self.assertIn("does not restart a task by itself", readme)


class TrustLevels(unittest.TestCase):
    def test_move_up_only_when_you_set_them(self):
        self.assertIn("move up only when you set them", fn_source("trust_levels"))
        readme = flat(DOCS[0].read_text())
        self.assertIn("Spending, public sends and direction move up only when you set them", readme)
        self.assertNotIn("direction move only when", readme)
        for doc in DOCS:
            self.assertIn("move up only when you set them", alt(doc, "trust-levels.png"))


class KillSwitch(unittest.TestCase):
    def test_scope_is_limited(self):
        s = fn_source("guardrails")
        self.assertNotIn("stops everything", s)
        self.assertIn("Running tasks keep working", s)
        self.assertIn("direct API call", s)
        self.assertIn("A stop wins over the cap", s)
        for doc in DOCS:
            a = alt(doc, "guardrails.png")
            self.assertIn("running tasks keep working", a)
            self.assertIn("even under the cap", a)
        readme = flat(DOCS[0].read_text())
        self.assertIn("Running tasks keep working", readme)


if __name__ == "__main__":
    unittest.main()
