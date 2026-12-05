"""The MCP front door (server/swarm_mcp.py, docs/mcp.md): auth refusals, tools/list, file_task defaults and refusals,
read scope, answers and the review tools. Only fake names and tokens are used."""
import json
import unittest

from helpers import ADMIN, WORKER, Backend

import swarm_mcp

HOOK = "http://127.0.0.1:9/hook"
NAMES = ["file_task", "get_task_status", "list_tasks", "wait_for_task", "answer_task", "list_review_cards",
         "open_review_card", "reply_review_card"]


class McpCase(unittest.TestCase):
    def setUp(self):
        self.b = Backend()
        self.addCleanup(self.b.close)
        self.api = self.b.api
        self.bot_tok = self.b.bot("acme-bot", url=HOOK, projects=("acme",))
        self.other_tok = self.b.bot("other-bot", projects=("other",))
        self.chief_tok = self.b.bot("chief-bot", role="chief", url=HOOK)
        self.b.req("PUT", "/projects/acme", {"allow_push": True})
        # acme and chief: webhook agents tied to their bot by bot_id. other-bot: a poll agent named like its bot. loner: no bot.
        for name, body in (("acme", {"wake": "webhook", "bot_id": "acme-bot"}), ("other-bot", {"wake": "poll"}),
                           ("chief", {"wake": "webhook", "bot_id": "chief-bot"}), ("loner", {"wake": "poll"})):
            self.b.req("PUT", f"/bus/agents/{name}", dict(body, kind="bot"), expect=201)
        self.tok = {n: self.b.req("GET", f"/bus/agents/{n}/token")["token"] for n in ("acme", "other-bot", "chief", "loner")}
        self.tok["other"] = self.tok["other-bot"]
        self.n = 0

    # ---- helpers ----
    def rpc(self, method, params=None, tok=None, headers=None, expect=200):
        self.n += 1
        msg = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            msg["params"] = params
        st, out = self.b.call("POST", "/mcp", msg, tok=tok or self.tok["acme"], headers=headers)
        self.assertEqual(st, expect, out)
        return out

    def tool(self, name, args=None, tok=None, error=False):
        out = self.rpc("tools/call", {"name": name, "arguments": args or {}}, tok=tok)
        res = out["result"]
        self.assertEqual(res["isError"], error, res)
        self.assertEqual(json.loads(res["content"][0]["text"]), res["structuredContent"])
        return res["structuredContent"]

    def task(self, owner="acme-bot", **kw):
        body = dict({"prompt": "look into the thing", "owner": owner, "project": "acme"}, **kw)
        return self.b.req("POST", "/tasks", body, tok=ADMIN)["task"]["id"]

    def wait_task(self, tid, waiting_on="owner"):
        self.api.s.run("UPDATE tasks SET state = 'waiting', waiting_on = ?, question = 'which one?' WHERE id = ?", waiting_on, tid)

    # ---- transport and auth ----
    def test_auth_refusals(self):
        for tok, status in ((ADMIN, 403), (WORKER, 403), (self.bot_tok, 403), (self.chief_tok, 403)):
            st, out = self.b.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, tok=tok)
            self.assertEqual(st, status, out)
            self.assertIn("bus agent token", out["hint"])
        # a task token
        tid = self.task()
        claim = self.b.claim()
        self.assertEqual(claim["id"], tid)
        st, _ = self.b.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, tok=claim["task_token"])
        self.assertEqual(st, 403)
        for tok in (None, "nope", "ab_acme.1.deadbeef", self.tok["acme"][:-1] + ("1" if self.tok["acme"][-1] == "0" else "0")):
            st, _ = self.b.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, tok=tok)
            self.assertEqual(st, 401, tok)
        self.b.req("POST", "/bus/agents/acme/token/rotate", {})
        st, _ = self.b.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, tok=self.tok["acme"])
        self.assertEqual(st, 401)

    def test_origin_get_version_and_last_seen(self):
        self.rpc("ping", headers={"Origin": "https://evil.example"}, expect=403)
        self.rpc("ping", headers={"Origin": self.b.base}, expect=200)
        self.rpc("ping", headers={"MCP-Protocol-Version": "1999-01-01"}, expect=400)
        self.rpc("ping", headers={"MCP-Protocol-Version": "2025-06-18"}, expect=200)
        st, _ = self.b.call("GET", "/mcp", tok=None)
        self.assertEqual(st, 405)
        self.api.s.run("UPDATE agents SET last_seen_at = NULL WHERE name = 'acme'")
        self.rpc("ping")
        self.assertIsNone(self.api.s.one("SELECT last_seen_at FROM agents WHERE name = 'acme'")["last_seen_at"])

    def test_initialize_notifications_and_batches(self):
        out = self.rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t"}})
        self.assertEqual(out["result"]["protocolVersion"], "2025-03-26")
        self.assertIn("tools", out["result"]["capabilities"])
        out = self.rpc("initialize", {"protocolVersion": "1999-01-01"})
        self.assertEqual(out["result"]["protocolVersion"], swarm_mcp.VERSIONS[0])
        st, out = self.b.call("POST", "/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"}, tok=self.tok["acme"])
        self.assertEqual((st, out), (202, b""))
        st, out = self.b.call("POST", "/mcp", raw=json.dumps([{"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                                               {"jsonrpc": "2.0", "method": "notifications/initialized"}]).encode(),
                              tok=self.tok["acme"])
        self.assertEqual(st, 200)
        self.assertEqual(out, [{"jsonrpc": "2.0", "id": 1, "result": {}}])
        st, out = self.b.call("POST", "/mcp", raw=b"{nope", tok=self.tok["acme"])
        self.assertEqual((st, out["error"]["code"]), (400, -32700))
        self.assertEqual(self.rpc("nope/nope")["error"]["code"], -32601)
        self.assertEqual(self.rpc("tools/call", {"name": "merge_pr"})["error"]["code"], -32602)

    def test_tools_list_names(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], NAMES)
        for t in tools:
            self.assertEqual(t["inputSchema"]["type"], "object")

    # ---- file_task ----
    def test_file_task_defaults(self):
        out = self.tool("file_task", {"prompt": "Audit the checkout copy", "project": "acme"})
        self.assertTrue(out["queued"])
        t = self.api.s.one("SELECT * FROM tasks WHERE id = ?", out["task"]["id"])
        self.assertEqual(t["owner"], "acme-bot")
        self.assertEqual((t["report_only"], t["push"], t["open_pr"], t["push_main"]), (1, 0, 0, 0))
        self.assertEqual(t["repo"], "acme/acme")
        for k in ("meta", "notify_url", "token", "lease_worker", "prompt"):
            self.assertNotIn(k, out["task"])
        out = self.tool("file_task", {"prompt": "Fix the typo", "project": "acme", "open_pr": True})
        t = self.api.s.one("SELECT * FROM tasks WHERE id = ?", out["task"]["id"])
        self.assertEqual((t["report_only"], t["push"], t["open_pr"]), (0, 1, 1))

    def test_file_task_refusals(self):
        for extra, word in (({"merge": True}, "merge"), ({"deploy": True}, "deploy"), ({"push_main": True}, "push_main"),
                            ({"branch": "main"}, "branch"), ({"worker": "w1"}, "worker"), ({"command": "rm -rf /"}, "command"),
                            ({"notify_url": "https://example.com"}, "notify_url"), ({"meta": {}}, "meta"),
                            ({"parent_id": "t1"}, "parent_id"), ({"owner": "other-bot"}, "owner"), ({"frobnicate": 1}, "frobnicate")):
            out = self.tool("file_task", dict({"prompt": "x", "project": "acme"}, **extra), error=True)
            self.assertIn(word, out["error"])
        out = self.tool("file_task", {"prompt": "x", "project": "acme", "merge": True, "deploy": True}, error=True)
        self.assertIn("merge", out["error"])
        self.assertIn("deploy", out["error"])
        self.assertIn("project is required", self.tool("file_task", {"prompt": "x"}, error=True)["error"])
        # the bot's project binding still holds
        self.assertIn("not bound", self.tool("file_task", {"prompt": "x", "project": "other"}, error=True)["error"])
        self.assertIn("not one of", self.tool("file_task", {"prompt": "x", "project": "acme", "repo": "evil/repo"}, error=True)["error"])
        # an agent with no bot cannot file
        self.assertIn("no bot", self.tool("file_task", {"prompt": "x", "project": "acme"}, tok=self.tok["loner"], error=True)["error"])
        self.assertEqual(self.api.s.one("SELECT COUNT(*) AS n FROM tasks")["n"], 0)

    def test_idempotency_key_per_agent(self):
        a = self.tool("file_task", {"prompt": "once", "project": "acme", "idempotency_key": "k1"})
        b = self.tool("file_task", {"prompt": "once", "project": "acme", "idempotency_key": "k1"})
        self.assertEqual(a["task"]["id"], b["task"]["id"])
        self.assertTrue(b["duplicate"])
        key = self.api.s.one("SELECT idempotency_key FROM tasks WHERE id = ?", a["task"]["id"])["idempotency_key"]
        self.assertTrue(key.startswith("mcp-") and "k1" not in key)

    def test_follow_up(self):
        tid = self.task(push_main=False)
        self.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", tid)
        out = self.tool("file_task", {"prompt": "now do more", "follow_up": tid})
        self.assertEqual(out["task"]["parent_id"], tid)
        self.assertIn("follow-up stays", self.tool("file_task", {"prompt": "x", "follow_up": tid, "project": "other"}, error=True)["error"])
        # a waiting parent is answered in place
        w = self.task(prompt="second")
        self.wait_task(w)
        out = self.tool("file_task", {"prompt": "the blue one", "follow_up": w})
        self.assertTrue(out["answered"])
        self.assertEqual(self.api.s.one("SELECT state FROM tasks WHERE id = ?", w)["state"], "queued")
        # another bot's task is not readable
        o = self.task(owner="other-bot", project="other", prompt="theirs")
        self.assertIn("may read", self.tool("file_task", {"prompt": "x", "follow_up": o}, error=True)["error"])

    def test_chief_follow_up_preserves_parent_owner_and_pull_request(self):
        parent = self.task(branch="agent/first", pr_number=17)
        self.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", parent)

        out = self.tool("file_task", {"prompt": "Continue the work", "follow_up": parent}, tok=self.tok["chief"])
        child = out["task"]["id"]
        row = self.api.s.one("SELECT owner, branch, pr_number FROM tasks WHERE id = ?", child)
        self.assertEqual(row, {"owner": "acme-bot", "branch": "agent/first", "pr_number": 17})
        self.assertEqual(self.tool("get_task_status", {"task_id": child})["task"]["parent_id"], parent)

    def test_worker_cannot_fetch_pinned_chief_agent_token(self):
        self.b.claim()
        self.b.req("POST", "/orchestrators", {"name": "steward", "worker_id": "w1", "project": "acme", "brief": "Triage work"})
        agent = {"kind": "orchestrator", "wake": "tmux", "orchestrator": "steward"}
        # a Chief agent may not use worker delivery at all, so a worker never has a pinned Chief agent to ask for
        self.assertEqual(self.b.call("PUT", "/bus/agents/chief-bot", agent)[0], 409)
        self.assertEqual(self.b.call("GET", "/bus/agents/chief-bot/token?worker=w1", tok=WORKER)[0], 404)

        self.b.req("PUT", "/bus/agents/other-bot", agent)
        path = "/bus/agents/other-bot/token?worker=w1"
        self.assertTrue(self.b.req("GET", path, tok=WORKER)["token"] == self.tok["other"])
        self.b.bot("manager-alias", role="chief")
        self.assertEqual(self.b.call("PUT", "/bus/agents/steward", dict(agent, aliases=["manager-alias"]))[0], 409)
        self.assertEqual(self.b.call("GET", "/bus/agents/steward/token?worker=w1", tok=WORKER)[0], 404)

    def test_script_tasks_are_not_continued_over_mcp(self):
        # a follow-up or an answer would run the parent's command again, so both are refused like a new script
        done = self.task(command="echo hi", prompt="run it")
        self.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", done)
        self.assertIn("script", self.tool("file_task", {"prompt": "again", "follow_up": done}, error=True)["error"])
        waiting = self.task(command="echo hi", prompt="run it too")
        self.wait_task(waiting)
        self.assertIn("script", self.tool("file_task", {"prompt": "yes", "follow_up": waiting}, error=True)["error"])
        self.assertIn("script", self.tool("answer_task", {"task_id": waiting, "answer": "yes"}, error=True)["error"])
        self.assertIn("script", self.tool("answer_task", {"task_id": waiting, "answer": "yes"}, tok=self.tok["chief"], error=True)["error"])
        self.assertEqual(self.api.s.one("SELECT state FROM tasks WHERE id = ?", waiting)["state"], "waiting")
        self.assertEqual(self.api.s.one("SELECT COUNT(*) AS n FROM tasks WHERE parent_id IN (?, ?)", done, waiting)["n"], 0)

    # ---- reads ----
    def test_get_task_status_scope(self):
        mine = self.task()
        theirs = self.task(owner="other-bot", project="other", prompt="theirs")
        self.api.s.run("INSERT INTO files(task_id, kind, name, data, size, at) VALUES(?,?,?,?,?,?)", mine, "report", "REPORT.md",
                       b"# Findings\nall good", 19, 1)
        out = self.tool("get_task_status", {"task_id": mine, "include_report": True})
        self.assertEqual(out["task"]["id"], mine)
        self.assertTrue(out["recent_events"])
        self.assertIn("all good", out["report"])
        self.assertIn("may read", self.tool("get_task_status", {"task_id": theirs}, error=True)["error"])
        self.assertIn("may read", self.tool("get_task_status", {"task_id": "nope"}, error=True)["error"])
        # the chief's agent reads any task
        self.assertEqual(self.tool("get_task_status", {"task_id": theirs}, tok=self.tok["chief"])["task"]["id"], theirs)
        ids = [t["id"] for t in self.tool("list_tasks")["tasks"]]
        self.assertEqual(ids, [mine])
        ids = {t["id"] for t in self.tool("list_tasks", tok=self.tok["chief"])["tasks"]}
        self.assertEqual(ids, {mine, theirs})

    def test_wait_for_task(self):
        orig = swarm_mcp.SLEEP
        self.addCleanup(setattr, swarm_mcp, "SLEEP", orig)
        tid = self.task()
        calls = []

        def fake_sleep(_):
            calls.append(1)
            if len(calls) == 2:
                self.api.event(tid, "progress", "agent", "halfway")
        swarm_mcp.SLEEP = fake_sleep
        first = self.tool("wait_for_task", {"task_id": tid, "timeout_seconds": 0})
        self.assertFalse(first["finished"])
        out = self.tool("wait_for_task", {"task_id": tid, "cursor": first["cursor"], "timeout_seconds": 10})
        self.assertEqual([e["text"] for e in out["events"]], ["halfway"])
        self.assertIn("cursor", out["handle"])
        self.api.s.run("UPDATE tasks SET state = 'done' WHERE id = ?", tid)
        out = self.tool("wait_for_task", {"task_id": tid, "cursor": out["cursor"], "until": "finished", "timeout_seconds": 5})
        self.assertTrue(out["finished"])
        self.assertNotIn("handle", out)
        self.assertIn("invalid cursor", self.tool("wait_for_task", {"task_id": tid, "cursor": "x~y"}, error=True)["error"])

    # ---- answers ----
    def test_answer_task(self):
        tid = self.task()
        self.wait_task(tid)
        out = self.tool("answer_task", {"task_id": tid, "answer": "the blue one"})
        self.assertTrue(out["resumed"])
        self.assertEqual(out["task"]["state"], "queued")
        self.assertIn("only a waiting task", self.tool("answer_task", {"task_id": tid, "answer": "x"}, error=True)["error"])
        human = self.task(prompt="ask them")
        self.wait_task(human, "human")
        self.assertIn("human", self.tool("answer_task", {"task_id": human, "answer": "x"}, error=True)["error"])
        self.assertIn("human", self.tool("answer_task", {"task_id": human, "answer": "x"}, tok=self.tok["chief"], error=True)["error"])
        main = self.task(prompt="ship it")
        self.api.s.run("UPDATE tasks SET push_main = 1 WHERE id = ?", main)
        self.wait_task(main)
        self.assertIn("main", self.tool("answer_task", {"task_id": main, "answer": "x"}, error=True)["error"])
        self.assertEqual(self.api.s.one("SELECT state FROM tasks WHERE id = ?", main)["state"], "waiting")

    # ---- review ----
    def test_review_tools(self):
        card = {"project": "acme", "key": "hero-copy", "type": "copy", "title": "Hero copy", "ask": "Pick a headline"}
        item = self.b.req("PUT", "/review/items", card, tok=self.tok["acme"], expect=201)["item"]
        theirs = self.b.req("PUT", "/review/items", dict(card, key="theirs"), tok=self.tok["other"], expect=201)["item"]
        cards = self.tool("list_review_cards")["cards"]
        self.assertEqual([c["id"] for c in cards], [item["id"]])
        self.assertEqual(len(self.tool("list_review_cards", tok=self.tok["chief"])["cards"]), 2)
        self.assertEqual(self.tool("open_review_card", {"id": item["id"]})["item"]["title"], "Hero copy")
        self.assertIn("not found", self.tool("open_review_card", {"id": item["id"]}, tok=self.tok["other"], error=True)["error"])
        self.assertIn("not supported", self.tool("reply_review_card", {"id": item["id"], "body": "hi"}, error=True)["error"])
        # withdrawing is for your own cards: not another bot's, and not by a Chief agent that may read every card
        for tok in (self.tok["other"], self.tok["chief"]):
            self.assertIn("of yours", self.tool("reply_review_card", {"id": item["id"], "body": "x", "outcome": "held"},
                                                tok=tok, error=True)["error"])
        self.assertIn("of yours", self.tool("reply_review_card", {"id": theirs["id"], "body": "x", "outcome": "held"},
                                            error=True)["error"])
        self.assertEqual(self.api.s.one("SELECT status FROM review_items WHERE id = ?", theirs["id"])["status"], "open")
        out = self.tool("reply_review_card", {"id": item["id"], "body": "no longer needed", "outcome": "declined"})
        self.assertEqual(out["card"]["status"], "closed")
        self.assertIn("declined: no longer needed", out["card"]["close_reason"])


if __name__ == "__main__":
    unittest.main()
