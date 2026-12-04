"""The Agent Bus (server/swarm_bus.py): mirrors agent-control's bus.test.mjs, bus_review_fixes.test.mjs and bus_review_round2.test.mjs.

Kit differences: whole-second timestamps, no cron (`api.bus.flush(now=...)` is the cron), a fake webhook injected as
`api.bus.poster`. Only fake values are used: 127.0.0.1, example.com and a made-up token string.
"""
import json
import os
import re
import subprocess
import sys
import time
import unittest

from helpers import ADMIN, SERVER, WORKER, Backend, sb

FAKE_SECRET = "sk-ant-" + "x" * 30   # matches the sk- pattern in config/secret-patterns.txt; not a real key
HOOK = "http://127.0.0.1:9/shopbot"
MIN = 60
HOUR = 3600
DAY = 86400
EVIL = "ok\x1b[201~rm -rf /\r\nline2\ttab\x1b\x07\x00\u0085\u009b\x7fend"
CLEAN = "ok[201~rm -rf /\nline2\ttabend"
CTRL = re.compile("[\u0000-\u0008\u000b-\u001f\u007f-\u009f]")


def beat(b, name, **body):
    body.setdefault("worker", "w1")
    body.setdefault("supervisor_id", "sup-aaaaaaaa")
    return b.req("POST", f"/worker/orchestrators/{name}/heartbeat", body, tok=WORKER)


class BusCase(unittest.TestCase):
    """chief (poll, seen), shopbot (webhook), polisher (tmux, running), owner1 (human, poll), quiet (service, poll)."""
    orch_name = "polisher"

    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.api = self.b.api
        self.bus = self.api.bus
        self.posts = []
        self.status = 200
        self.bus.poster = self.poster
        self.t0 = int(time.time())
        self.b.bot("shopbot-bot", url=HOOK)
        self.b.bot("app-bot", projects=("app",))
        self.b.req("POST", "/worker/claim", {"worker": "w1"}, tok=WORKER)
        self.add_orch(self.orch_name)
        for name, body in (("shopbot", {"kind": "bot", "wake": "webhook", "bot_id": "shopbot-bot", "aliases": ["shopbot-bot@relay", "@Shopbot-Old"]}),
                           ("chief", {"kind": "bot", "wake": "poll"}),
                           ("polisher", {"kind": "orchestrator", "wake": "tmux", "orchestrator": self.orch_name}),
                           ("owner1", {"kind": "human", "wake": "poll"}),
                           ("quiet", {"kind": "service", "wake": "poll"})):
            self.b.req("PUT", f"/bus/agents/{name}", body, expect=201)
        self.tok = {n: self.b.req("GET", f"/bus/agents/{n}/token")["token"] for n in ("shopbot", "chief", "polisher", "owner1", "quiet")}
        self.b.req("GET", "/bus/agents", tok=self.tok["chief"])   # chief checks in

    def add_orch(self, name):
        self.b.req("POST", "/orchestrators", {"name": name, "worker_id": "w1", "project": "app", "owner_bot_id": "app-bot",
                                               "brief": "Keep improving the app.", "relay_agent_name": None, "start": True})
        beat(self.b, name, state="running")

    # fake webhook
    def poster(self, url, data, headers):
        self.posts.append({"url": url, "body": json.loads(data), "headers": headers})
        if self.status == "raise":
            raise OSError("connection refused")
        return self.status, b"{}"

    def send(self, who, expect=None, **body):
        status, out = self.b.call("POST", "/bus/send", body, tok=self.tok.get(who, who))
        if expect is not None:
            self.assertEqual(status, expect, out)
        return out if expect is not None else (status, out)

    def get(self, path, who=ADMIN, expect=200):
        return self.b.req("GET", path, tok=self.tok.get(who, who), expect=expect)

    def rows(self, sql, *a):
        return self.api.s.q(sql, *a)

    def msg(self, mid):
        return self.api.s.one("SELECT * FROM bus_messages WHERE id = ?", mid)

    def agent(self, name):
        return self.api.s.one("SELECT * FROM agents WHERE name = ?", name)

    def flush(self, dt=0, **kw):
        return self.bus.flush(now=self.t0 + dt, **kw)

    def alerts(self, where="1"):
        return self.rows(f"SELECT * FROM bus_messages WHERE sender = 'agent-control' AND {where} ORDER BY id")

    def count(self):
        return self.api.s.one("SELECT COUNT(*) AS n FROM bus_messages")["n"]

    def age(self, mid, seconds):
        self.api.s.run("UPDATE bus_messages SET created_at = ? WHERE id = ?", self.t0 - seconds, mid)

    def fill(self, recipient, n=100, held=1, sender="x", created=None):
        for _ in range(n):
            self.api.s.run("INSERT INTO bus_messages(sender, recipient, thread, body, held, state, created_at) VALUES(?,?,'fill','x',?,'queued',?)",
                           sender, recipient, held, created or self.t0)


class RegistrationTest(BusCase):
    def test_register_validation(self):
        put = lambda n, body, expect, tok=ADMIN: self.b.req("PUT", f"/bus/agents/{n}", body, tok=tok, expect=expect)  # noqa: E731
        self.b.bot("nourl")
        self.api.s.run("INSERT OR REPLACE INTO bots(id, role, notify_url, created_at) VALUES('badurl', 'project', 'ftp://example.com/x', 1)") \
            if False else None
        put("zz", {"kind": "bot", "wake": "webhook", "bot_id": "nope"}, 400)
        put("zz", {"kind": "bot", "wake": "webhook", "bot_id": "nourl"}, 400)
        put("zz", {"kind": "bot", "wake": "webhook"}, 400)
        put("zz", {"kind": "orchestrator", "wake": "tmux", "orchestrator": "missing"}, 400)
        put("zz", {"kind": "orchestrator", "wake": "tmux"}, 400)
        put("zz", {"kind": "robot", "wake": "poll"}, 400)
        put("zz", {"kind": "bot", "wake": "pigeon"}, 400)
        put("zz", {"kind": "bot", "wake": "poll", "notices": "maybe"}, 400)
        put("zz", {"kind": "bot", "wake": "poll", "aliases": "nope"}, 400)
        put("zz", {"kind": "bot", "wake": "poll", "aliases": ["bad alias"]}, 400)
        put("C", {"kind": "bot", "wake": "poll"}, 400)
        put("z", {"kind": "bot", "wake": "poll"}, 400)
        put("x" * 33, {"kind": "bot", "wake": "poll"}, 400)
        put("zz", {"kind": "bot", "wake": "webhook", "bot_id": "shopbot-bot"}, 403, tok=WORKER)
        put("zz", {"kind": "bot", "wake": "webhook", "bot_id": "shopbot-bot"}, 403, tok=self.tok["chief"])
        self.assertIsNone(self.agent("zz"))

    def test_notify_url_must_be_valid_for_webhook_agents(self):
        self.api.s.run("UPDATE bots SET notify_url = 'ftp://example.com/x' WHERE id = 'app-bot'")
        self.b.req("PUT", "/bus/agents/zz", {"kind": "bot", "wake": "webhook", "bot_id": "app-bot"}, expect=400)

    def test_reserved_name(self):
        self.b.req("PUT", "/bus/agents/agent-control", {"kind": "service", "wake": "poll"}, expect=400)

    def test_aliases_share_the_address_space_and_replace(self):
        a = self.b.req("PUT", "/bus/agents/zed", {"kind": "bot", "wake": "poll", "aliases": ["Old-Zed", "OLD-zed"]}, expect=201)
        self.assertEqual(a["aliases"], ["old-zed"])
        self.assertNotIn("notify", json.dumps(a))
        put = lambda n, body, expect: self.b.req("PUT", f"/bus/agents/{n}", body, expect=expect)  # noqa: E731
        put("chief", {"aliases": ["old-zed"]}, 409)          # alias used by another agent
        put("chief", {"aliases": ["shopbot"]}, 409)            # alias equal to another agent's name
        put("old-zed", {"kind": "bot", "wake": "poll"}, 409)  # name equal to an alias
        put("chief", {"aliases": ["boss"]}, 200)
        put("chief", {"aliases": ["lead"]}, 200)
        self.assertEqual([r["alias"] for r in self.rows("SELECT alias FROM agent_aliases WHERE name = 'chief'")], ["lead"])
        self.assertEqual(self.get("/bus/agents")["agents"][0]["name"], "chief")

    def test_digest_minutes_floor(self):
        for v in (0, 1, 4, -1, True, "5", 10 ** 9):
            self.b.req("PUT", "/bus/agents/shopbot", {"digest_minutes": v}, expect=400)
        self.assertEqual(self.b.req("PUT", "/bus/agents/shopbot", {"digest_minutes": 5})["digest_minutes"], 5)
        self.api.s.run("UPDATE agents SET digest_minutes = 0 WHERE name = 'shopbot'")   # legacy row
        self.assertEqual([a for a in self.get("/bus/agents")["agents"] if a["name"] == "shopbot"][0]["digest_minutes"], 5)

    def test_retire_hides_agent_and_bumps_nothing_else(self):
        self.b.req("DELETE", "/bus/agents/quiet")
        self.b.req("DELETE", "/bus/agents/quiet", expect=404)
        self.assertNotIn("quiet", [a["name"] for a in self.get("/bus/agents")["agents"]])
        self.send("chief", expect=410, to="quiet", body="hi")


class TokenTest(BusCase):
    def test_token_scoping_and_rotation(self):
        self.assertRegex(self.tok["shopbot"], r"^ab_shopbot\.1\.[0-9a-f]{64}$")
        self.get("/bus/agents", "shopbot")
        for bad in ("ab_shopbot.1.deadbeef", "nope", "ab_shopbot.x.y", "ab_nobody.1.abc"):
            self.b.req("GET", "/bus/agents", tok=bad, expect=401)
        self.assertEqual(self.bus.token_for("shopbot"), self.tok["shopbot"])
        # an agent token cannot mint, rotate, register or retire
        self.b.req("GET", "/bus/agents/chief/token", tok=self.tok["shopbot"], expect=403)
        self.b.req("POST", "/bus/agents/shopbot/token/rotate", tok=self.tok["shopbot"], expect=403)
        self.b.req("PUT", "/bus/agents/shopbot", {"description": "x"}, tok=self.tok["shopbot"], expect=403)
        self.b.req("DELETE", "/bus/agents/chief", tok=self.tok["shopbot"], expect=403)
        fresh = self.b.req("POST", "/bus/agents/shopbot/token/rotate")["token"]
        self.assertRegex(fresh, r"^ab_shopbot\.2\.")
        self.b.req("GET", "/bus/agents", tok=self.tok["shopbot"], expect=401)
        self.get("/bus/agents", fresh)
        self.b.req("DELETE", "/bus/agents/shopbot")
        self.b.req("GET", "/bus/agents", tok=fresh, expect=401)
        self.send("chief", expect=410, to="shopbot", body="hi")
        self.b.req("GET", "/bus/agents/shopbot/token", expect=410)
        self.b.req("POST", "/bus/agents/shopbot/token/rotate", expect=410)
        self.assertGreater(self.agent("chief")["last_seen_at"], 0)

    def test_agent_token_acts_as_itself_only(self):
        out = self.send("chief", expect=201, to="quiet", body="hi", **{"from": "owner1"})
        self.assertEqual(out["from"], "chief")
        out = self.send(ADMIN, expect=201, to="chief", body="as alias", **{"from": "@Shopbot-Old"})
        self.send(ADMIN, expect=201, to="chief", body="free", **{"from": "Owner <3>"})
        self.assertEqual(out["from"], "shopbot")
        self.assertEqual([r["sender"] for r in self.rows("SELECT sender FROM bus_messages WHERE body IN ('as alias','free') ORDER BY id")], ["shopbot", "Owner 3"])

    def test_worker_token_only_for_pinned_orchestrator_agent(self):
        w = self.b.req("GET", "/bus/agents/polisher/token?worker=w1", tok=WORKER)
        self.assertEqual(w["token"], self.tok["polisher"])
        self.b.req("GET", "/bus/agents/polisher/token", tok=WORKER, expect=400)   # the worker name is required
        self.b.req("GET", "/bus/agents/polisher/token?worker=w2", tok=WORKER, expect=404)
        self.b.req("GET", "/bus/agents/chief/token?worker=w1", tok=WORKER, expect=404)
        self.b.req("GET", "/bus/agents/shopbot/token", tok=WORKER, expect=404)
        self.b.req("GET", "/bus/agents/nobody/token", tok=WORKER, expect=404)
        self.b.req("POST", "/bus/agents/polisher/token/rotate", tok=WORKER, expect=403)
        self.b.req("POST", "/bus/send", {"to": "chief", "body": "x"}, tok=WORKER, expect=403)
        self.b.req("GET", "/bus/inbox", tok=WORKER, expect=403)

    def test_no_token_without_agent(self):
        self.b.req("GET", "/bus/agents/ghost/token", expect=404)
        self.b.req("POST", "/bus/agents/ghost/token/rotate", expect=404)

    def test_token_strings_only_in_the_token_response(self):
        self.b.bot("plain")   # bot tokens are not bus tokens
        toks = list(self.tok.values())
        a = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.flush()
        seen = [self.b.call("PUT", "/bus/agents/shopbot", {"description": "d"})[1], self.get("/bus/agents"), self.get(f"/bus/messages/{a['id']}"),
                self.get("/bus/threads/" + a["thread"]), self.get("/bus/inbox?agent=chief&all=1"),
                self.b.call("GET", "/bus", tok=ADMIN)[1], self.b.call("DELETE", "/bus/agents/quiet")[1]]
        dump = "\n".join(json.dumps(x) if not isinstance(x, bytes) else x.decode() for x in seen)
        dump += "\n".join(json.dumps(self.posts)) + "\n".join(str(dict(r)) for r in self.rows("SELECT * FROM bus_messages"))
        for t in toks:
            self.assertNotIn(t, dump)
            self.assertNotIn(t.split(".")[2], dump)

    def test_secret_is_separate_from_the_admin_token(self):
        self.get("/bus/agents", "shopbot")
        path = self.b.tmp + "/bus-token-secret"
        with open(path) as fh:
            sec = fh.read().strip()
        self.assertGreaterEqual(len(sec), 32)
        self.assertNotIn(ADMIN, sec)
        self.api.admin_token = "rotated-admin-token-for-tests"
        self.assertTrue(self.bus.agent_from_token(self.tok["shopbot"]))   # rotating the admin token leaves bus tokens alone
        self.bus._secret = "other-secret-".ljust(40, "y")
        self.assertIsNone(self.bus.agent_from_token(self.tok["shopbot"]))


class SendValidationTest(BusCase):
    def test_empty_oversize_secret_and_bad_fields_are_refused_and_not_stored(self):
        before = self.count()
        self.send("shopbot", expect=400, to="chief", body="")
        self.send("shopbot", expect=400, to="chief", body="   \n")
        self.send("shopbot", expect=400, to="chief")
        self.send("shopbot", expect=400, to="chief", body=5)
        self.send("shopbot", expect=400, to="chief", body="\x1b\r\x00")
        big = self.send("shopbot", expect=413, to="chief", body="x" * 3701)
        self.assertIn("put long text in a file", big["error"])
        self.send("shopbot", expect=400, to="chief", body=f"key {FAKE_SECRET}")
        self.send("shopbot", expect=400, to="chief", body="ok", meta={"k": FAKE_SECRET})
        self.send("shopbot", expect=400, to="chief", body="ok", meta=["list"])
        self.send("shopbot", expect=400, to="chief", body="ok", meta="text")
        self.send("shopbot", expect=413, to="chief", body="ok", meta={"k": "x" * 9000})
        self.send("shopbot", expect=400, to="chief", body="x", thread="Bad Thread")
        self.send("shopbot", expect=400, to="chief", body="x", thread="-leading")
        self.send("shopbot", expect=400, to="chief", body="x", client_msg_id="a b")
        self.send("shopbot", expect=400, to="chief", body="x", client_msg_id="a" * 101)
        self.send("shopbot", expect=201, to="chief", body="x" * 3700)
        self.assertEqual(self.count(), before + 1)

    def test_meta_round_trip_and_limits(self):
        self.send("shopbot", expect=201, to="chief", body="meta", meta={"a": 1})
        msgs = self.get("/bus/inbox", "chief")["messages"]
        self.assertEqual(msgs[-1]["meta"], {"a": 1})
        self.send("shopbot", expect=201, to="chief", body="meta", meta={"k": "x" * 7000})

    def test_control_characters_are_stripped_everywhere(self):
        for to in ("polisher", "shopbot", "chief"):
            self.send("owner1", expect=201, to=to, body=EVIL, urgent=True)
        self.flush()
        for m in self.rows("SELECT body FROM bus_messages"):
            self.assertIsNone(CTRL.search(m["body"]))
            self.assertEqual(m["body"], CLEAN)
        om = self.rows("SELECT text FROM orchestrator_messages WHERE bus_message_id IS NOT NULL")[0]["text"]
        self.assertNotIn("\r", om)
        self.assertIsNone(re.search("[\u0000-\u0008\u000b-\u000c\u000e-\u001f\u007f-\u009f]", om))
        self.assertTrue(om.endswith(CLEAN))
        self.assertEqual(self.posts[0]["body"]["body"], CLEAN)

    def test_legacy_orchestrator_message_also_strips_control_characters(self):
        r = self.b.req("POST", "/orchestrators/polisher/messages", {"text": EVIL})
        self.assertEqual(self.api.s.one("SELECT text FROM orchestrator_messages WHERE id = ?", r["id"])["text"], CLEAN)
        self.assertEqual(self.msg(r["bus_id"])["body"], CLEAN)

    def test_longest_message_fits_the_supervisor_limit(self):
        long_orch = "o" * 32
        self.add_orch(long_orch)
        self.b.req("PUT", f"/bus/agents/{long_orch}", {"kind": "orchestrator", "wake": "tmux", "orchestrator": long_orch}, expect=201)
        sender = "a" * 32
        self.b.req("PUT", f"/bus/agents/{sender}", {"kind": "service", "wake": "poll"}, expect=201)
        self.tok[sender] = self.b.req("GET", f"/bus/agents/{sender}/token")["token"]
        thread = "t" * 80
        self.send(sender, expect=413, to=long_orch, thread=thread, body="x" * 3701)
        self.api.s.run("UPDATE sqlite_sequence SET seq = 999999999 WHERE name = 'bus_messages'")   # the biggest ids make the biggest header
        self.send(sender, expect=201, to=long_orch, thread=thread, body="x" * 3700)
        om = self.rows("SELECT text FROM orchestrator_messages WHERE name = ? AND bus_message_id IS NOT NULL", long_orch)[0]["text"]
        self.assertLessEqual(len(om), 4000)
        self.assertTrue(om.endswith("x" * 3700))

    def test_unknown_name_404_with_did_you_mean_and_aliases_resolve(self):
        for to in ("shopbot-bot@relay", " @Shopbot-Old ", "SHOPBOT"):
            self.assertEqual(self.send("chief", expect=201, to=to, body="via")["to"], "shopbot")
        before = self.count()
        status, out = self.send("chief", to="shopb", body="x")
        self.assertEqual(status, 404)
        self.assertRegex(out["error"], "unknown agent shopb")
        self.assertEqual(out["did_you_mean"], ["shopbot"])
        self.assertEqual(self.send("chief", to="zzzz-nothing", body="x")[1]["did_you_mean"], [])
        self.assertEqual(self.count(), before)

    def test_default_thread_is_a_sorted_dm(self):
        out = self.send("shopbot", expect=201, to="chief", body="hi")
        self.assertEqual(out["thread"], "dm:chief+shopbot")
        self.assertEqual(self.send("chief", expect=201, to="shopbot", body="hi")["thread"], "dm:chief+shopbot")

    def test_idempotent_client_msg_id(self):
        a = self.send("chief", expect=201, to="quiet", body="once", client_msg_id="c-1")
        d = self.send("chief", expect=200, to="quiet", body="once", client_msg_id="c-1")
        self.assertTrue(d["duplicate"])
        self.assertEqual(d["id"], a["id"])
        self.assertEqual(self.count(), 1)
        # the key is per sender
        self.assertNotIn("duplicate", self.send("owner1", expect=201, to="quiet", body="once", client_msg_id="c-1"))

    def test_queue_limit_per_recipient_is_100(self):
        self.fill("chief", 100)
        self.send("shopbot", expect=429, to="chief", body="one more")
        self.send("shopbot", expect=201, to="quiet", body="other recipient is fine")

    def test_noop_cannot_be_urgent(self):
        self.send("shopbot", expect=400, to="chief", body="hb", noop=True, urgent=True)
        self.send("shopbot", expect=400, to="chief", body="hb", noop=True, meta={"blocker": True})


class WebhookDeliveryTest(BusCase):
    def test_send_stores_then_flush_posts_payload_and_logs_attempt(self):
        out = self.send("chief", expect=201, to="shopbot", body="ship it", client_msg_id="c-1", urgent=True)
        self.assertEqual((out["to"], out["from"], out["thread"], out["state"], out["wake"]), ("shopbot", "chief", "dm:chief+shopbot", "queued", "now"))
        self.assertTrue(self.bus.wake.is_set())
        self.assertEqual(self.posts, [])
        self.assertEqual(self.flush()["retried"], 1)
        self.assertEqual(len(self.posts), 1)
        p = self.posts[0]
        self.assertEqual(p["url"], HOOK)
        self.assertEqual(p["headers"]["Idempotency-Key"], f"bus:{out['id']}")
        body = p["body"]
        self.assertEqual(body, {
            "kind": "bus_message", "idempotency_key": f"bus:{out['id']}", "id": out["id"], "from": "chief", "to": "shopbot",
            "thread": "dm:chief+shopbot", "body": "ship it", "urgent": True, "reply_expected": True, "created_at": body["created_at"],
            "meta": None, "newer_in_thread": 0, "thread_latest_id": out["id"],
            "ack": {"method": "POST", "path": f"/bus/messages/{out['id']}/ack"},
            "reply": {"method": "POST", "path": "/bus/send", "to": "chief", "thread": "dm:chief+shopbot"}, "etiquette": body["etiquette"]})
        g = self.get(f"/bus/messages/{out['id']}", "chief")
        self.assertEqual(g["state"], "delivered")
        self.assertTrue(g["delivered_at"])
        self.assertEqual([(a["transport"], a["ok"], a["http_status"]) for a in g["attempts"]], [("webhook", True, 200)])
        # duplicate: same message, no second webhook
        d = self.send("chief", expect=200, to="shopbot", body="ship it", client_msg_id="c-1", urgent=True)
        self.flush(5)
        self.assertEqual((d["duplicate"], d["id"], len(self.posts), self.count()), (True, out["id"], 1, 1))

    def test_bot_key_is_sent_as_authorization(self):
        self.b.req("PUT", "/bots/shopbot-bot", {"role": "project", "notify_url": HOOK, "notify_auth": "fake-trigger-key"})
        self.send("chief", expect=201, to="shopbot", body="x", urgent=True)
        self.flush()
        self.assertEqual(self.posts[0]["headers"].get("Authorization"), "Bearer fake-trigger-key")
        self.assertNotIn("fake-trigger-key", json.dumps(self.posts[0]["body"]))

    def test_failure_schedules_backoff_and_retry_delivers(self):
        self.status = 500
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.flush()
        m = self.msg(out["id"])
        self.assertEqual((m["state"], m["attempts"], m["last_error"], m["next_attempt_at"]), ("queued", 1, "HTTP 500", self.t0 + 60))
        self.assertEqual(len(self.rows("SELECT * FROM bus_attempts WHERE message_id = ? AND ok = 0", out["id"])), 1)
        self.flush(30)
        self.assertEqual(len(self.posts), 1)   # not due yet
        self.status = 200
        self.assertEqual(self.flush(61)["retried"], 1)
        self.assertEqual(len(self.posts), 2)
        m = self.msg(out["id"])
        self.assertEqual((m["state"], m["next_attempt_at"], m["last_error"]), ("delivered", None, None))
        self.assertEqual(len(self.rows("SELECT * FROM bus_attempts WHERE message_id = ? AND ok = 1", out["id"])), 1)

    def test_network_error_is_retried(self):
        self.status = "raise"
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.flush()
        m = self.msg(out["id"])
        self.assertEqual((m["state"], m["attempts"]), ("queued", 1))
        self.assertIn("connection refused", m["last_error"])

    def test_backoff_steps_then_failed_and_sender_alerted_once(self):
        self.status = 503
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        t, expect_next = 0, [60, 300, 900, 3600]
        for i, gap in enumerate(expect_next):
            self.flush(t)
            m = self.msg(out["id"])
            self.assertEqual((m["state"], m["attempts"], m["next_attempt_at"]), ("queued", i + 1, self.t0 + t + gap))
            t += gap + 1
        self.flush(t)
        m = self.msg(out["id"])
        self.assertEqual((m["state"], m["attempts"], m["next_attempt_at"]), ("failed", 5, None))
        self.assertTrue(m["alerted_at"])
        self.assertEqual(len(self.posts), 5)
        al = self.alerts()
        self.assertEqual(len(al), 1)   # the 5 minute urgent alert already told the sender; not repeated on failure
        self.assertEqual((al[0]["recipient"], al[0]["client_msg_id"]), ("chief", f"urgent:{out['id']}"))
        self.assertRegex(al[0]["body"], f"#{out['id']} to shopbot")
        self.flush(t + 1000)
        self.assertEqual(len(self.alerts("recipient = 'chief' AND client_msg_id LIKE '%:%'")), 1)
        self.assertTrue(any(x["from"] == "agent-control" for x in self.get("/bus/inbox", "chief")["messages"]))

    def test_now_message_fails_by_age_after_two_hours_and_sender_is_told(self):
        self.status = 500
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.age(out["id"], 3 * HOUR)
        self.flush()
        self.assertEqual(self.msg(out["id"])["state"], "failed")
        self.assertEqual(len(self.posts), 1)
        al = self.alerts("recipient = 'chief'")
        self.assertEqual([a["client_msg_id"] for a in al], [f"failed:{out['id']}"])
        self.assertRegex(al[0]["body"], "failed: HTTP 500")

    def test_lease_prevents_double_send(self):
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.api.s.run("UPDATE bus_messages SET lease_until = ? WHERE id = ?", self.t0 + 60, out["id"])
        self.assertIsNone(self.bus.webhook_round(out["id"], now=self.t0))
        self.assertEqual(self.flush()["retried"], 0)
        self.assertEqual(self.posts, [])
        self.assertTrue(self.bus.webhook_round(out["id"], now=self.t0 + 61)["ok"])
        self.assertIsNone(self.bus.webhook_round(out["id"], now=self.t0 + 62))   # already delivered
        self.assertEqual(len(self.posts), 1)

    def test_orphan_with_expired_lease_is_picked_up(self):
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.api.s.run("UPDATE bus_messages SET lease_until = ? WHERE id = ?", self.t0 - 10, out["id"])   # a crashed round left it
        self.flush()
        self.assertEqual((self.msg(out["id"])["state"], len(self.posts)), ("delivered", 1))

    def test_webhook_round_refuses_message_older_than_24h(self):
        out = self.send("chief", expect=201, to="shopbot", body="hello", urgent=True)
        self.age(out["id"], 25 * HOUR)
        self.assertEqual(self.bus.webhook_round(out["id"], now=self.t0)["error"], "expired")
        self.assertEqual(self.posts, [])
        m = self.msg(out["id"])
        self.assertEqual((m["state"], m["last_error"]), ("failed", "not picked up within 24 hours; expired"))


class WakePolicyTest(BusCase):
    def test_wake_types(self):
        self.assertEqual(self.send("chief", expect=201, to="shopbot", body="a", urgent=True)["wake"], "now")
        self.assertEqual(self.send("chief", expect=201, to="shopbot", body="b", meta={"blocker": True})["wake"], "now")
        self.assertEqual(self.send("chief", expect=201, to="shopbot", body="c")["wake"], "digest")
        self.assertEqual(self.send("shopbot", expect=201, to="chief", body="d")["wake"], "inbox")
        self.assertEqual(self.send("chief", expect=201, to="polisher", body="e")["wake"], "now")
        noop = self.send("chief", expect=201, to="shopbot", body="hb", noop=True)
        self.assertEqual((noop["wake"], noop["state"]), ("never", "delivered"))
        held = self.rows("SELECT held FROM bus_messages WHERE body = 'c'")[0]["held"]
        self.assertEqual(held, 1)

    def test_orchestrator_question_is_urgent(self):
        out = self.send("polisher", expect=201, to="shopbot", body="need X?", reply_expected=True)
        self.assertEqual(out["wake"], "now")
        self.assertTrue(self.msg(out["id"])["urgent"])

    def test_digest_waits_for_interval_then_sends_one_post(self):
        a = self.send("chief", expect=201, to="shopbot", body="a")["id"]
        b = self.send("chief", expect=201, to="shopbot", body="b")["id"]
        self.flush(30 * MIN)
        self.assertEqual(self.posts, [])
        self.assertEqual(self.flush(61 * MIN)["digests"], 1)
        self.assertEqual(len(self.posts), 1)
        p = self.posts[0]["body"]
        self.assertEqual((p["kind"], p["count"], [m["id"] for m in p["messages"]]), ("bus_digest", 2, [a, b]))
        self.assertEqual({self.msg(a)["state"], self.msg(b)["state"]}, {"delivered"})
        self.flush(130 * MIN)
        self.assertEqual(len(self.posts), 1)

    def test_failed_digest_does_not_count_and_is_retried(self):
        a = self.send("chief", expect=201, to="shopbot", body="a")["id"]
        self.status = 500
        self.flush(61 * MIN)
        self.assertIsNone(self.agent("shopbot")["last_digest_at"])
        self.assertEqual((self.msg(a)["state"], self.msg(a)["attempts"]), ("queued", 1))
        self.status = 200
        self.flush(61 * MIN + 61)
        self.assertEqual(self.msg(a)["state"], "delivered")

    def test_urgent_delivery_carries_pending_held_messages(self):
        h = self.send("chief", expect=201, to="shopbot", body="held")["id"]
        u = self.send("chief", expect=201, to="shopbot", body="now", urgent=True)["id"]
        self.flush()
        self.assertEqual(len(self.posts), 1)
        self.assertEqual((self.posts[0]["body"]["pending_count"], self.posts[0]["body"]["pending"][0]["id"]), (1, h))
        self.assertEqual({self.msg(h)["state"], self.msg(u)["state"]}, {"delivered"})

    def test_digest_minimum_of_five_applies_to_a_stored_zero(self):
        self.api.s.run("UPDATE agents SET digest_minutes = 0 WHERE name = 'shopbot'")
        self.send("chief", expect=201, to="shopbot", body="a")
        self.flush(2 * MIN)
        self.assertEqual(len(self.posts), 0)
        self.flush(6 * MIN)
        self.assertEqual(len(self.posts), 1)
        self.send("chief", expect=201, to="shopbot", body="b")
        self.flush(7 * MIN)
        self.assertEqual(len(self.posts), 1)   # one minute after the last digest: not again

    def test_noop_and_held_do_not_use_up_the_immediate_wake_for_an_answer(self):
        self.send("shopbot", expect=201, to="chief", thread="q1", body="need X?", reply_expected=True)
        self.assertEqual(self.send("chief", expect=201, to="shopbot", thread="q1", body="hb", noop=True)["wake"], "never")
        self.assertEqual(self.send("chief", expect=201, to="shopbot", thread="q1", body="here is X")["wake"], "now")
        self.assertEqual(self.send("chief", expect=201, to="shopbot", thread="q1", body="more")["wake"], "digest")

    def test_held_claim_requires_created_within_24h(self):
        old = self.send("chief", expect=201, to="shopbot", body="old")["id"]
        fresh = self.send("chief", expect=201, to="shopbot", body="fresh")["id"]
        self.age(old, 25 * HOUR)
        self.api.s.run("UPDATE bus_messages SET lease_until = NULL WHERE id = ?", old)
        rows = self.bus.claim_held("shopbot", self.t0, expire=False)
        self.assertEqual([m["id"] for m in rows], [fresh])
        self.assertIsNone(self.msg(old)["lease_until"])
        self.assertEqual(self.msg(old)["state"], "queued")
        # with expire (the default) the old one is failed first
        self.bus.claim_held("shopbot", self.t0)
        self.assertEqual(self.msg(old)["state"], "failed")


class PollAndAckTest(BusCase):
    def test_inbox_marks_delivered_logs_attempt_and_ack_reports_staleness(self):
        a = self.send("polisher", expect=201, to="chief", body="HOLD", thread="task:t1")
        b = self.send("polisher", expect=201, to="chief", body="GO", thread="task:t1")
        self.assertEqual(a["state"], "queued")
        inbox = self.get("/bus/inbox", "chief")
        self.assertEqual([(m["id"], m["newer_in_thread"], m["thread_latest_id"], m["state"]) for m in inbox["messages"]],
                         [(a["id"], 1, b["id"], "delivered"), (b["id"], 0, b["id"], "delivered")])
        self.assertEqual(len(self.rows("SELECT * FROM bus_attempts WHERE transport = 'poll' AND ok = 1")), 2)
        self.get("/bus/inbox", "chief")
        self.assertEqual(len(self.rows("SELECT * FROM bus_attempts WHERE transport = 'poll'")), 2)   # logged once
        r = self.b.req("POST", f"/bus/messages/{a['id']}/ack", tok=self.tok["chief"])
        self.assertEqual(r, {"ok": True, "id": a["id"], "thread": a["thread"], "first": True, "newer_in_thread": 1, "thread_latest_id": b["id"]})
        self.assertFalse(self.b.req("POST", f"/bus/messages/{a['id']}/ack", tok=self.tok["chief"])["first"])
        self.assertEqual([m["id"] for m in self.get("/bus/inbox", "chief")["messages"]], [b["id"]])
        self.assertEqual([m["id"] for m in self.get("/bus/inbox?all=1&limit=1", "chief")["messages"]], [a["id"]])
        self.assertEqual([m["id"] for m in self.get(f"/bus/inbox?all=1&after={a['id']}", "chief")["messages"]], [b["id"]])
        self.assertEqual(len(self.get("/bus/threads/task:t1", "chief")["messages"]), 2)
        self.assertTrue(self.msg(a["id"])["read_at"])
        self.assertEqual(self.msg(a["id"])["state"], "read")

    def test_message_detail_has_attempts(self):
        a = self.send("polisher", expect=201, to="chief", body="x")
        self.get("/bus/inbox", "chief")
        g = self.get(f"/bus/messages/{a['id']}", "polisher")
        self.assertEqual([(x["transport"], x["ok"]) for x in g["attempts"]], [("poll", True)])
        self.assertEqual((g["from"], g["to"], g["state"]), ("polisher", "chief", "delivered"))

    def test_access_control(self):
        a = self.send("polisher", expect=201, to="chief", body="private", thread="x-1")
        self.get(f"/bus/messages/{a['id']}", "shopbot", expect=404)
        self.b.req("POST", f"/bus/messages/{a['id']}/ack", tok=self.tok["shopbot"], expect=404)
        self.b.req("POST", f"/bus/messages/{a['id']}/ack", tok=self.tok["polisher"], expect=404)   # the sender cannot ack
        self.get(f"/bus/messages/{a['id']}", "polisher")
        self.get("/bus/messages/9999", "polisher", expect=404)
        self.get("/bus/messages/abc", expect=404)
        self.assertEqual(self.get("/bus/threads/x-1", "shopbot")["messages"], [])
        self.assertEqual(len(self.get("/bus/threads/x-1", "polisher")["messages"]), 1)
        self.assertEqual(len(self.get("/bus/threads/x-1")["messages"]), 1)
        self.b.req("GET", "/bus/inbox", expect=400)
        self.assertEqual(len(self.get("/bus/inbox?agent=chief")["messages"]), 1)
        self.assertEqual(self.get("/bus/inbox", "shopbot")["messages"], [])
        self.b.req("POST", f"/bus/messages/{a['id']}/ack")
        self.b.req("GET", "/bus/messages/1", tok=WORKER, expect=403)


class TmuxTest(BusCase):
    def om_rows(self):
        return self.rows("SELECT * FROM orchestrator_messages WHERE bus_message_id IS NOT NULL ORDER BY id")

    def test_send_queues_a_pane_message_and_heartbeat_confirms_it(self):
        out = self.send("chief", expect=201, to="polisher", body="please rebase", thread="task:t9")
        self.assertEqual((out["state"], out.get("warning")), ("queued", None))
        om = self.om_rows()
        self.assertEqual((len(om), om[0]["bus_message_id"], om[0]["sender"], om[0]["name"]), (1, out["id"], "chief", "polisher"))
        head, _, rest = om[0]["text"].partition("\n\n")
        self.assertEqual(rest, "please rebase")
        self.assertIn(f"bus #{out['id']} thread task:t9", head)
        self.assertIn(f"swarmctl bus ack {out['id']}", head)
        self.assertIn('swarmctl bus send chief "..."', head)
        hb = beat(self.b, "polisher", state="running")
        self.assertEqual((hb["message"]["id"], hb["message"]["text"]), (om[0]["id"], om[0]["text"]))
        self.assertEqual(self.msg(out["id"])["state"], "queued")
        beat(self.b, "polisher", state="running", delivered_message_id=om[0]["id"])
        g = self.get(f"/bus/messages/{out['id']}", "chief")
        self.assertEqual(g["state"], "delivered")
        self.assertEqual([(a["transport"], a["ok"]) for a in g["attempts"]], [("tmux", True)])
        beat(self.b, "polisher", state="running", delivered_message_id=om[0]["id"])   # again: no second attempt
        self.assertEqual(len(self.get(f"/bus/messages/{out['id']}", "chief")["attempts"]), 1)
        self.assertTrue(self.b.req("POST", f"/bus/messages/{out['id']}/ack", tok=self.tok["polisher"])["first"])

    def test_urgent_message_head_starts_with_urgent_and_others_do_not(self):
        """0.8.1: the supervisor reads URGENT from the first line to shorten the busy-pane wait."""
        urgent = self.send("chief", expect=201, to="polisher", body="stop now", thread="task:t9", urgent=True)
        plain = self.send("chief", expect=201, to="polisher", body="fyi", thread="task:t9", reply_expected=False)
        texts = {r["bus_message_id"]: r["text"] for r in self.om_rows()}
        self.assertTrue(texts[urgent["id"]].startswith(f"URGENT bus #{urgent['id']} thread task:t9 | "))
        self.assertTrue(texts[plain["id"]].startswith(f"bus #{plain['id']} thread task:t9 | "))
        self.assertEqual(texts[urgent["id"]].split("\n", 1)[0].count("URGENT"), 1)

    def test_legacy_orchestrator_message_mirrors_to_the_bus(self):
        r = self.b.req("POST", "/orchestrators/polisher/messages", {"text": "legacy hello"})
        self.assertTrue(r["queued"] and r["id"] and r["bus_id"])
        m = self.msg(r["bus_id"])
        self.assertEqual((m["sender"], m["recipient"], m["thread"], m["body"], m["state"]), ("admin", "polisher", "dm:admin+polisher", "legacy hello", "queued"))
        self.assertEqual(self.api.s.one("SELECT bus_message_id FROM orchestrator_messages WHERE id = ?", r["id"])["bus_message_id"], r["bus_id"])
        beat(self.b, "polisher", state="running", delivered_message_id=r["id"])
        self.assertEqual(self.msg(r["bus_id"])["state"], "delivered")
        self.b.req("DELETE", "/bus/agents/polisher")   # no agent: response unchanged (no bus_id)
        r2 = self.b.req("POST", "/orchestrators/polisher/messages", {"text": "again"})
        self.assertTrue(r2["queued"])
        self.assertNotIn("bus_id", r2)

    def test_legacy_protected_agent_detach_quarantines_copies_but_not_bus_message(self):
        private = self.send("chief", expect=201, to="polisher", body="private plan")["id"]
        copy = self.om_rows()[0]["id"]
        unlinked = self.api.s.run("INSERT INTO orchestrator_messages(name, at, sender, text) VALUES(?,?,?,?)",
                                  "polisher", self.t0, "admin", "older unlinked message").lastrowid
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.b.req("PUT", "/bus/agents/helper", {"kind": "orchestrator", "wake": "tmux", "orchestrator": "polisher"}, expect=201)
        ordinary = self.send("chief", expect=201, to="helper", body="ordinary")["id"]
        ordinary_copy = self.om_rows()[-1]["id"]
        self.add_orch("second")
        self.b.req("PUT", "/bus/agents/polisher", {"orchestrator": "second"}, expect=409)
        self.assertIsNone(self.om_rows()[0]["quarantined_at"])
        self.assertEqual(beat(self.b, "polisher", delivered_message_id=copy)["message"]["id"], ordinary_copy)
        self.assertEqual(self.msg(private)["state"], "queued")

        self.b.req("PUT", "/bus/agents/polisher", {"wake": "poll"})
        for mid in (copy, unlinked):
            self.assertEqual(beat(self.b, "polisher", delivered_message_id=mid)["message"]["id"], ordinary_copy)
            row = self.api.s.one("SELECT quarantined_at, delivered_at FROM orchestrator_messages WHERE id = ?", mid)
            self.assertIsNotNone(row["quarantined_at"])
            self.assertIsNone(row["delivered_at"])
        self.assertEqual(self.msg(private)["state"], "queued")
        self.assertEqual(self.rows("SELECT * FROM bus_attempts WHERE message_id = ?", private), [])
        self.assertIsNone(beat(self.b, "polisher", delivered_message_id=ordinary_copy)["message"])
        self.assertEqual(self.msg(ordinary)["state"], "delivered")
        inbox = self.get("/bus/inbox", "polisher")["messages"]
        self.assertEqual([(m["id"], m["body"]) for m in inbox], [(private, "private plan")])

    def test_retiring_a_protected_agent_quarantines_its_held_copies(self):
        """Retire is a detach too: old rows the protected agent held back must not become deliverable once it is gone."""
        private = self.send("chief", expect=201, to="polisher", body="private plan")["id"]
        copy = self.om_rows()[0]["id"]
        unlinked = self.api.s.run("INSERT INTO orchestrator_messages(name, at, sender, text) VALUES(?,?,?,?)",
                                  "polisher", self.t0, "admin", "older unlinked message").lastrowid
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.assertIsNone(beat(self.b, "polisher")["message"], "held while the protected agent is on the route")

        self.b.req("DELETE", "/bus/agents/polisher")
        for mid in (copy, unlinked):
            self.assertIsNone(beat(self.b, "polisher", delivered_message_id=mid)["message"])
            row = self.api.s.one("SELECT quarantined_at, delivered_at FROM orchestrator_messages WHERE id = ?", mid)
            self.assertIsNotNone(row["quarantined_at"])
            self.assertIsNone(row["delivered_at"])
        self.assertEqual(self.msg(private)["state"], "queued")
        self.assertEqual(self.rows("SELECT * FROM bus_attempts WHERE message_id = ?", private), [])
        self.assertNotIn("tmux_repaired", self.flush(MIN))
        self.b.req("DELETE", "/bus/agents/polisher", expect=404)
        # The route itself works again for new messages, which the retired agent never held.
        out = self.b.req("POST", "/orchestrators/polisher/messages", {"text": "after retire"})
        self.assertEqual(beat(self.b, "polisher")["message"]["id"], out["id"])

    def _held_rows(self):
        private = self.send("chief", expect=201, to="polisher", body="private plan")["id"]
        copy = self.om_rows()[0]["id"]
        unlinked = self.api.s.run("INSERT INTO orchestrator_messages(name, at, sender, text) VALUES(?,?,?,?)",
                                  "polisher", self.t0, "admin", "older unlinked message").lastrowid
        return private, copy, unlinked

    def _assert_quarantined(self, private, *mids):
        for mid in mids:
            self.assertIsNone(beat(self.b, "polisher", delivered_message_id=mid)["message"])
            row = self.api.s.one("SELECT quarantined_at, delivered_at FROM orchestrator_messages WHERE id = ?", mid)
            self.assertIsNotNone(row["quarantined_at"])
            self.assertIsNone(row["delivered_at"])
        self.assertEqual(self.msg(private)["state"], "queued")

    def _worker_token(self, name, expect=200):
        return self.b.req("GET", f"/bus/agents/{name}/token?worker=w1", tok=WORKER, expect=expect)

    def test_losing_protection_in_place_is_refused_and_keeps_rows_held(self):
        """A legacy human tmux agent may not turn ordinary on its route: that would let the worker fetch its token (its
        whole inbox history) and let the repair sweep rebuild copies of mail sent while it was protected."""
        private, copy, unlinked = self._held_rows()
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.assertIsNone(beat(self.b, "polisher")["message"])
        err = self.b.req("PUT", "/bus/agents/polisher", {"kind": "orchestrator"}, expect=409)["error"]
        self.assertIn("former manager-level agent", err)
        self.assertIsNone(beat(self.b, "polisher")["message"])
        self.assertEqual(self.msg(private)["state"], "queued")
        # Off the worker route first, then ordinary: still never back on tmux, and never a worker-fetchable token.
        self.b.req("PUT", "/bus/agents/polisher", {"wake": "poll"})
        self._assert_quarantined(private, copy, unlinked)
        self.b.req("PUT", "/bus/agents/polisher", {"kind": "orchestrator"})
        self.b.req("PUT", "/bus/agents/polisher", {"wake": "tmux", "orchestrator": "polisher"}, expect=409)
        self._worker_token("polisher", expect=404)
        self.assertIsNotNone(self.agent("polisher")["protected_at"])
        # A fresh identity takes over worker delivery with no history.
        self.b.req("PUT", "/bus/agents/polisher-2", {"kind": "orchestrator", "wake": "tmux", "orchestrator": "polisher"}, expect=201)
        self.assertTrue(self._worker_token("polisher-2")["token"])

    def test_demoting_a_chief_bot_keeps_its_agents_history_off_the_worker(self):
        self.b.req("PUT", "/bus/agents/polisher", {"aliases": ["boss-bot"]})
        private, copy, unlinked = self._held_rows()
        self.b.bot("boss-bot")
        self.api.s.run("UPDATE bots SET role = 'chief' WHERE id = 'boss-bot'")   # legacy: promoted before the tmux refusal
        self.assertIsNone(beat(self.b, "polisher")["message"])
        self.b.req("PUT", "/bots/boss-bot", {"role": "project"})
        self._assert_quarantined(private, copy, unlinked)
        self.assertNotIn("tmux_repaired", self.flush(MIN))   # no rebuilt copy of the manager-era message
        self.assertEqual(self.rows("SELECT id FROM orchestrator_messages WHERE bus_message_id = ? AND quarantined_at IS NULL",
                                   private), [])
        self.assertIsNone(beat(self.b, "polisher")["message"])
        self._worker_token("polisher", expect=404)
        self.b.req("POST", "/orchestrators/polisher/messages", {"text": "after demotion"}, expect=409)
        self.assertEqual(self.b.req("GET", "/orchestrators/polisher")["quarantined_messages"], 2)

    def test_promotion_then_demotion_keeps_the_mark(self):
        self.b.req("PUT", "/bus/agents/helper", {"kind": "bot", "wake": "poll", "aliases": ["lead-bot"]}, expect=201)
        self._worker_token("helper", expect=404)   # no orchestrator: never fetchable anyway
        self.b.bot("lead-bot", role="chief")
        self.assertIsNotNone(self.agent("helper")["protected_at"])
        self.b.req("PUT", "/bots/lead-bot", {"role": "project"})
        self.b.req("PUT", "/bus/agents/helper", {"wake": "tmux", "orchestrator": "polisher"}, expect=409)

    def test_startup_marks_legacy_manager_agents(self):
        """Rows from before the mark (or the alert agent of an older environment) are marked when the backend starts."""
        self.api.s.run("UPDATE agents SET kind = 'human', protected_at = NULL WHERE name = 'polisher'")
        self.bus.mark_existing_managers()
        self.api.s.run("UPDATE agents SET kind = 'orchestrator' WHERE name = 'polisher'")   # e.g. a later env change
        self._worker_token("polisher", expect=404)
        self.assertIsNone(beat(self.b, "polisher")["message"])

    def test_former_alert_agent_still_needs_a_new_worker_name(self):
        self.bus.alert_agent = "polisher"
        self.bus.mark_existing_managers()
        self.bus.alert_agent = "chief"
        self._worker_token("polisher", expect=404)
        error = self.b.req("PUT", "/bus/agents/polisher", {"wake": "tmux", "orchestrator": "polisher"}, expect=409)
        self.assertIn("former alert agents", error["error"])
        self.assertIn("register a new agent name", error["error"])

    def test_late_receipt_stops_repair_only_for_the_copy_offered_on_that_route(self):
        self.add_orch("helper")
        message = self.send("chief", 201, to="polisher", body="route change")
        self.age(message["id"], 60)
        legacy_reply = beat(self.b, "polisher")["message"]
        self.assertNotIn("receipt_key", legacy_reply)
        offered = beat(self.b, "polisher", worker_receipt_keys=True)["message"]
        self.assertEqual(legacy_reply["id"], offered["id"])
        self.assertEqual(beat(self.b, "polisher", worker_receipt_keys=True)["message"]["receipt_key"], offered["receipt_key"])
        self.b.req("PUT", "/bus/agents/polisher", {"orchestrator": "helper"})
        self.assertNotIn("tmux_repaired", self.flush(1))
        self.assertFalse(self.bus.tmux_enqueue(self.msg(message["id"]), self.agent("polisher")))
        self.assertIsNone(beat(self.b, "polisher")["message"])
        for route, key in (("helper", offered["receipt_key"]), ("polisher", None), ("polisher", "0" * 32)):
            self.assertIsNone(beat(self.b, route, delivered_message_id=offered["id"], delivered_receipt_key=key)["message"])
            self.assertEqual(self.msg(message["id"])["state"], "queued")
        for _ in range(2):
            beat(self.b, "polisher", delivered_message_id=offered["id"], delivered_receipt_key=offered["receipt_key"])
        self.assertEqual(self.msg(message["id"])["state"], "delivered")
        self.assertEqual(len(self.rows("SELECT id FROM bus_attempts WHERE message_id = ?", message["id"])), 1)
        self.assertNotIn("tmux_repaired", self.flush(180))
        self.assertIsNone(beat(self.b, "helper")["message"])
        self.assertEqual(len(self.get("/orchestrators/polisher/quarantined")["messages"]), 1)

    def test_unoffered_and_expired_copies_do_not_stop_repair(self):
        self.add_orch("helper")
        first = self.send("chief", 201, to="polisher", body="offered")
        second = self.send("chief", 201, to="polisher", body="not offered")
        offered = beat(self.b, "polisher", worker_receipt_keys=True)["message"]
        unoffered = self.rows("SELECT id FROM orchestrator_messages WHERE bus_message_id = ?", second["id"])[0]["id"]
        self.b.req("PUT", "/bus/agents/polisher", {"orchestrator": "helper"})
        beat(self.b, "polisher", delivered_message_id=unoffered, delivered_receipt_key=offered["receipt_key"])
        self.assertEqual(self.msg(second["id"])["state"], "queued")
        self.assertTrue(self.bus.tmux_enqueue(self.msg(second["id"]), self.agent("polisher")))
        self.api.s.run("UPDATE orchestrator_messages SET quarantined_at = ? WHERE id = ?", self.t0 - 90, offered["id"])
        self.age(first["id"], 60)
        self.assertEqual(self.flush(1)["tmux_repaired"], 1)
        beat(self.b, "polisher", delivered_message_id=offered["id"], delivered_receipt_key=offered["receipt_key"])
        self.assertEqual(self.msg(first["id"])["state"], "queued")
        copies = self.rows("SELECT name FROM orchestrator_messages WHERE bus_message_id = ? AND quarantined_at IS NULL", first["id"])
        self.assertEqual(copies, [{"name": "helper"}])

    def test_late_receipt_cannot_mark_a_now_protected_recipient_delivered(self):
        self.add_orch("helper")
        message = self.send("chief", 201, to="polisher", body="route change")
        offered = beat(self.b, "polisher", worker_receipt_keys=True)["message"]
        self.b.req("PUT", "/bus/agents/polisher", {"orchestrator": "helper"})
        self.bus.alert_agent = "polisher"
        beat(self.b, "polisher", delivered_message_id=offered["id"], delivered_receipt_key=offered["receipt_key"])
        self.assertEqual(self.msg(message["id"])["state"], "queued")
        self.assertIsNone(beat(self.b, "helper", worker_receipt_keys=True)["message"])

    def test_startup_quarantines_legacy_unlinked_messages_on_retired_protected_routes(self):
        store = self.api.s
        store.run("DELETE FROM meta WHERE key = 'bus_retired_route_quarantine_v1'")
        store.run("UPDATE agents SET kind = 'human', retired_at = ? WHERE name = 'polisher'", self.t0)
        self.add_orch("helper")
        store.run("UPDATE agents SET wake = 'tmux', orchestrator = 'helper', retired_at = ? WHERE name = 'quiet'", self.t0)

        def legacy_message(route, at, text, delivered_at=None):
            return store.run("INSERT INTO orchestrator_messages(name, at, sender, text, delivered_at) VALUES(?,?,?,?,?)",
                             route, at, "admin", text, delivered_at).lastrowid

        older = legacy_message("polisher", self.t0 - 1, "old held message")
        boundary = legacy_message("polisher", self.t0, "same second as retirement")
        newer = legacy_message("polisher", self.t0 + 1, "after retirement")
        delivered = legacy_message("polisher", self.t0 - 2, "already delivered", self.t0 - 1)
        ordinary = legacy_message("helper", self.t0 - 1, "ordinary route")

        sb.Backend(store, self.api.public_url, self.api.keys)

        self.assertIsNotNone(self.agent("polisher")["protected_at"])
        self.assertEqual(beat(self.b, "polisher")["message"]["id"], newer)
        for mid in (older, boundary):
            self.assertEqual(beat(self.b, "polisher", delivered_message_id=mid)["message"]["id"], newer)
            self.assertIsNone(store.one("SELECT delivered_at FROM orchestrator_messages WHERE id = ?", mid)["delivered_at"])
        self.assertEqual(beat(self.b, "helper")["message"]["id"], ordinary)
        held = self.get("/orchestrators/polisher/quarantined")["messages"]
        self.assertEqual({row["id"]: row["text"] for row in held},
                         {older: "old held message", boundary: "same second as retirement"})
        self.assertIsNone(store.one("SELECT quarantined_at FROM orchestrator_messages WHERE id = ?", delivered)["quarantined_at"])

        self.assertIsNone(beat(self.b, "polisher", delivered_message_id=newer)["message"])
        self.b.req("PUT", "/bus/agents/helper", {"kind": "orchestrator", "wake": "tmux", "orchestrator": "helper"}, expect=201)
        store.run("UPDATE agents SET kind = 'human' WHERE name = 'helper'")
        self.b.req("DELETE", "/bus/agents/helper")
        after_retire = legacy_message("helper", self.agent("helper")["retired_at"], "new message within retirement second")
        sb.Backend(store, self.api.public_url, self.api.keys)
        self.assertEqual(beat(self.b, "helper")["message"]["id"], after_retire)

    def test_quarantined_messages_are_counted_readable_by_admin_and_survive_delete(self):
        private, copy, unlinked = self._held_rows()
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.assertEqual(self.b.req("DELETE", "/bus/agents/polisher")["quarantined"], 2)
        self.assertEqual(self.b.req("GET", "/orchestrators/polisher")["quarantined_messages"], 2)
        ev = [e for e in self.b.req("GET", "/orchestrators/polisher")["events"] if e["type"] == "messages-quarantined"]
        self.assertEqual(len(ev), 1)
        self.assertNotIn("private plan", ev[0]["text"])
        q = self.b.req("GET", "/orchestrators/polisher/quarantined")["messages"]
        self.assertEqual([(x["id"], x["bus_message_id"]) for x in q], [(copy, private), (unlinked, None)])
        self.assertEqual(q[1]["text"], "older unlinked message")
        for tok in (self.tok["chief"], WORKER):
            self.assertIn(self.b.call("GET", "/orchestrators/polisher/quarantined", tok=tok)[0], (401, 403, 404))
        self.b.req("POST", "/orchestrators/polisher/stop")
        beat(self.b, "polisher", state="stopped")
        self.b.req("POST", "/orchestrators/polisher/delete")
        q = self.b.req("GET", "/orchestrators/polisher/quarantined")["messages"]
        self.assertEqual([x["id"] for x in q], [copy, unlinked], "an orchestrator delete keeps them")
        self.b.req("POST", f"/orchestrators/polisher/quarantined/{unlinked}/discard")
        self.b.req("POST", f"/orchestrators/polisher/quarantined/{unlinked}/discard", expect=404)
        self.assertEqual([x["id"] for x in self.b.req("GET", "/orchestrators/polisher/quarantined")["messages"]], [copy])
        self.assertEqual(self.msg(private)["state"], "queued")

    def test_manual_sweep_preserves_legacy_rows_from_an_unrecognizable_retired_route(self):
        store = self.api.s
        cutoff = self.t0 - 10
        store.run("UPDATE agents SET retired_at = ? WHERE name = 'polisher'", cutoff - 1)

        def queue(name, at, text, delivered=None):
            return store.run("INSERT INTO orchestrator_messages(name, at, sender, text, delivered_at) VALUES(?,?,?,?,?)",
                             name, at, "admin", text, delivered).lastrowid

        old = queue("polisher", cutoff - 1, "older unlinked message")
        newer = queue("polisher", cutoff, "at the cutoff")
        queue("polisher", cutoff - 2, "already typed", delivered=cutoff - 1)
        queue("helper", cutoff - 2, "another route")
        self.b.req("PUT", "/bus/agents/replacement", {"kind": "orchestrator", "wake": "tmux", "orchestrator": "polisher"}, expect=201)
        linked = self.send("chief", 201, to="replacement", body="linked")
        store.run("UPDATE orchestrator_messages SET at = ? WHERE bus_message_id = ?", cutoff - 2, linked["id"])
        path = "/orchestrators/polisher/quarantine"
        for before in (None, True, str(cutoff), 0, self.t0 + 100, 10**40):
            self.b.req("POST", path, {"before": before}, expect=400)
        for tok in (self.tok["chief"], WORKER):
            self.assertIn(self.b.call("POST", path, {"before": cutoff}, tok=tok)[0], (401, 403, 404))
        result = subprocess.run([sys.executable, os.path.join(SERVER, "swarmctl"), "orchestrator", "quarantine", "polisher",
                                 "--before", str(cutoff), "--json"], capture_output=True, text=True, timeout=10,
                                env={**os.environ, "SWARM_URL": self.b.base, "SWARM_TOKEN_FILE": os.path.join(self.b.tmp, "admin")})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"name": "polisher", "quarantined": 1})
        self.assertEqual(self.b.req("POST", path, {"before": cutoff})["quarantined"], 0)
        self.assertEqual(beat(self.b, "polisher")["message"]["id"], newer)
        self.assertIn("linked", beat(self.b, "polisher", delivered_message_id=newer)["message"]["text"])
        rows = self.get("/orchestrators/polisher/quarantined")["messages"]
        self.assertEqual([(row["id"], row["text"]) for row in rows], [(old, "older unlinked message")])

    def test_deleting_an_orchestrator_keeps_rows_a_protected_agent_holds_back(self):
        _, _, unlinked = self._held_rows()
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.b.req("POST", "/orchestrators/polisher/stop")
        beat(self.b, "polisher", state="stopped")
        self.b.req("POST", "/orchestrators/polisher/delete")
        q = self.b.req("GET", "/orchestrators/polisher/quarantined")["messages"]
        self.assertIn(unlinked, [x["id"] for x in q])
        self.add_orch("polisher")   # re-created with the same name: still kept, still never served
        self.assertIn(unlinked, [x["id"] for x in self.b.req("GET", "/orchestrators/polisher/quarantined")["messages"]])
        self.assertIsNone(beat(self.b, "polisher")["message"])
        self.assertEqual(self.b.call("POST", "/orchestrators/polisher/quarantined/99999999999999999999/discard")[0], 404)

    def test_retiring_an_ordinary_agent_keeps_unlinked_rows_and_quarantines_its_copies(self):
        mid = self.send("chief", expect=201, to="polisher", body="for the pane")["id"]
        copy = self.om_rows()[0]["id"]
        self.b.req("DELETE", "/bus/agents/polisher")
        self.assertIsNotNone(self.api.s.one("SELECT quarantined_at FROM orchestrator_messages WHERE id = ?", copy)["quarantined_at"])
        out = self.b.req("POST", "/orchestrators/polisher/messages", {"text": "unlinked"})
        self.assertEqual(beat(self.b, "polisher")["message"]["id"], out["id"])
        self.assertEqual(self.msg(mid)["state"], "queued")

    def test_retired_protected_agent_does_not_block_unlinked_admin_messages(self):
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.b.req("DELETE", "/bus/agents/polisher")
        out = self.b.req("POST", "/orchestrators/polisher/messages", {"text": "first"})
        self.assertNotIn("bus_id", out)
        self.assertEqual(beat(self.b, "polisher")["message"]["id"], out["id"])
        self.assertIsNone(beat(self.b, "polisher", delivered_message_id=out["id"])["message"])
        self.b.req("POST", "/orchestrators/polisher/messages", {"text": "next"})

    def test_admin_message_mirrors_to_first_eligible_agent_not_manager_or_poll_agent(self):
        for name, wake in (("aa-manager", "tmux"), ("bb-poll", "poll")):
            self.b.req("PUT", f"/bus/agents/{name}", {"kind": "orchestrator", "wake": wake,
                                                     "orchestrator": "polisher"}, expect=201)
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'aa-manager'")
        out = self.b.req("POST", "/orchestrators/polisher/messages", {"text": "for the pane"})
        self.assertEqual(self.msg(out["bus_id"])["recipient"], "polisher")
        self.assertEqual(beat(self.b, "polisher")["message"]["id"], out["id"])
        self.assertIsNone(beat(self.b, "polisher", delivered_message_id=out["id"])["message"])
        self.assertEqual(self.msg(out["bus_id"])["state"], "delivered")

    def test_admin_message_to_protected_route_is_refused_without_queueing(self):
        self.api.s.run("UPDATE agents SET kind = 'human' WHERE name = 'polisher'")
        self.b.req("POST", "/orchestrators/polisher/messages", {"text": "for the pane"}, expect=409)
        self.assertEqual(self.rows("SELECT * FROM orchestrator_messages"), [])
        self.assertEqual(self.count(), 0)

    def test_wrong_queue_copy_cannot_ride_or_ack_and_rebinding_gets_a_fresh_copy(self):
        self.add_orch("second")
        mid = self.send("chief", expect=201, to="polisher", body="move me")["id"]
        stale_route = self.agent("polisher")
        old = self.om_rows()[0]["id"]
        wrong = self.api.s.run("INSERT INTO orchestrator_messages(name, at, sender, text, bus_message_id) VALUES(?,?,?,?,?)",
                               "second", self.t0, "chief", "move me", mid).lastrowid
        self.assertIsNone(beat(self.b, "second", delivered_message_id=wrong)["message"])
        self.assertEqual(self.msg(mid)["state"], "queued")

        self.b.req("PUT", "/bus/agents/polisher", {"orchestrator": "second"})
        self.bus.tmux_enqueue(self.msg(mid), stale_route)
        self.assertEqual([row["id"] for row in self.om_rows()], [old, wrong])
        self.assertIsNone(beat(self.b, "polisher", delivered_message_id=old)["message"])
        self.flush(MIN)
        fresh = beat(self.b, "second", delivered_message_id=wrong)["message"]["id"]
        self.assertNotIn(fresh, (old, wrong))
        self.assertEqual(self.msg(mid)["state"], "queued")
        self.assertIsNone(beat(self.b, "second", delivered_message_id=fresh)["message"])
        self.assertEqual(self.msg(mid)["state"], "delivered")


class ExpiryTest(BusCase):
    def test_poll_and_tmux_messages_expire_after_24h_and_are_never_typed(self):
        a = self.send("shopbot", expect=201, to="owner1", body="for owner1")["id"]
        b = self.send("shopbot", expect=201, to="polisher", body="for polisher")["id"]
        c = self.send("shopbot", expect=201, to="chief", body="for chief")["id"]
        self.flush(DAY - 60)
        self.assertEqual(self.rows("SELECT * FROM bus_messages WHERE state = 'failed'"), [])
        self.flush(DAY + 60)
        failed = self.rows("SELECT * FROM bus_messages WHERE state = 'failed' AND sender = 'shopbot' ORDER BY id")
        self.assertEqual([m["recipient"] for m in failed], ["owner1", "polisher", "chief"])
        self.assertTrue(all(m["last_error"] == "not picked up within 24 hours; expired" for m in failed))
        self.assertEqual(self.rows("SELECT * FROM orchestrator_messages WHERE bus_message_id = ? AND delivered_at IS NULL", b), [])
        self.assertEqual(beat(self.b, "polisher", state="running")["message"], None)   # never typed
        to_chief = self.alerts("recipient = 'chief'")
        self.assertTrue(to_chief and all("unreachable" in m["body"] for m in to_chief), [m["body"] for m in to_chief])
        self.assertGreaterEqual(len(self.alerts("recipient = 'shopbot'")), 1)   # the sender is told too
        self.assertEqual((a, c), (a, c))

    def test_expiry_never_touches_delivered_read_leased_or_in_flight(self):
        mk = lambda body: self.send("shopbot", expect=201, to="chief", body=body)["id"]  # noqa: E731
        dele, read, flight, lease, plain = mk("delivered"), mk("read"), mk("inflight"), mk("leased"), mk("plain")
        self.api.s.run("UPDATE bus_messages SET created_at = ?", self.t0 - 30 * HOUR)
        self.api.s.run("UPDATE bus_messages SET delivered_at = ? WHERE id = ?", self.t0, dele)   # race: delivered_at set, state not yet moved
        self.api.s.run("UPDATE bus_messages SET read_at = ? WHERE id = ?", self.t0, read)
        self.api.s.run("INSERT INTO bus_attempts(message_id, transport, started_at) VALUES(?, 'webhook', ?)", flight, self.t0 - 10)
        self.api.s.run("UPDATE bus_messages SET lease_until = ? WHERE id = ?", self.t0 + 60, lease)
        self.flush()
        st = {m["id"]: m["state"] for m in self.rows("SELECT id, state FROM bus_messages")}
        for mid in (dele, read, flight, lease):
            self.assertNotEqual(st[mid], "failed", mid)
        self.assertEqual(st[plain], "failed")

    def test_expire_message_is_conditional_on_the_row_state(self):
        mid = self.send("shopbot", expect=201, to="chief", body="x")["id"]
        row = self.msg(mid)
        self.get("/bus/inbox", "chief")   # delivered meanwhile
        self.assertFalse(self.bus.expire_message(row, self.t0 + 2 * DAY))
        self.assertEqual(self.msg(mid)["state"], "delivered")

    def test_expired_held_messages_fail_and_never_ride_along(self):
        old = self.send("chief", expect=201, to="shopbot", body="old")["id"]
        self.age(old, 25 * HOUR)
        self.flush()
        m = self.msg(old)
        self.assertEqual((m["state"], m["last_error"]), ("failed", "not picked up within 24 hours; expired"))
        self.assertEqual(self.posts, [])

    def test_expired_urgent_realerts_the_sender(self):
        out = self.send("shopbot", expect=201, to="polisher", body="now!", urgent=True)["id"]
        self.flush(6 * MIN)
        self.assertEqual([a["client_msg_id"] for a in self.alerts("recipient = 'shopbot'")], [f"urgent:{out}"])
        self.assertTrue(self.msg(out)["alerted_at"])
        self.flush(25 * HOUR)
        m = self.msg(out)
        self.assertEqual(m["state"], "failed")
        self.assertEqual(sorted(a["client_msg_id"] for a in self.alerts("recipient = 'shopbot'")), sorted([f"urgent:{out}", f"failed:{out}"]))
        self.assertEqual(self.rows("SELECT * FROM orchestrator_messages WHERE bus_message_id = ? AND delivered_at IS NULL", out), [])


class ReachabilityTest(BusCase):
    def warn(self, who, to, body="x", **kw):
        return self.send(who, expect=201, to=to, body=body, **kw).get("warning")

    def test_poll_agent_unseen(self):
        w = self.warn("quiet", "owner1", "a")
        self.assertRegex(w, r"^owner1 is unreachable: has not checked in.*Stored; it will be delivered when owner1 is reachable\.$")
        self.get("/bus/agents", "owner1")
        self.assertIsNone(self.warn("quiet", "owner1", "b"))
        self.api.s.run("UPDATE agents SET last_seen_at = ? WHERE name = 'owner1'", self.t0 - 11 * MIN)
        self.assertIsNotNone(self.warn("quiet", "owner1", "c"))
        self.assertEqual(self.count(), 3)   # always stored

    def test_orchestrator_reasons(self):
        self.api.s.run("UPDATE orchestrators SET desired = 'stopped'")
        self.assertRegex(self.warn("chief", "polisher", "d"), r"polisher is unreachable: orchestrator is stopped")
        self.assertEqual(len(self.rows("SELECT * FROM orchestrator_messages WHERE bus_message_id IS NOT NULL")), 1)   # still queued for it
        self.api.s.run("UPDATE orchestrators SET desired = 'running', state = 'starting'")
        self.assertRegex(self.warn("chief", "polisher", "e"), r"orchestrator state is starting")
        self.api.s.run("UPDATE orchestrators SET state = 'running', last_heartbeat_at = 1")
        self.assertRegex(self.warn("chief", "polisher", "f"), r"heartbeat")
        self.api.s.run("UPDATE orchestrators SET last_heartbeat_at = ?", self.t0 - 601)
        self.assertRegex(self.warn("chief", "polisher", "g"), r"heartbeat")
        self.api.s.run("UPDATE orchestrators SET last_heartbeat_at = ?", self.t0 - 500)
        self.assertIsNone(self.warn("chief", "polisher", "h"))

    def test_orchestrator_agent_not_running_after_deletion(self):
        self.api.s.run("UPDATE orchestrators SET deleted_at = ?", self.t0)
        self.assertRegex(self.warn("chief", "polisher"), r"orchestrator not found")

    def test_webhook_reasons(self):
        self.api.s.run("UPDATE bots SET notify_url = NULL WHERE id = 'shopbot-bot'")
        self.assertRegex(self.warn("chief", "shopbot", "g", urgent=True), r"no valid notify_url")
        self.api.s.run("UPDATE bots SET notify_url = ? WHERE id = 'shopbot-bot'", HOOK)
        self.api.s.run("DELETE FROM bus_attempts")
        self.api.s.run("UPDATE bus_messages SET state = 'delivered'")
        self.status = 502
        for body in ("h", "i", "j"):   # one failed attempt each
            self.assertIsNone(self.warn("chief", "shopbot", body, urgent=True))
            self.flush()
        w = self.warn("chief", "shopbot", "k", urgent=True)
        self.assertRegex(w, r"last 3 webhook attempts failed \(latest: HTTP 502\)")
        self.status = 200
        self.flush(70)   # a success clears it
        self.assertIsNone(self.warn("chief", "shopbot", "l", urgent=True))

    def test_alert_agent_told_after_15_minutes_once_per_hour(self):
        self.b.req("PUT", "/bus/agents/idle", {"kind": "service", "wake": "poll"}, expect=201)   # never checks in
        self.assertIsNotNone(self.warn("quiet", "idle", "a"))
        self.warn("quiet", "idle", "b")
        self.assertEqual(self.alerts(), [])   # not before 15 minutes of being unreachable
        self.flush(16 * MIN)
        al = self.alerts("recipient = 'chief'")
        self.assertEqual(len(al), 1)
        self.assertTrue(al[0]["client_msg_id"].startswith("unreachable:idle:"))
        self.assertRegex(al[0]["body"], r"^idle is unreachable: has not checked in")
        self.flush(17 * MIN)
        self.assertEqual(len(self.alerts("recipient = 'chief'")), 1)   # same hour: once
        self.flush(80 * MIN)
        self.assertEqual(len(self.alerts("recipient = 'chief'")), 2)   # next hour: again

    def test_recovery_clears_the_episode(self):
        self.warn("owner1", "quiet")
        self.assertTrue(self.agent("quiet")["unreachable_since"])
        self.get("/bus/agents", "quiet")
        self.flush(60)
        self.assertIsNone(self.agent("quiet")["unreachable_since"])

    def test_human_agents_never_alert_or_escalate(self):
        self.api.s.run("UPDATE agents SET last_seen_at = ? WHERE name = 'owner1'", self.t0 - 5 * HOUR)
        self.warn("polisher", "owner1", "fyi")
        self.flush(20 * MIN)
        self.flush(4 * HOUR)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(self.rows("SELECT * FROM notices WHERE key LIKE 'alert:bus%'"), [])
        g = self.agent("owner1")
        self.assertEqual((g["unreachable_since"], g["alerted_at"], g["escalated_at"]), (None, None, None))

    def test_reachability_function(self):
        self.assertEqual(self.bus.reachability(None), {"reachable": False, "reason": "unknown agent"})
        self.assertTrue(self.bus.reachability(self.agent("chief"))["reachable"])
        self.b.req("DELETE", "/bus/agents/chief")
        self.assertEqual(self.bus.reachability(self.agent("chief"))["reason"], "retired")


class AlertTest(BusCase):
    def test_urgent_undelivered_after_5_minutes_alerts_the_sender_and_never_loops(self):
        out = self.send("shopbot", expect=201, to="polisher", body="now!", urgent=True)["id"]
        self.flush(60)
        self.assertEqual(self.alerts(), [])
        self.flush(6 * MIN)
        al = self.alerts()
        self.assertEqual((len(al), al[0]["client_msg_id"], al[0]["recipient"]), (1, f"urgent:{out}", "shopbot"))
        self.assertRegex(al[0]["body"], f"Urgent message #{out} to polisher .* still undelivered after 5 minutes")
        self.flush(20 * MIN)
        self.assertEqual(len(self.alerts()), 1)

    def test_failed_message_alerts_sender_with_failed_key(self):
        out = self.send("shopbot", expect=201, to="owner1", body="x")["id"]
        self.api.s.run("UPDATE bus_messages SET state = 'failed', last_error = 'boom' WHERE id = ?", out)
        self.flush()
        al = self.alerts("recipient = 'shopbot'")
        self.assertEqual([a["client_msg_id"] for a in al], [f"failed:{out}"])
        self.assertRegex(al[0]["body"], f"#{out} to owner1 .* failed: boom")
        self.assertTrue(al[0]["urgent"])
        self.flush(10)
        self.assertEqual(len(self.alerts("recipient = 'shopbot'")), 1)

    def test_alert_to_a_retired_or_unknown_sender_is_skipped(self):
        out = self.send(ADMIN, to="owner1", body="x", **{"from": "ghost-sender"})
        self.assertEqual(out[0], 201)
        self.api.s.run("UPDATE bus_messages SET state = 'failed', last_error = 'x'")
        self.flush()
        self.assertEqual(self.alerts("recipient = 'ghost-sender'"), [])

    def test_rejected_alert_enqueue_stays_retryable(self):
        u = self.send("shopbot", expect=201, to="chief", body="urgent", urgent=True)["id"]
        self.age(u, 10 * MIN)
        self.fill("shopbot", 100)   # the alert to the sender will be rejected with 429
        s1 = self.flush()
        self.assertIsNone(self.msg(u)["alerted_at"])
        self.assertGreaterEqual(s1.get("alertFailures", 0), 1)
        self.api.s.run("DELETE FROM bus_messages WHERE thread = 'fill'")
        self.flush(1)
        self.assertTrue(self.msg(u)["alerted_at"])
        self.assertEqual(len(self.rows("SELECT * FROM bus_messages WHERE client_msg_id = ?", f"urgent:{u}")), 1)

    def test_rejected_ops_alert_does_not_use_up_the_hourly_claim(self):
        self.api.s.run("UPDATE bots SET notify_url = NULL WHERE id = 'shopbot-bot'")
        self.send("owner1", expect=201, to="shopbot", body="x", urgent=True)
        self.fill("chief", 100, created=self.t0 + 19 * MIN)   # chief (the alert agent) is full: 429
        self.flush(20 * MIN)
        self.assertIsNone(self.agent("shopbot")["alerted_at"])
        self.assertEqual(self.alerts("recipient = 'chief' AND client_msg_id LIKE 'unreachable:%'"), [])
        self.api.s.run("DELETE FROM bus_messages WHERE thread = 'fill'")
        self.flush(21 * MIN)
        self.assertEqual(len(self.alerts("recipient = 'chief' AND client_msg_id LIKE 'unreachable:shopbot:%'")), 1)
        self.assertTrue(self.agent("shopbot")["alerted_at"])

    def test_alert_agent_is_never_alerted_about_itself(self):
        self.api.s.run("UPDATE agents SET last_seen_at = ? WHERE name = 'chief'", self.t0 - HOUR)
        self.send("quiet", expect=201, to="chief", body="x")
        self.flush(20 * MIN)
        self.assertEqual(self.alerts("recipient = 'chief' AND client_msg_id LIKE 'unreachable:chief:%'"), [])

    def test_missing_alert_agent_falls_back_to_the_chief_notice(self):
        self.b.bot("cos", role="chief", url="http://127.0.0.1:9/cos")
        self.b.req("DELETE", "/bus/agents/chief")
        self.api.s.run("UPDATE bots SET notify_url = NULL WHERE id = 'shopbot-bot'")
        self.send("owner1", expect=201, to="shopbot", body="x", urgent=True)
        self.flush(20 * MIN)
        self.assertEqual(self.alerts("recipient = 'chief'"), [])
        self.assertTrue(self.rows("SELECT * FROM notices WHERE key LIKE 'alert:bus:unreachable:shopbot%'"))


class RetentionTest(BusCase):
    def test_force_flush_deletes_old_attempts_and_messages(self):
        old = self.t0 - 100 * DAY
        self.api.s.run("INSERT INTO bus_messages(sender, recipient, thread, body, state, created_at) VALUES('a','chief','t','old','read',?)", old)
        self.api.s.run("INSERT INTO bus_messages(sender, recipient, thread, body, state, created_at) VALUES('a','chief','t','mid','read',?)", self.t0 - 80 * DAY)
        self.api.s.run("INSERT INTO bus_attempts(message_id, transport, started_at) VALUES(999, 'webhook', ?)", self.t0 - 40 * DAY)
        self.api.s.run("INSERT INTO bus_attempts(message_id, transport, started_at) VALUES(998, 'webhook', ?)", self.t0 - 10 * DAY)
        self.flush(force=True)
        self.assertEqual(self.rows("SELECT * FROM bus_messages WHERE body = 'old'"), [])
        self.assertEqual(len(self.rows("SELECT * FROM bus_messages WHERE body = 'mid'")), 1)
        self.assertEqual(self.rows("SELECT * FROM bus_attempts WHERE message_id = 999"), [])
        self.assertEqual(len(self.rows("SELECT * FROM bus_attempts WHERE message_id = 998")), 1)

    def test_hourly_bounded_batches_over_indexed_columns(self):
        old = self.t0 - 100 * DAY
        for i in range(1200):
            self.api.s.run("INSERT INTO bus_messages(sender, recipient, thread, body, state, created_at) VALUES('a','b','t','old','read',?)", old + i)
        hour = self.t0 - self.t0 % HOUR
        n = lambda: self.api.s.one("SELECT COUNT(*) AS n FROM bus_messages")["n"]  # noqa: E731
        self.bus.flush(now=hour + 5 * MIN)
        self.assertEqual(n(), 1200)   # not the retention minute: nothing deleted
        self.bus.flush(now=hour + 17 * MIN)
        self.assertEqual(n(), 700)    # one batch of 500
        self.bus.flush(force=True)
        self.bus.flush(force=True)
        self.assertEqual(n(), 0)
        idx = [r["name"] for r in self.rows("SELECT name FROM sqlite_master WHERE type = 'index'")]
        self.assertIn("bus_messages_created", idx)
        self.assertIn("bus_attempts_started", idx)


class PageTest(BusCase):
    def test_page_is_admin_only_and_escapes(self):
        self.send("chief", expect=201, to="quiet", body="<script>alert(1)</script>")
        status, html = self.b.call("GET", "/bus", tok=ADMIN)
        self.assertEqual(status, 200)
        text = html.decode() if isinstance(html, bytes) else str(html)
        self.assertIn("Agent Bus", text)
        self.assertNotIn("<script>alert(1)</script>", text)
        self.assertIn("shopbot", text)
        for tok in (self.tok["chief"], WORKER, self.tok["shopbot"]):
            self.assertEqual(self.b.call("GET", "/bus", tok=tok)[0], 403)

    def test_page_without_a_token_is_refused_even_from_loopback(self):
        # The test server is reached over 127.0.0.1, exactly like a request through a reverse proxy.
        self.assertIn(self.b.call("GET", "/bus", tok=None)[0], (401, 403))


if __name__ == "__main__":
    unittest.main()
