import unittest
from pathlib import Path

from helpers import SERVER

import swarm_worker

TEMPLATES = Path(SERVER).parent / "templates"


class ReviewPromptTest(unittest.TestCase):
    def test_claims_not_evidence(self):
        t = (TEMPLATES / "review-prompt.md").read_text()
        self.assertIn("claims to check, not evidence", t)
        self.assertIn("Risks checked", t)
        self.assertIn("do not infer that it passed", t)
        self.assertIn("{{PR}}", t)

    def test_review_templates_use_the_same_verdict_and_the_actual_base(self):
        for name in ("review-prompt.md", "review-recheck-prompt.md"):
            with self.subTest(name=name):
                template = (TEMPLATES / name).read_text()
                self.assertIn("first line must be exactly `Verdict: PASS`", template)
                self.assertIn("`Verdict: FAIL`", template)
                self.assertIn("actual target branch", template)

    def test_shared_guidance_uses_declared_kind_on_start_and_resume(self):
        for mode in ("start", "resume"):
            with self.subTest(mode=mode):
                report = swarm_worker.build_prompt({"kind": "review", "prompt": "Review this."}, mode)
                self.assertIn("- code-review:", report)
                self.assertNotIn("- code-change:", report)
                self.assertIn("Skills used:", report)
        prompt = "The words 'code review' do not change this task's kind."
        research = swarm_worker.build_prompt({"kind": "research", "prompt": prompt})
        self.assertIn("- research-evidence:", research)
        guessed = swarm_worker.build_prompt({"kind": "custom", "prompt": prompt})
        script = swarm_worker.build_prompt({"kind": "code", "command": "true", "prompt": prompt})
        self.assertNotIn("## Shared job skill", guessed)
        self.assertNotIn("## Shared job skill", script)


if __name__ == "__main__":
    unittest.main()
