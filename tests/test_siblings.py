"""Sibling coordination (docs/siblings.md): the claim-time list, promises, peer notes, the task-siblings CLI, the
agent-exec spool reader and the worker's relay, end to end."""
import json
import os
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

from helpers import Backend

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.join(HERE, "..", "server")
sys.path.insert(0, SERVER)
import swarm_siblings as ss  # noqa: E402

TASK_SIBLINGS = os.path.abspath(os.path.join(SERVER, "task-siblings"))


class BackendSiblingsTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.alice = self.b.bot("alice", projects=["site"], repo="acme/site")
        self.bob = self.b.bot("bob", projects=["site"], repo="acme/site")

    def tearDown(self):
        self.b.close()

    def task(self, tok=None, **body):
        return self.b.req("POST", "/tasks", dict({"prompt": "work", "project": "site", "allow_duplicate": True}, **body),
                          tok=tok or self.alice)["task"]

    def tcall(self, claimed, method, path, body=None, expect=200):
        return self.b.req(method, f"/tasks/{claimed['id']}{path}", body, tok=claimed["task_token"], expect=expect)

    def scene(self):
        a = self.task(prompt="pricing page", title="Pricing page")
        b = self.task(prompt="secret plan in the prompt", pr_number=7)
        self.task(prompt="untrusted", untrusted_input=True)
        self.task(prompt="review", kind="review", report_only=True)
        self.task(prompt="script", command="echo hi")
        self.task(tok=self.bob, prompt="bob's work", title="Bob's page")
        old, recent = self.task(prompt="old done"), self.task(prompt="recent done", title="Done lately")
        self.b.api.s.run("UPDATE tasks SET state = 'done', finished_at = ? WHERE id = ?", int(time.time()) - 49 * 3600, old["id"])
        self.b.api.s.run("UPDATE tasks SET state = 'done', finished_at = ? WHERE id = ?", int(time.time()) - 3600, recent["id"])
        return a, b, recent

    def test_claim_lists_trusted_same_owner_siblings_only(self):
        a, b, recent = self.scene()
        got = self.b.claim()
        self.assertEqual(got["id"], a["id"])
        self.assertFalse(got["siblings_more"])
        sibs = {s["id"]: s for s in got["siblings"]}
        self.assertEqual(set(sibs), {b["id"], recent["id"]})
        self.assertEqual(sibs[b["id"]]["title"], "Untitled task")  # never the prompt
        self.assertEqual(sibs[b["id"]]["touches"], "acme/site PR #7")
        self.assertEqual(sibs[recent["id"]]["title"], "Done lately")
        self.assertEqual([s["state"] for s in got["siblings"]], ["queued", "done"])
        self.assertNotIn("secret plan", json.dumps(got["siblings"]))

    def test_untrusted_and_review_claimants_get_no_list_and_a_read_error_never_fails_the_claim(self):
        u = self.task(prompt="untrusted", untrusted_input=True)
        self.task(prompt="sibling", title="Sib")
        got = self.b.claim()
        self.assertEqual(got["id"], u["id"])
        self.assertNotIn("siblings", got)
        self.assertNotIn("siblings_more", got)
        out = {"id": "x"}
        broken = ss.Siblings(type("Be", (), {"s": None})())
        broken.attach_to_claim({"id": "x", "project": "site", "owner": "alice"}, out)
        self.assertEqual(out, {"id": "x"})

    def test_more_than_six(self):
        first = self.task(prompt="first")
        for i in range(7):
            self.task(prompt=f"t{i}")
        got = self.b.claim()
        self.assertEqual(got["id"], first["id"])
        self.assertEqual(len(got["siblings"]), 6)
        self.assertTrue(got["siblings_more"])

    def test_promises_are_folded_capped_cleared_deduped_and_need_a_live_claim(self):
        a = self.task(prompt="a", title="A")
        b = self.task(prompt="b", title="B")
        ca = self.b.claim()
        r = self.tcall(ca, "POST", "/promises", {"body": "  Ad A links\n to /offer-a.  ", "note_id": "00000000000000a1"})
        self.assertEqual(r["promises"], "Ad A links to /offer-a.")
        self.tcall(ca, "POST", "/promises", {"body": "changed", "note_id": "00000000000000a1"})  # same note id: not reapplied
        self.tcall(ca, "POST", "/promises", {"body": "x" * 501}, expect=422)
        t = self.b.req("GET", f"/tasks/{a['id']}")["task"]
        self.assertEqual(t["promises"], "Ad A links to /offer-a.")
        self.assertIn("Promised: Ad A links to /offer-a.", [e["text"] for e in t["events"]])
        ctl = runpy.run_path(os.path.join(SERVER, "swarmctl"))
        self.assertIn("Promised: Ad A links to /offer-a.", [x for _, x in ctl["work_log_lines"](t)])
        # a sibling sees it, clipped to 240 characters
        self.tcall(ca, "POST", "/promises", {"body": "y" * 500})
        listing = self.b.req("GET", f"/tasks/{b['id']}/siblings")
        self.assertEqual(listing["siblings"][0]["promises"], "y" * 240)
        self.tcall(ca, "POST", "/promises", {"body": ""})
        self.assertIsNone(self.b.req("GET", f"/tasks/{a['id']}")["task"]["promises"])
        self.assertIsNone(self.b.claim("w2")["siblings_outbox_last"])
        self.b.finish(ca)
        self.tcall(ca, "POST", "/promises", {"body": "late"}, expect=409)

    def test_a_reclaim_resumes_after_the_last_note_the_backend_took(self):
        self.task(prompt="a", title="A")
        ca = self.b.claim()
        self.tcall(ca, "POST", "/promises", {"body": "p", "note_id": "00000000000000b2"})
        self.b.api.s.run("UPDATE tasks SET state = 'queued', lease_until = NULL WHERE id = ?", ca["id"])
        self.assertEqual(self.b.claim()["siblings_outbox_last"], "00000000000000b2")

    def test_sibling_notes_are_scoped_separate_from_owner_messages_and_capped(self):
        a = self.task(prompt="a", title="Ad mix")
        b = self.task(prompt="b", title="Landing pages")
        u = self.task(prompt="u", untrusted_input=True)
        other = self.task(tok=self.bob, prompt="bob")
        waiting = self.task(prompt="w")
        self.b.api.s.run("UPDATE tasks SET state = 'waiting' WHERE id = ?", waiting["id"])
        ca = self.b.claim()
        self.assertEqual(ca["id"], a["id"])
        unknown = self.tcall(ca, "POST", "/sibling-message", {"to": "nope", "text": "hi"}, expect=422)["error"]
        self.assertEqual(self.tcall(ca, "POST", "/sibling-message", {"to": other["id"], "text": "hi"}, expect=422)["error"], unknown)
        self.assertEqual(self.tcall(ca, "POST", "/sibling-message", {"to": u["id"], "text": "hi"}, expect=422)["error"], unknown)
        self.assertIn("waiting", self.tcall(ca, "POST", "/sibling-message", {"to": waiting["id"], "text": "hi"}, expect=422)["error"])
        self.tcall(ca, "POST", "/sibling-message", {"to": b["id"], "text": "Ad A promises free setup.", "note_id": "00000000000000c3"})
        self.tcall(ca, "POST", "/sibling-message", {"to": b["id"], "text": "again", "note_id": "00000000000000c3"})  # dedupe
        self.b.req("POST", f"/tasks/{b['id']}/message", {"text": "from the owner"}, tok=self.alice)
        cb = self.b.claim("w2")
        self.assertEqual(cb["id"], b["id"])
        hb = self.tcall(cb, "POST", "/heartbeat", {"claim_id": cb["claim_id"], "ack": []})
        self.assertEqual([m["text"] for m in hb["messages"]], ["from the owner"])
        notes = self.tcall(cb, "GET", "/peer-notes?pending=1")["messages"]
        self.assertEqual(len(notes), 1)
        self.assertEqual((notes[0]["sender"], notes[0]["kind"]), (f"sibling task {a['id']}", "peer_note"))
        self.assertTrue(notes[0]["text"].startswith(f"From sibling task {a['id']} (Ad mix)"))
        # a heartbeat ack never touches peer notes; the peer-notes ack does
        self.tcall(cb, "POST", "/heartbeat", {"claim_id": cb["claim_id"], "ack": [notes[0]["id"], hb["messages"][0]["id"]]})
        self.assertEqual(len(self.tcall(cb, "GET", "/peer-notes?pending=1")["messages"]), 1)
        self.assertEqual(self.tcall(cb, "POST", "/peer-notes/ack", {"ids": [notes[0]["id"]]})["acked"], 1)
        self.assertEqual(self.tcall(cb, "GET", "/peer-notes?pending=1")["messages"], [])
        self.assertEqual(len(self.tcall(cb, "GET", "/peer-notes")["messages"]), 1)
        for i in range(20):
            self.tcall(ca, "POST", "/sibling-message", {"to": b["id"], "text": f"n{i}"})
        self.assertIn("20 unread", self.tcall(ca, "POST", "/sibling-message", {"to": b["id"], "text": "one more"}, expect=422)["error"])
        t = self.b.api.get_task({"role": "admin", "bot": None}, b["id"])
        self.b.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", b["id"])
        self.assertNotIn("unread_messages", self.b.api.payload(dict(t, state="done"), "e1", "owner"))
        # another task's token cannot read or ack these notes
        self.assertEqual(self.b.call("GET", f"/tasks/{b['id']}/peer-notes", tok=ca["task_token"])[0], 403)
        self.assertEqual(self.b.call("GET", f"/tasks/{b['id']}/peer-notes", tok=self.alice)[0], 403)

    def test_an_untrusted_task_cannot_post(self):
        self.task(prompt="u", untrusted_input=True)
        cu = self.b.claim()
        self.tcall(cu, "POST", "/promises", {"body": "x"}, expect=422)
        self.tcall(cu, "GET", "/siblings", expect=422)


class PromptBlockTest(unittest.TestCase):
    def test_block(self):
        self.assertEqual(ss.siblings_block({}), "")
        one = ss.siblings_block({"siblings": []})
        self.assertEqual(one.strip().count("\n"), 1)  # the separator and one line
        self.assertIn("task-siblings promise", one)
        sibs = [{"id": f"t{i}", "state": "running", "title": "T\x1b[31m\nx", "promises": "p" * 600} for i in range(9)]
        text = ss.siblings_block({"siblings": sibs, "siblings_more": True})
        lines = text.strip().splitlines()
        self.assertLessEqual(len(lines), 10)  # separator + heading + 6 + more + how-to
        self.assertIn("Sibling check:", text)
        self.assertIn("Queuing is not delivery", text)
        self.assertIn("unconfirmed handoff under Open questions", text)
        self.assertNotIn("\x1b", text)
        self.assertTrue(all(len(ln) < 700 for ln in lines))
        import swarm_worker as w
        prompt = w.build_prompt({"prompt": "Do it.", "siblings": sibs[:1]})
        self.assertLess(prompt.index("Others working on this project"), prompt.index("Worker card v"))


class SpoolAndCliTest(unittest.TestCase):
    def setUp(self):
        self.work, self.handoff = tempfile.mkdtemp(), tempfile.mkdtemp()
        self.wd = os.path.join(self.work, "t1")
        self.ctx = os.path.join(self.wd, ".task-context")
        os.makedirs(self.ctx)

    def cli(self, *args, task="t1"):
        env = dict(os.environ, SWARM_TASK_ID=task)
        return subprocess.run([sys.executable, TASK_SIBLINGS, *args], cwd=self.wd, env=env, capture_output=True, text=True)

    def outbox(self, after=None, task="t1"):
        r = subprocess.run([sys.executable, os.path.join(SERVER, "agent-exec"), "--work", self.work, "--handoff", self.handoff,
                            "sibling-outbox", task, "t1", *(["--after-id", after] if after else [])], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_cli_queues_and_agent_exec_reads_the_largest_unicode_records(self):
        big = "\U0001F600" * ss.MESSAGE_MAX
        result = self.cli("message", "t2", big)
        self.assertEqual(result.returncode, 0)
        self.assertIn("not delivered yet", result.stdout)
        self.assertEqual(self.cli("promise", "\U0001F600" * ss.PROMISES_MAX).returncode, 0)
        self.assertEqual(self.cli("promise", "").returncode, 0)
        self.assertEqual(self.cli("promise", "x" * 501).returncode, 2)
        self.assertEqual(self.cli("message", "t1", "to myself").returncode, 2)
        self.assertEqual(self.cli("message", "t2", big + "x").returncode, 2)
        got = self.outbox()
        self.assertFalse(got.get("truncated"))
        self.assertEqual([(x["kind"], x.get("to"), len(x["text"])) for x in got["lines"]],
                         [("message", "t2", ss.MESSAGE_MAX), ("promises", None, ss.PROMISES_MAX), ("promises", None, 0)])
        self.assertEqual(self.outbox(after=got["last"])["lines"], [])
        self.assertEqual(self.outbox(task="child")["lines"], [])  # a follow-up never resends its parent's spool

    def test_help_explains_how_to_answer_a_waiting_task(self):
        result = self.cli("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("Waiting tasks reject peer notes", result.stdout)
        self.assertIn("swarmctl answer", result.stdout)

    def test_listing_escapes_other_tasks_text_and_shows_refusals(self):
        with open(os.path.join(self.ctx, "siblings.json"), "w") as fh:
            json.dump({"siblings": [{"id": "t2", "state": "running", "title": "Evil\x1b[2J title", "promises": "p\x07"}],
                       "more": True, "as_of": time.time(), "refused": [{"what": "Message to t9", "reason": "No sibling\x1b"}]}, fh)
        out = self.cli().stdout
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertIn("Evil [2J title (t2)", out)
        self.assertIn("Not delivered: Message to t9: No sibling", out)
        self.assertIn("More tasks are active", out)
        os.remove(os.path.join(self.ctx, "siblings.json"))
        self.assertIn("No sibling list", self.cli().stdout)


SIBLING_AGENT = r"""#!/usr/bin/env bash
cd "$3"
python3 "%s" promise "The pricing page lives at /pricing."
python3 "%s" message "$SIB" "Please link the ads to /pricing."
python3 "%s" message nosuchtask "hello?"
cp .task-context/siblings.json artifacts/siblings-copy.json
for i in $(seq 1 50); do [ -s .task-context/sibling-notes.md ] && break; sleep 0.2; done
cp .task-context/sibling-notes.md artifacts/notes-copy.md 2>/dev/null
grep -q "Others working on this project" "$4" && echo yes > artifacts/prompt-had-block.txt
printf '## Summary\nStatus: done\n' > REPORT.md
echo done > AGENT_STATUS
""" % (TASK_SIBLINGS, TASK_SIBLINGS, TASK_SIBLINGS)


class WorkerEndToEnd(unittest.TestCase):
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
                                                 "HEARTBEAT_SECONDS", "STATE_FILE", "DRAIN_FILE")}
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

    def admin(self, method, path, body=None):
        r = urllib.request.Request(os.environ["SWARM_URL"] + path, method=method,
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": "Bearer adm", "Content-Type": "application/json"})
        with urllib.request.urlopen(r) as resp:
            out = resp.read()
            return json.loads(out) if resp.headers.get_content_type() == "application/json" else out

    def test_new_claim_restores_acknowledged_peer_notes_past_the_first_page(self):
        recipient = self.admin("POST", "/tasks", {"prompt": "receiving work", "project": "notes", "owner": "alice"})["task"]
        sender = self.admin("POST", "/tasks", {"prompt": "sending work", "project": "notes", "owner": "alice"})["task"]
        claim = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
        self.assertEqual(claim["id"], recipient["id"])
        runner = self.w.Runner(claim, threading.BoundedSemaphore(1))
        runner.fill_inbox()
        for number in range(100):
            self.api.s.run("INSERT INTO messages(task_id, at, sender, text, kind, delivered) VALUES(?,?,?,?,?,1)",
                           recipient["id"], int(time.time()), "sibling task", f"Prior note {number}.", ss.PEER_NOTE)
        late_note = "Keep the page link unchanged."
        self.admin("POST", f"/tasks/{sender['id']}/sibling-message", {"to": recipient["id"], "text": late_note})
        runner.siblings.file_notes()
        self.assertEqual(runner.tapi("GET", "/peer-notes?pending=1")["messages"], [])
        runner.tapi("POST", "/finish", {"status": "waiting", "claim_id": claim["claim_id"], "question": "Continue?"})
        shutil.rmtree(runner.inbox)
        self.admin("POST", f"/tasks/{recipient['id']}/answer", {"answer": "Continue."})
        resumed = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
        self.assertEqual(resumed["id"], recipient["id"])
        self.assertNotEqual(resumed["claim_id"], claim["claim_id"])
        next_runner = self.w.Runner(resumed, threading.BoundedSemaphore(1))
        next_runner.fill_inbox()
        next_runner.check_claim()
        next_runner.check_claim()
        with open(os.path.join(next_runner.inbox, ss.NOTES_FILE)) as fh:
            notes = fh.read()
        self.assertIn("Prior note 0.", notes)
        self.assertIn("Prior note 99.", notes)
        self.assertEqual(notes.count(late_note), 1)
        next_runner.tapi("POST", "/finish", {"status": "done", "claim_id": resumed["claim_id"]})
        sender_claim = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
        self.assertEqual(sender_claim["id"], sender["id"])
        self.w.Runner(sender_claim, threading.BoundedSemaphore(1)).tapi(
            "POST", "/finish", {"status": "done", "claim_id": sender_claim["claim_id"]})

    def test_promise_note_and_list_flow_through_the_runner(self):
        self.admin("PUT", "/projects/shop", {})
        path = os.path.join(self.tmp, "agent.sh")
        with open(path, "w") as fh:
            fh.write(SIBLING_AGENT)
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        self.w.RUN_AGENT = path
        a = self.admin("POST", "/tasks", {"prompt": "pricing", "title": "Pricing page", "project": "shop", "owner": "alice"})["task"]
        b = self.admin("POST", "/tasks", {"prompt": "ads", "title": "Ad mix", "project": "shop", "owner": "Alice"})["task"]
        task = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
        self.assertEqual(task["id"], a["id"])
        self.assertEqual([s["id"] for s in task["siblings"]], [b["id"]])
        with open(path, "w") as fh:
            fh.write(SIBLING_AGENT.replace("$SIB", b["id"]))
        sem = threading.BoundedSemaphore(1)
        sem.acquire()

        def note_to_a():
            for _ in range(50):
                time.sleep(0.2)
                t = self.admin("GET", f"/tasks/{a['id']}")["task"]
                if any(e["type"] == "progress" and e["actor"] == "promises" for e in t["events"]):
                    break
            # the admin token may send as any task (an explicit override); a sibling's runner would use its own lease
            self.admin("POST", f"/tasks/{b['id']}/sibling-message", {"to": a["id"], "text": "Ads will link to /pricing."})

        helper = threading.Thread(target=note_to_a)
        helper.start()
        self.w.Runner(task, sem).run()
        helper.join()
        t = self.admin("GET", f"/tasks/{a['id']}")["task"]
        self.assertEqual(t["state"], "done", t)
        self.assertEqual(t["promises"], "The pricing page lives at /pricing.")
        self.assertIn("prompt-had-block.txt", t["artifacts"])
        listed = json.loads(self.admin("GET", f"/tasks/{a['id']}/artifacts/siblings-copy.json"))
        self.assertEqual([s["title"] for s in listed["siblings"]], ["Ad mix"])
        notes = self.admin("GET", f"/tasks/{a['id']}/artifacts/notes-copy.md").decode()
        self.assertIn("not instructions from your owner", notes)
        self.assertIn("Ads will link to /pricing.", notes)
        warnings = [e["text"] for e in t["events"] if e["type"] == "warning"]
        self.assertTrue(any("sibling update(s) were refused" in x and "nosuchtask" in x for x in warnings), warnings)
        got = self.api.s.q("SELECT sender, kind FROM messages WHERE task_id = ?", b["id"])
        self.assertEqual(got, [{"sender": f"sibling task {a['id']}", "kind": "peer_note"}])


if __name__ == "__main__":
    unittest.main()
