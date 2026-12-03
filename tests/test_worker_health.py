"""Worker health guard, plain failure reasons, the live work log (task-update) and unclean review exits.

Ported from agent-control's 2026-12-02 changes (worker health guard + problem alerts, live work log, verdict recovery).
"""
import contextlib
import io
import json
import os
import runpy
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "server")
sys.path.insert(0, SERVER)
import swarm_health as sh  # noqa: E402

TASK_UPDATE = os.path.abspath(os.path.join(SERVER, "task-update"))

LAUNCH_FAIL_AGENT = r"""#!/usr/bin/env bash
cd "$3"; mkdir -p .task-context
echo "error: unknown option '--permission-mode'" > .task-context/agent-stderr.log
exit 1
"""

PROGRESS_AGENT = r"""#!/usr/bin/env bash
cd "$3"; mkdir -p .task-context
"%s" progress --percent 40 "Read the brief; drafting the page now."
sleep 3
"%s" progress "Page drafted; writing the report."
printf '## Summary\nStatus: done\n\nDone.\n' > REPORT.md
echo done > AGENT_STATUS
""" % (TASK_UPDATE, TASK_UPDATE)

MANY_NOTES_AGENT = r"""#!/usr/bin/env bash
cd "$3"; mkdir -p .task-context
for i in $(seq 1 12); do "%s" progress "Note $i"; done
printf '## Summary\nStatus: done\n\nDone.\n' > REPORT.md
echo done > AGENT_STATUS
""" % TASK_UPDATE

RESUME_AGENT = r"""#!/usr/bin/env bash
cd "$3"; mkdir -p .task-context
if grep -q "Here is the answer" "$4"; then
  "%s" progress "After the answer."
  printf '## Summary\nStatus: done\n\nDone.\n' > REPORT.md
  echo done > AGENT_STATUS
else
  "%s" progress "Before the question."
  printf '## Summary\nStatus: blocked\n' > REPORT.md
  printf 'blocked\nWhich color?\n' > AGENT_STATUS
fi
""" % (TASK_UPDATE, TASK_UPDATE)

UNCLEAN_REVIEW_AGENT = r"""#!/usr/bin/env bash
cd "$3"; mkdir -p .task-context
printf '## Summary\nStatus: done\n\n- server/run-agent:42 the limit regex misses 529\n' > REPORT.md
echo done > AGENT_STATUS
exit 1
"""

DONE_THEN_EXIT_CODE_AGENT = r"""#!/usr/bin/env bash
cd "$3"; mkdir -p .task-context
printf '## Summary\nStatus: done\n\nDone.\n' > REPORT.md
echo done > AGENT_STATUS
exit 1
"""


class HealthUnitTest(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(sh.classify("write failed: No space left on device"), "disk")
        self.assertEqual(sh.classify("OSError: [Errno 28] ENOSPC"), "disk")
        self.assertEqual(sh.classify("error: unknown option '--permission-mode'"), "launch")
        self.assertEqual(sh.classify("bash: claude: command not found"), "launch")
        self.assertIsNone(sh.classify("agent exited 1 without a valid AGENT_STATUS"))
        # disk wins: a full disk also breaks the CLI
        self.assertEqual(sh.classify("claude: command not found\nno space left on device"), "disk")

    def test_failure_reason(self):
        self.assertEqual(sh.failure_reason("worker_error", "x; worker health: launch (the AI tool failed to start)"),
                         ("launch", "the AI tool failed to start"))
        self.assertEqual(sh.failure_reason("no_status", "ENOSPC while writing"), ("disk", "the worker ran out of disk space"))
        self.assertEqual(sh.failure_reason("timeout", "the run hit its time limit")[0], "timeout")
        self.assertEqual(sh.failure_reason("lost", "worker stopped responding too many times")[0], "lost")
        self.assertEqual(sh.failure_reason("worker_error", "git clone failed: fatal: could not read from remote")[0], "checkout")
        self.assertEqual(sh.failure_reason("failed", "something odd"), (None, None))
        self.assertEqual(sh.failure_reason(None, None), (None, None))

    def test_check_disk_and_cli(self):
        tmp = tempfile.mkdtemp()
        self.assertEqual(sh.check(tmp, min_free_mb=10 ** 12, probe=lambda c: (False, None, ""))[0], "disk")
        ok = lambda c: (True, 0, "Usage: --permission-mode <mode>")  # noqa: E731
        self.assertIsNone(sh.check(tmp, min_free_mb=0, probe=ok))
        self.assertIsNone(sh.check(tmp, min_free_mb=0, probe=lambda c: (False, None, "")), "no CLI installed: nothing to check")
        self.assertEqual(sh.check(tmp, min_free_mb=0, probe=lambda c: (True, 0, "Usage: claude [options]")),
                         ("launch", "claude no longer accepts --permission-mode"))
        self.assertEqual(sh.check(tmp, min_free_mb=0, probe=lambda c: (True, 127, ""))[0], "launch")

        def boom(c):
            raise OSError("sudo: no tty")
        self.assertEqual(sh.check(tmp, min_free_mb=0, probe=boom)[0], "launch")

    def test_guard_trips_rechecks_and_clears(self):
        clock, results = [100.0], [("disk", "120 MB free, needs 1024 MB"), ("disk", "still full"), None]
        g = sh.Guard(lambda: results.pop(0), clock=lambda: clock[0], recheck=60)
        self.assertTrue(g.claim_ok())
        self.assertIsNone(g.note_failure("agent exited 1"))   # nothing disk- or launch-like: no check runs
        self.assertEqual(len(results), 3)
        self.assertTrue(g.claim_ok())
        self.assertEqual(g.note_failure("No space left on device"), "disk")   # the check confirms it
        self.assertEqual(g.report(), {"ok": False, "reason": "disk", "detail": "120 MB free, needs 1024 MB"})
        self.assertFalse(g.claim_ok())            # not due yet: no check runs
        self.assertEqual(len(results), 2)
        clock[0] += 61
        self.assertFalse(g.claim_ok())            # check runs and fails
        self.assertEqual(g.report()["detail"], "still full")
        clock[0] += 61
        self.assertTrue(g.claim_ok())             # check passes
        self.assertEqual(g.report(), {"ok": True})

    def test_failure_text_alone_never_trips_the_guard(self):
        g = sh.Guard(lambda: None)
        self.assertIsNone(g.note_failure("error: unknown option '--permission-mode'\nNo space left on device"))
        self.assertTrue(g.claim_ok())

    def test_a_trip_during_a_recheck_is_not_cleared_by_it(self):
        g = sh.Guard(lambda: None, clock=lambda: 0.0, recheck=0)

        def check_while_a_task_fails():
            g.trip("launch", "a task just failed to launch")
            return None
        g.trip("disk", "full")
        g.checker = check_while_a_task_fails
        self.assertFalse(g.claim_ok())
        self.assertEqual(g.report()["reason"], "launch")
        g.checker = lambda: None
        self.assertTrue(g.claim_ok())

    def test_github_trouble_needs_an_http_status(self):
        self.assertEqual(sh.failure_reason("publish_failed", "gh: HTTP 502 from api.github.com")[0], "github")
        self.assertEqual(sh.failure_reason("publish_failed", "not pushed: possible secret in new lines at "
                                           ".github/workflows/ci.yml:512")[0], "publish_failed")

    def test_guard_check_that_raises_keeps_the_worker_stopped(self):
        def broken():
            raise RuntimeError("probe exploded")
        g = sh.Guard(broken, clock=lambda: 0.0, recheck=0)
        g.trip("launch", "x")
        self.assertFalse(g.claim_ok())
        self.assertEqual(g.report()["reason"], "check")


class TaskUpdateTest(unittest.TestCase):
    def run_tu(self, cwd, *args, task="t-one"):
        env = dict(os.environ, SWARM_TASK_ID=task) if task else {k: v for k, v in os.environ.items() if k != "SWARM_TASK_ID"}
        return subprocess.run([sys.executable, TASK_UPDATE, *args], cwd=cwd, capture_output=True, text=True, env=env)

    def test_writes_progress_lines_and_refuses_bad_ones(self):
        wd = tempfile.mkdtemp()
        os.makedirs(os.path.join(wd, ".task-context"))
        sub = os.path.join(wd, "src")
        os.makedirs(sub)
        self.assertEqual(self.run_tu(sub, "progress", "--percent", "60", "Three of", "five done").returncode, 0)
        self.assertEqual(self.run_tu(wd, "progress", "Second note").returncode, 0)
        self.assertEqual(self.run_tu(wd, "progress", "Another task's note", task="t-two").returncode, 0)
        self.assertEqual(self.run_tu(wd, "progress", "See https://example.com/x").returncode, 2)
        self.assertEqual(self.run_tu(wd, "progress", "--percent", "101", "too far").returncode, 2)
        self.assertEqual(self.run_tu(wd, "progress", "--percent", "²", "superscript").returncode, 2)
        self.assertEqual(self.run_tu(wd, "progress", "x" * 281).returncode, 2)
        for control in ("\x1b", "\x9b", "\n", "\u202e"):
            self.assertEqual(self.run_tu(wd, "progress", f"Before{control}after").returncode, 2)
        self.assertEqual(self.run_tu(wd, "title", "nope").returncode, 2)
        self.assertEqual(self.run_tu(wd, "progress", "no task", task=None).returncode, 2)
        self.assertEqual(self.run_tu(tempfile.mkdtemp(), "progress", "no folder").returncode, 2)
        with open(os.path.join(wd, ".task-context", "progress-t-one.jsonl")) as fh:
            lines = [json.loads(x) for x in fh]
        self.assertEqual([(x["text"], x.get("percent")) for x in lines], [("Three of five done", 60), ("Second note", None)])
        self.assertTrue(all(len(x["id"]) == 16 for x in lines) and lines[0]["id"] != lines[1]["id"])
        self.assertTrue(os.path.exists(os.path.join(wd, ".task-context", "progress-t-two.jsonl")))


def note(i, **extra):
    return json.dumps(dict({"id": f"{i:016x}", "text": f"step {i}"}, **extra))


class AgentExecProgressTest(unittest.TestCase):
    def setUp(self):
        self.work, self.handoff = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.ctx = os.path.join(self.work, "t1", ".task-context")
        os.makedirs(self.ctx)

    def run_ae(self, task="t1", after=None):
        r = subprocess.run([sys.executable, os.path.join(SERVER, "agent-exec"), "--work", self.work, "--handoff", self.handoff,
                            "progress", task, "t1", *(["--after-id", after] if after else [])], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_reads_batches_after_an_id_and_skips_bad_lines(self):
        rows = [note(i, percent=i * 5) for i in range(1, 13)]
        rows.insert(2, "not json")
        rows.insert(3, json.dumps({"text": "no id"}))
        rows.insert(4, json.dumps({"id": "00000000000000ff", "text": "bad percent", "percent": 400}))
        with open(os.path.join(self.ctx, "progress-t1.jsonl"), "w") as fh:
            fh.write("\n".join(rows) + "\n")
        first = self.run_ae()
        self.assertEqual(len(first["lines"]), 10)
        self.assertTrue(first["more"])
        self.assertEqual([x["text"] for x in first["lines"]][:3], ["step 1", "step 2", "bad percent"])
        self.assertNotIn("percent", first["lines"][2])
        second = self.run_ae(after=first["last"])
        self.assertEqual([x["text"] for x in second["lines"]], ["step 10", "step 11", "step 12"])
        self.assertFalse(second["more"])
        self.assertEqual(self.run_ae(after=second["last"]), {"lines": [], "last": second["last"], "more": False})
        # an id that is not in the file (a fresh folder after a move) starts at the top; the backend drops repeats
        self.assertEqual(self.run_ae(after="abcdefabcdefabcd")["lines"][0]["text"], "step 1")

    def test_a_follow_up_in_the_parent_folder_never_reads_the_parent_notes(self):
        with open(os.path.join(self.ctx, "progress-parent.jsonl"), "w") as fh:
            fh.write(note(1) + "\n")
        self.assertEqual(self.run_ae(task="child"), {"lines": [], "last": None, "more": False})
        self.assertEqual(len(self.run_ae(task="parent")["lines"]), 1)

    def test_reads_all_500_notes_at_the_maximum_encoded_size(self):
        text = "😀" * 280
        path = os.path.join(self.ctx, "progress-t1.jsonl")
        with open(path, "w") as fh:
            for index in range(1, 501):
                fh.write(note(index, text=text, percent=100, at=1796256000) + "\n")
        self.assertGreater(os.path.getsize(path), 1024 * 1024)
        after = None
        for start in range(1, 501, 10):
            batch = self.run_ae(after=after)
            self.assertEqual(batch["lines"], [{"id": f"{index:016x}", "text": text, "percent": 100}
                                              for index in range(start, start + 10)])
            self.assertEqual(batch["more"], start < 491)
            self.assertFalse(batch.get("truncated"))
            after = batch["last"]
        self.assertEqual(after, f"{500:016x}")

    def test_reports_truncation_and_never_parses_the_tail_of_an_oversized_record(self):
        with open(os.path.join(self.ctx, "progress-t1.jsonl"), "w") as fh:
            fh.write(" " * 4096 + note(1) + "\n" + note(2, text="bad\x1btext") + "\n" + note(3) + "\n" + note(4))
        batch = self.run_ae()
        self.assertTrue(batch["truncated"])
        self.assertFalse(batch["more"])
        self.assertEqual(batch["lines"], [{"id": "0000000000000003", "text": "step 3"}])

    def test_reports_a_scan_limit_even_at_a_record_boundary(self):
        with open(os.path.join(self.ctx, "progress-t1.jsonl"), "w") as fh:
            fh.write((" " * 4095 + "\n") * 1024 + note(1) + "\n")
        self.assertEqual(self.run_ae(), {"lines": [], "last": None, "more": False, "truncated": True})

    def test_ignores_a_nonregular_spool(self):
        os.mkdir(os.path.join(self.ctx, "progress-t1.jsonl"))
        self.assertEqual(self.run_ae(), {"lines": [], "last": None, "more": False})


class WorkLogOutputTest(unittest.TestCase):
    def test_escapes_controls_in_every_human_output_path(self):
        cmd = runpy.run_path(os.path.join(SERVER, "swarmctl"))["cmd_worklog"]
        task = {"id": "task\x1b", "state": "waiting", "question": "Final\x9b question", "events": [
            {"type": "state", "text": "running", "actor": "Worker\x07"},
            {"type": "progress", "actor": "agent", "text": "Legacy\x1b note 😀"},
            {"type": "state", "text": "waiting", "meta": {"question": "Asked\x9d question"}},
            {"type": "state", "text": "failed", "meta": {"error": "error\nnext line"}},
            {"type": "state", "text": "queued", "meta": {"next_step": "Next\u202e step"}},
        ]}
        output = io.StringIO()
        with mock.patch.dict(cmd.__globals__, {"call": mock.Mock(return_value={"task": task})}), contextlib.redirect_stdout(output):
            cmd(SimpleNamespace(id=task["id"], json=False, limit=0))
        lines = output.getvalue().split("\n")[:-1]
        self.assertEqual(len(lines), 7)
        self.assertTrue(all(line.isprintable() for line in lines), lines)
        for text in (r"task\x1b", r"Worker\x07", r"Legacy\x1b note 😀", r"Asked\x9d question",
                     r"error\nnext line", r"Next\u202e step", r"Final\x9b question"):
            self.assertIn(text, output.getvalue())


class WorkerHealthEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        for name, val in (("admin", "adm"), ("worker", "wrk")):
            with open(os.path.join(cls.tmp, name), "w") as fh:
                fh.write(val)
        os.environ.update(SWARM_ADMIN_TOKEN_FILE=os.path.join(cls.tmp, "admin"),
                          SWARM_BACKEND_WORKER_TOKEN_FILE=os.path.join(cls.tmp, "worker"),
                          SWARM_WORKER_TOKEN_FILE=os.path.join(cls.tmp, "worker"),
                          SWARM_WORK_DIR=os.path.join(cls.tmp, "work"),
                          SWARM_TASK_SCOPE="0", SWARM_QUIET="1", SWARM_AGENT_USER="",
                          SWARM_HANDOFF_DIR=os.path.join(cls.tmp, "handoff"), SWARM_RUNNER_DIR=os.path.join(cls.tmp, "runner"),
                          SWARM_BOT_KEYS_DIR=os.path.join(cls.tmp, "keys"), SWARM_HEARTBEAT_SECONDS="1")
        import swarm_backend as sb
        cls.srv, cls.api = sb.make_server(os.path.join(cls.tmp, "t.db"), "127.0.0.1:0")
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        os.environ["SWARM_URL"] = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        import swarm_worker as w
        cls.w = w
        cls.saved = {k: getattr(w, k) for k in ("URL", "WORK", "HANDOFF", "RUNNER_DIR", "RUN_AGENT", "AGENT_USER",
                                                 "HEARTBEAT_SECONDS", "STATE_FILE", "DRAIN_FILE", "HEALTH")}
        w.URL, w.WORK = os.environ["SWARM_URL"], os.environ["SWARM_WORK_DIR"]
        w.HANDOFF, w.RUNNER_DIR = os.environ["SWARM_HANDOFF_DIR"], os.environ["SWARM_RUNNER_DIR"]
        w.AGENT_USER, w.HEARTBEAT_SECONDS = "", 1
        w.STATE_FILE = os.path.join(cls.tmp, "runner", "runner-state.json")
        w.DRAIN_FILE = os.path.join(cls.tmp, "runner", "drain")

    @classmethod
    def tearDownClass(cls):
        for k, v in cls.saved.items():
            setattr(cls.w, k, v)
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.w.HEALTH = sh.Guard(lambda: ("launch", "claude --help exited 1"), recheck=3600)

    def agent(self, script):
        path = os.path.join(self.tmp, f"agent-{time.time_ns()}")
        with open(path, "w") as fh:
            fh.write(script)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.w.RUN_AGENT = path

    def admin(self, method, path, body=None):
        if method == "POST" and path == "/tasks" and isinstance(body, dict) and "owner" not in body:
            body = dict(body, owner="tester")
        r = urllib.request.Request(os.environ["SWARM_URL"] + path, method=method,
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": "Bearer adm", "Content-Type": "application/json"})
        with urllib.request.urlopen(r) as resp:
            return json.loads(resp.read())

    def run_one(self):
        task = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
        sem = threading.BoundedSemaphore(1)
        sem.acquire()
        self.w.Runner(task, sem).run()
        return self.admin("GET", f"/tasks/{task['id']}")["task"]

    def test_launch_failure_trips_the_guard_and_names_the_cause(self):
        self.agent(LAUNCH_FAIL_AGENT)
        self.admin("POST", "/tasks", {"prompt": "anything"})
        t = self.run_one()
        self.assertEqual(t["state"], "failed", t)
        self.assertIn("worker health: launch", t["error"])
        self.assertEqual(self.w.HEALTH.report(), {"ok": False, "reason": "launch", "detail": "claude --help exited 1"})
        self.assertFalse(self.w.health_gate())
        p = self.api.payload(self.api.get_task({"role": "admin", "bot": None}, t["id"]), "e1", "owner")
        self.assertEqual((p["failure_reason"], p["failure_line"]), ("launch", "the AI tool failed to start"))

    def test_launch_like_output_with_a_passing_check_leaves_the_guard_alone(self):
        self.w.HEALTH = sh.Guard(lambda: None, recheck=3600)
        self.agent(LAUNCH_FAIL_AGENT)
        self.admin("POST", "/tasks", {"prompt": "anything"})
        t = self.run_one()
        self.assertEqual((t["state"], t["outcome"]), ("failed", "no_status"), t)
        self.assertNotIn("worker health", t["error"])
        self.assertTrue(self.w.HEALTH.report()["ok"])

    def test_an_ordinary_failure_leaves_the_guard_alone(self):
        self.agent("#!/usr/bin/env bash\ncd \"$3\"; echo 'tests failed: no space left on device in fixture' > out.txt; exit 1\n")
        self.admin("POST", "/tasks", {"prompt": "anything"})
        t = self.run_one()
        self.assertEqual((t["state"], t["outcome"]), ("failed", "no_status"), t)
        self.assertTrue(self.w.HEALTH.report()["ok"])
        p = self.api.payload(self.api.get_task({"role": "admin", "bot": None}, t["id"]), "e2", "owner")
        self.assertEqual(p["failure_reason"], "no_status")

    def test_low_disk_trips_the_gate_without_a_failed_task(self):
        old = sh.MIN_FREE_DISK_MB
        sh.MIN_FREE_DISK_MB = 10 ** 12
        try:
            self.assertFalse(self.w.health_gate())
            self.assertEqual(self.w.HEALTH.report()["reason"], "disk")
        finally:
            sh.MIN_FREE_DISK_MB = old

    def test_progress_notes_reach_the_work_log(self):
        self.agent(PROGRESS_AGENT)
        tid = self.admin("POST", "/tasks", {"prompt": "write the page"})["task"]["id"]
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        notes = [(e["text"], (e["meta"] or {}).get("percent")) for e in t["events"] if e["type"] == "progress" and e["actor"] == "agent"]
        self.assertEqual(notes, [("Read the brief; drafting the page now.", 40), ("Page drafted; writing the report.", None)])
        ctl = runpy.run_path(os.path.join(SERVER, "swarmctl"))
        lines = [x for _, x in ctl["work_log_lines"](t)]
        self.assertEqual(lines[0], "Started on test")
        self.assertIn("Read the brief; drafting the page now. (40%)", lines)
        self.assertEqual(lines[-1], "Finished")
        self.assertTrue(ctl["work_log_header"](t).startswith(tid + "  done"))

    def agent_notes(self, t):
        return [e["text"] for e in t["events"] if e["type"] == "progress" and e["actor"] == "agent"]

    def test_every_note_written_before_a_short_run_ends_is_delivered(self):
        self.agent(MANY_NOTES_AGENT)
        self.admin("POST", "/tasks", {"prompt": "many notes"})
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        self.assertEqual(self.agent_notes(t), [f"Note {i}" for i in range(1, 13)])

    def test_progress_needs_a_negotiated_backend_and_a_matching_batch_ack(self):
        previous, pending = "0000000000000001", "0000000000000002"
        for protocol, reply, delivered in ((None, {}, False), (1, {}, False), (1, {"progress_ack": previous}, False),
                                           (1, {"progress_ack": pending}, True)):
            with self.subTest(protocol=protocol, reply=reply):
                task = {"id": "t1", "progress_last_id": previous}
                if protocol is not None:
                    task["progress_protocol"] = protocol
                runner = self.w.Runner(task, None)
                notes = [{"id": pending, "text": "Continue"}]
                runner.progress_notes = mock.Mock(return_value=(notes, pending, False, False))
                runner.tapi = mock.Mock(return_value=reply)
                runner.pending_ack = [42]
                runner.flush_progress()
                body = runner.tapi.call_args.args[2]
                self.assertEqual(body.get("notes"), notes if protocol == 1 else None)
                self.assertEqual(body["ack"], [42])
                self.assertEqual(runner.pending_ack, [])
                self.assertEqual(runner.progress_after, pending if delivered else previous)
                self.assertEqual(bool(runner.warnings), not delivered)

    def test_an_incomplete_progress_read_warns_at_finish(self):
        for truncated_before_finish in (False, True):
            with self.subTest(truncated_before_finish=truncated_before_finish):
                runner = self.w.Runner({"id": "t1", "progress_protocol": 1}, None)
                truncated = ([], None, False, True)
                clean = ([], None, False, False)
                runner.progress_notes = mock.Mock(side_effect=[truncated, clean] if truncated_before_finish else [truncated])
                runner.tapi = mock.Mock(return_value={})
                if truncated_before_finish:
                    runner.beat()
                runner.flush_progress()
                self.assertEqual(len(runner.warnings), 1)
                self.assertIn("truncated", runner.warnings[0])

    def test_a_resumed_task_does_not_replay_its_old_notes(self):
        self.agent(RESUME_AGENT)
        tid = self.admin("POST", "/tasks", {"prompt": "paint it"})["task"]["id"]
        self.assertEqual(self.run_one()["state"], "waiting")
        self.admin("POST", f"/tasks/{tid}/answer", {"answer": "Use green"})
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        self.assertEqual(self.agent_notes(t), ["Before the question.", "After the answer."])

    def test_review_that_wrote_done_survives_an_unclean_exit(self):
        self.agent(UNCLEAN_REVIEW_AGENT)
        tid = self.admin("POST", "/tasks", {"prompt": "review it", "kind": "review", "report_only": True})["task"]["id"]
        t = self.run_one()
        self.assertEqual(t["state"], "done", t)
        warn = [e for e in t["events"] if e["type"] == "warning"]
        self.assertTrue(any("unclean exit" in (e["text"] or "") for e in warn), t["events"])
        self.assertTrue(tid)

    def test_a_code_task_that_exits_unclean_still_fails(self):
        self.agent(DONE_THEN_EXIT_CODE_AGENT)
        self.admin("POST", "/tasks", {"prompt": "build it"})
        t = self.run_one()
        self.assertEqual((t["state"], t["outcome"]), ("failed", "agent_error"), t)


class HeartbeatNotesTest(unittest.TestCase):
    def test_heartbeat_drops_nonprintable_notes_without_rejecting_the_heartbeat(self):
        from helpers import Backend
        backend = Backend()
        try:
            backend.req("POST", "/tasks", {"prompt": "x"})
            claim = backend.claim()
            for control in ("\x1b", "\x9b", "\n", "\u202e", "\u200d"):
                reply = backend.req("POST", f"/tasks/{claim['id']}/heartbeat", {
                    "claim_id": claim["claim_id"], "notes": [{"id": "000000000000000a", "text": f"Bad{control}note"}],
                }, tok=claim["task_token"])
                self.assertNotIn("progress_ack", reply)
            self.assertIsNone(backend.api.progress_last_id(claim["id"]))
            valid_id = "000000000000000b"
            reply = backend.req("POST", f"/tasks/{claim['id']}/heartbeat", {"claim_id": claim["claim_id"], "notes": [
                {"id": "000000000000000a", "text": "Bad\x1bnote"}, {"id": valid_id, "text": "Valid note"},
            ]}, tok=claim["task_token"])
            self.assertEqual(reply["progress_ack"], valid_id)
            self.assertEqual(backend.api.progress_last_id(claim["id"]), valid_id)
            events = backend.req("GET", f"/tasks/{claim['id']}")["task"]["events"]
            self.assertEqual([event["text"] for event in events if event["type"] == "progress"], ["Valid note"])
        finally:
            backend.close()

    def test_notes_validation_and_secret_hiding(self):
        from helpers import Backend
        b = Backend()
        try:
            api = b.api
            self.assertEqual(api.progress_notes(None), [])
            out = api.progress_notes([{"text": "  Built   the page ", "percent": 50}, {"text": "x", "percent": True},
                                      {"text": "token ghp_" + "a" * 36}, {"text": ""}])
            self.assertEqual(out[0], ("Built the page", {"source": "task-update", "percent": 50}))
            self.assertEqual(out[1], ("x", {"source": "task-update"}))
            self.assertEqual(out[2][0], "[note hidden: it looks like a secret]")
            self.assertEqual(len(out), 3)
            for bad in ("text", [{"text": "a"}] * 11, ["a"]):
                with self.assertRaises(Exception):
                    api.progress_notes(bad)
        finally:
            b.close()

    def test_heartbeat_stores_notes_up_to_the_cap(self):
        from helpers import Backend, sb
        b = Backend()
        old = sb.PROGRESS_CAP
        sb.PROGRESS_CAP = 3
        try:
            b.req("POST", "/tasks", {"prompt": "x"})
            c = b.claim()
            self.assertEqual(c["progress_protocol"], 1)
            def beat(*notes):
                return b.req("POST", f"/tasks/{c['id']}/heartbeat", {"claim_id": c["claim_id"], "notes": list(notes)}, tok=c["task_token"])
            beat({"id": "000000000000000a", "text": "note a", "percent": 10}, {"text": "note b"})
            repeat = beat({"id": "000000000000000a", "text": "note a again"})
            self.assertEqual(repeat["progress_ack"], "000000000000000a")
            capped = beat({"id": "000000000000000c", "text": "note c"}, {"id": "000000000000000d", "text": "note d"})
            self.assertEqual(capped["progress_ack"], "000000000000000d")
            ev = b.req("GET", f"/tasks/{c['id']}")["task"]["events"]
            got = [(e["text"], e["meta"]) for e in ev if e["type"] == "progress" and e["actor"] == "agent"]
            self.assertEqual(got, [("note a", {"source": "task-update", "id": "000000000000000a", "percent": 10}),
                                   ("note b", {"source": "task-update"}),
                                   ("note c", {"source": "task-update", "id": "000000000000000c"})])
            self.assertEqual(b.api.progress_last_id(c["id"]), "000000000000000c")
        finally:
            sb.PROGRESS_CAP = old
            b.close()


if __name__ == "__main__":
    unittest.main()
