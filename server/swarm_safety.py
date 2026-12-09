"""Safety limits (docs/safety.md): per-task caps by project tier, the outbound gate, the kill switch and the safety ledger.
A small port of agent-control's safety limits, on the kit's own pieces.

  tier      projects.tier: `client` (strict) or `own` (flexible). Unset, or no known project: client
  caps      per task, per kind: send (people reached), publish (live/production publishes), data (production records)
            changed. projects.safety_caps overrides them per kind ({"send": 200}; null = no cap)
  gate      POST /tasks/ID/outbound (the runner, with the task's live claim) for each `outbound check` the agent ran.
            Within the cap: allowed and counted. Over it: held, and ONE review card asks the human; only the human's
            explicit approve on that very card releases it, anything else denies it. Only allowed or released requests
            count toward the cap. The request id is a fingerprint of (kind, count, what), so a resumed task reads its verdict
  stop      safety_stops rows ('*' = everything, or one project). While on: every gate request answers `stopped`, the
            runner's publish-check refuses the push, and queued tasks of that scope are not claimed
  ledger    safety_events, append-only (triggers refuse UPDATE and DELETE): every declaration, verdict and stop change

Not ported (no kit surface): the judge task on the other model family (deferred: an over-cap request goes straight to the
human's card), canary deploys and automatic rollback (the kit does not deploy), `destroy` and review routing.
Standard library only.
"""
import hashlib
import json
import re
import secrets
import time

KINDS = ("send", "publish", "data")
TIERS = ("client", "own")
# Per task. None = no cap. client: one person, no live publish and 25 records without the human; own: room for normal work.
TIER_CAPS = {"client": {"send": 1, "publish": 0, "data": 25}, "own": {"send": 50, "publish": None, "data": 500}}
MAX_COUNT = 10_000_000
ALLOW_OPTION = "Let it go ahead"
KEEP_OPTION = "Keep it stopped"
RID_RE = re.compile(r"^[0-9a-f]{32}$")
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
NO_PROJECT = "no-project"  # review cards need a project; a task without one files under this name
LEDGER_MAX = 500

# Queued tasks in a stopped scope wait; used inside the claim query (alias t = tasks).
CLAIM_FILTER = (" AND NOT EXISTS (SELECT 1 FROM safety_stops ss WHERE ss.scope = '*'"
                " OR lower(ss.scope) = lower(coalesce(t.project, '')))")

KIND_TEXT = {
    "send": lambda n: f"reach {n} {'person' if n == 1 else 'people'}",
    "publish": lambda n: "publish to a live site or production" + (f" ({n} publishes)" if n != 1 else ""),
    "data": lambda n: f"change {n} production {'record' if n == 1 else 'records'}",
}


class SafetyError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


def now():
    return int(time.time())


def one_line(s, n):
    t = " ".join(str(s or "").split())
    return t[:n]


def fingerprint(kind, count, what):
    """The request id: the same declared action always maps to the same request, so a resumed task reads its verdict.
    server/outbound computes the same value (tests check they agree)."""
    raw = "\x1f".join(("v2", kind, str(count), " ".join(what.split())))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def legacy_fingerprint(kind, count, what):
    raw = "\x1f".join((kind, str(count), what.lower()))
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def tier_of(project_row):
    """The project's tier. Unset, or no known project, is client (strict)."""
    t = str((project_row or {}).get("tier") or "").lower()
    return t if t in TIERS else "client"


def caps_for(project_row):
    """Per-task caps: the tier's, with any per-project override (a whole number >= 0, or None for no cap)."""
    caps = dict(TIER_CAPS[tier_of(project_row)])
    raw = (project_row or {}).get("safety_caps")
    try:
        o = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        o = None
    if isinstance(o, dict):
        for k in KINDS:
            if k in o and (o[k] is None or (isinstance(o[k], int) and not isinstance(o[k], bool) and 0 <= o[k] <= MAX_COUNT)):
                caps[k] = o[k]
    return caps


def within(cap, used, count):
    return cap is None or used + count <= cap


def clean_settings(b, cur):
    """PUT /projects fields `tier` and `safety_caps` -> (tier, caps JSON or None). Fields not sent keep their value."""
    tier = cur.get("tier") if cur else None
    caps = cur.get("safety_caps") if cur else None
    if isinstance(caps, dict):
        caps = json.dumps(caps)
    if "tier" in b:
        v = b["tier"]
        if v not in (None, "", "default") and v not in TIERS:
            raise SafetyError(400, "tier must be client, own, or null for the default (client)")
        tier = v if v in TIERS else None
    if "safety_caps" in b:
        v = b["safety_caps"]
        if v is not None and (not isinstance(v, dict) or any(k not in KINDS for k in v) or any(
                n is not None and (not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= MAX_COUNT) for n in v.values())):
            raise SafetyError(400, "safety_caps must be {send, publish, data} with whole numbers (null = no cap), or null for the tier's caps")
        caps = json.dumps(v, sort_keys=True) if v else None
    return tier, caps


class Safety:
    """`be` is the Backend (store, projects, review queue)."""

    def __init__(self, be):
        self.be = be
        self.s = be.s

    # ---------------- ledger ----------------
    def log(self, kind, project=None, task_id=None, detail=None):
        self.s.run("INSERT INTO safety_events(at, project, task_id, kind, detail) VALUES(?,?,?,?,?)", now(), project, task_id, kind,
                   json.dumps(detail, sort_keys=True)[:4000] if detail is not None else None)

    def ledger(self, qs):
        where, args = [], []
        for k in ("project", "task_id", "kind"):
            if qs.get(k):
                where.append(f"{k} = ?")
                args.append(qs[k])
        if str(qs.get("after") or "").isdigit():
            where.append("id > ?")
            args.append(int(qs["after"]))
        try:
            lim = max(1, min(int(qs.get("limit") or 100), LEDGER_MAX))
        except ValueError:
            lim = 100
        rows = self.s.q("SELECT * FROM safety_events" + (" WHERE " + " AND ".join(where) if where else "") +
                        " ORDER BY id DESC LIMIT ?", *args, lim)
        for r in rows:
            r["detail"] = json.loads(r["detail"]) if r["detail"] else None
        return {"events": rows}

    # ---------------- kill switch ----------------
    def stop_state(self, project):
        """{stopped, scope, reason, set_at}; '*' wins over the project's own row."""
        r = self.s.one("SELECT scope, reason, set_by, set_at FROM safety_stops WHERE scope = '*' OR lower(scope) = lower(?)"
                       " ORDER BY scope = '*' DESC LIMIT 1", str(project or ""))
        return {"stopped": True, "scope": r["scope"], "reason": r["reason"], "set_at": r["set_at"]} if r else {"stopped": False}

    def project_settings(self, project):
        exact = self.be.project(project)
        if exact or not project:
            return exact
        matches = self.s.q("SELECT * FROM projects WHERE lower(name) = lower(?) LIMIT 2", project)
        if len(matches) > 1:
            raise SafetyError(409, "project name is ambiguous: use its registered spelling")
        return self.be.shape_project(matches[0]) if matches else None

    def set_stop(self, who, b):
        scope = str(b.get("scope") or "").strip()
        stopped = b.get("stopped")
        if not isinstance(stopped, bool):
            raise SafetyError(400, "stopped must be true or false")
        if not scope:
            raise SafetyError(400, "scope is required: '*' for everything or a project name")
        if scope != "*":
            p = self.s.one("SELECT name FROM projects WHERE lower(name) = lower(?)", scope)
            if not p:
                raise SafetyError(404, "no such project (register it with PUT /projects/NAME, or stop everything with '*')")
            scope = p["name"]
        reason = one_line(b.get("reason"), 300) or None
        by = "admin" if who["role"] == "admin" else f"chief:{who.get('bot')}"
        with self.s.tx():
            if stopped:
                self.s.run("INSERT INTO safety_stops(scope, reason, set_by, set_at) VALUES(?,?,?,?) ON CONFLICT(scope) DO UPDATE"
                           " SET reason = excluded.reason, set_by = excluded.set_by, set_at = excluded.set_at", scope, reason, by, now())
            else:
                self.s.run("DELETE FROM safety_stops WHERE scope = ?", scope)
            self.log("stop" if stopped else "resume", None if scope == "*" else scope, None,
                     {"scope": scope, "by": by, "reason": reason})
        return self.overview(who)

    def publish_refusal(self, t):
        """For publish-check: the reason a push is refused right now, or None. Read live, right before the push."""
        st = self.stop_state(t["project"])
        if not st["stopped"]:
            return None
        self.log("publish_refused", t["project"], t["id"], {"scope": st["scope"]})
        return ("the safety kill switch is on for " + ("everything" if st["scope"] == "*" else f"project {st['scope']}") +
                (f" ({st['reason']})" if st["reason"] else "") + "; the push waits until `swarmctl safety resume`")

    # ---------------- overview ----------------
    def overview(self, who=None):
        held = self.s.q("SELECT * FROM safety_requests WHERE state = 'held' ORDER BY created_at DESC LIMIT 50")
        held = [r for r in (self.settle(r) for r in held) if r["state"] == "held"]
        projects = self.s.q("SELECT * FROM projects ORDER BY name")
        stops = self.s.q("SELECT scope, reason, set_by, set_at FROM safety_stops ORDER BY scope = '*' DESC, scope")
        return {"stopped_all": any(s["scope"] == "*" for s in stops), "stops": stops,
                "held": [{k: r[k] for k in ("id", "task_id", "project", "kind", "count", "what", "card_id", "created_at")} for r in held],
                "projects": [{"name": p["name"], "tier": tier_of(p), "tier_set": p.get("tier"), "caps": caps_for(p)} for p in projects],
                "default": {"tier": "client", "caps": TIER_CAPS["client"]}}

    # ---------------- the gate ----------------
    def clean_request(self, b):
        kind = b.get("kind")
        if kind not in KINDS:
            raise SafetyError(400, "kind must be send, publish or data")
        count = b.get("count")
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_COUNT:
            raise SafetyError(400, "count must be a whole number of at least 1")
        raw = b.get("what")
        if not isinstance(raw, str) or not raw.isprintable():
            raise SafetyError(400, "what must be one plain line")
        what = " ".join(raw.split())
        if not what:
            raise SafetyError(400, "what is required: one plain line on what this does")
        if len(what) > 300:
            raise SafetyError(400, "what must be at most 300 characters")
        if self.be.secret_hit(what):
            raise SafetyError(400, "what looks like it contains a secret value; not stored")
        rid = fingerprint(kind, count, what)
        if b.get("rid") is not None and b["rid"] != rid:
            raise SafetyError(400, "rid does not match the declaration (kind, count, what)")
        return kind, count, what, rid

    def gate(self, task, b):
        """One declaration from the task's live claim (the route checked it). Returns the answer for the CLI."""
        kind, count, what, rid = self.clean_request(b)
        allow_hold = b.get("allow_hold") is not False
        t = task
        with self.s.tx():
            stop = self.stop_state(t["project"])
            if stop["stopped"]:
                # The kill switch wins over everything, including a request released earlier.
                self.log("gate_stopped", t["project"], t["id"], {"kind": kind, "count": count, "what": what, "scope": stop["scope"]})
                return {"decision": "stopped", "kind": kind, "count": count, "reason": stop["reason"], "rid": rid,
                        "message": "Stopped: " + ("all sends and publishes are switched off" if stop["scope"] == "*" else
                                                  "sends and publishes are switched off for this project") +
                                   ". Do not do it. Finish without it and say so in REPORT.md."}
            prior = self.s.one("SELECT * FROM safety_requests WHERE task_id = ? AND rid = ?", t["id"], rid)
            declaration = (kind, count, what)
            if prior and (prior["kind"], prior["count"], prior["what"]) != declaration:
                raise SafetyError(409, "stored request does not match the declaration")
            if not prior:
                legacy = self.s.one("SELECT * FROM safety_requests WHERE task_id = ? AND rid = ?",
                                    t["id"], legacy_fingerprint(*declaration))
                if legacy and (legacy["kind"], legacy["count"], legacy["what"]) == declaration:
                    prior = legacy
            if not prior:
                proj = self.project_settings(t["project"])
                tier, cap = tier_of(proj), caps_for(proj)[kind]
                used = self.s.one("SELECT coalesce(sum(count), 0) AS n FROM safety_requests WHERE task_id = ? AND kind = ?"
                                  " AND state IN ('allowed','released')", t["id"], kind)["n"]
                state = "allowed" if within(cap, used, count) else "held"
                if state == "held" and not allow_hold:
                    self.log("gate_denied", t["project"], t["id"],
                             {"kind": kind, "count": count, "cap": cap, "used": used, "tier": tier, "what": what,
                              "reason": "over_cap_no_hold"})
                    return {"decision": "denied", "reason": "over_cap_no_hold", "kind": kind, "count": count,
                            "cap": cap, "used": used, "tier": tier, "rid": rid,
                            "message": "Over this project's cap. Do not do it; no approval card was requested."}
                rowid = "sr" + secrets.token_hex(8)
                self.s.run("INSERT INTO safety_requests(id, task_id, rid, project, owner, kind, count, what, tier, cap, used, state,"
                           " created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rowid, t["id"], rid, t["project"], t["owner"], kind,
                           count, what, tier, cap, used, state, now())
                self.log("gate_" + state, t["project"], t["id"],
                         {"request": rowid, "kind": kind, "count": count, "cap": cap, "used": used, "tier": tier, "what": what})
                if state == "held":
                    self.file_card(self.row(rowid), t)
            elif allow_hold and prior["state"] == "held" and not prior["card_id"]:
                self.file_card(prior, t)   # the first card failed to file: try again, so someone is asked
                prior = self.row(prior["id"])
        r = self.settle(prior or self.row(rowid))
        if prior:
            self.log("gate_repeat", t["project"], t["id"], {"request": r["id"], "state": r["state"]})
        replay = bool(prior and prior["told_at"] and r["state"] in ("allowed", "released"))
        if r["state"] in ("allowed", "released"):
            self.s.run("UPDATE safety_requests SET told_at = ? WHERE id = ? AND told_at IS NULL", now(), r["id"])
        return dict(self.answer(r, replay), rid=rid)

    def row(self, rid):
        return self.s.one("SELECT * FROM safety_requests WHERE id = ?", rid)

    def answer(self, r, replay=False):
        decision = "allowed" if r["state"] == "released" else r["state"]
        msg = {"allowed": ("Released by the human. Go ahead, exactly as declared." if r["state"] == "released"
                           else "Within the cap. Go ahead, exactly as declared."),
               "held": (f"Over this project's cap ({r['tier']} tier), so the human decides on one review card ({r['card_id']}). "
                        "Do not do it yet. End blocked with the question \"The human decides on the held action (safety card "
                        f"{r['card_id']}).\"; when you are resumed, run the same outbound check again."),
               "denied": "Denied. Do not do it. Finish without it and say in REPORT.md what was not done and why."}[decision]
        if replay:
            msg = "Already allowed for this same declaration. If you already did it, do not do it again; a new batch needs its own check."
        out = {"decision": decision, "request": r["id"], "rid": r["rid"], "kind": r["kind"], "count": r["count"], "cap": r["cap"],
               "used": r["used"], "tier": r["tier"], "card": r["card_id"], "reason": r["reason"], "message": msg}
        if replay:
            out["replay"] = True
        return out

    # ---------------- the human's card ----------------
    def file_card(self, r, t):
        """ONE review card for a held request, filed as the task's owner bot (the kit has no system filer) so the human's
        answer reaches the bot that resumes the task. The card's content hash is kept: only a decision on the card exactly as
        filed (same hash, first revision) counts, so an edit by the bot before the human decides denies it."""
        action = KIND_TEXT[r["kind"]](r["count"])
        project = r["project"] if r["project"] and PROJECT_RE.match(r["project"]) else NO_PROJECT
        bot = (r["owner"] or "safety")[:80]
        title = one_line(r["what"], 81)
        if len(title) > 80:
            title = title[:79].rstrip() + "…"
        body = {"project": project, "bot": bot, "key": f"safety:{r['id']}", "type": "decision",
                "title": title,
                "ask": one_line(f"An agent (task {r['task_id']}) wants to {action}: {r['what']}. This is over the {r['tier']} "
                                f"cap ({r['cap'] if r['cap'] is not None else 'none'} per task; {r['used']} used). Let it go ahead once?", 4000),
                "body": ("Only your approve on this card releases it (with no option, or the option \"" + ALLOW_OPTION + "\"). "
                         "Reject, request changes, \"" + KEEP_OPTION + "\", an approve with edited text or a decision by anyone else "
                         "denies it (an edit asks the agent to declare the revised action and file it again). "
                         "Approvals of other cards never release it."),
                "recommendation": KEEP_OPTION,
                "options": [{"label": ALLOW_OPTION, "reason": "The agent may do it once, exactly as described."},
                            {"label": KEEP_OPTION, "reason": "The task finishes without it.", "suggested": True}],
                "requester": f"task {r['task_id']} (owner {bot})",
                "original_ask": one_line(f"outbound check --kind {r['kind']} --count {r['count']} --what \"{r['what']}\"", 2000),
                "serves": one_line(f"{project}: safety limits", 200)}
        try:
            _, out = self.be.review.upsert({"role": "admin", "bot": None}, body)
        except Exception as e:  # the request stays held (fail closed); the ledger says why
            self.log("card_failed", r["project"], r["task_id"], {"request": r["id"], "error": str(e)[:200]})
            return
        item = out["item"]
        self.s.run("UPDATE safety_requests SET card_id = ?, card_hash = ? WHERE id = ?", item["id"], item["content_hash"], r["id"])
        self.log("card_filed", r["project"], r["task_id"], {"request": r["id"], "card": item["id"]})

    def settle(self, r):
        """A held request whose card was decided becomes released (the human's explicit approve on that exact card) or
        denied (anything else). Returns the current row."""
        if r["state"] != "held" or not r["card_id"]:
            return r
        c = self.s.one("SELECT id, key, status, decision FROM review_items WHERE id = ?", r["card_id"])
        if c and c["status"] == "open":
            return r
        d = json.loads(c["decision"]) if c and c["decision"] else {}
        allow = bool(c and c["key"] == f"safety:{r['id']}" and c["status"] == "approved" and d.get("by") == "admin"
                     and d.get("content_hash") == r["card_hash"] and d.get("revision") == 1
                     and d.get("option") in (None, ALLOW_OPTION) and not d.get("edited_text"))
        state = "released" if allow else "denied"
        why = "the human approved it" if allow else (
            "the card was " + (c["status"].replace("_", " ") if c else "removed") +
            ("" if not c or c["status"] != "approved" else
             " with edited text; the agent must declare the revised action and get it approved as filed"
             if d.get("edited_text") else " but not as an explicit release by the human"))
        n = self.s.run("UPDATE safety_requests SET state = ?, reason = ?, decided_at = ? WHERE id = ? AND state = 'held'",
                       state, why, now(), r["id"]).rowcount
        if n:
            self.log("human_released" if allow else "human_denied", r["project"], r["task_id"],
                     {"request": r["id"], "card": r["card_id"], "by": d.get("by")})
        return self.row(r["id"])

    # ---------------- self-test ----------------
    def selftest(self):
        """Trip each guard against temporary rows, then roll them all back. Returns {ok, checks}."""
        checks = []

        def check(name, ok):
            checks.append({"check": name, "ok": bool(ok)})

        class Rollback(Exception):
            pass

        probe = "selftest-" + secrets.token_hex(4)
        try:
            with self.s.tx():
                check("unknown project is client tier", tier_of(None) == "client" and caps_for(None) == TIER_CAPS["client"])
                check("client cap holds a second person", within(1, 0, 1) and not within(1, 1, 1))
                check("per-project override applies", caps_for({"tier": "own", "safety_caps": '{"send": 2}'})["send"] == 2)
                check("publish on client is always held", not within(TIER_CAPS["client"]["publish"], 0, 1))
                self.s.run("INSERT INTO safety_stops(scope, reason, set_by, set_at) VALUES(?, 'self-test', 'selftest', ?)", probe, now())
                check("kill switch row is read", self.stop_state(probe)["stopped"])
                check("kill switch refuses the push", self.publish_refusal({"project": probe, "id": probe}) is not None)
                check("claims skip a stopped project", "safety_stops" in CLAIM_FILTER)
                self.log("selftest_probe", probe)
                try:
                    self.s.run("UPDATE safety_events SET kind = 'x' WHERE project = ?", probe)
                    check("ledger is append-only", False)
                except Exception:
                    check("ledger is append-only", True)
                raise Rollback()
        except Rollback:
            pass
        ok = all(c["ok"] for c in checks)
        self.log("selftest", None, None, {"ok": ok, "failed": [c["check"] for c in checks if not c["ok"]]})
        return {"ok": ok, "checks": checks}
