"""Earned autonomy (server/swarm_autonomy.py, docs/earned-autonomy.md): levels, the ledger written with each review decision,
risk-weighted evidence, freedom and goal cards, the nightly pass and its watermark, layered rules and the claim. Fake values only."""
import json
import os
import sys
import unittest

from helpers import ADMIN, Backend

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))
import swarm_worker  # noqa: E402


class AutonomyCase(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.api = self.b.api
        self.api.bus.poster = lambda bot, payload: (200, None)
        self.bot = self.b.bot("acme-bot", projects=("acme",))
        self.other = self.b.bot("other-bot", projects=("other",))
        self.chief = self.b.bot("chief-bot", role="chief")
        self.n = 0

    def file(self, tok=None, expect=201, **body):
        self.n += 1
        body.setdefault("project", "acme")
        body.setdefault("key", f"k{self.n}")
        body.setdefault("title", "Headline for the launch page")
        return self.b.req("PUT", "/review/items", body, tok=tok or self.bot, expect=expect)

    def decide(self, item, action="approve", tok=ADMIN, expect=200, **body):
        body.update(action=action, content_hash=item["content_hash"])
        return self.b.req("POST", f"/review/items/{item['id']}/decision", body, tok=tok, expect=expect)

    def kinds(self, project="acme"):
        return {k["kind"]: k for k in self.b.req("GET", f"/autonomy/{project}")["kinds"]}

    def approve_copy(self, n, edited=False):
        for _ in range(n):
            it = self.file(kind="copy", body="Draft text")["item"]
            self.decide(it, **({"edited_text": "Something else"} if edited else {}))

    # ---------------- levels and the ledger ----------------
    def test_new_project_starts_at_ask_and_only_human_sets_levels(self):
        k = self.kinds()
        self.assertTrue(all(x["level"] == "ask" for x in k.values()))
        self.assertTrue(k["spend"]["locked"] and k["public_send"]["locked"] and k["direction"]["locked"])
        self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": "tell"}, tok=self.chief, expect=403)
        self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": "tell"}, tok=self.bot, expect=403)
        self.b.req("POST", "/autonomy/acme/level", {"kind": "spend", "level": "tell"})
        self.assertEqual(self.kinds()["spend"]["level"], "tell")
        self.b.req("GET", "/autonomy/acme", tok=self.other, expect=404)   # a bot sees only its bound projects

    def test_decision_writes_ledger_without_text_and_reject_drops_a_level(self):
        self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": "silent"})
        it = self.file(kind="copy")["item"]
        self.decide(it, action="reject", note="This sentence is the private comment of the human, never shared")
        sig = self.b.req("GET", "/autonomy/acme/ledger")["signals"]
        self.assertEqual((sig[0]["source"], sig[0]["kind"], sig[0]["outcome"], sig[0]["actor"], sig[0]["item_id"]),
                         ("verdict", "copy", "rejected", "human", it["id"]))
        self.assertNotIn("private comment", json.dumps(sig))
        self.assertEqual(self.kinds()["copy"]["level"], "tell")
        # A Tell filing undone by the human drops again; a chief (delegated) reject records but never moves a level.
        tell = self.file(kind="copy", tell=True, undo="Revert commit abc on the site repo")["item"]
        self.assertTrue(tell["tell"])
        self.decide(tell, action="reject")
        self.assertEqual(self.kinds()["copy"]["level"], "ask")
        self.assertEqual(self.b.req("GET", "/autonomy/acme/ledger")["signals"][0]["outcome"], "undone")
        self.b.req("POST", "/autonomy/acme/level", {"kind": "design", "level": "tell"})
        self.decide(self.file(kind="design")["item"], action="reject", tok=self.chief)
        self.assertEqual(self.kinds()["design"]["level"], "tell")
        self.assertEqual(self.b.req("GET", "/autonomy/acme/ledger")["signals"][0]["actor"], "delegated")
        # A Tell filing needs kind and undo; unknown kinds are refused; cards without a kind count as direction.
        self.file(tell=True, kind="copy", expect=400)
        self.file(kind="bogus", expect=400)
        self.decide(self.file()["item"])
        self.assertEqual(self.b.req("GET", "/autonomy/acme/ledger")["signals"][0]["kind"], "direction")

    def test_evidence_is_risk_weighted_and_reset_by_a_no(self):
        self.approve_copy(5)
        self.assertFalse(self.kinds()["copy"]["due"])
        self.approve_copy(1)
        self.assertTrue(self.kinds()["copy"]["due"])
        self.approve_copy(2, edited=True)   # 6 clean of 8: under 80%
        self.assertFalse(self.kinds()["copy"]["due"])
        # direction is never due, however many approvals
        for _ in range(12):
            self.decide(self.file(kind="direction")["item"])
        self.assertFalse(self.kinds()["direction"]["due"])

    def test_tell_acknowledgments_do_not_count_as_clean_approvals(self):
        self.approve_copy(5)
        for level, expected_clean in (("ask", 5), ("tell", 0)):
            with self.subTest(level=level):
                if level == "tell":
                    self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": level})
                card = self.file(kind="copy", tell=True, undo="Restore the previous headline")["item"]
                self.decide(card)
                signal = self.b.req("GET", "/autonomy/acme/ledger")["signals"][0]
                self.assertEqual((signal["outcome"], signal["item_id"]), ("acknowledged", card["id"]))
                kind = self.kinds()["copy"]
                self.assertEqual(kind["clean"], expected_clean)
                self.assertFalse(kind["due"])
                self.api.s.run("UPDATE autonomy_ledger SET outcome = 'approved' WHERE item_id = ?", card["id"])
                kind = self.kinds()["copy"]
                self.assertEqual(kind["clean"], expected_clean)
                self.assertFalse(kind["due"])

    def test_bot_notes_carry_no_text_and_human_starts_are_signals(self):
        self.b.req("POST", "/autonomy/acme/signals", {"kind": "copy", "said": "approve", "text": "they said yes"}, tok=self.bot, expect=400)
        self.b.req("POST", "/autonomy/acme/signals", {"kind": "copy", "said": "approve", "count": 2}, tok=self.bot, expect=201)
        self.b.req("POST", "/autonomy/other/signals", {"kind": "copy", "said": "approve"}, tok=self.bot, expect=404)
        self.b.req("POST", "/tasks", {"project": "acme", "prompt": "Rewrite the headline copy", "report_only": True})
        sig = self.b.req("GET", "/autonomy/acme/ledger")["signals"]
        self.assertEqual([(s["source"], s["actor"]) for s in sig], [("start", "human"), ("note", "bot")])
        self.assertEqual(sig[1]["count"], 2)
        self.assertNotIn("headline", json.dumps(sig).lower())
        self.assertFalse(self.kinds()["copy"]["due"])   # notes never count as evidence

    # ---------------- reserved keys and the freedom card ----------------
    def test_reserved_keys(self):
        self.file(key="autonomy:promote:acme:20260101", expect=403)
        self.b.req("PUT", "/review/items", {"project": "acme", "key": "Autonomy:x", "title": "t", "bot": "acme-bot",
                                            "requester": "a", "original_ask": "b", "serves": "c"}, expect=403)

    def nightly(self, expect=200, **extra):
        inp = self.b.req("GET", "/autonomy/acme/nightly-input", tok=self.chief)
        body = {"through": inp["through"], "note_version": inp["note"]["version"], "note": ["Keep headlines short."]}
        body.update(extra)
        return inp, self.b.req("POST", "/autonomy/acme/nightly", body, tok=self.chief, expect=expect)

    def test_nightly_proposal_and_step_up_only_from_named_level(self):
        self.approve_copy(6)
        inp, out = self.nightly(proposals=[{"kind": "copy", "evidence": "Six approvals as-is."}, {"kind": "spend"},
                                           {"kind": "design"}])
        self.assertEqual(inp["eligible"], ["copy"])
        self.assertEqual((out["proposed"], out["ignored"]), (["copy"], ["spend", "design"]))
        card = self.b.req("GET", f"/review/items/{out['card']}")["item"]
        self.assertEqual((card["bot"], card["kind"]), ("autonomy", "direction"))
        self.decide(card, tok=self.chief, expect=403)   # only the human answers a freedom card
        self.assertEqual(self.kinds()["copy"]["level"], "ask")
        d = self.decide(card)["item"]["decision"]
        self.assertEqual(d["applied"], ["copy"])
        self.assertEqual(self.kinds()["copy"]["level"], "tell")
        # A card named for a level that changed meanwhile does nothing.
        self.approve_copy(12)
        _, out = self.nightly(proposals=[{"kind": "copy"}])
        card = self.b.req("GET", f"/review/items/{out['card']}")["item"]
        self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": "ask"})
        d = self.decide(card)["item"]["decision"]
        self.assertEqual((d["applied"], d["not_applied"]), ([], ["copy"]))
        self.assertEqual(self.kinds()["copy"]["level"], "ask")

    def test_edited_freedom_approval_records_the_edit_without_raising_the_level(self):
        self.approve_copy(6)
        _, proposal = self.nightly(proposals=[{"kind": "copy"}])
        card = self.b.req("GET", f"/review/items/{proposal['card']}")["item"]
        edit = "Keep the copy level at Ask."
        before = self.kinds()["copy"]
        decision = self.decide(card, edited_text=edit)["item"]["decision"]
        self.assertEqual((decision["edited_text"], decision["applied"], decision["not_applied"]), (edit, [], ["copy"]))
        self.assertEqual(self.kinds()["copy"], before)
        self.decide(card, expect=409)
        _, revised = self.nightly(proposals=[{"kind": "copy", "evidence": "Revised proposal."}])
        self.assertNotEqual(revised["card"], card["id"])
        self.assertEqual(self.kinds()["copy"]["level"], "ask")

    def test_fresh_evidence_can_replace_a_freedom_card_after_requested_changes(self):
        self.approve_copy(6)
        _, proposal = self.nightly(proposals=[{"kind": "copy"}])
        card = self.b.req("GET", f"/review/items/{proposal['card']}")["item"]
        self.decide(card, action="changes", note="Gather fresh evidence first.")
        _, too_soon = self.nightly(proposals=[{"kind": "copy"}])
        self.assertIsNone(too_soon["card"])

        self.approve_copy(6)
        _, replacement = self.nightly(proposals=[{"kind": "copy", "evidence": "Six more clean approvals."}])
        self.assertNotEqual(replacement["card"], card["id"])
        self.assertEqual(self.b.req("GET", f"/review/items/{card['id']}")["item"]["status"], "changes_requested")
        _, repeat = self.nightly(proposals=[{"kind": "copy"}])
        self.assertEqual(repeat["card"], replacement["card"])
        revised = self.b.req("GET", f"/review/items/{replacement['card']}")["item"]
        self.assertIn("Six more clean approvals.", revised["body"])
        self.assertEqual(self.decide(revised)["item"]["decision"]["applied"], ["copy"])
        self.assertEqual(self.kinds()["copy"]["level"], "tell")

    def test_nightly_watermark_stale_and_privacy(self):
        it = self.file(kind="copy")["item"]
        self.decide(it, action="changes", note="Please never call our customers users in any of the copy")
        inp = self.b.req("GET", "/autonomy/acme/nightly-input", tok=self.chief)
        self.assertNotIn("customers users", json.dumps(inp))   # the pass never sees the human's words
        self.assertEqual(len(inp["signals"]), 1)
        # Repeating the human's feedback word for word is refused (422) and nothing is applied.
        st, out = self.b.call("POST", "/autonomy/acme/nightly", {"through": inp["through"], "note_version": 0,
                              "note": ["Never call our customers users in any of the copy"]}, tok=self.chief)
        self.assertEqual((st, out.get("code")), (422, "raw_feedback"))
        ok = self.b.req("POST", "/autonomy/acme/nightly", {
            "through": inp["through"], "note_version": 0, "note": ["Say customers, not users."],
            "core": [{"text": "Refer to people who pay us as customers.", "example": "users -> customers", "card_id": it["id"]}]},
            tok=self.chief)
        self.assertEqual(ok["note"]["lines"], ["Say customers, not users."])
        rules = self.b.req("GET", "/autonomy/acme/rules")["rules"]
        self.assertEqual((rules[0]["set_by"], rules[0]["sources"]), ("nightly", [it["id"]]))
        # New signals arrive; a pass built from older inputs is refused and the stored watermark is held.
        self.decide(self.file(kind="copy")["item"])
        newer = self.b.req("GET", "/autonomy/acme/nightly-input", tok=self.chief)
        self.assertEqual(newer["watermark"], inp["through"])
        self.assertEqual([s["id"] for s in newer["signals"]], [newer["through"]])
        self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": "ask"})
        st, out = self.b.call("POST", "/autonomy/acme/nightly", {"through": inp["through"] - 1, "note_version": 1, "note": []},
                              tok=self.chief)
        self.assertEqual((st, out.get("code")), (409, "stale"))
        # The human's note edit wins over a pass that read the older note.
        self.b.req("PUT", "/autonomy/acme/note", {"lines": ["My own words."], "version": 1})
        st, out = self.b.call("POST", "/autonomy/acme/nightly", {"through": newer["through"], "note_version": 1, "note": []},
                              tok=self.chief)
        self.assertEqual((st, out.get("code")), (409, "stale_note"))
        self.assertEqual(self.b.req("GET", "/autonomy/acme")["note"]["lines"], ["My own words."])
        self.b.req("GET", "/autonomy/acme/nightly-input", tok=self.bot, expect=403)

    # ---------------- rules ----------------
    def test_rule_registry_flags_due_rules_without_changing_scope_or_state(self):
        path = "/autonomy/acme/rules"
        data = {"text": "Use short labels.", "scope": "channel:email"}
        self.b.req("POST", path, dict(data, renewal_date="2024-02-30"), expect=400)
        rule = self.b.req("POST", path, dict(data, renewal_date="2024-02-29"), expect=201)["rule"]
        self.assertEqual((rule["owner"], rule["source_project"], rule["source_scope"]),
                         ("human", "acme", "channel:email"))
        refreshed = self.b.req("POST", path, data, expect=201)["rule"]
        self.assertEqual((refreshed["id"], refreshed["renewal_date"]), (rule["id"], "2024-02-29"))
        due, = self.b.req("GET", path + "?due=1", tok=self.bot)["rules"]
        self.assertEqual((due["id"], due["state"]), (rule["id"], "active"))
        self.assertIn(rule["text"], self.api.autonomy.rules_file("acme", ["channel:email"]))
        self.assertIsNone(self.api.autonomy.rules_file("acme", ["channel:social"]))
        self.b.req("GET", path + "?due=1", tok=self.other, expect=404)
        self.b.req("POST", path, dict(data, renewal_date=None), expect=201)
        self.assertEqual(self.b.req("GET", path + "?due=1")["rules"], [])

    def test_rules_human_wins_and_caps(self):
        r = self.b.req("POST", "/autonomy/acme/rules", {"text": "No exclamation marks.", "scope": "core"}, expect=201)["rule"]
        self.b.req("POST", "/autonomy/acme/rules", {"text": "x"}, tok=self.chief, expect=403)
        inp = self.b.req("GET", "/autonomy/acme/nightly-input", tok=self.chief)
        # The pass leaves the human's rule out: it stays active. The pass's own rule is added.
        self.b.req("POST", "/autonomy/acme/nightly", {"through": inp["through"], "note_version": 0,
                   "core": [{"text": "Short sentences."}], "scoped": [{"scope": "channel:email", "text": "Subject under 50 characters."}]},
                   tok=self.chief)
        texts = {x["text"]: x for x in self.b.req("GET", "/autonomy/acme/rules")["rules"]}
        self.assertEqual(set(texts), {"No exclamation marks.", "Short sentences.", "Subject under 50 characters."})
        self.assertEqual(texts["Short sentences."]["owner"], "nightly-autonomy")
        self.assertIsNone(texts["Short sentences."]["renewal_date"])
        # The human retires the pass's rule; the next pass cannot bring it back.
        self.b.req("POST", f"/autonomy/acme/rules/{texts['Short sentences.']['id']}", {"state": "retired"})
        self.b.req("POST", f"/autonomy/acme/rules/{r['id']}", {"state": "retired"})
        self.b.req("POST", "/autonomy/acme/nightly", {"through": inp["through"], "note_version": 1,
                   "core": [{"text": "Short sentences."}, {"text": "No exclamation marks."}]}, tok=self.chief)
        active = {x["text"] for x in self.b.req("GET", "/autonomy/acme/rules")["rules"]}
        self.assertEqual(active, {"Subject under 50 characters."})
        st, _ = self.b.call("POST", "/autonomy/acme/nightly", {"through": inp["through"], "note_version": 2,
                            "core": [{"text": f"Rule {i}."} for i in range(16)]}, tok=self.chief)
        self.assertEqual(st, 400)

    def test_claim_carries_levels_note_and_matching_rules(self):
        self.b.req("POST", "/autonomy/acme/rules", {"text": "Plain words.", "scope": "core"}, expect=201)
        self.b.req("POST", "/autonomy/acme/rules", {"text": "Subject under 50 characters.", "scope": "channel:email"}, expect=201)
        self.b.req("POST", "/autonomy/acme/rules", {"text": "Square images.", "scope": "channel:social"}, expect=201)
        self.b.req("PUT", "/autonomy/acme/note", {"lines": ["Aim for paying customers."], "version": 0})
        self.b.req("POST", "/autonomy/acme/level", {"kind": "copy", "level": "tell"})
        self.b.req("POST", "/tasks", {"project": "acme", "prompt": "Draft the welcome email", "report_only": True,
                                      "tags": ["channel:email"]})
        t = self.b.claim()
        self.assertEqual(t["autonomy"]["levels"]["copy"], "tell")
        self.assertIn("Subject under 50", t["rules"])
        self.assertIn("Plain words.", t["rules"])
        self.assertNotIn("Square images", t["rules"])
        block = swarm_worker.autonomy_block(t)
        self.assertLessEqual(len(block.strip().splitlines()), 16)   # the separator plus at most 15 lines
        self.assertIn("Aim for paying customers.", block)
        self.assertEqual(block.count(".task-context/rules.md"), 1)
        self.assertIn(block, swarm_worker.build_prompt(t))
        self.assertEqual(swarm_worker.autonomy_block({"prompt": "x"}), "")

    def test_claim_omits_guidance_for_restricted_tasks(self):
        self.b.req("POST", "/autonomy/acme/rules", {"text": "Plain words.", "scope": "core"}, expect=201)
        self.b.req("PUT", "/autonomy/acme/note", {"lines": ["Aim for paying customers."], "version": 0})
        for fields in ({"untrusted_input": True}, {"command": "true", "kind": "research"},
                       {"kind": "review_pr"}, {"kind": "review"}, {"kind": "script", "command": "true"}):
            with self.subTest(fields=fields):
                queued = self.b.req("POST", "/tasks", dict(fields, project="acme", report_only=True, allow_duplicate=True,
                                                            prompt="Check the public draft"))["task"]
                claim = self.b.claim()
                self.assertEqual(claim["id"], queued["id"])
                self.assertIsNone(claim["autonomy"])
                self.assertIsNone(claim["rules"])
                self.assertEqual(self.b.finish(claim)[0], 200)

    # ---------------- outcome goal ----------------
    def test_goal_drafted_by_bot_confirmed_by_human_for_exact_version(self):
        g = {"statement": "Grow paying customers", "metric": "paying customers", "target": 100, "target_date": "2027-03-31"}
        out = self.b.req("PUT", "/autonomy/acme/goal", dict(g, ask=True), tok=self.bot)
        self.assertEqual((out["goal"]["version"], out["goal"]["confirmed"]), (1, False))
        card = self.b.req("GET", f"/review/items/{out['card']}")["item"]
        # The draft changes before the human answers: the old card confirms nothing.
        self.b.req("PUT", "/autonomy/acme/goal", dict(g, target=120), tok=self.bot)
        self.assertFalse(self.decide(card)["item"]["decision"]["applied"])
        self.b.req("POST", "/autonomy/acme/goal/confirm", {"version": 1}, expect=409)
        self.b.req("POST", "/autonomy/acme/goal/confirm", {"version": 2}, tok=self.bot, expect=403)
        self.b.req("POST", "/autonomy/acme/goal/confirm", {"version": 2})
        # A new current value keeps the confirmation; a bot cannot revise a confirmed goal.
        out = self.b.req("PUT", "/autonomy/acme/goal", dict(g, target=120, current=30), tok=self.bot)
        self.assertEqual((out["goal"]["confirmed"], out["goal"]["percent"]), (True, 25))
        self.b.req("PUT", "/autonomy/acme/goal", dict(g, target=200), tok=self.bot, expect=403)

    def test_goal_card_with_edited_approval_does_not_confirm_current_version(self):
        goal = {"statement": "Grow paying customers", "metric": "paying customers", "target": 100, "target_date": "2027-03-31"}
        draft = self.b.req("PUT", "/autonomy/acme/goal", dict(goal, ask=True), tok=self.bot)
        card = self.b.req("GET", f"/review/items/{draft['card']}")["item"]
        result = self.decide(card, edited_text="Aim for 150 paying customers.")["item"]["decision"]
        self.assertEqual((result["applied"], result["edited_text"]), (False, "Aim for 150 paying customers."))
        current = self.b.req("GET", "/autonomy/acme/goal")["goal"]
        self.assertEqual((current["version"], current["target"], current["confirmed"]), (1, 100, False))
        revised = self.b.req("PUT", "/autonomy/acme/goal", dict(goal, target=150, ask=True), tok=self.bot)
        card = self.b.req("GET", f"/review/items/{revised['card']}")["item"]
        self.assertTrue(self.decide(card)["item"]["decision"]["applied"])
        current = self.b.req("GET", "/autonomy/acme/goal")["goal"]
        self.assertEqual((current["version"], current["target"], current["confirmed"]), (2, 150, True))


if __name__ == "__main__":
    unittest.main()
