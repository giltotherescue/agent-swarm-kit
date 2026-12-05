"""CI cost controls (.github/workflows/tests.yml, scripts/ci_docs_only.py): pushes test only main, a newer PR push
cancels the older run, and a docs-only PR runs just the tests that name a changed doc while still reporting success."""
import importlib.util
import io
import os
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("ci_docs_only", os.path.join(ROOT, "scripts", "ci_docs_only.py"))
ci = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci)


def tracked_files():
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return out.splitlines()


class Plan(unittest.TestCase):
    def run_main(self, text):
        out = io.StringIO()
        ci.main(io.StringIO(text), out)
        return dict(line.split("=", 1) for line in out.getvalue().splitlines())

    def test_code_tests_workflow_and_packaging_run_everything(self):
        for p in ("server/swarm_worker.py", "tests/test_authz.py", ".github/workflows/tests.yml", "VERSION",
                  "scripts/ci_docs_only.py", "templates/task-brief.md", "server/worker-card.md",
                  "skills/huh/SKILL.md", "docs/images/src/build.py", "docs/images/src/fetch-fonts.sh",
                  "config/swarm.env.example", "docs/sub/page.md", "notes.md"):
            self.assertEqual(ci.plan([p])[0], "full", p)
        self.assertEqual(ci.plan(["CHANGELOG.md", "server/swarm_backend.py"])[0], "full")

    def test_empty_or_broken_input_runs_everything(self):
        self.assertEqual(self.run_main(""), {"mode": "full", "tests": ""})
        self.assertEqual(self.run_main("\n  \n"), {"mode": "full", "tests": ""})

    def test_docs_only_runs_tests_that_name_the_doc(self):
        self.assertEqual(ci.plan(["LICENSE"])[0], "docs")
        self.assertEqual(ci.plan(["docs/zz-" + "unnamed-page.md"]), ("docs", []))  # split so no test names it
        mode, tests = ci.plan(["docs/backend.md"])
        self.assertEqual(mode, "docs")
        self.assertIn("test_authz", tests)  # pins the route table
        self.assertIn("test_templates", ci.plan(["docs/which-tool-when.md"])[1])  # read through a loop variable
        self.assertIn("test_templates", ci.plan(["SETUP-WITH-GROKBOT.md"])[1])
        self.assertIn("test_diagram_claims", ci.plan(["README.md", "docs/how-it-works.md"])[1])
        self.assertEqual(self.run_main("docs/images/review-loop.png\n")["mode"], "docs")

    def test_skippable_set_holds_only_docs_and_images(self):
        skipped = [f for f in tracked_files() if ci.skippable(f)]
        self.assertIn("docs/backend.md", skipped)
        for f in skipped:
            self.assertTrue(f == "LICENSE" or f.endswith((".md", ".png", ".webp", ".svg", ".txt")), f)
            self.assertFalse(f.startswith(("server/", "tests/", "scripts/", "templates/", "skills/", "config/", ".github/")), f)


class Workflow(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, ".github", "workflows", "tests.yml"), encoding="utf-8") as fh:
            self.text = fh.read()

    def test_push_runs_only_on_main_and_drafts_stay_covered(self):
        self.assertRegex(self.text, r"\n  push:\n(?:\s*#.*\n)*    branches: \[main\]\n")
        self.assertRegex(self.text, r"\n  pull_request:\n")
        self.assertNotIn("types:", self.text)  # default types keep draft PRs running
        self.assertNotIn("draft", self.text.replace("drafts included", ""))

    def test_newer_pr_push_cancels_but_main_does_not(self):
        self.assertIn("github.event.pull_request.number || github.sha", self.text)
        self.assertIn("cancel-in-progress: ${{ github.event_name == 'pull_request' }}", self.text)

    def test_job_always_runs_so_ship_advice_sees_a_success(self):
        for key in ("paths:", "paths-ignore:"):
            self.assertNotIn(key, self.text)
        self.assertIn("timeout-minutes: 30", self.text)
        self.assertIn("python3 -m unittest discover -s tests", self.text)
        self.assertIn("if: steps.plan.outputs.mode != 'docs'\n", self.text)  # an empty plan runs it all
        self.assertIn('|| echo "mode=full"', self.text)  # so does a plan script that crashes
        self.assertIn("--no-renames", self.text)  # a rename from code into docs/ lists the code path too


if __name__ == "__main__":
    unittest.main()
