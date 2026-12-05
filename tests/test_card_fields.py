"""Every new card says who asked, the original ask and what it serves (requester, original_ask, serves)."""
from contextlib import redirect_stderr
from io import StringIO
import unittest
from unittest.mock import patch

from helpers import Backend

FIELDS = {"requester": "Dana", "original_ask": "Can we ship the homepage?", "serves": "Acme client"}


class CardFieldsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = Backend()
        cls.web = cls.b.bot("web", projects=["site"], repo="acme/site")

    @classmethod
    def tearDownClass(cls):
        cls.b.close()

    def test_waiting_card_lists_every_gap_and_stores_nothing(self):
        st, err = self.b.call("POST", "/waiting", {"project": "site", "kind": "decision", "ask": "Ship?", "dedupe_key": "g1"},
                              tok=self.web, bare=True)
        self.assertEqual(st, 400)
        for k in FIELDS:
            self.assertIn(f"{k} is required", err["error"])
        self.assertEqual(len(err["errors"]), 3)
        st, err = self.b.call("POST", "/waiting", {"project": "site", "kind": "decision", "ask": "Ship?", "dedupe_key": "g1",
                                                   "requester": "Dana", "serves": "  "}, tok=self.web, bare=True)
        self.assertEqual((st, len(err["errors"])), (400, 2))
        self.assertEqual([i for i in self.b.req("GET", "/waiting", tok=self.web)["items"] if i.get("dedupe_key") == "g1"], [])

    def test_waiting_card_stores_fields_and_update_keeps_them(self):
        body = dict(FIELDS, project="site", kind="decision", ask="Ship it?", dedupe_key="g2")
        item = self.b.req("POST", "/waiting", body, tok=self.web)["item"]
        self.assertEqual({k: item[k] for k in FIELDS}, FIELDS)
        again = self.b.req("POST", "/waiting", {"project": "site", "kind": "decision", "ask": "Ship it now?", "dedupe_key": "g2"},
                           tok=self.web, bare=True)
        self.assertTrue(again["updated"])
        self.assertEqual({k: again["item"][k] for k in FIELDS}, FIELDS)

    def test_waiting_upsert_uses_state_at_transaction_entry(self):
        store = self.b.api.s
        tx = store.tx
        for initial, changed in (("open", "done"), ("done", "open")):
            with self.subTest(initial=initial, changed=changed):
                body = {"project": "site", "kind": "decision", "ask": "Ship?", "dedupe_key": f"race-{initial}"}
                item = self.b.req("POST", "/waiting", dict(body, **FIELDS), tok=self.web, bare=True)["item"]
                store.run("UPDATE items SET status = ? WHERE id = ?", initial, item["id"])

                def transition_at_entry():
                    store.run("UPDATE items SET status = ? WHERE id = ?", changed, item["id"])
                    return tx()

                with patch.object(store, "tx", side_effect=transition_at_entry):
                    status, out = self.b.call("POST", "/waiting", dict(body, ask="Ship now?"), tok=self.web, bare=True)
                if changed == "done":
                    self.assertEqual(status, 400)
                    self.assertEqual(len(out["errors"]), 3)
                else:
                    self.assertEqual(status, 200)
                    self.assertTrue(out["updated"])
                    self.assertEqual(out["item"]["id"], item["id"])
                rows = store.q("SELECT * FROM items WHERE bot = 'web' AND dedupe_key = ?", body["dedupe_key"])
                self.assertEqual(len(rows), 1)
                self.assertEqual((rows[0]["status"], rows[0]["ask"]), (changed, "Ship?" if changed == "done" else "Ship now?"))
                self.assertEqual({k: rows[0][k] for k in FIELDS}, FIELDS)

    def test_legacy_standalone_filings_log_missing_fields_without_payloads(self):
        log = StringIO()
        ask = "Private card text that must not appear in logs"
        with redirect_stderr(log):
            self.b.req("POST", "/waiting", {"project": "site", "kind": "decision", "ask": ask, "dedupe_key": "nightly-chat-ask"},
                       tok=self.web, bare=True, expect=400)
            for method in ("PUT", "POST"):
                self.b.req(method, "/review/items", {"project": "site", "title": ask, "key": "legacy-review",
                                                     "requester": "Private requester"}, tok=self.web, bare=True, expect=400)
        # stderr can also carry unrelated noise (Python 3.14 ResourceWarning for a GC'd HTTPError), so only check our lines
        lines = log.getvalue().splitlines()
        self.assertEqual([l for l in lines if l.startswith("card filing rejected")], [
            "card filing rejected on /waiting: missing requester, original_ask, serves",
            "card filing rejected on /review/items: missing original_ask, serves",
            "card filing rejected on /review/items: missing original_ask, serves",
        ])
        self.assertNotIn(ask, log.getvalue())
        self.assertNotIn("Private requester", log.getvalue())

    def test_review_card_requires_fields_on_create(self):
        base = {"project": "site", "key": "rv1", "title": "Price?"}
        st, err = self.b.call("PUT", "/review/items", base, tok=self.web, bare=True)
        self.assertEqual(st, 400)
        self.assertEqual(len(err["errors"]), 3)
        out = self.b.req("PUT", "/review/items", dict(base, **FIELDS), tok=self.web, expect=201)
        self.assertEqual({k: out["item"][k] for k in FIELDS}, FIELDS)
        # an update that leaves the fields out keeps them
        out = self.b.req("PUT", "/review/items", dict(base, recommendation="$49"), tok=self.web, bare=True)
        self.assertEqual((out["result"], out["item"]["serves"]), ("updated", "Acme client"))

    def test_review_update_preserves_blank_provenance_but_can_replace_it(self):
        base = {"project": "site", "key": "rv-blank", "title": "Price?"}
        self.b.req("PUT", "/review/items", dict(base, **FIELDS, recommendation="$49"), tok=self.web, bare=True, expect=201)
        for blank in (None, "", " \t "):
            with self.subTest(blank=blank):
                body = dict(base, **dict.fromkeys(FIELDS, blank), recommendation=None)
                out = self.b.req("PUT", "/review/items", body, tok=self.web, bare=True)
                self.assertEqual({k: out["item"][k] for k in FIELDS}, FIELDS)
                self.assertIsNone(out["item"]["recommendation"])
                self.assertEqual(out["result"], "updated" if blank is None else "unchanged")
        self.b.req("PUT", "/review/items", dict(base, requester=[]), tok=self.web, bare=True, expect=400)
        out = self.b.req("PUT", "/review/items", dict(base, requester="  Alex  "), tok=self.web, bare=True)
        self.assertEqual(out["item"]["requester"], "Alex")

    def test_task_fields_flow_into_follow_up_and_cards(self):
        t = self.b.req("POST", "/tasks", dict(FIELDS, prompt="do the thing", owner="web", project="site"))["task"]
        self.assertEqual({k: t[k] for k in FIELDS}, FIELDS)
        self.b.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", t["id"])
        f = self.b.req("POST", "/tasks", {"prompt": "more", "follow_up": t["id"]})["task"]
        self.assertEqual({k: f[k] for k in FIELDS}, FIELDS)
        # a card filed against the task inherits its fields when the filer leaves them out
        item = self.b.req("POST", "/waiting", {"project": "site", "kind": "decision", "ask": "Which?", "dedupe_key": "g3",
                                               "task_id": t["id"]}, tok=self.web, bare=True)["item"]
        self.assertEqual({k: item[k] for k in FIELDS}, FIELDS)

    def test_enqueue_dedupe_uses_all_normalized_provenance(self):
        body = dict(FIELDS, prompt="Enqueue distinct requests", owner="web")
        first = self.b.req("POST", "/tasks", body)["task"]
        padded = dict(body, **{key: f" {value} " for key, value in FIELDS.items()})
        repeat = self.b.req("POST", "/tasks", padded)
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(repeat["task"]["id"], first["id"])
        for key, value in FIELDS.items():
            with self.subTest(field=key):
                changed = f"Different {value}"
                task = self.b.req("POST", "/tasks", dict(body, **{key: changed}))["task"]
                self.assertNotEqual(task["id"], first["id"])
                self.assertEqual(task[key], changed)

    def test_enqueue_validates_provenance_on_idempotent_replay(self):
        body = dict(FIELDS, prompt="Retry the first client's request", owner="web", idempotency_key="provenance-replay")
        first = self.b.req("POST", "/tasks", body)["task"]
        conflict = self.b.req("POST", "/tasks", dict(body, serves="Another client"), expect=409)
        self.assertEqual(conflict["task_id"], first["id"])
        err = self.b.req("POST", "/tasks", dict(body, serves=[]), expect=400)
        self.assertIn("serves must be text", err["error"])

    def test_enqueue_without_provenance_keeps_legacy_hash(self):
        body = {"prompt": "Replay a legacy enqueue", "owner": "web", "provider": "codex", "model": "test-model",
                "idempotency_key": "legacy-provenance"}
        first = self.b.req("POST", "/tasks", body)["task"]
        row = self.b.api.s.one("SELECT prompt_hash FROM tasks WHERE id = ?", first["id"])
        self.assertEqual(row["prompt_hash"], "9b7deefc0351f8f8768e212a34f66fb6b7115fd1e950c30adeb7a1a3f3d490b9")
        repeat = self.b.req("POST", "/tasks", dict(body, requester=None, original_ask="", serves="  "))
        self.assertTrue(repeat["duplicate"])
        self.assertEqual(repeat["task"]["id"], first["id"])

    def test_waiting_task_card_carries_fields_with_fallbacks(self):
        t = self.b.req("POST", "/tasks", dict(FIELDS, prompt="ask the human", owner="web", project="site"))["task"]
        plain = self.b.req("POST", "/tasks", {"prompt": "no fields", "owner": "web", "project": "site"})["task"]
        projectless = self.b.req("POST", "/tasks", {"prompt": "no project", "owner": "web"})["task"]
        self.assertIsNone(projectless["project"])
        for x in (t, plain, projectless):
            self.b.api.s.run("UPDATE tasks SET state='waiting', waiting_on='human', question='Which?' WHERE id = ?", x["id"])
        items = {i["task_id"]: i for i in self.b.req("GET", "/waiting", tok=self.web)["items"] if i.get("task_id")}
        self.assertEqual({k: items[t["id"]][k] for k in FIELDS}, FIELDS)
        self.assertEqual((items[plain["id"]]["requester"], items[plain["id"]]["serves"]), ("web", "site"))
        self.assertEqual(items[projectless["id"]]["serves"], "not recorded")

    def test_routine_payload_on_task_without_provenance_gets_fallbacks(self):
        # the shipped result handler files {project, kind, ask, dedupe_key, task_id} and nothing else
        for task_project, expected_serves in (("task-project", "task-project"), (None, "site")):
            with self.subTest(task_project=task_project):
                task = self.b.req("POST", "/tasks", {"prompt": "Plain brief\nmore", "owner": "web", "project": task_project})["task"]
                self.assertEqual(task["project"], task_project)
                self.b.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", task["id"])
                item = self.b.req("POST", "/waiting", {"project": "site", "kind": "decision", "ask": "Owner call?",
                                                       "dedupe_key": f"task-{task['id']}-q1", "task_id": task["id"]},
                                  tok=self.web, bare=True)["item"]
                self.assertEqual((item["requester"], item["serves"]), ("web", expected_serves))
                self.assertTrue(item["original_ask"].startswith("Plain brief"))

    def test_routine_prompts_name_the_fields(self):
        import os
        txt = open(os.path.join(os.path.dirname(__file__), "..", "templates", "routine-prompts.md")).read()
        self.assertIn("Every new item needs requester", txt)


if __name__ == "__main__":
    unittest.main()
