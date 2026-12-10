import unittest
from pathlib import Path

from helpers import SERVER

import swarm_worker

TEMPLATES = Path(SERVER).parent / "templates"


class ReviewPromptTest(unittest.TestCase):
    def test_fresh_recheck_retains_scope_and_owner_answers_not_saved_next_step(self):
        for follow_up in (False, True):
            with self.subTest(follow_up=follow_up):
                task = {"kind": "review", "pr_number": 12, "parent_id": "prior-review", "follow_up": follow_up,
                        "prompt": "Recheck the supplied finding.", "outcome": "next", "attempts": 2,
                        "next_step": "Legacy reviewer conclusion.", "answers": [{"text": "Earlier owner clarification."}]}
                for answer in (None, "Current owner clarification."):
                    prompt = swarm_worker.build_prompt(dict(task, pending_answer=answer))
                    self.assertIn(task["prompt"], prompt)
                    self.assertIn("Earlier owner clarification.", prompt)
                    self.assertNotIn(task["next_step"], prompt)
                    if answer:
                        self.assertIn(answer, prompt)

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

    def test_review_templates_limit_new_findings_to_the_change(self):
        for name in ("review-prompt.md", "review-recheck-prompt.md"):
            with self.subTest(name=name):
                template = (TEMPLATES / name).read_text()
                self.assertIn("Except for base and CI", template)
                self.assertRegex(template, r"introduces? or materially worsens?")
                self.assertIn("Skip nits", template)
                self.assertIn("Report a repeated pattern once", template)
        recheck = (TEMPLATES / "review-recheck-prompt.md").read_text()
        self.assertIn("Keep every unresolved supplied blocker", recheck)
        self.assertIn("Do not reopen fixed findings without evidence of a regression", recheck)


if __name__ == "__main__":
    unittest.main()
