"""Task dependencies (needs), check-backs, event-driven wakes and the worker card (docs/task-dependencies.md,
docs/event-wakes.md, docs/worker-card.md). Ported from agent-control 0073/0074 and the worker card. Only fake values are used."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest

from helpers import ADMIN, WORKER, Backend, SERVER

sys.path.insert(0, SERVER)
import swarm_worker as sw  # noqa: E402


class NeedsTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.site = self.b.bot("site-bot", projects=("site",))
        self.shop = self.b.bot("shop-bot", projects=("shop",))

    def queue(self, prompt, tok=None, **extra):
        return self.b.req("POST", "/tasks", dict({"prompt": prompt, "project": "site"}, **extra), tok=tok or self.site)["task"]

    def test_task_waits_until_every_needed_task_is_done(self):
        a, c = self.queue("first part"), self.queue("second part")
        w = self.queue("join them", needs=[a["id"], c["id"]])
        self.assertEqual([x["title"] for x in w["blocked_on"]], ["Untitled task", "Untitled task"])
        self.assertNotIn("needs", w)
        got = self.b.claim()
        self.assertEqual(got["id"], a["id"])
        self.b.finish(got, "done", summary="ok")
        got = self.b.claim()
        self.assertEqual(got["id"], c["id"])
        self.assertIsNone(self.b.claim())   # the waiter still needs c
        self.b.finish(got, "done", summary="ok")
        self.assertEqual(self.b.claim()["id"], w["id"])

    def test_owner_visible_events_carry_no_prerequisite_ids(self):
        # the admin attaches a prerequisite the site bot cannot read; the bot's own event log must not reveal its id
        hidden = self.b.req("POST", "/tasks", {"prompt": "private prep", "project": "site", "owner": "shop-bot"}, tok=ADMIN)["task"]
        mine = self.b.req("POST", "/tasks", {"prompt": "after prep", "project": "site", "owner": "site-bot",
                                             "needs": [hidden["id"]]}, tok=ADMIN)["task"]
        got = self.b.req("GET", f"/tasks/{mine['id']}?events=1", tok=self.site)["task"]
        queued = [e for e in got["events"] if e["type"] == "state" and e["text"] == "queued"]
        self.assertEqual(queued[0]["meta"], {"needs": 1})
        self.assertNotIn(hidden["id"], json.dumps(got["events"]))

    def test_duplicate_check_ignores_needs_order_but_not_a_later_start(self):
        a, c = self.queue("first"), self.queue("second")
        w = self.queue("join", needs=[a["id"], c["id"]])
        again = self.b.req("POST", "/tasks", {"prompt": "join", "project": "site", "needs": [c["id"], a["id"]]}, tok=self.site)
        self.assertEqual((again["duplicate"], again["task"]["id"]), (True, w["id"]))
        later = self.b.req("POST", "/tasks", {"prompt": "first", "project": "site", "run_after_minutes": 60}, tok=self.site)
        self.assertFalse(later["duplicate"])

    def test_needs_must_be_readable_and_in_the_same_project(self):
        other = self.b.req("POST", "/tasks", {"prompt": "shop work", "project": "shop"}, tok=self.shop)["task"]
        self.b.req("POST", "/tasks", {"prompt": "x", "project": "site", "needs": [other["id"]]}, tok=self.site, expect=404)
        self.b.req("POST", "/tasks", {"prompt": "x", "project": "site", "needs": ["t-missing"]}, tok=self.site, expect=404)
        self.b.req("POST", "/tasks", {"prompt": "x", "project": "site", "needs": [str(i) for i in range(11)]},
                   tok=self.site, expect=400)

    def test_failed_need_fails_the_waiter_and_cancelled_need_cancels_it(self):
        a, c = self.queue("will fail"), self.queue("will be cancelled")
        w1, w2 = self.queue("after a", needs=[a["id"]]), self.queue("after c", needs=[c["id"]])
        got = self.b.claim()
        self.b.finish(got, "failed", error="broken")
        self.b.req("POST", f"/tasks/{c['id']}/cancel", {}, tok=self.site)
        self.b.api.sweep_needs()
        t1 = self.b.req("GET", f"/tasks/{w1['id']}", tok=self.site)["task"]
        t2 = self.b.req("GET", f"/tasks/{w2['id']}", tok=self.site)["task"]
        self.assertEqual((t1["state"], t1["outcome"]), ("failed", "needs_failed"))
        self.assertIn("Did not start", t1["error"])
        self.assertEqual((t2["state"], t2["outcome"]), ("cancelled", "needs_cancelled"))

    def test_follow_up_answering_a_waiting_task_refuses_gates(self):
        t = self.queue("ask me")
        got = self.b.claim()
        self.b.finish(got, "waiting", question="which one?")
        self.b.req("POST", "/tasks", {"prompt": "the blue one", "follow_up": t["id"], "run_after_minutes": 5},
                   tok=self.site, expect=400)


class CheckBackTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.site = self.b.bot("site-bot", projects=("site",))

    def test_check_back_requeues_the_same_task_after_the_delay(self):
        t = self.b.req("POST", "/tasks", {"prompt": "watch the deploy", "project": "site"}, tok=self.site)["task"]
        got = self.b.claim()
        _, out = self.b.finish(got, "next", next_step="check-back: 15m see whether the deploy is live")
        task = out["task"]
        self.assertEqual((task["state"], task["outcome"]), ("queued", "check_back"))
        self.assertGreater(task["check_back_at"], time.time() + 14 * 60)
        self.assertLess(task["check_back_at"], time.time() + 16 * 60)
        self.assertIsNone(self.b.claim())
        self.b.api.s.run("UPDATE tasks SET not_before = ? WHERE id = ?", int(time.time()) - 1, t["id"])
        again = self.b.claim()
        self.assertEqual((again["id"], again["attempts"]), (t["id"], 2))

    def test_reaper_keeps_the_check_back_claim_budget(self):
        t = self.b.req("POST", "/tasks", {"prompt": "watch it", "project": "site"}, tok=self.site)["task"]
        got = self.b.claim()
        self.b.finish(got, "next", next_step="check-back: 1m look again")
        self.b.api.s.run("UPDATE tasks SET not_before = 0, attempts = 6 WHERE id = ?", t["id"])
        self.b.claim()
        self.b.api.s.run("UPDATE tasks SET lease_until = 1, outcome = 'check_back' WHERE id = ?", t["id"])
        self.b.api.reap()
        self.assertEqual(self.b.req("GET", f"/tasks/{t['id']}", tok=self.site)["task"]["state"], "queued")

    def test_delay_parsing(self):
        d = self.b.api.check_back_delay
        self.assertEqual(d("check-back: 15m look again"), 900)
        self.assertEqual(d("check back in 2h"), 7200)
        self.assertEqual(d("Check-back: 48h"), 86400)      # capped at a day
        self.assertIsNone(d("check the deploy in 15m"))
        self.assertIsNone(d("check-back: soon"))

    def test_run_after_minutes_at_enqueue(self):
        t = self.b.req("POST", "/tasks", {"prompt": "later", "project": "site", "run_after_minutes": 30}, tok=self.site)["task"]
        self.assertGreater(t["check_back_at"], time.time() + 29 * 60)
        self.assertIsNone(self.b.claim())
        self.b.req("POST", "/tasks", {"prompt": "x", "project": "site", "run_after_minutes": 0}, tok=self.site, expect=400)


class WakeTest(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.site = self.b.bot("site-bot", projects=("site",))

    def test_health_lists_wake_and_long_poll_returns_on_enqueue(self):
        self.assertIn("wake", self.b.req("GET", "/health", tok=None)["features"])
        n = self.b.req("GET", "/worker/wake?after=-1&wait=0", tok=WORKER)["wake"]
        out = {}

        def poll():
            out["r"] = self.b.req("GET", f"/worker/wake?after={n}&wait=20", tok=WORKER)
            out["at"] = time.time()
        th = threading.Thread(target=poll)
        start = time.time()
        th.start()
        time.sleep(0.3)
        self.b.req("POST", "/tasks", {"prompt": "new work", "project": "site"}, tok=self.site)
        th.join(10)
        self.assertTrue(out["r"]["changed"])
        self.assertLess(out["at"] - start, 5)

    def test_wake_times_out_without_events_and_needs_the_worker_token(self):
        n = self.b.req("GET", "/worker/wake?after=-1&wait=0", tok=WORKER)["wake"]
        r = self.b.req("GET", f"/worker/wake?after={n}&wait=0.2", tok=WORKER)
        self.assertFalse(r["changed"])
        self.b.req("GET", "/worker/wake?after=1", tok=self.site, expect=403)
        self.assertEqual(self.b.call("GET", "/worker/wake?after=1", tok=ADMIN)[0], 403)


class WorkerCardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "projects"))
        self.card = os.path.join(self.dir, "card.md")
        with open(self.card, "w") as fh:
            fh.write("Worker card v7: test card\n{project_overlay}\n---\nPublishing: {publish}\nAGENT_STATUS contract\n")
        with open(os.path.join(self.dir, "projects", "acme-site.md"), "w") as fh:
            fh.write("## Project rules: acme-site\n- Be kind.\n")

    def render(self, task):
        return sw.render_rules(task, "commit only", card_file=self.card, folder=os.path.join(self.dir, "projects"))

    def test_overlay_by_project_then_repo_name(self):
        folder = os.path.join(self.dir, "projects")
        self.assertEqual(sw.overlay_name({"project": "acme-site"}, folder), "acme-site")
        self.assertEqual(sw.overlay_name({"project": "other", "repo": "Acme/Acme-Site"}, folder), "acme-site")
        self.assertIsNone(sw.overlay_name({"project": "../projects/acme-site"}, folder))
        self.assertIsNone(sw.overlay_name({"project": "none"}, folder))
        text = self.render({"project": "acme-site"})
        self.assertIn("- Be kind.", text)
        self.assertIn("Publishing: commit only", text)
        self.assertNotIn("{project_overlay}", self.render({"project": "none"}))
        self.assertEqual(sw.card_version(self.card), "v7")

    def test_missing_card_fails_the_prompt_build(self):
        with self.assertRaises(OSError):
            sw.render_rules({}, "x", card_file=os.path.join(self.dir, "missing.md"))

    def test_shipped_card_keeps_the_contract(self):
        text = sw.build_prompt({"prompt": "do it", "project": "example"})
        self.assertTrue(text.startswith("do it"))
        for needle in ("Worker card v", "## Project rules: example", "AGENT_STATUS", "## Facts worth keeping", "check-back:"):
            self.assertIn(needle, text)
        self.assertNotIn("{", text.split("do it", 1)[1].replace("{publish}", ""))


if __name__ == "__main__":
    unittest.main()
