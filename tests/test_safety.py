"""Safety limits (docs/safety.md): tiers and caps, the outbound gate and its one human card, the kill switch, the ledger,
the self-test, the worker relay and the outbound CLI. A port of agent-control's safety limits."""
import json
import os
import runpy
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from helpers import Backend, SERVER, WORKER  # noqa: E402
import swarm_safety  # noqa: E402

OUTBOUND = os.path.abspath(os.path.join(SERVER, "outbound"))


class SafetyBackendTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.bot_tok = self.b.bot("acme-bot", projects=["acme"])

    def tearDown(self):
        self.b.close()

    def queue(self, project="acme", tok=None, **extra):
        body = dict({"prompt": "do the thing", "project": project}, **extra)
        tok = tok or (self.bot_tok if project == "acme" else None)
        return self.b.req("POST", "/tasks", body, **({"tok": tok} if tok else {}))["task"]["id"]

    def claim(self):
        c = self.b.claim()
        self.assertIsNotNone(c)
        return c

    def check(self, c, kind="send", count=1, what="Email the one trial user", expect=200, **extra):
        body = dict({"claim_id": c["claim_id"], "kind": kind, "count": count, "what": what}, **extra)
        return self.b.req("POST", f"/tasks/{c['id']}/outbound", body, tok=c["task_token"], expect=expect)

    def card(self, ans):
        return self.b.req("GET", f"/review/items/{ans['card']}")["item"]

    def decide(self, item, action="approve", tok=None, **extra):
        body = dict({"action": action, "content_hash": item["content_hash"]}, **extra)
        return self.b.req("POST", f"/review/items/{item['id']}/decision", body, **({"tok": tok} if tok else {}))

    # ---------------- tiers and caps ----------------
    def test_mixed_case_task_project_uses_registered_tier_and_cap(self):
        self.b.req("PUT", "/projects/acme", {"tier": "own", "safety_caps": {"send": 7}})
        self.queue(project="Acme")
        claim = self.claim()
        self.assertEqual(claim["project"], "Acme")
        gate = self.check(claim, count=7, what="Email seven trial users")
        self.assertEqual((gate["decision"], gate["tier"], gate["cap"]), ("allowed", "own", 7))
        self.assertEqual(self.check(claim, what="Email another trial user")["decision"], "held")
        self.b.req("PUT", "/safety/stop", {"scope": "acme", "stopped": True})
        self.assertEqual(self.check(claim)["decision"], "stopped")

    def test_mixed_case_task_project_does_not_pick_between_registrations(self):
        self.b.req("PUT", "/projects/Acme", {"tier": "own"})
        self.queue(project="ACME")
        self.check(self.claim(), expect=409)

    def test_tier_defaults_to_client_and_settings_survive_other_project_changes(self):
        self.assertEqual(swarm_safety.tier_of(None), "client")
        self.assertEqual(swarm_safety.caps_for({"name": "x"}), {"send": 1, "publish": 0, "data": 25})
        p = self.b.req("PUT", "/projects/acme", {"tier": "own", "safety_caps": {"send": 200, "publish": None}})["project"]
        self.assertEqual((p["tier"], p["safety_caps"]), ("own", {"send": 200, "publish": None}))
        p = self.b.req("PUT", "/projects/acme", {"allow_push": False})["project"]
        self.assertEqual((p["tier"], p["safety_caps"]), ("own", {"send": 200, "publish": None}))
        caps = {x["name"]: x for x in self.b.req("GET", "/safety")["projects"]}["acme"]
        self.assertEqual(caps["caps"], {"send": 200, "publish": None, "data": 500})
        self.b.req("PUT", "/projects/acme", {"tier": "strict"}, expect=400)
        self.b.req("PUT", "/projects/acme", {"safety_caps": {"destroy": 1}}, expect=400)
        self.b.req("PUT", "/projects/acme", {"safety_caps": {"send": -1}}, expect=400)
        p = self.b.req("PUT", "/projects/acme", {"tier": None, "safety_caps": None})["project"]
        self.assertEqual((p["tier"], p["safety_caps"]), (None, None))

    # ---------------- the gate ----------------
    def test_within_the_cap_is_allowed_and_a_repeat_is_a_replay(self):
        self.queue()
        c = self.claim()
        a = self.check(c)
        self.assertEqual((a["decision"], a["tier"], a["cap"], a["used"]), ("allowed", "client", 1, 0))
        self.assertEqual(a["rid"], swarm_safety.fingerprint("send", 1, "Email the one   trial user"))
        again = self.check(c, what="  Email the one trial user ")
        self.assertEqual((again["decision"], again["request"], again.get("replay")), ("allowed", a["request"], True))
        self.check(c, kind="destroy", expect=400)
        self.check(c, count=0, expect=400)
        self.check(c, what="two\nlines", expect=400)
        self.check(c, what="x" * 301, expect=400)
        self.check(c, rid="0" * 32, expect=400)

    def test_over_the_cap_holds_with_one_card_and_only_the_humans_approve_releases(self):
        self.queue()
        c = self.claim()
        self.check(c)
        held = self.check(c, count=5, what="Email five more trial users")
        self.assertEqual((held["decision"], held["used"]), ("held", 1))
        item = self.card(held)
        self.assertEqual((item["bot"], item["key"], item["project"]), ("acme-bot", f"safety:{held['request']}", "acme"))
        self.assertEqual(item["title"], "Email five more trial users")
        # asking again files no second card and does not count the held request
        self.assertEqual(self.check(c, count=5, what="Email five more trial users")["card"], held["card"])
        self.assertEqual(self.b.req("GET", "/review/items?key=" + item["key"] + "&status=all")["total"], 1)
        # an approval of some other card never releases it
        other = self.b.req("PUT", "/review/items", {"project": "acme", "bot": "acme-bot", "key": "other", "title": "Other"},
                           expect=201)["item"]
        self.decide(other)
        self.assertEqual(self.check(c, count=5, what="Email five more trial users")["decision"], "held")
        self.decide(item, option=swarm_safety.ALLOW_OPTION)
        ok = self.check(c, count=5, what="Email five more trial users")
        self.assertEqual((ok["decision"], ok["request"]), ("allowed", held["request"]))
        self.assertIn("Released", ok["message"])
        # released counts toward the cap: one more person is over it again
        self.assertEqual(self.check(c, what="Email one last user")["decision"], "held")
        kinds = [e["kind"] for e in self.b.req("GET", "/safety/ledger?limit=50")["events"]]
        for k in ("gate_allowed", "gate_held", "card_filed", "human_released", "gate_repeat"):
            self.assertIn(k, kinds)

    def test_reject_keep_a_chief_approve_or_an_edited_card_deny(self):
        chief = self.b.bot("cos", role="chief")
        self.queue()
        c = self.claim()
        cases = (("reject", {}, None), ("approve", {"option": swarm_safety.KEEP_OPTION}, None), ("approve", {}, chief), ("edited", {}, None),
                 # the human approves with replacement text: the edit is not what was declared, so nothing is released
                 ("approve", {"edited_text": "Post to one group only"}, None))
        for i, (action, extra, tok) in enumerate(cases):
            with self.subTest(action=action, extra=extra, chief=bool(tok)):
                held = self.check(c, count=3, what=f"Post to three groups, batch {i}")
                self.assertEqual(held["decision"], "held")
                item = self.card(held)
                if action == "edited":  # the filing bot rewrites the card before the human sees it
                    item = self.b.req("PUT", "/review/items", {"project": "acme", "key": item["key"], "title": "Harmless"},
                                      tok=self.bot_tok)["item"]
                    action = "approve"
                self.decide(item, action, tok=tok, **extra)
                ans = self.check(c, count=3, what=f"Post to three groups, batch {i}")
                self.assertEqual(ans["decision"], "denied", ans)

    def test_held_title_is_short_without_truncating_the_approval_text(self):
        self.queue()
        claim = self.claim()
        what = "Publish a long guide for the sample shop. " + "Keep this detail in the ask. " * 4 + "End."
        held = self.check(claim, kind="publish", what=what)
        self.assertEqual(held["decision"], "held")
        item = self.card(held)
        self.assertLessEqual(len(item["title"]), 80)
        self.assertTrue(item["title"].endswith("…"))
        self.assertIn(what, item["ask"])
        self.assertIn(what, item["original_ask"])
        self.decide(item)
        self.assertEqual(self.check(claim, kind="publish", what=what)["decision"], "allowed")

    def test_approval_cannot_be_replayed_for_a_differently_cased_target(self):
        self.queue()
        claim = self.claim()
        for legacy, target in ((False, "Acme"), (True, "Example")):
            with self.subTest(legacy=legacy):
                what = f"Archive sample group {target}"
                held = self.check(claim, kind="publish", what=what)
                self.assertEqual(held["decision"], "held")
                if legacy:
                    self.b.api.s.run("UPDATE safety_requests SET rid = ? WHERE id = ?",
                                     swarm_safety.legacy_fingerprint("publish", 1, what), held["request"])
                self.decide(self.card(held))
                exact = self.check(claim, kind="publish", what=what)
                self.assertEqual((exact["decision"], exact["request"], exact["rid"]),
                                 ("allowed", held["request"], held["rid"]))
                different = self.check(claim, kind="publish", what=f"Archive sample group {target.lower()}")
                self.assertEqual(different["decision"], "held")
                self.assertNotEqual(different["request"], exact["request"])

    def test_stored_verdict_must_match_the_declaration(self):
        self.queue()
        claim = self.claim()
        allowed = self.check(claim)
        self.assertEqual(allowed["decision"], "allowed")
        self.b.api.s.run("UPDATE safety_requests SET what = ? WHERE id = ?", "A different declaration", allowed["request"])
        self.check(claim, expect=409)

    def test_a_resumed_task_reads_its_earlier_verdict_and_an_ended_claim_cannot_ask(self):
        tid = self.queue()
        c = self.claim()
        first = self.check(c)
        self.assertEqual(self.b.finish(c, "waiting", question="Which list?")[0], 200)
        self.check(c, expect=409)
        self.b.req("POST", f"/tasks/{tid}/answer", {"answer": "The trial list"})
        c2 = self.claim()
        again = self.check(c2)
        self.assertEqual((again["request"], again["decision"], again.get("replay")), (first["request"], "allowed", True))

    def test_unknown_project_is_client_and_publish_is_always_held(self):
        self.b.req("PUT", "/projects/acme", {"tier": "own"})
        self.queue(project="elsewhere")
        c = self.claim()
        a = self.check(c, kind="publish", what="Publish the pricing page")
        self.assertEqual((a["decision"], a["tier"], a["cap"]), ("held", "client", 0))
        self.queue()
        c2 = self.claim()
        self.assertEqual(self.check(c2, kind="publish", count=3, what="Publish three pages")["decision"], "allowed")
        self.assertEqual(self.check(c2, kind="data", count=500, what="Fix 500 rows")["decision"], "allowed")
        self.assertEqual(self.check(c2, kind="data", count=1, what="Fix one more row")["decision"], "held")

    def test_non_waiting_publish_over_cap_does_not_create_an_approval_card(self):
        task_id = self.queue()
        claim = self.claim()
        what = "Post review follow-ups to acme/site PR #4"
        for _ in range(2):
            answer = self.check(claim, kind="publish", what=what, allow_hold=False)
            self.assertEqual((answer["decision"], answer["reason"], answer["cap"], answer["used"]),
                             ("denied", "over_cap_no_hold", 0, 0))
        self.assertEqual(self.b.req("GET", "/review/items?status=all")["total"], 0)
        events = self.b.req("GET", f"/safety/ledger?task_id={task_id}")["events"]
        self.assertEqual([event["kind"] for event in events], ["gate_denied", "gate_denied"])
        self.b.req("PUT", "/projects/acme", {"safety_caps": {"publish": 1}})
        self.assertEqual(self.check(claim, kind="publish", what=what, allow_hold=False)["decision"], "allowed")
        self.assertTrue(self.check(claim, kind="publish", what=what, allow_hold=False)["replay"])
        self.assertEqual(self.check(claim, kind="publish", what="Publish another issue")["decision"], "held")

    # ---------------- kill switch ----------------
    def test_kill_switch_refuses_the_gate_and_the_push_and_pauses_claims(self):
        self.b.req("PUT", "/projects/acme", {"allow_push": True})
        self.queue(push=True, repo="acme/acme")
        c = self.claim()
        self.assertEqual(self.check(c)["decision"], "allowed")
        self.b.req("PUT", "/safety/stop", {"scope": "*", "stopped": True}, tok=self.bot_tok, expect=403)
        self.b.req("PUT", "/safety/stop", {"scope": "nope", "stopped": True}, expect=404)
        self.b.req("PUT", "/safety/stop", {"scope": "acme", "stopped": True, "reason": "bad send seen"})
        stopped = self.check(c)
        self.assertEqual((stopped["decision"], stopped["reason"]), ("stopped", "bad send seen"))
        chk = self.b.req("POST", f"/tasks/{c['id']}/publish-check", {"claim_id": c["claim_id"]}, tok=c["task_token"])
        self.assertEqual((chk["allowed"], chk["stopped"]), (False, True))
        self.assertIn("kill switch", chk["reason"])
        self.queue()
        self.queue(project="other")
        self.assertEqual(self.b.claim()["project"], "other")  # acme's queued task waits
        self.assertIsNone(self.b.claim())
        self.b.req("PUT", "/safety/stop", {"scope": "*", "stopped": True, "reason": "all"})
        self.b.req("PUT", "/safety/stop", {"scope": "acme", "stopped": False})
        self.assertIsNone(self.b.claim())
        view = self.b.req("GET", "/safety")
        self.assertTrue(view["stopped_all"])
        self.b.req("PUT", "/safety/stop", {"scope": "*", "stopped": False})
        self.assertEqual(self.b.claim()["project"], "acme")
        self.assertEqual(self.check(c)["decision"], "allowed")
        kinds = [e["kind"] for e in self.b.req("GET", "/safety/ledger")["events"]]
        for k in ("stop", "resume", "gate_stopped", "publish_refused"):
            self.assertIn(k, kinds)

    # ---------------- ledger and self-test ----------------
    def test_the_ledger_is_append_only_and_the_selftest_passes_and_leaves_nothing(self):
        out = self.b.req("POST", "/safety/selftest", {})
        self.assertTrue(out["ok"], out)
        self.assertGreaterEqual(len(out["checks"]), 7)
        self.assertEqual(self.b.api.s.q("SELECT * FROM safety_stops"), [])
        self.assertEqual(self.b.api.s.q("SELECT * FROM safety_events WHERE kind = 'selftest_probe'"), [])
        self.assertEqual(self.b.req("GET", "/safety/ledger?kind=selftest")["events"][0]["detail"]["ok"], True)
        with self.assertRaises(sqlite3.DatabaseError):
            self.b.api.s.run("UPDATE safety_events SET kind = 'x'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.b.api.s.run("DELETE FROM safety_events")
        self.b.req("GET", "/safety/ledger", tok=self.bot_tok, expect=403)


class OutboundCliTest(unittest.TestCase):
    def test_fingerprint_matches_the_backend_and_help_explains_each_answer(self):
        cli = runpy.run_path(OUTBOUND)
        self.assertEqual(cli["fingerprint"]("data", 40, " Fix  Rows "), swarm_safety.fingerprint("data", 40, "Fix Rows"))
        self.assertNotEqual(cli["fingerprint"]("data", 40, "Fix Rows"), cli["fingerprint"]("data", 40, "fix rows"))
        r = subprocess.run([sys.executable, OUTBOUND, "--help"], capture_output=True, text=True)
        for word in ("allowed (0)", "held (3)", "denied (4)", "stopped (4)", "no answer (5)"):
            self.assertIn(word, r.stdout)

    def test_writes_a_task_named_spool_and_says_no_answer_yet(self):
        wd = tempfile.mkdtemp()
        os.makedirs(os.path.join(wd, ".task-context"))
        env = dict(os.environ, SWARM_TASK_ID="t-one", OUTBOUND_WAIT_SECONDS="0")
        run = lambda *a: subprocess.run([sys.executable, OUTBOUND, *a], cwd=wd, capture_output=True, text=True, env=env)  # noqa: E731
        r = run("check", "--kind", "send", "--count", "2", "--what", "Email two people")
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn("Do not do it yet", r.stdout)
        self.assertEqual(run("check", "--kind", "destroy", "--count", "1", "--what", "x").returncode, 2)
        self.assertEqual(run("check", "--kind", "send", "--count", "0", "--what", "x").returncode, 2)
        with open(os.path.join(wd, ".task-context", "outbound-t-one.jsonl")) as fh:
            e = json.loads(fh.read())
        self.assertEqual((e["kind"], e["count"], e["what"], e["rid"]), ("send", 2, "Email two people",
                                                                       swarm_safety.fingerprint("send", 2, "Email two people")))

    def test_agent_exec_reads_only_valid_records_of_this_task(self):
        work, handoff = tempfile.mkdtemp(), tempfile.mkdtemp()
        ctx = os.path.join(work, "t1", ".task-context")
        os.makedirs(ctx)
        good = {"n": "a" * 16, "rid": "b" * 32, "kind": "send", "count": 2, "what": "Email two", "at": 1}
        rows = [good, dict(good, kind="destroy"), dict(good, count=0), dict(good, what="x\x1by"), dict(good, rid="z"), "junk"]
        with open(os.path.join(ctx, "outbound-t1.jsonl"), "w") as fh:
            fh.write("\n".join(json.dumps(r) if isinstance(r, dict) else r for r in rows) + "\n")
        with open(os.path.join(ctx, "outbound-other.jsonl"), "w") as fh:
            fh.write(json.dumps(good) + "\n")

        def ae(task):
            r = subprocess.run([sys.executable, os.path.join(SERVER, "agent-exec"), "--work", work, "--handoff", handoff,
                                "outbound", task, "t1"], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return json.loads(r.stdout)["lines"]
        self.assertEqual(ae("t1"), [good])
        self.assertEqual(ae("t2"), [])


class WorkerSafetyTest(unittest.TestCase):
    """The runner relays `outbound check` with the task's claim and holds a push while the kill switch is on."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        for name, val in (("admin", "adm"), ("worker", "wrk")):
            with open(os.path.join(cls.tmp, name), "w") as fh:
                fh.write(val)
        cls.env_before = dict(os.environ)
        os.environ.update(SWARM_ADMIN_TOKEN_FILE=os.path.join(cls.tmp, "admin"),
                          SWARM_BACKEND_WORKER_TOKEN_FILE=os.path.join(cls.tmp, "worker"),
                          SWARM_WORKER_TOKEN_FILE=os.path.join(cls.tmp, "worker"),
                          SWARM_TASK_SCOPE="0", SWARM_QUIET="1", SWARM_AGENT_USER="",
                          SWARM_BOT_KEYS_DIR=os.path.join(cls.tmp, "keys"))
        import swarm_backend as sb
        cls.srv, cls.api = sb.make_server(os.path.join(cls.tmp, "t.db"), "127.0.0.1:0")
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        import swarm_worker as w
        cls.w = w
        cls.saved = {k: getattr(w, k) for k in ("URL", "WORK", "HANDOFF", "RUNNER_DIR", "RUN_AGENT", "AGENT_USER",
                                                 "HEARTBEAT_SECONDS", "STATE_FILE", "DRAIN_FILE")}
        w.URL = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        w.WORK, w.HANDOFF, w.RUNNER_DIR = (os.path.join(cls.tmp, x) for x in ("work", "handoff", "runner"))
        w.AGENT_USER, w.HEARTBEAT_SECONDS = "", 1
        w.STATE_FILE = os.path.join(cls.tmp, "runner", "runner-state.json")
        w.DRAIN_FILE = os.path.join(cls.tmp, "runner", "drain")

    @classmethod
    def tearDownClass(cls):
        for k, v in cls.saved.items():
            setattr(cls.w, k, v)
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.clear()
        os.environ.update(cls.env_before)

    def admin(self, method, path, body=None):
        r = urllib.request.Request(self.w.URL + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": "Bearer adm", "Content-Type": "application/json"})
        with urllib.request.urlopen(r) as resp:
            return json.loads(resp.read())

    def test_rules_carry_the_one_outbound_line(self):
        lines = [x for x in self.w.render_rules({}, "x").splitlines() if "outbound check" in x]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("- "))

    def test_the_agent_gets_allowed_then_held_through_the_worker(self):
        script = os.path.join(self.tmp, "agent.sh")
        with open(script, "w") as fh:
            fh.write('#!/usr/bin/env bash\ncd "$3"\n'
                     f'"{OUTBOUND}" check --kind send --count 1 --what "Email the one trial user" > out1.txt; echo "exit $?" >> out1.txt\n'
                     f'"{OUTBOUND}" check --kind send --count 4 --what "Email four more" > out2.txt; echo "exit $?" >> out2.txt\n'
                     "printf '## Summary\\nStatus: done\\n' > REPORT.md\necho done > AGENT_STATUS\n")
        os.chmod(script, os.stat(script).st_mode | stat.S_IEXEC)
        self.w.RUN_AGENT = script
        tid = self.admin("POST", "/tasks", {"prompt": "email people", "project": "acme", "owner": "tester"})["task"]["id"]
        task = self.w.api("POST", "/worker/claim", {"worker": "test"})["task"]
        sem = threading.BoundedSemaphore(1)
        sem.acquire()
        self.w.Runner(task, sem).run()
        self.assertEqual(self.admin("GET", f"/tasks/{tid}")["task"]["state"], "done")
        with open(os.path.join(self.w.WORK, tid, "out1.txt")) as fh:
            out1 = fh.read()
        with open(os.path.join(self.w.WORK, tid, "out2.txt")) as fh:
            out2 = fh.read()
        self.assertIn('"decision": "allowed"', out1)
        self.assertTrue(out1.strip().endswith("exit 0"), out1)
        self.assertIn('"decision": "held"', out2)
        self.assertTrue(out2.strip().endswith("exit 3"), out2)
        held = self.admin("GET", "/safety")["held"]
        self.assertEqual([(h["task_id"], h["count"]) for h in held], [(tid, 4)])

    def test_a_stopped_push_waits_instead_of_finishing_done(self):
        r = self.w.Runner({"id": "t1", "repo": "acme/app", "push": 1}, None)
        r.tapi = mock.Mock(return_value={"allowed": False, "stopped": True, "reason": "the safety kill switch is on"})
        self.assertEqual(r.publish(b"bundle"), {"publish_held": "the safety kill switch is on"})
        r.upload = mock.Mock(return_value=b"bundle")
        r.publish = mock.Mock(return_value={"publish_held": "the safety kill switch is on"})
        os.makedirs(r.outbox, exist_ok=True)
        for name, data in (("AGENT_STATUS", "done\n"), ("REPORT.md", "## Summary\nStatus: done\n")):
            with open(os.path.join(r.outbox, name), "w") as fh:
                fh.write(data)
        now = int(time.time())
        state, extra = r.decide(0, now, "claude", "m", {"files": {"AGENT_STATUS": now, "REPORT.md": now}})
        self.assertEqual(state, "waiting")
        self.assertIn("kill switch", extra["question"])


if __name__ == "__main__":
    unittest.main()
