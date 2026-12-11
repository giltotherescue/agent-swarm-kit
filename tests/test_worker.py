"""Worker end to end with a fake agent CLI: question, answer, resume, done, script task."""
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "server"))

FAKE_AGENT = r"""#!/usr/bin/env bash
# fake run-agent: <provider> <model> <workdir> <prompt> [session]
cd "$3"
mkdir -p artifacts .task-context
echo "sess-123" > .task-context/session
if grep -q "Here is the answer" "$4"; then
  if grep -q 'starting a new model session' "$4"; then
    [[ -z "$5" ]] && grep -q 'Paint the fence' "$4" || exit 3
  else
    [[ "$5" == "sess-123" ]] || { echo "expected resume of sess-123, got '$5'"; exit 3; }
  fi
  printf '## Summary\nStatus: done\n\nPainted it %s.\n' "$(grep -o 'Use [a-z]*' "$4")" > REPORT.md
  echo chart > artifacts/chart.txt
  echo done > AGENT_STATUS
else
  printf '## Summary\nStatus: blocked\n' > REPORT.md
  printf 'blocked\nWhich color?\n' > AGENT_STATUS
  if grep -qx 'Activity log: yes' "$4"; then
    printf '%s\n' '{"kind":"blocked","summary":"Waiting for a color"}' > .task-context/activity-log.json
  fi
fi
"""

CHAIN_AGENT = r"""#!/usr/bin/env bash
# fake run-agent for chain cycles: checks the time limit, the fresh session and the handed-on checkpoint
cd "$3"
mkdir -p artifacts .task-context
echo "timeout=$SWARM_TASK_TIMEOUT session=${5:-none}" >> CALLS
note="first cycle"
if grep -q "cycle 1 of at most 2" "$4"; then
  echo "found bug A" > CHECKPOINT.md
elif grep -q "cycle 2 of at most 2" "$4"; then
  [[ ! -e CHECKPOINT.md ]] || { echo "stale checkpoint left in the folder"; exit 3; }
  grep -q "found bug A" .task-context/attachments/checkpoint.md && note="checkpoint ok"
fi
echo "sess-chain" > .task-context/session
printf '## Summary\nStatus: done\n\n%s\n' "$note" > REPORT.md
echo done > AGENT_STATUS
"""


class WorkerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        for name, val in (("admin", "adm"), ("worker", "wrk")):
            open(os.path.join(cls.tmp, name), "w").write(val)
        agent = os.path.join(cls.tmp, "fake-agent")
        open(agent, "w").write(FAKE_AGENT)
        os.chmod(agent, os.stat(agent).st_mode | stat.S_IEXEC)
        os.environ.update(SWARM_ADMIN_TOKEN_FILE=os.path.join(cls.tmp, "admin"),
                          SWARM_BACKEND_WORKER_TOKEN_FILE=os.path.join(cls.tmp, "worker"),
                          SWARM_WORKER_TOKEN_FILE=os.path.join(cls.tmp, "worker"),
                          SWARM_WORK_DIR=os.path.join(cls.tmp, "work"), SWARM_RUN_AGENT=agent,
                          SWARM_TASK_SCOPE="0", SWARM_QUIET="1", SWARM_AGENT_USER="",
                          SWARM_HANDOFF_DIR=os.path.join(cls.tmp, "handoff"), SWARM_RUNNER_DIR=os.path.join(cls.tmp, "runner"),
                          SWARM_BOT_KEYS_DIR=os.path.join(cls.tmp, "keys"), SWARM_HEARTBEAT_SECONDS="1")
        import swarm_backend as sb
        cls.srv, cls.api = sb.make_server(os.path.join(cls.tmp, "t.db"), "127.0.0.1:0")
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        os.environ["SWARM_URL"] = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        import swarm_worker
        cls.w = swarm_worker
        # The module reads settings at import; set them again in case another test file imported it first.
        w = swarm_worker
        w.URL = os.environ["SWARM_URL"]
        w.WORK = os.environ["SWARM_WORK_DIR"]
        w.HANDOFF = os.environ["SWARM_HANDOFF_DIR"]
        w.RUNNER_DIR = os.environ["SWARM_RUNNER_DIR"]
        w.RUN_AGENT = agent
        w.AGENT_USER = ""
        w.HEARTBEAT_SECONDS = 1
        w.STATE_FILE = os.path.join(cls.tmp, "runner", "runner-state.json")
        w.DRAIN_FILE = os.path.join(cls.tmp, "runner", "drain")
        cls.fake_agent = agent

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def admin(self, method, path, body=None):
        if method == "POST" and path == "/tasks" and isinstance(body, dict) and "owner" not in body and not body.get("follow_up"):
            body = dict(body, owner="tester")  # enqueue needs an owner
        r = urllib.request.Request(os.environ["SWARM_URL"] + path, method=method,
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": "Bearer adm", "Content-Type": "application/json"})
        with urllib.request.urlopen(r) as resp:
            data = resp.read()
            return json.loads(data) if resp.headers.get_content_type() == "application/json" else data.decode()

    def run_one(self, worker="test"):
        task = self.w.api("POST", "/worker/claim", {"worker": worker})["task"]
        sem = threading.BoundedSemaphore(1)
        sem.acquire()
        self.w.Runner(task, sem).run()
        return self.admin("GET", f"/tasks/{task['id']}")["task"]

    def tearDown(self):
        self.w.RUN_AGENT = self.fake_agent
        self.w.TIMEOUT = 14400

    def test_artifact_upload_omits_lfs_pointer_but_keeps_other_files(self):
        pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"a" * 64 + b"\nsize 2048\n"
        with tempfile.TemporaryDirectory(dir=self.tmp) as directory:
            agent = Path(directory, "artifact-agent")
            agent.write_bytes(b"#!/usr/bin/env bash\ncd \"$3\"\nmkdir -p artifacts\n"
                              b"cat > artifacts/image.png <<'POINTER'\n" + pointer + b"POINTER\n"
                              b"cp artifacts/image.png artifacts/example.txt\nprintf '\\nThis is documentation.\\n' >> artifacts/example.txt\n"
                              b"printf 'Status: done\\n' > REPORT.md\nprintf 'done\\n' > AGENT_STATUS\n")
            agent.chmod(0o700)
            self.w.RUN_AGENT = str(agent)
            tid = self.admin("POST", "/tasks", {"prompt": "Gather files"})["task"]["id"]
            task = self.run_one()
        self.assertEqual((task["id"], task["state"]), (tid, "done"))
        self.assertEqual(set(task["artifacts"]), {"example.txt", "ARTIFACTS-NOTE.txt"})
        note = self.admin("GET", f"/tasks/{tid}/artifacts/ARTIFACTS-NOTE.txt")
        self.assertIn("NOT UPLOADED: image.png (Git LFS pointer", note)

    def test_question_answer_resume(self):
        tid = self.admin("POST", "/tasks", {"prompt": "Paint the fence", "owner": "web"})["task"]["id"]
        t = self.run_one()
        self.assertEqual((t["id"], t["state"], t["question"]), (tid, "waiting", "Which color?"))
        self.admin("POST", f"/tasks/{tid}/answer", {"answer": "Use green"})
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        self.assertIn("Painted it Use green", self.admin("GET", f"/tasks/{tid}/report"))
        self.assertEqual(t["artifacts"], ["chart.txt"])

    def test_worker_records_activity_for_an_opted_in_task_once(self):
        self.admin("PUT", "/projects/fence", {})
        task = self.admin("POST", "/tasks", {"project": "fence", "owner": "web",
                                              "prompt": "Paint the fence\nActivity log: yes"})["task"]
        self.assertEqual(self.run_one()["state"], "waiting")
        route = "/activity-log?project=fence"
        entries = self.admin("GET", route)["entries"]
        self.assertEqual([(entry["bot"], entry["kind"], entry["summary"]) for entry in entries],
                         [("web", "blocked", "Waiting for a color")])
        self.admin("POST", f"/tasks/{task['id']}/answer", {"answer": "Use green"})
        self.assertEqual(self.run_one()["state"], "done")
        self.assertEqual(self.admin("GET", route)["entries"], entries)

    def test_answer_on_another_worker_starts_a_new_session(self):
        tid = self.admin("POST", "/tasks", {"prompt": "Paint the fence", "owner": "web"})["task"]["id"]
        original = self.run_one()
        self.assertEqual(original["state"], "waiting")
        self.w.api("POST", "/worker/claim", {"worker": "test", "draining": True})
        self.admin("POST", f"/tasks/{tid}/answer", {"answer": "Use green"})
        result = self.run_one("second-worker")
        self.assertEqual(result["state"], "done", result)
        self.assertEqual(result["workspace_host"], "second-worker")
        self.assertNotEqual(result["workdir"], original["workdir"])

    def test_chain_cycles_hand_on_a_checkpoint_with_a_fresh_session(self):
        chain_agent = os.path.join(self.tmp, "chain-agent")
        with open(chain_agent, "w") as fh:
            fh.write(CHAIN_AGENT)
        os.chmod(chain_agent, 0o755)
        self.w.RUN_AGENT = chain_agent
        root = self.admin("POST", "/tasks", {"prompt": "Polish the app", "chain": True, "max_cycles": 2,
                                             "timeout_minutes": 90})["task"]["id"]
        t1 = self.run_one()
        self.assertEqual((t1["id"], t1["state"]), (root, "done"), t1)
        self.assertEqual(self.admin("GET", f"/tasks/{root}/artifacts/checkpoint.md").strip(), "found bug A")
        t2 = self.run_one()
        self.assertEqual((t2["state"], t2["cycle"], t2["parent_id"]), ("done", 2, root), t2)
        calls = open(os.path.join(self.w.WORK, root, "CALLS")).read().splitlines()
        self.assertEqual(calls, ["timeout=5400 session=none", "timeout=5400 session=none"])
        self.assertIn("checkpoint ok", self.admin("GET", f"/tasks/{t2['id']}/report"))
        self.assertIsNone(self.w.api("POST", "/worker/claim", {"worker": "test"})["task"])  # cycle 2 was the last

    def test_script_task(self):
        tid = self.admin("POST", "/tasks", {"prompt": "run checks", "command": "echo hello-from-script; exit 3"})["task"]["id"]
        t = self.run_one()
        self.assertEqual((t["id"], t["state"], t["outcome"]), (tid, "failed", "script_failed"))
        log = self.admin("GET", f"/tasks/{tid}/artifacts/script.log")
        self.assertIn("hello-from-script", log)



REPO_AGENT = r"""#!/usr/bin/env bash
# fake run-agent for repo tasks. Words in the prompt drive it. The environment is scrubbed, so paths are baked in.
set -e
cd "$3"
P="$4"; S="${5:-}"
echo "$1 $S" >> CALLS
mkdir -p artifacts .task-context
[[ -n "$S" ]] || S="sess-$RANDOM"
echo "$S" > ".task-context/session-$1"
G=(git -c user.name=t -c user.email=t@example.com)
if grep -q "EXPECT_RESUME" "$P" && [[ "${5:-}" != sess-* ]]; then echo "expected a resumed session"; exit 3; fi
if grep -q "NEED_FILE" "$P"; then
  need=$(grep -o 'NEED_FILE [A-Za-z0-9_.-]*' "$P" | head -1 | cut -d' ' -f2)
  if [[ ! -f "$need" ]]; then printf '## Summary\nStatus: blocked\n' > REPORT.md; printf 'blocked\nmissing %s\n' "$need" > AGENT_STATUS; exit 0; fi
fi
if grep -q "LEAK" "$P"; then echo "token=gh""p_$(printf 'A%.0s' $(seq 36))" > leak.txt; git add leak.txt; "${G[@]}" commit -qm leak; fi
if grep -q "SLEEP" "$P"; then trap '' TERM; sleep 60; fi
f=$(grep -o 'COMMIT [A-Za-z0-9_.-]*' "$P" | head -1 | cut -d' ' -f2 || true)
if [[ -n "$f" ]]; then echo "$f" > "$f"; git add "$f"; "${G[@]}" commit -qm "add $f"; fi
if grep -q "REVIEW" "$P" || grep -q "path:line" "$P"; then
  if grep -q "path:line" "$P"; then printf '## Summary\nStatus: done\n\n## Findings\n- High: bad thing at server/run-agent:42\n' > REPORT.md
  else printf '## Summary\nStatus: done\n\n## Findings\n- High: bad thing somewhere\n' > REPORT.md; fi
else printf '## Summary\nStatus: done\n\nDid it.\n' > REPORT.md; fi
echo done > AGENT_STATUS
"""


LIMIT_AGENT = r"""#!/usr/bin/env bash
# fake run-agent: claude is out of quota, codex works
cd "$3"
echo "$1" >> CALLS
[[ "$1" == claude ]] && exit 75
mkdir -p .task-context
printf '## Summary\nStatus: done\n\n## Must-fix findings\n- None\n' > REPORT.md
echo done > AGENT_STATUS
"""


class ReviewIndependenceTest(WorkerTest):
    """docs/code-review.md: a policy review stays on the family that did not write the code."""

    def agent(self):
        path = os.path.join(self.tmp, "limit-agent")
        open(path, "w").write(LIMIT_AGENT)
        os.chmod(path, 0o755)
        self.w.RUN_AGENT = path

    def calls(self, tid):
        p = os.path.join(self.w.WORK, tid, "CALLS")
        return open(p).read().split() if os.path.exists(p) else []

    def test_usage_limit_does_not_fall_back_to_the_author_family(self):
        self.agent()
        os.environ["SWARM_FALLBACK_PROVIDER"] = "codex"
        try:
            tid = self.admin("POST", "/tasks", {"prompt": "<!-- swarm-review: round=1 tier=ordinary model=policy author=codex -->\nReview",
                                                "kind": "review", "report_only": True, "provider": "claude"})["task"]["id"]
            t = self.run_one()
            self.assertEqual(self.calls(tid), ["claude"], "no codex fallback for codex-written code")
            self.assertNotEqual(t["state"], "done", t)
            if t["state"] in ("queued", "waiting"):
                self.admin("POST", f"/tasks/{tid}/cancel", {})
            # An unmarked task keeps the ordinary fallback.
            tid = self.admin("POST", "/tasks", {"prompt": "Plain work", "provider": "claude"})["task"]["id"]
            t = self.run_one()
            self.assertEqual(self.calls(tid), ["claude", "codex"])
            self.assertEqual(t["state"], "done", t)
        finally:
            os.environ.pop("SWARM_FALLBACK_PROVIDER", None)

    def test_same_family_reviewer_is_refused(self):
        self.agent()
        tid = self.admin("POST", "/tasks", {"prompt": "<!-- swarm-review: round=1 tier=ordinary model=policy author=codex -->\nReview",
                                            "kind": "review", "report_only": True, "provider": "codex"})["task"]["id"]
        t = self.run_one()
        self.assertEqual(t["state"], "failed", t)
        self.assertIn("family that wrote the code", t["error"])
        self.assertEqual(self.calls(tid), [], "no model ran")


class ReviewPolicyUnitTest(unittest.TestCase):
    """Runner pieces without a backend: publication gate and non-UTF-8 diffs."""

    @classmethod
    def setUpClass(cls):
        import swarm_worker
        cls.w = swarm_worker

    def runner(self, task, **attrs):
        r = self.w.Runner.__new__(self.w.Runner)
        r.task, r.warnings = task, []
        for k, v in attrs.items():
            setattr(r, k, v)
        return r

    def test_followups_are_not_published_without_a_trusted_opt_in(self):
        out = tempfile.mkdtemp()
        open(os.path.join(out, "REPORT.md"), "w").write("## Must-fix findings\n- None\n## Follow-up findings\n- a.py:1 clamp\n")
        open(os.path.join(out, "AGENT_STATUS"), "w").write("done\n")
        ran, real = [], self.w.sh
        issue_url = "https://github.com/acme/site/issues/1"
        existing_issue = ""
        create_status = 0

        def gh(cmd, **kwargs):
            ran.append(cmd[:3])
            stdout = {"user": "review-bot\n", "list": existing_issue}.get(cmd[2], issue_url + "\n")
            return subprocess.CompletedProcess(cmd, create_status if cmd[2] == "create" else 0, stdout, "")

        self.w.sh = gh
        patterns = mock.patch.object(self.w, "secret_patterns", return_value=[re.compile(r"never-matches")])
        patterns.start()
        self.addCleanup(patterns.stop)
        try:
            base = {"id": "t1", "repo": "acme/site", "pr_number": 4}
            note = self.runner(dict(base, untrusted=1, review_followups=1), outbox=out, clone=out).file_followups({})
            self.assertIn("untrusted input", note)
            note = self.runner(dict(base, review_followups=0), outbox=out, clone=out).file_followups({})
            self.assertIn("not filed", note)
            note = self.runner(base, outbox=out, clone=out).file_followups({})  # a task from before the stored opt-in
            self.assertIn("not filed", note)
            # a marker (or quoted marker) in the prompt is not permission
            quoted = dict(base, prompt="<!-- swarm-review: round=1 tier=none model=policy followups=issue -->\nReview.")
            note = self.runner(quoted, outbox=out, clone=out).file_followups({"followups": "issue"})
            self.assertIn("not filed", note)
            self.assertEqual(ran, [], "no gh call")
            gated = []

            def runner(decision):
                r = self.runner(dict(base, review_followups=1), outbox=out, clone=out, claim_id="c1")
                r.tapi = lambda m, path, body=None, **k: ran.append("gate") or gated.append((path, body)) or (
                    decision() if callable(decision) else {"decision": decision})
                return r
            # The outbound gate decides, with the live claim: held (a card asks a human), denied, stopped (kill switch),
            # a lost claim or a gate error keep the residuals in the report.
            for decision in ("held", "denied", "stopped", None):
                self.assertIn("not filed", runner(decision).file_followups({}))

            def lost():
                raise self.w.ClaimLost("claim ended")

            def broken():
                raise OSError("backend down")
            self.assertIn("claim ended", runner(lost).file_followups({}))
            self.assertIn("outbound check failed", runner(broken).file_followups({}))
            before_write = [["gh", "api", "user"], ["gh", "issue", "list"], "gate"]
            self.assertEqual(ran, before_write * 6, "only reads without an allowed outbound check")
            path, body = gated[0]
            self.assertEqual((path, body["claim_id"], body["kind"], body["count"]), ("/outbound", "c1", "publish", 1))
            self.assertIn("acme/site PR #4", body["what"])
            self.assertRegex(body["what"], r"sha256 [0-9a-f]{16}")
            self.assertIs(body["allow_hold"], False)
            ran.clear()
            self.assertIn("publish cap", runner(lambda: {"decision": "denied", "reason": "over_cap_no_hold"}).file_followups({}))
            self.assertEqual(ran, before_write)
            ran.clear()
            create_status = 1
            self.assertIn("could not open", runner("allowed").file_followups({}))
            self.assertEqual(ran, before_write + [["gh", "issue", "create"]])
            ran.clear()
            note = runner(lambda: {"decision": "allowed", "replay": True}).file_followups({})
            self.assertIn("may already have been filed", note)
            self.assertIn("filing was not confirmed", note)
            self.assertEqual(ran, before_write, "a replayed allow does not send again")
            create_status = 0
            for write in ("create", "comment"):
                ran.clear()
                gated.clear()
                self.assertEqual(runner("allowed").file_followups({}), issue_url)
                self.assertEqual(ran, before_write + [["gh", "issue", write]])
                self.assertEqual([body["count"] for _, body in gated], [1])
                existing_issue = issue_url
            # A follow-up that looks like a secret is never sent, and never reaches the gate either.
            ran.clear()
            gated.clear()
            real_pats = self.w.secret_patterns
            self.w.secret_patterns = lambda: [re.compile(r"clamp")]
            try:
                self.assertIn("secret", runner("allowed").file_followups({}))
            finally:
                self.w.secret_patterns = real_pats
            self.assertEqual((ran, gated), ([], []))
        finally:
            self.w.sh = real

    def test_followups_refuse_missing_empty_or_invalid_secret_patterns(self):
        with tempfile.TemporaryDirectory() as out:
            with open(os.path.join(out, "REPORT.md"), "w") as report:
                report.write("## Follow-up findings\n- a.py:1 follow up\n")
            with open(os.path.join(out, "AGENT_STATUS"), "w") as status:
                status.write("done\n")
            task = {"id": "t1", "repo": "acme/site", "pr_number": 4, "review_followups": 1}
            runner = self.runner(task, outbox=out, clone=out, tapi=mock.Mock())
            path = os.path.join(out, "secret-patterns.txt")
            with mock.patch.object(self.w, "PATTERNS_FILE", path), mock.patch.object(self.w, "sh") as gh:
                for text in (None, "# No patterns\n", "[\n"):
                    if text is not None:
                        with open(path, "w") as patterns:
                            patterns.write(text)
                    self.assertIn("no usable secret-scan patterns", runner.file_followups({}))
                gh.assert_not_called()
                runner.tapi.assert_not_called()

    def test_non_utf8_diff_does_not_abort_tier_selection(self):
        repo = tempfile.mkdtemp()
        g = ["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True)
        open(os.path.join(repo, "fr.po"), "wb").write('msgstr "caf\u00e9"\n'.encode("latin-1"))
        subprocess.run(g + ["add", "."], check=True)
        subprocess.run(g + ["commit", "-qm", "init"], check=True)
        subprocess.run(g + ["checkout", "-qb", "feat"], check=True)
        open(os.path.join(repo, "fr.po"), "wb").write('msgstr "th\u00e9 \u00e0 la cr\u00e8me"\n'.encode("latin-1"))
        subprocess.run(g + ["commit", "-qam", "translate"], check=True)
        for marker, want in (("tier=auto", "ordinary"), ("tier=high", "high")):
            task = {"id": "t2", "repo": "acme/site", "prompt": f"<!-- swarm-review: round=1 {marker} model=policy -->"}
            p = self.runner(task, clone=repo, pr_base="main", branch="feat").review_policy()
            self.assertEqual(p["tier"], want, p)
        p = self.runner(task, clone=repo, pr_base="main", branch="feat").review_policy()
        self.assertEqual(p["round"], 1)


class RepoWorkerTest(WorkerTest):
    """The runner clones and pushes from its own copy; the agent only gets a bundle (must-fix 1, 5, 8)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.git_root = os.path.join(cls.tmp, "remotes")
        bare = os.path.join(cls.git_root, "acme", "site.git")
        os.makedirs(os.path.dirname(bare))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", bare], check=True)
        seed = os.path.join(cls.tmp, "seed")
        subprocess.run(["git", "clone", "-q", bare, seed], check=True, capture_output=True)
        open(os.path.join(seed, "README.md"), "w").write("site\n")
        g = ["git", "-C", seed, "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(g + ["add", "."], check=True)
        subprocess.run(g + ["commit", "-qm", "init"], check=True)
        subprocess.run(g + ["push", "-q", "origin", "HEAD:main"], check=True, capture_output=True)
        cls.bare = bare
        cls.repo_agent = os.path.join(cls.tmp, "repo-agent")
        open(cls.repo_agent, "w").write(REPO_AGENT)
        os.chmod(cls.repo_agent, 0o755)
        cls.w.GIT_URL = "file://" + cls.git_root + "/{repo}.git"

    def setUp(self):
        self.w.RUN_AGENT = self.repo_agent

    def files_on(self, branch):
        r = subprocess.run(["git", "-C", self.bare, "ls-tree", "--name-only", branch], capture_output=True, text=True)
        return sorted(r.stdout.split()) if r.returncode == 0 else None

    test_question_answer_resume = None
    test_worker_records_activity_for_an_opted_in_task_once = None
    test_answer_on_another_worker_starts_a_new_session = None
    test_script_task = None

    def test_pr_recheck_starts_fresh_with_legacy_saved_context(self):
        parent_id = self.admin("POST", "/tasks", {"prompt": "Prior review", "kind": "review", "report_only": True})["task"]["id"]
        self.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", parent_id)
        task_id = self.admin("POST", "/tasks", {
            "prompt": "<!-- swarm-review: round=2 tier=ordinary author=codex -->\nRecheck the supplied finding.",
            "follow_up": parent_id, "repo": "acme/site", "pr_number": 12,
            "kind": "review", "report_only": True, "provider": "claude", "model": "default",
        })["task"]["id"]
        legacy_workdir = os.path.join(self.w.WORK, parent_id)
        subprocess.run(["git", "clone", "-q", self.bare, legacy_workdir], check=True)
        with open(os.path.join(legacy_workdir, "REPORT.md"), "w") as report:
            report.write("Prior reviewer conclusion\n")
        with open(os.path.join(legacy_workdir, "prior-notes.txt"), "w") as notes:
            notes.write("Legacy work bundle content\n")
        git_args = ["git", "-C", legacy_workdir, "-c", "user.name=Reviewer", "-c", "user.email=reviewer"]
        subprocess.run(git_args + ["add", "prior-notes.txt"], check=True)
        subprocess.run(git_args + ["commit", "-qm", "Save legacy notes"], check=True)
        bundle = os.path.join(self.tmp, "legacy-review.bundle")
        subprocess.run(git_args + ["bundle", "create", bundle, "HEAD"], check=True)
        with open(bundle, "rb") as saved_bundle:
            data = saved_bundle.read()
        self.api.s.run("INSERT INTO files(task_id,kind,name,data,size,at) VALUES(?,?,?,?,?,?)",
                       task_id, "bundle", "work.bundle", data, len(data), int(time.time()))
        self.api.s.run("UPDATE tasks SET workdir = ?, workspace_host = 'test', session_id = ?, session_provider = 'claude',"
                       " session_model = 'older-model', attempts = 1, unpushed = 1 WHERE id = ?",
                       parent_id, "sess-prior-review", task_id)
        with mock.patch.object(self.w.Runner, "decide_branch", return_value="main"):
            result = self.run_one()
        self.assertEqual(result["state"], "done", result)
        self.assertNotEqual(result["workdir"], parent_id)
        self.assertFalse(os.path.exists(os.path.join(self.w.WORK, result["workdir"], "prior-notes.txt")))
        saved = self.api.s.one("SELECT session_id, session_model FROM tasks WHERE id = ?", task_id)
        self.assertTrue(saved["session_id"].startswith("sess-"))
        self.assertNotEqual(saved["session_id"], "sess-prior-review")
        self.assertEqual(saved["session_model"], "default")
        with open(os.path.join(self.w.WORK, result["workdir"], "CALLS")) as calls:
            self.assertEqual(calls.read().strip(), "claude")
        with open(os.path.join(legacy_workdir, "REPORT.md")) as report:
            self.assertEqual(report.read(), "Prior reviewer conclusion\n")

    def test_push_then_follow_up_resumes_the_parent_folder(self):
        tid = self.admin("POST", "/tasks", {"prompt": "COMMIT a.txt", "repo": "acme/site", "push": True})["task"]["id"]
        t = self.run_one()
        self.assertEqual((t["id"], t["state"]), (tid, "done"), t)
        self.assertEqual(t["pushed_branch"], f"agent/{tid}")
        self.assertEqual(self.files_on(f"agent/{tid}"), ["README.md", "a.txt"])
        self.assertEqual(self.files_on("main"), ["README.md"], "main is never touched")
        # Two follow-ups at once: the second is held behind the first.
        f1 = self.admin("POST", "/tasks", {"follow_up": tid, "prompt": "EXPECT_RESUME NEED_FILE a.txt COMMIT b.txt"})
        f2 = self.admin("POST", "/tasks", {"follow_up": tid, "prompt": "EXPECT_RESUME NEED_FILE b.txt COMMIT c.txt"})
        self.assertEqual(f2["held_behind"], f1["task"]["id"])
        self.assertEqual(f1["task"]["branch"], f"agent/{tid}")
        t1 = self.run_one()
        self.assertEqual((t1["id"], t1["state"]), (f1["task"]["id"], "done"), t1)
        self.assertEqual(t1["workdir"], tid, "follow-up ran in the parent's folder")
        t2 = self.run_one()
        self.assertEqual((t2["id"], t2["state"]), (f2["task"]["id"], "done"), t2)
        self.assertEqual(self.files_on(f"agent/{tid}"), ["README.md", "a.txt", "b.txt", "c.txt"])
        # Follow-up rules for tasks still in flight.
        q = self.admin("POST", "/tasks", {"prompt": "queued one", "repo": "acme/site"})["task"]["id"]
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.admin("POST", "/tasks", {"follow_up": q, "prompt": "more"})
        self.assertEqual(e.exception.code, 409)
        self.admin("POST", f"/tasks/{q}/cancel", {})

    def test_follow_up_restores_unpushed_parent_work(self):
        pid = self.admin("POST", "/tasks", {"prompt": "COMMIT local.txt", "repo": "acme/site"})["task"]["id"]
        p = self.run_one()
        # 0.8.0 done means landed: commits that exist only on the worker are not "done".
        self.assertEqual((p["state"], p["outcome"], p["unpushed"], p["unpushed_commits"]), ("waiting", "blocked", 1, 1), p)
        self.assertIn("NOT on GitHub", p["question"])
        self.assertIsNone(self.files_on(f"agent/{pid}"), "nothing was pushed")
        shutil.rmtree(os.path.join(self.w.WORK, pid))  # the folder is gone (cleanup or another worker)
        # The owner accepts the unlanded work as it is (marks it done); a follow-up must still restore it from the bundle.
        self.api.s.run("UPDATE tasks SET state = 'done', outcome = 'done', finished_at = 1 WHERE id = ?", pid)
        fid = self.admin("POST", "/tasks", {"follow_up": pid, "prompt": "NEED_FILE local.txt COMMIT more.txt", "push": True})["task"]["id"]
        t = self.run_one()
        self.assertEqual((t["id"], t["state"]), (fid, "done"), t)
        self.assertEqual(self.files_on(f"agent/{pid}"), ["README.md", "local.txt", "more.txt"])

    def test_follow_up_answers_a_waiting_parent(self):
        pid = self.admin("POST", "/tasks", {"prompt": "NEED_FILE nothing.txt", "repo": "acme/site", "push": True})["task"]["id"]
        self.assertEqual(self.run_one()["state"], "waiting")
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.admin("POST", "/tasks", {"follow_up": pid, "prompt": "go", "open_pr": True})
        self.assertEqual(e.exception.code, 400)
        r = self.admin("POST", "/tasks", {"follow_up": pid, "prompt": "Use the other file"})
        self.assertTrue(r["answered_parent"])
        self.assertEqual((r["task"]["id"], r["task"]["state"], r["task"]["pending_answer"]), (pid, "queued", "Use the other file"))
        self.admin("POST", f"/tasks/{pid}/cancel", {})

    def test_default_branch_is_never_pushed(self):
        self.admin("POST", "/tasks", {"prompt": "COMMIT x.txt", "repo": "acme/site", "push": True, "branch": "main"})
        t = self.run_one()
        self.assertEqual((t["state"], t["outcome"]), ("failed", "publish_failed"), t)
        self.assertEqual(self.files_on("main"), ["README.md"])

    def test_secret_in_new_lines_blocks_the_push(self):
        tid = self.admin("POST", "/tasks", {"prompt": "LEAK COMMIT y.txt", "repo": "acme/site", "push": True})["task"]["id"]
        t = self.run_one()
        self.assertEqual((t["state"], t["outcome"]), ("failed", "publish_failed"), t)
        self.assertIn("leak.txt:1", t["error"])
        self.assertNotIn("AAAAAAAA", t["error"])
        self.assertIsNone(self.files_on(f"agent/{tid}"))

    def test_cancel_stops_a_run_that_ignores_stop_signals(self):
        old = self.w.STOP_GRACE
        self.w.STOP_GRACE = "2"
        try:
            tid = self.admin("POST", "/tasks", {"prompt": "SLEEP COMMIT z.txt", "repo": "acme/site", "push": True})["task"]["id"]
            task = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
            sem = threading.BoundedSemaphore(1)
            sem.acquire()
            r = self.w.Runner(task, sem)
            th = threading.Thread(target=r.run)
            th.start()
            time.sleep(3)
            self.admin("POST", f"/tasks/{tid}/cancel", {})
            th.join(30)
            self.assertFalse(th.is_alive(), "runner stopped")
            t = self.admin("GET", f"/tasks/{tid}")["task"]
            self.assertEqual(t["state"], "cancelled")
            self.assertIsNone(self.files_on(f"agent/{tid}"), "nothing published after cancel")
            ps = subprocess.run(["pgrep", "-f", "sleep 60"], capture_output=True, text=True).stdout.split()
            pgid = int(open(os.path.join(self.w.WORK, ".swarm-pids", tid)).read())
            self.assertFalse(any(os.getpgid(int(p)) == pgid for p in ps if os.path.exists(f"/proc/{p}")), "agent killed")
        finally:
            self.w.STOP_GRACE = old

    def test_time_limit_marks_failed(self):
        self.w.TIMEOUT = 2
        os.environ["SWARM_TASK_TIMEOUT"] = "2"
        self.admin("POST", "/tasks", {"prompt": "slow", "command": "sleep 20"})
        t = self.run_one()
        os.environ.pop("SWARM_TASK_TIMEOUT")
        self.assertEqual((t["state"], t["outcome"]), ("failed", "timeout"), t)

    def test_review_gate_asks_once_for_path_line(self):
        tid = self.admin("POST", "/tasks", {"prompt": "REVIEW please", "kind": "review", "report_only": True})["task"]["id"]
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        self.assertIn("server/run-agent:42", self.admin("GET", f"/tasks/{tid}/report"))
        calls = open(os.path.join(self.w.WORK, tid, "CALLS")).read().splitlines()
        self.assertEqual(len(calls), 2)

    def test_review_policy_note_and_cap_stop(self):
        # docs/code-review.md: a marked review gets the tier and round in its report; past the cap no model runs
        tid = self.admin("POST", "/tasks", {"prompt": "<!-- swarm-review: round=1 tier=ordinary model=policy -->\nREVIEW please",
                                            "kind": "review", "report_only": True})["task"]["id"]
        self.assertEqual(self.run_one()["state"], "done")
        rep = self.admin("GET", f"/tasks/{tid}/report")
        self.assertIn("## Review policy", rep)
        self.assertIn("- Risk tier: ordinary (set by the caller)", rep)
        self.assertIn("- Round: 1 of at most 2", rep)
        tid = self.admin("POST", "/tasks", {"prompt": "<!-- swarm-review: round=3 tier=ordinary model=policy -->\nREVIEW again",
                                            "kind": "review", "report_only": True})["task"]["id"]
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        self.assertIn("Review cap reached", t["summary"])
        self.assertIn("No review ran", self.admin("GET", f"/tasks/{tid}/report"))
        self.assertFalse(os.path.exists(os.path.join(self.w.WORK, tid, "CALLS")), "no model ran")

    def test_agent_environment_holds_no_worker_token(self):
        tid = self.admin("POST", "/tasks", {"prompt": "show env", "command": "env > artifacts/env.txt; id -un >> artifacts/env.txt"})["task"]["id"]
        self.assertEqual(self.run_one()["state"], "done")
        env = self.admin("GET", f"/tasks/{tid}/artifacts/env.txt")
        self.assertNotIn("SWARM_WORKER_TOKEN_FILE", env)
        self.assertNotIn("wrk", [ln.split("=", 1)[-1] for ln in env.splitlines()])
        self.assertNotIn("SWARM_URL", env)
        self.assertIn("SWARM_TASK_ID=" + tid, env)


    def test_task_base_env_reaches_the_whole_task(self):
        # SHOPBOT_TEST_BASE=origin/<PR base> is in the task's own environment (a plain script, no shim), and an
        # unmapped project gets nothing. Unit cases: tests/test_task_base_env.py.
        for project, want in (("shopbot", True), ("other", False)):
            self.admin("POST", "/tasks", {"prompt": "env " + project, "command": "env > artifacts/env.txt"})
            task = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
            task.update(project=project, base="feat/y")
            sem = threading.BoundedSemaphore(1); sem.acquire()
            self.w.Runner(task, sem).run()
            env = self.admin("GET", f"/tasks/{task['id']}/artifacts/env.txt")
            self.assertEqual("SHOPBOT_TEST_BASE=origin/feat/y" in env, want, env)

    def test_failing_collector_diagnostic_is_redacted_in_log_and_finish(self):
        # A collector that fails while naming a token-shaped pin, with padding past the old 500-character cut.
        real = self.w.AGENT_EXEC
        wrap = os.path.join(self.tmp, "collect-fails")
        with open(wrap, "w") as fh:
            fh.write("#!/usr/bin/env bash\n"
                     "for a in \"$@\"; do if [[ $a == collect ]]; then\n"
                     "  printf 'gitlink scan failed at TOKEN=abcdefgh12345\\n' >&2; printf '%0486d' 0 | tr 0 p >&2; exit 1\n"
                     f"fi; done\nexec {real} \"$@\"\n")
        os.chmod(wrap, 0o755)
        sent, real_http = [], self.w.http
        def spy(method, path, *a, **k):
            if path.endswith("/finish"):
                sent.append(json.dumps(a[1] if len(a) > 1 else k.get("body")))
            return real_http(method, path, *a, **k)
        import contextlib, io
        buf = io.StringIO()
        self.w.AGENT_EXEC, self.w.http = wrap, spy
        try:
            tid = self.admin("POST", "/tasks", {"prompt": "Paint the fence", "owner": "web"})["task"]["id"]
            with contextlib.redirect_stdout(buf):
                t = self.run_one()
        finally:
            self.w.AGENT_EXEC, self.w.http = real, real_http
        self.assertEqual((t["id"], t["state"]), (tid, "failed"), t)
        self.assertTrue(sent, "a finish was sent")
        blob = buf.getvalue() + "\n".join(sent) + json.dumps(t)
        self.assertIn("agent-exec collect failed", blob)
        for frag in ("abcdefgh12345", "abcdefgh", "12345"):
            self.assertNotIn(frag, blob)

class PrepareContextTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.inbox = self.root / "handoff/inbox/job"
        self.context = self.root / "work/job/.task-context"
        (self.inbox / "attachments").mkdir(parents=True)

    def prepare(self, task="job", check=True):
        return subprocess.run([sys.executable, str(Path(HERE).parent / "server/agent-exec"),
                               "--work", str(self.root / "work"), "--handoff", str(self.root / "handoff"),
                               "prepare", task, "job"], check=check, capture_output=True, text=True)

    def test_resumed_run_only_sees_current_attachments(self):
        (self.inbox / "attachments/old.txt").write_text("old")
        (self.inbox / "attachments/current.txt").write_text("first")
        self.prepare()
        self.assertTrue((self.context / "attachments/old.txt").is_file())
        (self.inbox / "attachments/old.txt").unlink()
        (self.inbox / "attachments/current.txt").write_text("second")
        outside = self.root / "outside.txt"
        outside.write_text("unchanged")
        current = self.context / "attachments/current.txt"
        current.unlink()
        current.symlink_to(outside)

        self.assertEqual(json.loads(self.prepare().stdout)["state"], "existing")
        self.assertFalse((self.context / "attachments/old.txt").exists())
        self.assertFalse(current.is_symlink())
        self.assertEqual(current.read_text(), "second")
        self.assertEqual(outside.read_text(), "unchanged")

    def test_reused_folder_drops_prior_parent_files(self):
        (self.inbox / "parent").mkdir()
        (self.inbox / "parent/REPORT.md").write_text("prior report")
        self.prepare()
        self.assertTrue((self.context / "parent/REPORT.md").is_file())
        (self.inbox.parent / "follow-up").mkdir()
        self.prepare("follow-up")
        self.assertFalse((self.context / "parent").exists())

    def test_prepare_refuses_a_link_in_place_of_generated_folder(self):
        self.context.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        sentinel = outside / "keep.txt"
        sentinel.write_text("unchanged")
        (self.context / "attachments").symlink_to(outside)
        self.assertNotEqual(self.prepare(check=False).returncode, 0)
        self.assertEqual(sentinel.read_text(), "unchanged")


if __name__ == "__main__":
    unittest.main()
