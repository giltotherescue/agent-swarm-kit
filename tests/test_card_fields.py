"""Every new card says who asked, the original ask and what it serves (requester, original_ask, serves)."""
import unittest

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

    def test_waiting_task_card_carries_fields_with_fallbacks(self):
        t = self.b.req("POST", "/tasks", dict(FIELDS, prompt="ask the human", owner="web", project="site"))["task"]
        plain = self.b.req("POST", "/tasks", {"prompt": "no fields", "owner": "web", "project": "site"})["task"]
        for x in (t, plain):
            self.b.api.s.run("UPDATE tasks SET state='waiting', waiting_on='human', question='Which?' WHERE id = ?", x["id"])
        items = {i["task_id"]: i for i in self.b.req("GET", "/waiting", tok=self.web)["items"] if i.get("task_id")}
        self.assertEqual({k: items[t["id"]][k] for k in FIELDS}, FIELDS)
        self.assertEqual((items[plain["id"]]["requester"], items[plain["id"]]["serves"]), ("web", "site"))

    def test_routine_payload_on_task_without_provenance_gets_fallbacks(self):
        # the shipped result handler files {project, kind, ask, dedupe_key, task_id} and nothing else
        t = self.b.req("POST", "/tasks", {"prompt": "Plain brief\nmore", "owner": "web", "project": "site"})["task"]
        self.b.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", t["id"])
        item = self.b.req("POST", "/waiting", {"project": "site", "kind": "decision", "ask": "Owner call?",
                                               "dedupe_key": f"task-{t['id']}-q1", "task_id": t["id"]}, tok=self.web, bare=True)["item"]
        self.assertEqual((item["requester"], item["serves"]), ("web", "site"))
        self.assertTrue(item["original_ask"].startswith("Plain brief"))

    def test_routine_prompts_name_the_fields(self):
        import os
        txt = open(os.path.join(os.path.dirname(__file__), "..", "templates", "routine-prompts.md")).read()
        self.assertIn("Every new item needs requester", txt)


if __name__ == "__main__":
    unittest.main()
