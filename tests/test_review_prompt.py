import os
import unittest

P = os.path.join(os.path.dirname(__file__), "..", "templates", "review-prompt.md")


class ReviewPromptTest(unittest.TestCase):
    def test_claims_not_evidence(self):
        t = open(P).read()
        self.assertIn("claims to check, not evidence", t)
        self.assertIn("Risks checked", t)
        self.assertIn("do not infer that it passed", t)
        self.assertIn("{{PR}}", t)


if __name__ == "__main__":
    unittest.main()
