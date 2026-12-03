"""MCP front door (docs/mcp.md): `POST /mcp` speaks the Model Context Protocol, so Claude Code, Cursor and other MCP clients
can file tasks, follow them, answer their questions and read Review cards with ordinary tool calls. A port of agent-control's
MCP server (same eight tool names and argument names, so one client config works against either).

Transport: Streamable HTTP, stateless. Each POST is one JSON-RPC message (or a batch of at most 20) and gets one JSON answer.
No SSE stream (`GET /mcp` is 405) and no session id. Notifications get 202 with no body.

Auth: a bus agent token (`ab_...`) only. The admin token, worker token, bot and chief trigger keys and task tokens get 403, so
nobody pastes them into a client config; a missing or bad token gets 401. Verifying the token does not touch the agent's
last_seen_at (a person's client must not make a bot look reachable). A request with an Origin header from another site is
refused (the transport's DNS-rebinding guard).

Identity: the agent's bot (`agents.bot_id`). A chief bot's agent is a manager and reads every task and card. Everyone else reads
tasks owned by its bot, its name or an alias, and cards filed as them. Writes go through the kit's own Api methods as the bot.
Responses carry a compact task shape: never tokens, notify URLs, meta or lease fields. Standard library only.
"""
import hashlib
import json
import sys
import threading
import time
import urllib.parse

VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "agent-swarm-kit", "title": "agent-swarm-kit", "version": "1.0.0"}
TERMINAL = ("done", "failed", "cancelled")
WAIT_DEFAULT, WAIT_MAX, POLL_S = 25, 50, 1.0
WAITS_PER_AGENT = 3   # long-polls one agent may hold at once; more return at once, so waits cannot use up server slots
_waits, _waits_lock = {}, threading.Lock()
EVENT_MAX, REPORT_MAX, EVENTS_PER_READ, BATCH_MAX = 2000, 40_000, 50, 20
SLEEP = time.sleep      # tests replace these
CLOCK = time.monotonic

# Enqueue options a client may not set over MCP, with the reason it gets back.
REFUSED = {
    "merge": "merging is never available over MCP",
    "auto_merge": "auto-merge is never available over MCP",
    "deploy": "deploy is never available over MCP",
    "push_main": "pushing to main is never available over MCP",
    "branch": "pushing to a named branch is not available over MCP; use follow_up to continue your own task",
    "push_pr": "pushing onto an existing PR is not available over MCP; use follow_up to continue your own task",
    "pr_number": "working on an existing PR is not available over MCP; use follow_up to continue your own task",
    "worker": "worker pinning is admin-only", "target_worker": "worker pinning is admin-only",
    "admin_lane": "the admin lane is admin-only",
    "command": "script tasks are admin-only",
    "owner": "the owner comes from your token", "from_bot": "the owner comes from your token",
    "assignee": "assignee is set by the queue",
    "notify_url": "notices go to your bot's registered address",
    "meta": "meta is server-owned",
    "parent_id": "use follow_up",
    "priority": "priority is admin-only",
    "catalog": "not available over MCP",
    "ask_human": "a task that waits on the human is filed by the operator, not over MCP",
}


class HttpError(Exception):
    """An HTTP-level refusal (the backend turns it into its own ApiError)."""

    def __init__(self, status, message, hint=None):
        super().__init__(message)
        self.status, self.message, self.hint = status, message, hint


class ToolError(Exception):
    """A refusal the client sees as a tool result with isError: true."""


def S(description, **extra):
    return dict({"type": "string", "description": description}, **extra)


def B(description):
    return {"type": "boolean", "description": description}


def obj(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required), "additionalProperties": False}


TASK_ID = S("Task id, like t20260105120000-a1b2c3.", pattern="^[A-Za-z0-9][A-Za-z0-9_.:-]{0,80}$")
CARD_ID = S("Review card id, like r0123456789abcdef.", pattern="^[A-Za-z0-9_-]{1,120}$")
LIMIT = {"type": "integer", "minimum": 1, "maximum": 50, "description": "Default 20."}

TOOLS = [
    {"name": "file_task", "title": "File a task",
     "description": "Queue work for a worker. Safe defaults: report-only unless you set open_pr or push (or continue a task with "
                    "follow_up); never merges, deploys or pushes to main. Returns the task; follow it with wait_for_task.",
     "inputSchema": obj({
         "prompt": S("The brief: what to do and why, in full. The worker sees only this (plus the repo)."),
         "project": S("Registered project name, e.g. acme-site. Required unless follow_up is set."),
         "repo": S("owner/name. Defaults to the project's repo; a bot key may name only one of the project's repos."),
         "kind": S("Task kind, e.g. code, research, design, ops, question."),
         "model": S("Model family or name. Default: the project's."),
         "open_pr": B("Open a draft PR from the task's own branch."),
         "push": B("Push the task's own branch agent/<task-id> without a PR."),
         "report_only": B("REPORT.md and artifacts only, no commit. The default when no publishing flag is set."),
         "follow_up": dict(TASK_ID, description="Continue one of your finished tasks (same branch and PR), or answer it if it "
                                                "is waiting (then send only prompt)."),
         "title": S("Short plain-English name (about 8 words)."),
         "base": S("Base branch for a new PR."),
         "requester": S("Who asked for this work."),
         "original_ask": S("The request that started it, quoted or summarized."),
         "serves": S("Which client, goal or channel it serves."),
         "untrusted_input": B("The brief carries email, tickets or scraped pages; the task may not push."),
         "idempotency_key": S("Retry-safe key: the same key from the same agent returns the task it already created.", maxLength=80),
         "allow_duplicate": B("Queue even if an active task has the same prompt."),
     }, ["prompt"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True}},
    {"name": "get_task_status", "title": "Get task status",
     "description": "Read one task: state, outcome, the question it waits on, PR link, the last 10 events and (optionally) its report.",
     "inputSchema": obj({"task_id": TASK_ID, "include_report": B("Include the REPORT.md text (clipped).")}, ["task_id"]),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "list_tasks", "title": "List my tasks",
     "description": "Your bot's recent tasks, newest first (a chief agent sees all).",
     "inputSchema": obj({"project": S("Only this project."),
                         "state": S("Only this state.", enum=["queued", "running", "waiting", "done", "failed", "cancelled"]),
                         "limit": LIMIT}),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "wait_for_task", "title": "Wait for or follow a task",
     "description": "Long-poll a task. Returns as soon as there are new events or a state change (until=change) or the task "
                    "finishes or asks a question (until=finished), or after timeout_seconds. Call again with the returned "
                    "cursor to keep following.",
     "inputSchema": obj({"task_id": TASK_ID, "cursor": S("The cursor from the previous call. Omit to start from now."),
                         "until": S("change (default) or finished.", enum=["change", "finished"]),
                         "timeout_seconds": {"type": "integer", "minimum": 0, "maximum": WAIT_MAX,
                                             "description": f"Default {WAIT_DEFAULT}."}}, ["task_id"]),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "answer_task", "title": "Answer a task's question",
     "description": "Answer a task that is waiting on your bot and resume it. A question waiting on the human, and a task "
                    "that may push to main, are answered by the operator, not here.",
     "inputSchema": obj({"task_id": TASK_ID, "answer": S("The answer, in full.", maxLength=4000)}, ["task_id", "answer"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}},
    {"name": "list_review_cards", "title": "List review cards",
     "description": "Review cards your bot filed (a chief agent sees the whole queue), newest first.",
     "inputSchema": obj({"status": S("open (default), changes_requested, answered, closed, current (open or changes "
                                     "requested), or all.",
                                     enum=["open", "changes_requested", "answered", "closed", "current", "all"]),
                         "project": S("Only this project."), "q": S("Search words."), "limit": LIMIT}),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "open_review_card", "title": "Open a review card",
     "description": "Read one review card in full: ask, options, recommendation and the decision.",
     "inputSchema": obj({"id": CARD_ID}, ["id"]),
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "reply_review_card", "title": "Reply to a review card",
     "description": "The kit's review queue has no comments. With outcome (held, declined or deferred) this withdraws your "
                    "open card with body as the reason; without outcome it is refused.",
     "inputSchema": obj({"id": CARD_ID, "body": S("The reason.", maxLength=4000),
                         "outcome": S("held, declined or deferred: withdraws the card.", enum=["held", "declined", "deferred"]),
                         "unblock": S("With outcome: what would unblock it."),
                         "waiting_on": S("With outcome: who or what it waits on.")}, ["id", "body"]),
     "annotations": {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False}},
]
FILE_ARGS = set(TOOLS[0]["inputSchema"]["properties"])

INSTRUCTIONS = ("agent-swarm-kit runs coding and research tasks on the operator's workers. file_task queues one (report-only "
                "unless you ask for a PR), wait_for_task follows it (call again with the cursor until it finishes), answer_task "
                "answers a question it waits on, and the review tools read your Review cards. A task's status lives in its "
                "record (get_task_status), not in chat.")


def clip(s, n):
    t = "" if s is None else str(s)
    return t if len(t) <= n else t[:n - 1] + "…"


# ---------------- auth ----------------
def check_origin(api, headers):
    """Refuse a browser request from another site. Desktop clients send no Origin."""
    origin = headers.get("Origin")
    if origin is None:
        return
    # Only the configured public URL and loopback count: the Host header is the caller's, so a DNS-rebinding page
    # could make it match its own Origin.
    ok = {"http://127.0.0.1", "http://localhost"}
    port = (headers.get("Host") or "").rpartition(":")[2]
    if port.isdigit():
        ok |= {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    if api.public_url:
        p = urllib.parse.urlparse(api.public_url)
        ok.add(f"{p.scheme}://{p.netloc}".lower())
    if origin.strip().rstrip("/").lower() not in ok:
        raise HttpError(403, "origin not allowed: /mcp refuses browser requests from other sites")


def authenticate(api, headers):
    """The bus agent this request acts as. Any other token type is refused with 403."""
    check_origin(api, headers)
    header = headers.get("Authorization") or ""
    parts = header.split(None, 1)
    tok = parts[1].strip() if len(parts) == 2 and parts[0].lower() == "bearer" else ""
    if not tok:
        raise HttpError(401, "unauthorized: send Authorization: Bearer <your bus agent token> (swarmctl bus token NAME)")
    if tok.startswith("ab_"):
        a = api.bus.agent_from_token(tok, touch=False)
        if not a:
            raise HttpError(401, "token not accepted")
        return {"role": "agent", "bot": None, "agent": a}
    api.who(header)  # raises 401 for an unknown token
    raise HttpError(403, "this token cannot do that",
                    "/mcp takes a bus agent token (ab_...) only. Never put the admin, worker, bot or task token in an MCP client.")


class Caller:
    def __init__(self, api, who):
        self.api, self.agent = api, who["agent"]
        names = {self.agent["name"]} | {r["alias"] for r in api.s.q("SELECT alias FROM agent_aliases WHERE name = ?", self.agent["name"])}
        # The agent's bot: its bot_id (webhook agents), else a bot registered under its name or one of its aliases.
        self.bot = next((b for b in (api.bot(n) for n in [self.agent.get("bot_id")] + sorted(names) if n) if b), None)
        self.manager = bool(self.bot and self.bot["role"] == "chief")
        # Reads: a chief agent reads everything; others go through the agent identity (review identities, owner set).
        self.read_who = {"role": "chief", "bot": self.bot["id"]} if self.manager else who
        if self.bot:
            names.add(self.bot["id"].lower())
        self.owners = sorted(n.lower() for n in names)

    def write_who(self):
        if not self.bot:
            raise ToolError(f"agent {self.agent['name']} has no bot to act as; the operator registers a bot with the agent's "
                            "name (or gives a webhook agent --bot BOT_ID) and binds it to the project")
        return {"role": "chief" if self.manager else "bot", "bot": self.bot["id"]}

    def may_read(self, t):
        return bool(t) and (self.manager or (t.get("owner") or "").lower() in self.owners)

    def task(self, task_id):
        t = self.api.s.one("SELECT * FROM tasks WHERE id = ?", str(task_id or ""))
        if not self.may_read(t):
            raise ToolError(f"no task {task_id} that your token may read")
        return t


# ---------------- shapes ----------------
def task_shape(api, t):
    title = t.get("title") or next((ln.strip() for ln in (t.get("prompt") or "").splitlines() if ln.strip()), "")
    waiting = t["state"] == "waiting"
    return {"id": t["id"], "project": t.get("project"), "repo": t.get("repo"), "kind": t.get("kind"), "title": clip(title, 120),
            "state": t["state"], "outcome": t.get("outcome"), "waiting_on": t.get("waiting_on") if waiting else None,
            "question": clip(t.get("question"), 4000) if waiting and t.get("question") else None,
            "model": t.get("model"), "open_pr": bool(t.get("open_pr")), "push": bool(t.get("push")),
            "report_only": bool(t.get("report_only")), "parent_id": t.get("parent_id"), "pr_url": t.get("pr_url"),
            "summary": clip(t["summary"], 2000) if t.get("summary") else None,
            "error": clip(t["error"], 2000) if t.get("error") else None,
            "has_report": bool(api.s.one("SELECT 1 FROM files WHERE task_id = ? AND kind = 'report'", t["id"])),
            "created_at": t.get("created_at"), "updated_at": t.get("updated_at")}


def event_shape(e):
    return {"id": e["id"], "at": e["at"], "type": e["type"], "actor": e["actor"], "text": clip(e["text"], EVENT_MAX) if e["text"] else None}


def card_shape(it):
    d = it.get("decision") or None
    return {"id": it["id"], "project": it["project"], "type": it["type"], "title": it["title"], "ask": clip(it["ask"], 600) if it["ask"] else None,
            "status": it["status"], "revision": it["revision"], "close_reason": it.get("close_reason"),
            "decision": {"action": d.get("action"), "option": d.get("option"), "note": clip(d["note"], 2000) if d.get("note") else None}
            if d else None, "updated_at": it["updated_at"]}


# ---------------- tools ----------------
def answer_refusal(t):
    if t.get("waiting_on") == "human" or t.get("ask_human"):
        return "this question waits on the human; the operator (or the Chief of Staff) answers it, not an MCP client"
    if t.get("push_main"):
        return "this task may push to main; the operator answers it with the admin token, not over MCP"
    if script_task(t):
        return "this is a script task; scripts are admin-only, so the operator continues it with the admin token, not over MCP"
    return None


def script_task(t):
    """A task that runs a command. A follow-up or answer would run that command again, so MCP refuses it like a new script."""
    return bool(t.get("command")) or str(t.get("kind") or "").lower() == "script"


def resume(caller, task_id, text):
    """Answer a waiting task as the bot. The refusal and the answer share one write transaction."""
    api = caller.api
    who = caller.write_who()
    with api.s.tx():
        t = caller.task(task_id)
        if t["state"] != "waiting":
            raise ToolError(f"only a waiting task takes an answer; {t['id']} is {t['state']}")
        no = answer_refusal(t)
        if no:
            raise ToolError(no)
        api.answer(who, t["id"], {"answer": text}, via="mcp")
    return {"resumed": True, "task": task_shape(api, api.s.one("SELECT * FROM tasks WHERE id = ?", t["id"]))}


def file_task(caller, a):
    bad = [k for k in a if k in REFUSED and a[k] not in (None, False)]
    if bad:
        raise ToolError("; ".join(f"{k}: {REFUSED[k]}" for k in bad))
    unknown = sorted(k for k in a if k not in FILE_ARGS and k not in REFUSED)
    if unknown:
        raise ToolError("unknown option " + ", ".join(unknown))
    prompt = a.get("prompt").strip() if isinstance(a.get("prompt"), str) else ""
    if not prompt:
        raise ToolError("prompt is required")
    api, who = caller.api, caller.write_who()
    if not a.get("follow_up"):
        if not a.get("project"):
            raise ToolError("project is required")
        return filed(caller, api.create_task(who, task_body(caller, who, a, prompt)))
    # A follow-up's checks and its write share one transaction, so the parent cannot start waiting in between.
    with api.s.tx():
        prev = caller.task(a["follow_up"])
        if prev.get("push_main"):
            raise ToolError(f"task {prev['id']} may push to main; continue it with the admin token, not over MCP")
        if script_task(prev):
            raise ToolError(f"task {prev['id']} is a script task; scripts are admin-only, so continue it with the admin "
                            "token, not over MCP")
        if prev["state"] == "waiting":
            extra = [k for k in ("open_pr", "push", "repo", "project", "model", "kind", "idempotency_key", "base")
                     if a.get(k) not in (None, False, "")]
            if extra:
                raise ToolError(f"task {prev['id']} is waiting, so follow_up answers it and resumes it as it is; "
                                f"{', '.join(extra)} cannot be set. Send only the answer (or use answer_task).")
            return dict(resume(caller, prev["id"], prompt), answered=True)
        for k in ("project", "repo"):
            if a.get(k) and str(a[k]).lower() != str(prev.get(k) or "").lower():
                raise ToolError(f"a follow-up stays in its task's {k} ({prev.get(k) or 'none'}); omit {k}")
        out = api.create_task(who, task_body(caller, who, a, prompt))
    return filed(caller, out)


def task_body(caller, who, a, prompt):
    b = {"prompt": prompt}
    for k in ("project", "repo", "kind", "model", "title", "base", "requester", "original_ask", "serves"):
        if a.get(k) not in (None, ""):
            b[k] = str(a[k])
    if str(b.get("kind") or "").lower() == "script":
        raise ToolError("kind: script tasks are admin-only")
    for k in ("open_pr", "push", "untrusted_input", "allow_duplicate"):
        if a.get(k) is True:
            b[k] = True
    if a.get("follow_up"):
        b["follow_up"] = a["follow_up"]   # inherits the parent's publishing flags (never push to main, checked above)
    else:
        b["owner"] = who["bot"]
        if not b.get("open_pr") and not b.get("push"):
            b["report_only"] = True       # the safe default: no publishing flag means report-only
    if a.get("idempotency_key"):
        key = f"mcp:{caller.agent['name']}:{a['idempotency_key']}"
        b["idempotency_key"] = "mcp-" + hashlib.sha256(key.encode()).hexdigest()[:40]
    return b


def filed(caller, out):
    api = caller.api
    row = api.s.one("SELECT * FROM tasks WHERE id = ?", (out.get("task") or {}).get("id"))
    if not caller.may_read(row):
        return {"queued": False, "note": "not queued"}
    res = {"queued": not out.get("duplicate"), "task": task_shape(api, row),
           "next": f'Follow it with wait_for_task {{"task_id": "{row["id"]}"}}.'}
    if out.get("duplicate"):
        res["duplicate"] = True
    if out.get("answered_parent"):
        res["answered"] = True
    return res


def recent_events(api, task_id, n):
    return list(reversed(api.s.q("SELECT id, at, type, actor, text FROM events WHERE task_id = ? ORDER BY id DESC LIMIT ?", task_id, n)))


def get_task_status(caller, a):
    api = caller.api
    t = caller.task(a.get("task_id"))
    out = {"task": task_shape(api, t), "recent_events": [event_shape(e) for e in recent_events(api, t["id"], 10)]}
    if a.get("include_report"):
        f = api.s.one("SELECT data FROM files WHERE task_id = ? AND kind = 'report' ORDER BY at DESC LIMIT 1", t["id"])
        text = bytes(f["data"]).decode("utf-8", "replace") if f else ""
        out["report"] = clip(text, REPORT_MAX) if text else None
        if len(text) > REPORT_MAX:
            out["report_note"] = f"Clipped at {REPORT_MAX} characters; read the full report with swarmctl report {t['id']}."
    return out


def int_arg(v, default, lo, hi, name):
    if v is None:
        return default
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ToolError(f"{name} must be a number")
    return int(min(max(v, lo), hi))


def list_tasks(caller, a):
    api = caller.api
    where, args = [], []
    if a.get("project"):
        where.append("project = ?")
        args.append(str(a["project"]))
    if a.get("state"):
        where.append("state = ?")
        args.append(str(a["state"]))
    if not caller.manager:
        where.append("lower(owner) IN (%s)" % ",".join("?" * len(caller.owners)))
        args += caller.owners
    limit = int_arg(a.get("limit"), 20, 1, 50, "limit")
    rows = api.s.q("SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else "") +
                   " ORDER BY created_at DESC, rowid DESC LIMIT ?", *args, limit)
    return {"tasks": [task_shape(api, t) for t in rows if caller.may_read(t)]}


def wait_for_task(caller, a):
    api = caller.api
    t = caller.task(a.get("task_id"))
    until = "finished" if a.get("until") == "finished" else "change"
    timeout = int_arg(a.get("timeout_seconds"), WAIT_DEFAULT, 0, WAIT_MAX, "timeout_seconds")
    name = caller.agent["name"]
    with _waits_lock:
        busy = _waits.get(name, 0) >= WAITS_PER_AGENT
        if not busy:
            _waits[name] = _waits.get(name, 0) + 1
    if busy:
        timeout = 0
    try:
        return _wait(caller, a, t, until, timeout)
    finally:
        if not busy:
            with _waits_lock:
                _waits[name] -= 1


def _wait(caller, a, t, until, timeout):
    api = caller.api
    intro = []
    if a.get("cursor") not in (None, ""):
        cur = str(a["cursor"])
        if not cur.isdigit() or len(cur) > 18:
            raise ToolError("invalid cursor; pass the cursor from the previous wait_for_task result, or omit it")
        cur = int(cur)
    else:
        intro = recent_events(api, t["id"], 5)   # start from now, with the last few events as context
        cur = intro[-1]["id"] if intro else 0
    start, deadline = t["state"], CLOCK() + timeout
    while True:
        fresh = api.s.q("SELECT id, at, type, actor, text FROM events WHERE task_id = ? AND id > ? ORDER BY id LIMIT ?",
                        t["id"], cur, EVENTS_PER_READ)
        settled = t["state"] in TERMINAL or t["state"] == "waiting"
        if settled if until == "finished" else (fresh or t["state"] != start or (settled and not a.get("cursor"))):
            break
        if CLOCK() + POLL_S > deadline:
            break
        SLEEP(POLL_S)
        t = api.s.one("SELECT * FROM tasks WHERE id = ?", t["id"])
        if not t:
            raise ToolError(f"task {a.get('task_id')} is gone")
    events = intro + fresh
    cursor = str(events[-1]["id"] if events else cur)
    out = {"finished": t["state"] in TERMINAL, "waiting": t["state"] == "waiting", "state": t["state"],
           "task": task_shape(api, t), "events": [event_shape(e) for e in events], "more_events": len(fresh) >= EVENTS_PER_READ,
           "cursor": cursor}
    if not out["finished"]:
        out["handle"] = {"task_id": t["id"], "cursor": cursor, "until": until}
        out["next"] = (f"The task is waiting on {t.get('waiting_on') or 'an answer'}; answer it with answer_task, then keep "
                       "following with wait_for_task and this cursor." if out["waiting"] else
                       f'Still {t["state"]}. Call wait_for_task again with {{"task_id": "{t["id"]}", "cursor": "{cursor}"}} to keep following.')
    return out


def answer_task(caller, a):
    text = a.get("answer").strip() if isinstance(a.get("answer"), str) else ""
    if not text:
        raise ToolError("answer is required")
    return resume(caller, a.get("task_id"), text)


CARD_STATUS = {"open": "open", "changes_requested": "changes_requested", "answered": "answered", "closed": "closed",
               "current": "pending", "all": "all"}


def list_review_cards(caller, a):
    status = a.get("status") or "open"
    if status not in CARD_STATUS:
        raise ToolError("status must be one of " + ", ".join(CARD_STATUS))
    qs = {"status": CARD_STATUS[status], "limit": str(int_arg(a.get("limit"), 20, 1, 50, "limit"))}
    for k in ("project", "q"):
        if a.get(k):
            qs[k] = str(a[k])
    out = caller.api.review.list(caller.read_who, qs)
    return {"cards": [card_shape(it) for it in out["items"]], "total": out["total"]}


def open_review_card(caller, a):
    return caller.api.review.detail(caller.read_who, str(a.get("id") or ""))


def reply_review_card(caller, a):
    body = a.get("body").strip() if isinstance(a.get("body"), str) else ""
    if not body:
        raise ToolError("body is required")
    if not a.get("outcome"):
        raise ToolError("comments are not supported in the kit's review queue; set outcome (held, declined or deferred) to "
                        "withdraw your open card with body as the reason, or file an updated card with PUT /review/items")
    if a["outcome"] not in ("held", "declined", "deferred"):
        raise ToolError("outcome must be held, declined or deferred")
    reason = f"{a['outcome']}: {body}"
    for k in ("unblock", "waiting_on"):
        if a.get(k):
            reason += f" ({k.replace('_', ' ')}: {a[k]})"
    # Withdrawing is for the caller's own cards only, even for a Chief agent that may read every card.
    item_id = str(a.get("id") or "")
    with caller.api.s.tx():
        card = caller.api.s.one("SELECT bot FROM review_items WHERE id = ?", item_id)
        if not card or (card["bot"] or "").lower() not in caller.owners:
            raise ToolError(f"no card {item_id} of yours to withdraw; you can only withdraw cards you filed")
        out = caller.api.review.close(caller.read_who, item_id, {"reason": reason})
    return {"replied": True, "closed": True, "id": out["item"]["id"], "outcome": a["outcome"], "card": card_shape(out["item"])}


HANDLERS = {"file_task": file_task, "get_task_status": get_task_status, "list_tasks": list_tasks, "wait_for_task": wait_for_task,
            "answer_task": answer_task, "list_review_cards": list_review_cards, "open_review_card": open_review_card,
            "reply_review_card": reply_review_card}


def tool_result(out, error=False):
    text = json.dumps(out, default=str) if error else json.dumps(out, indent=2, default=str)
    return {"content": [{"type": "text", "text": text}], "structuredContent": out, "isError": error}


def call_tool(caller, params):
    name = params.get("name") if isinstance(params, dict) else None
    fn = HANDLERS.get(name) if isinstance(name, str) else None
    if not fn:
        return None
    args = params.get("arguments")
    args = args if isinstance(args, dict) else {}
    try:
        return tool_result(fn(caller, args))
    except ToolError as e:
        return tool_result({"error": str(e)}, True)
    except Exception as e:
        # ApiError (backend) and ReviewError (review queue) carry a status and a safe message; anything else is a bug.
        if hasattr(e, "status") and hasattr(e, "message"):
            return tool_result({"error": e.message}, True)
        print("mcp tool", name, repr(e), file=sys.stderr, flush=True)
        return tool_result({"error": "internal error; try again"}, True)


def rpc_error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle_message(caller, msg):
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        # A client's response to a server request (we send none) gets nothing back; junk gets an error.
        if isinstance(msg, dict) and ("result" in msg or "error" in msg):
            return None
        return rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
    if msg.get("id") is None:
        return None   # notifications/initialized, notifications/cancelled, ...
    mid, method, params = msg["id"], msg["method"], msg.get("params") or {}
    if method == "initialize":
        want = params.get("protocolVersion") if isinstance(params, dict) else None
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": want if want in VERSIONS else VERSIONS[0], "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        r = call_tool(caller, params)
        if r is None:
            return rpc_error(mid, -32602, f"unknown tool {params.get('name') if isinstance(params, dict) else None}")
        return {"jsonrpc": "2.0", "id": mid, "result": r}
    if method in ("resources/list", "prompts/list"):
        return {"jsonrpc": "2.0", "id": mid, "result": {method.split("/")[0]: []}}
    return rpc_error(mid, -32601, f"method not found: {method}")


def handle(api, who, raw, headers):
    """POST /mcp after authenticate(). Returns (status, JSON data or b"")."""
    pv = headers.get("MCP-Protocol-Version")
    if pv and pv not in VERSIONS:
        return 400, rpc_error(None, -32600, f"unsupported MCP-Protocol-Version {pv}")
    try:
        msg = json.loads(raw.decode("utf-8")) if raw else None
    except ValueError:   # UnicodeDecodeError is a ValueError too
        return 400, rpc_error(None, -32700, "parse error")
    caller = who.get("caller") or Caller(api, who)  # built in the request's auth snapshot (Backend.agent_snapshot)
    if isinstance(msg, list):
        if not msg:
            return 400, rpc_error(None, -32600, "empty batch")
        if len(msg) > BATCH_MAX:
            return 400, rpc_error(None, -32600, f"a batch holds at most {BATCH_MAX} messages")
        out = [r for r in (handle_message(caller, m) for m in msg) if r is not None]
        return (200, out) if out else (202, b"")
    out = handle_message(caller, msg)
    return (200, out) if out is not None else (202, b"")
