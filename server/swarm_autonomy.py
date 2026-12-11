"""Earned autonomy (docs/earned-autonomy.md): trust levels per project and decision kind, a cheap signals ledger, a nightly
learning pass, layered rules and one outcome goal per project. A small port of agent-control's earned autonomy.

  levels    Ask (card, wait), Tell (do it, then an FYI card with an undo), Silent (do it, log only). No row = Ask.
            spend, public_send and direction are never raised by the server; only the human sets them.
  ledger    one row per signal, written in the same transaction as the human's review decision (kind, outcome, card id; never
            the comment text), plus tasks the human starts and "they said" notes from bots (kind and counts only).
  evidence  clean approvals by the human since the kind's level last changed (risk-weighted: copy 6, design 8, merge 10,
            twice that for Tell -> Silent), at least 80% of that kind's answers, and no reject or undo in 30 days.
  nightly   GET /autonomy/P/nightly-input (signals past the rowid watermark, the note, eligible kinds) and
            POST /autonomy/P/nightly (the rewritten note, rules, proposals, the watermark it read through).
  cards     keys starting with `autonomy:` are the server's (bots and admin cannot file them). Approving a freedom card moves a
            kind up only from the level the card named; approving a goal card confirms exactly the version it named.
Standard library only.
"""
import hashlib
import json
import re
import secrets
import time
from datetime import date, datetime, timezone

from swarm_siblings import allows_project_context

KINDS = ("copy", "design", "merge", "spend", "public_send", "direction")
LEVELS = ("ask", "tell", "silent")
LEVEL_LABEL = {"ask": "Ask", "tell": "Tell", "silent": "Silent"}
NEVER_RAISE = ("spend", "public_send", "direction")
CLEAN_NEEDED = {"copy": 6, "design": 8, "merge": 10}
CLEAN_RATE = 0.8
EVIDENCE_DAYS = 60
REVERT_DAYS = 30
DAY = 86400
OUTCOMES = ("approved", "edited", "changes", "rejected", "undone", "acknowledged")
CLEAN = ("approved",)
CHANGED = ("edited", "changes", "rejected", "undone")
SAID = {"approve": "approved", "changes": "changes", "reject": "rejected"}
NOTE_MAX_LINES = 15
NOTE_LINE_MAX = 160
BRIEF_MAX_LINES = 15
CORE = "core"
CORE_MAX = 15
SET_MAX = 12
RULE_TEXT_MAX = 200
EXAMPLE_MAX = 160
SIGNALS_MAX = 80
NOTES_PER_DAY = 20
RESERVED_PREFIX = "autonomy:"
PROMOTE_PREFIX = "autonomy:promote:"
GOAL_PREFIX = "autonomy:goal:"
SERVER_BOT = "autonomy"
RULES_FILE = "rules.md"
PROJECT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
SCOPE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}:[a-z0-9][a-z0-9_.-]{0,40}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,79}$")
LINK_RE = re.compile(r"https?://|www\.", re.I)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TYPE_KIND = {"pr": "merge", "copy": "copy", "creative": "public_send", "social_post": "public_send"}
# kind:<kind> tags a task gets from words in its title or brief (rules scoped to that kind then load for it)
KIND_WORDS = (("spend", r"\b(spend|budget|invoice|purchase|subscription|ad spend)\b"),
              ("public_send", r"\b(newsletter|publish|tweet|announce|press release|outreach|customer[- ]facing)\b"),
              ("merge", r"\b(merge|pull request|deploy)\b"),
              ("design", r"\b(design|layout|mockup|logo|styling)\b"),
              ("copy", r"\b(copy|headline|wording|tagline|subject line)\b"))
LEVEL_RULE = ("Before anything that needs the human's yes, use its kind's level. Ask: stop and ask (AGENT_STATUS blocked). "
              "Tell: do it, then add 'Tell: KIND: what you did. Undo: how to undo it.' to REPORT.md; the owner bot files an FYI "
              "card with that undo. Silent: do it and say so in REPORT.md.")
RULES_POINTER = f"Project rules for this job are in .task-context/{RULES_FILE}: read them before starting."
YES_FREEDOM = "Yes: each kind listed moves up one level. Any reject or undo moves it back down one level."


def now():
    return int(time.time())


def one_line(s):
    return " ".join(str(s or "").split())


def norm(s):
    return one_line(s).lower()


SHINGLE = 6


def shingles(text):
    """Every run of six words (lower case, punctuation dropped): any shared run counts as copying the human's words."""
    w = re.findall(r"[a-z0-9']+", str(text or "").lower())
    return {" ".join(w[i:i + SHINGLE]) for i in range(len(w) - SHINGLE + 1)}


def classify(item):
    """The decision kind of a review card: the filer's `kind`, else from its type; anything unclear is direction (strictest)."""
    k = item.get("kind")
    if k in KINDS:
        return k
    return TYPE_KIND.get(item.get("type"), "direction")


def scope_tags(v):
    raw = v if isinstance(v, list) else str(v or "").replace(",", " ").split() if isinstance(v, str) else []
    out = []
    for x in raw:
        x = str(x or "").strip().lower()
        if SCOPE_RE.match(x) and x not in out:
            out.append(x)
    return out[:8]


def rule_id(project, scope, rtype, text):
    return "r" + hashlib.sha256(f"{project}\n{scope}\n{rtype}\n{norm(text).rstrip('.!?;:,')}".encode()).hexdigest()[:16]


class AutonomyError(Exception):
    def __init__(self, status, message, **extra):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra


class Autonomy:
    def __init__(self, be):
        self.be = be
        self.s = be.s

    # ---------------- access ----------------
    def project(self, who, project, admin_only=False, readers=("admin", "chief", "bot")):
        """The project name a call may use. Admin and chief: any valid name. A bot: only projects it is bound to (404)."""
        if not isinstance(project, str) or not PROJECT_RE.match(project):
            raise AutonomyError(400, "project must be a project name (letters, numbers, . _ -)")
        if admin_only and who["role"] != "admin":
            raise AutonomyError(403, "only the human (admin token) can do that")
        if who["role"] not in readers:
            raise AutonomyError(403, "this token cannot do that")
        if who["role"] == "bot" and not any(p["name"] == project for p in self.be.bound_projects(who["bot"])):
            raise AutonomyError(404, "no such project")
        return project

    # ---------------- levels and evidence ----------------
    def level_rows(self, project):
        return {r["kind"]: r for r in self.s.q("SELECT * FROM autonomy_levels WHERE project = ?", project) if r["kind"] in KINDS}

    def track(self, project, t=None):
        """Per kind: level, evidence and whether a step up is due (the server decides; the nightly pass only proposes)."""
        t = t or now()
        rows = self.level_rows(project)
        answers = self.s.q("SELECT l.id, l.kind, l.outcome, l.created_at FROM autonomy_ledger l WHERE l.project = ? AND l.source = 'verdict'"
                           " AND l.actor = 'human' AND l.created_at > ? AND l.outcome != 'acknowledged'"
                           " AND (l.outcome != 'approved' OR NOT EXISTS (SELECT 1 FROM review_items r WHERE r.id = l.item_id AND r.tell = 1))"
                           " ORDER BY l.id DESC LIMIT 2000",
                           project, t - EVIDENCE_DAYS * DAY)
        out = []
        for kind in KINDS:
            row = rows.get(kind) or {}
            level = row.get("level") if row.get("level") in LEVELS else "ask"
            since = int(row.get("since") or 0)
            mine = [a for a in answers if a["kind"] == kind]
            fresh = [a for a in mine if a["id"] > since]
            clean = sum(a["outcome"] in CLEAN for a in fresh)
            changed = sum(a["outcome"] in CHANGED for a in fresh)
            recent_no = sum(a["outcome"] in ("rejected", "undone") and a["created_at"] > t - REVERT_DAYS * DAY for a in mine)
            locked = kind in NEVER_RAISE
            nxt = {"ask": "tell", "tell": "silent"}.get(level)
            needed = None if locked or not nxt else CLEAN_NEEDED[kind] * (2 if level == "tell" else 1)
            due = bool(needed) and recent_no == 0 and clean >= needed and clean / max(1, clean + changed) >= CLEAN_RATE
            if locked:
                why = "Never moves up on its own; only the human sets it."
            elif not nxt:
                why = "Already the most freedom."
            else:
                why = (f"{clean} clean approval(s) since the level last changed, {changed} changed or said no; needs {needed}"
                       + (" and no reject or undo for 30 days" if recent_no else "") + ".")
                if due:
                    why = "Earned a step up: " + why
            out.append({"kind": kind, "level": level, "since": since, "gen": int(row.get("gen") or 0), "set_by": row.get("set_by"), "reason": row.get("reason"),
                        "locked": locked, "next": nxt, "needed": needed, "clean": clean, "changed": changed,
                        "recent_no": recent_no, "due": due, "why": why})
        return out

    def view(self, who, project):
        project = self.project(who, project)
        return {"project": project, "kinds": self.track(project), "note": self.note(project), "goal": self.goal(project)}

    def put_level(self, project, kind, level, set_by, reason, t):
        """Any level write starts the kind's evidence over: `since` is the newest ledger id (an epoch, never a timestamp)."""
        since = self.s.one("SELECT MAX(id) AS m FROM autonomy_ledger")["m"] or 0
        self.s.run("INSERT INTO autonomy_levels(project, kind, level, since, set_by, reason, updated_at) VALUES(?,?,?,?,?,?,?)"
                   " ON CONFLICT(project, kind) DO UPDATE SET level = excluded.level, since = excluded.since, gen = gen + 1,"
                   " set_by = excluded.set_by, reason = excluded.reason, updated_at = excluded.updated_at",
                   project, kind, level, since, set_by, reason, t)

    def set_level(self, who, project, b):
        project = self.project(who, project, admin_only=True)
        kind, level = b.get("kind"), b.get("level")
        if kind not in KINDS:
            raise AutonomyError(400, "kind must be one of " + ", ".join(KINDS))
        if level not in LEVELS:
            raise AutonomyError(400, "level must be ask, tell or silent")
        with self.s.tx():
            self.put_level(project, kind, level, "human", "Set by the human.", now())
        return {"project": project, "kinds": self.track(project)}

    def drop(self, project, kind, reason, t):
        """A reject or undo by the human: one level down (silent -> tell -> ask) and the evidence starts over."""
        cur = (self.level_rows(project).get(kind) or {}).get("level") or "ask"
        self.put_level(project, kind, {"silent": "tell"}.get(cur, "ask"), "auto", reason, t)

    # ---------------- the ledger ----------------
    def ledger_add(self, project, source, actor, t, kind=None, outcome=None, item_id=None, task_id=None, work=None, count=1):
        level = ((self.level_rows(project).get(kind) or {}).get("level") or "ask") if kind else None
        self.s.run("INSERT INTO autonomy_ledger(project, source, kind, outcome, actor, level, item_id, task_id, work, count, created_at)"
                   " VALUES(?,?,?,?,?,?,?,?,?,?,?)", project, source, kind, outcome, actor, level, item_id, task_id, work, count, t)

    def on_decision(self, item, decision, who, t):
        """Called by Review.decide inside its transaction, after the decision is written. Raising rolls the decision back."""
        key = item["key"] or ""
        if key.startswith(PROMOTE_PREFIX) and item["bot"] == SERVER_BOT:
            return self.decide_promotion(item, decision, who, t)
        if key.startswith(GOAL_PREFIX) and item["bot"] == SERVER_BOT:
            return self.decide_goal(item, decision, t)
        if not PROJECT_RE.match(item["project"] or ""):
            return None
        kind = classify(item)
        action = decision["action"]
        if action == "reject":
            outcome = "undone" if item.get("tell") else "rejected"
        elif action == "request_changes":
            outcome = "changes"
        else:
            opts = json.loads(item["options"] or "[]")
            suggested = next((o["label"] for o in opts if o.get("suggested")), None)
            edited = decision.get("edited_text") is not None and str(decision["edited_text"]).strip() != str(item["body"] or "").strip()
            if edited or (decision.get("option") and suggested and decision["option"] != suggested):
                outcome = "edited"
            else:
                outcome = "acknowledged" if item.get("tell") else "approved"
        human = who["role"] == "admin"
        # Only kind, outcome and ids: the human's note and edited text stay on the card, never in the ledger.
        self.ledger_add(item["project"], "verdict", "human" if human else "delegated", t, kind=kind, outcome=outcome, item_id=item["id"])
        if human and outcome in ("rejected", "undone"):
            self.drop(item["project"], kind, "Dropped a level: the human undid a Tell filing." if outcome == "undone"
                      else "Dropped a level: the human rejected a card.", t)
        return None

    def record_start(self, task_id, who, project, work, b):
        """A task the human starts (admin token): the kind of work and its ids, never the brief. Also stores the task's tags."""
        tags = scope_tags(b.get("tags"))
        text = f"{b.get('title') or ''} {str(b.get('prompt') or '')[:4000]}"
        for kind, rx in KIND_WORDS:
            if re.search(rx, text, re.I) and f"kind:{kind}" not in tags:
                tags.append(f"kind:{kind}")
        if tags:
            self.s.run("UPDATE tasks SET tags = ? WHERE id = ?", json.dumps(tags[:12]), task_id)
        if who["role"] == "admin" and project and PROJECT_RE.match(project):
            self.ledger_add(project, "start", "human", now(), task_id=task_id, work=str(work or "code")[:20])

    def post_signal(self, who, project, b):
        """A bot reports what the human said in chat: the kind, approve/changes/reject and a count. No text is stored."""
        project = self.project(who, project)
        if "text" in b or "words" in b:
            raise AutonomyError(400, "notes carry no text: send kind, said (approve, changes or reject), count and an optional ref")
        kind, said = b.get("kind"), b.get("said")
        if kind not in KINDS:
            raise AutonomyError(400, "kind must be one of " + ", ".join(KINDS))
        if said not in SAID:
            raise AutonomyError(400, "said must be approve, changes or reject")
        count = b.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= 20:
            raise AutonomyError(400, "count must be a whole number from 1 to 20")
        ref = b.get("ref")
        if ref is not None and (not isinstance(ref, str) or not ID_RE.match(ref)):
            raise AutonomyError(400, "ref must be an id (a review item or task id)")
        t = now()
        with self.s.tx():
            n = self.s.one("SELECT COUNT(*) AS n FROM autonomy_ledger WHERE project = ? AND source = 'note' AND created_at > ?",
                           project, t - DAY)["n"]
            if n >= NOTES_PER_DAY:
                raise AutonomyError(429, f"at most {NOTES_PER_DAY} notes per project a day")
            self.ledger_add(project, "note", "bot", t, kind=kind, outcome=SAID[said],
                            item_id=ref if ref and ref.startswith("r") else None, task_id=ref if ref and ref.startswith("t") else None,
                            count=count)
        return {"ok": True, "project": project}

    def ledger(self, who, project, qs):
        project = self.project(who, project, readers=("admin", "chief"))
        try:
            lim = max(1, min(int(qs.get("limit") or 100), 1000))
        except ValueError:
            lim = 100
        rows = self.s.q("SELECT * FROM autonomy_ledger WHERE project = ? ORDER BY id DESC LIMIT ?", project, lim)
        return {"project": project, "signals": rows}

    # ---------------- the note ----------------
    def note(self, project):
        r = self.s.one("SELECT * FROM autonomy_notes WHERE project = ?", project)
        return {"lines": json.loads(r["lines"]) if r else [], "version": r["version"] if r else 0,
                "updated_by": r["updated_by"] if r else None, "updated_at": r["updated_at"] if r else None}

    def clean_lines(self, raw, what, most, privacy):
        if raw is None:
            return []
        if isinstance(raw, str):
            raw = raw.splitlines()
        if not isinstance(raw, list):
            raise AutonomyError(400, f"{what} must be a list of lines")
        lines = [one_line(x).lstrip("-* ").strip() for x in raw if isinstance(x, str)]
        lines = [x for x in lines if x]
        if len(lines) > most:
            raise AutonomyError(400, f"{what} holds at most {most} lines")
        for x in lines:
            self.check_text(x, what, NOTE_LINE_MAX, privacy)
        return lines

    def check_text(self, text, what, limit, privacy):
        if len(text) > limit:
            raise AutonomyError(400, f"each {what} line is at most {limit} characters")
        if not text.isprintable():
            raise AutonomyError(400, f"{what} must be plain printable text")
        if LINK_RE.search(text):
            raise AutonomyError(400, f"{what} must be plain words, not links")
        if self.be.secret_hit(text):
            raise AutonomyError(400, f"{what} looks like it contains a secret value; not stored")
        if privacy and shingles(text) & privacy:
            raise AutonomyError(422, f"{what} repeats the human's own review feedback word for word; derive a rule in your own words",
                                code="raw_feedback")

    def feedback_fragments(self, project):
        """Six-word runs of the human's review notes and edited text for this project (90 days). The note, rules and examples
        may not repeat any of them: the nightly pass derives guidance in its own words, it never copies feedback."""
        out = set()
        for r in self.s.q("SELECT decision FROM review_items WHERE project = ? AND decision IS NOT NULL AND decided_at > ?"
                          " ORDER BY decided_at DESC LIMIT 500", project, now() - 90 * DAY):
            try:
                d = json.loads(r["decision"])
            except ValueError:
                continue
            for k in ("note", "edited_text"):
                out |= shingles(d.get(k))
        return out

    def put_note(self, who, project, b):
        """The human edits the note (versioned: an edit based on an older note answers 409 with the current one)."""
        project = self.project(who, project, admin_only=True)
        lines = self.clean_lines(b.get("lines"), "note", NOTE_MAX_LINES, None)
        version = b.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            raise AutonomyError(400, "version is required: the note version you edited (0 for a new note)")
        with self.s.tx():
            self.write_note(project, lines, version, "human")
        return {"project": project, "note": self.note(project)}

    def write_note(self, project, lines, version, by):
        cur = self.note(project)
        if cur["version"] != version:
            raise AutonomyError(409, f"the note changed (version {cur['version']}); read it again", code="stale_note", note=cur)
        self.s.run("INSERT INTO autonomy_notes(project, lines, version, updated_by, updated_at) VALUES(?,?,1,?,?)"
                   " ON CONFLICT(project) DO UPDATE SET lines = excluded.lines, version = autonomy_notes.version + 1,"
                   " updated_by = excluded.updated_by, updated_at = excluded.updated_at",
                   project, json.dumps(lines), by, now())

    # ---------------- rules ----------------
    @staticmethod
    def registry_rule(row):
        row["sources"] = json.loads(row["sources"] or "[]")
        return dict(row, owner="human" if row["set_by"] == "human" else "nightly-autonomy",
                    source_project=row["project"], source_scope=row["scope"])

    def rules(self, project, scopes=None, states=("active",)):
        rows = [r for r in self.s.q("SELECT * FROM autonomy_rules WHERE project = ?", project)
                if r["state"] in states and (scopes is None or r["scope"] in scopes)]
        rows.sort(key=lambda r: (r["set_by"] != "human", -r["hits"], -(r["updated_at"] or 0), r["id"]))
        return [self.registry_rule(row) for row in rows]

    def list_rules(self, who, project, qs):
        project = self.project(who, project)
        states = ("active", "retired") if qs.get("all") == "1" else ("active",)
        rows = self.rules(project, states=states)
        if qs.get("due") == "1":
            today = datetime.now(timezone.utc).date().isoformat()
            rows = [row for row in rows if row["state"] == "active" and row["renewal_date"] and row["renewal_date"] <= today]
        return {"project": project, "rules": rows}

    def add_rule(self, who, project, b):
        """The human adds a rule (set_by human: no nightly pass changes or retires it)."""
        project = self.project(who, project, admin_only=True)
        scope = str(b.get("scope") or CORE).strip().lower()
        rtype = b.get("type") or "rule"
        text = one_line(b.get("text"))
        if scope != CORE and not SCOPE_RE.match(scope):
            raise AutonomyError(400, "scope must be core or a tag like channel:email")
        if rtype not in ("rule", "ban"):
            raise AutonomyError(400, "type must be rule or ban")
        if not text:
            raise AutonomyError(400, "text is required")
        self.check_text(text, "rule", RULE_TEXT_MAX, None)
        renewal = b.get("renewal_date")
        if renewal is not None:
            try:
                if date.fromisoformat(renewal).isoformat() != renewal:
                    raise ValueError
            except (TypeError, ValueError):
                raise AutonomyError(400, "renewal_date must be YYYY-MM-DD or null") from None
        t = now()
        with self.s.tx():
            rid = rule_id(project, scope, rtype, text)
            have = self.s.one("SELECT * FROM autonomy_rules WHERE id = ?", rid)
            n = self.s.one("SELECT COUNT(*) AS n FROM autonomy_rules WHERE project = ? AND scope = ? AND state = 'active' AND id != ?",
                           project, scope, rid)["n"]
            if n >= (CORE_MAX if scope == CORE else SET_MAX):
                raise AutonomyError(409, f"{scope} already holds {n} active rules; retire one first", code="full")
            if have:
                if "renewal_date" not in b:
                    renewal = have["renewal_date"]
                self.s.run("UPDATE autonomy_rules SET state = 'active', set_by = 'human', text = ?, updated_at = ?,"
                           " renewal_date = ? WHERE id = ?", text, t, renewal, rid)
            else:
                self.s.run("INSERT INTO autonomy_rules(id, project, scope, type, text, example, sources, hits, state, set_by,"
                           " created_at, updated_at, renewal_date) VALUES(?,?,?,?,?,NULL,'[]',1,'active','human',?,?,?)",
                           rid, project, scope, rtype, text, t, t, renewal)
        return {"rule": self.rule(rid)}

    def rule(self, rid):
        r = self.s.one("SELECT * FROM autonomy_rules WHERE id = ?", rid)
        return self.registry_rule(r) if r else None

    def set_rule_state(self, who, project, rid, b):
        """The human retires or restores a rule. It stays that way: the nightly pass never overrides the human's choice."""
        project = self.project(who, project, admin_only=True)
        state = b.get("state")
        if state not in ("active", "retired"):
            raise AutonomyError(400, "state must be active or retired")
        with self.s.tx():
            r = self.s.one("SELECT * FROM autonomy_rules WHERE id = ? AND project = ?", rid, project)
            if not r:
                raise AutonomyError(404, "no such rule")
            if state == "active" and r["state"] != "active":
                n = self.s.one("SELECT COUNT(*) AS n FROM autonomy_rules WHERE project = ? AND scope = ? AND state = 'active'",
                               project, r["scope"])["n"]
                if n >= (CORE_MAX if r["scope"] == CORE else SET_MAX):
                    raise AutonomyError(409, f"{r['scope']} is full; retire one first", code="full")
            self.s.run("UPDATE autonomy_rules SET state = ?, set_by = 'human', updated_at = ? WHERE id = ?", state, now(), rid)
        return {"rule": self.rule(rid)}

    def rules_file(self, project, tags):
        """The text of .task-context/rules.md: core plus the scoped sets matching the task's tags. None when there are none."""
        sets = [CORE] + [t for t in tags if t != CORE]
        rows = self.rules(project, scopes=sets)
        if not rows:
            return None
        out = [f"# Rules for this job (project {project})",
               "Core rules apply to all work here; a scoped set applies because this job carries its tag.",
               f"Follow them. If one blocks the work, say so in REPORT.md. Tags for this job: {', '.join(tags) or 'none'}."]
        for scope in sets:
            mine = [r for r in rows if r["scope"] == scope][:CORE_MAX if scope == CORE else SET_MAX]
            if mine:
                out += ["", "## Core" if scope == CORE else f"## {scope}"]
                out += [("- Never: " if r["type"] == "ban" else "- ") + r["text"] for r in mine]
        return "\n".join(out) + "\n"

    def nightly_rules(self, project, core, scoped, t):
        """Apply a pass's rules: core is rewritten in place (a nightly core rule it leaves out retires); scoped are changes.
        Rules the human set are never touched. Caps keep the best-supported rules."""
        touched = set()

        def upsert(scope, r):
            rid = rule_id(project, scope, "rule", r["text"])
            have = self.s.one("SELECT * FROM autonomy_rules WHERE id = ?", rid)
            if have and have["set_by"] == "human":
                return rid
            src = json.loads(have["sources"]) if have else []
            if r.get("card_id") and r["card_id"] not in src:
                src = (src + [r["card_id"]])[-10:]
            if have:
                self.s.run("UPDATE autonomy_rules SET text = ?, example = COALESCE(?, example), sources = ?, hits = hits + ?,"
                           " state = 'active', updated_at = ? WHERE id = ?", r["text"], r.get("example"), json.dumps(src),
                           max(0, r["signals"]), t, rid)
            else:
                self.s.run("INSERT INTO autonomy_rules(id, project, scope, type, text, example, sources, hits, state, set_by,"
                           " created_at, updated_at) VALUES(?,?,?,'rule',?,?,?,?,'active','nightly',?,?)", rid, project, scope,
                           r["text"], r.get("example"), json.dumps(src), max(1, r["signals"]), t, t)
            return rid
        if core is not None:
            touched.add(CORE)
            keep = [upsert(CORE, r) for r in core]
            for r in self.s.q("SELECT id FROM autonomy_rules WHERE project = ? AND scope = ? AND type = 'rule' AND state = 'active'"
                              " AND set_by = 'nightly'", project, CORE):
                if r["id"] not in keep:
                    self.s.run("UPDATE autonomy_rules SET state = 'retired', updated_at = ? WHERE id = ?", t, r["id"])
        for r in scoped:
            touched.add(r["scope"])
            if r.get("retire"):
                self.s.run("UPDATE autonomy_rules SET state = 'retired', updated_at = ? WHERE id = ? AND set_by = 'nightly'",
                           t, rule_id(project, r["scope"], "rule", r["text"]))
            else:
                upsert(r["scope"], r)
        for scope in touched:
            cap = CORE_MAX if scope == CORE else SET_MAX
            for r in self.rules(project, scopes=[scope])[cap:]:
                if r["set_by"] == "nightly":
                    self.s.run("UPDATE autonomy_rules SET state = 'retired', updated_at = ? WHERE id = ?", t, r["id"])

    # ---------------- claim ----------------
    def claim_extra(self, task):
        """What a worker gets on claim: `autonomy` (levels, note and the brief block, at most 15 lines) and `rules` (the text
        of .task-context/rules.md, or None). Restricted tasks get neither."""
        project = task.get("project")
        if not allows_project_context(task) or not PROJECT_RE.match(project):
            return {"autonomy": None, "rules": None}
        try:
            tags = json.loads(task.get("tags") or "[]")
        except ValueError:
            tags = []
        rules = self.rules_file(project, scope_tags(tags))
        levels = {k["kind"]: k["level"] for k in self.track(project)}
        note = self.note(project)["lines"]
        tail = ["Freedom here: " + ", ".join(f"{k} {LEVEL_LABEL[v]}" for k, v in levels.items()) + ".", LEVEL_RULE]
        if rules:
            tail.append(RULES_POINTER)
        head = "What the human wants for this project (follow it; ask before going against it):"
        room = BRIEF_MAX_LINES - 1 - len(tail)
        body = [f"- {x}" for x in note][:room]
        return {"autonomy": {"levels": levels, "note": note, "brief": "\n".join([head] + body + tail)}, "rules": rules}

    # ---------------- nightly pass ----------------
    def watermark(self, project):
        r = self.s.one("SELECT through FROM autonomy_nightly WHERE project = ?", project)
        return r["through"] if r else 0

    def nightly_input(self, who, project):
        project = self.project(who, project, readers=("admin", "chief"))
        through = self.watermark(project)
        # Delegated answers are not the human's taste and are passed over; bot notes are marked unverified.
        rows = self.s.q("SELECT id, created_at, source, kind, outcome, actor, work, count, item_id, task_id FROM autonomy_ledger"
                        " WHERE project = ? AND id > ? AND actor != 'delegated' ORDER BY id LIMIT ?", project, through, SIGNALS_MAX + 1)
        more = len(rows) > SIGNALS_MAX
        rows = rows[:SIGNALS_MAX]
        top = self.s.one("SELECT MAX(id) AS m FROM autonomy_ledger WHERE project = ?", project)["m"] or 0
        upto = rows[-1]["id"] if more else max(through, top)
        kinds = self.track(project)
        return {"project": project, "through": upto, "watermark": through, "more": more, "signals": rows,
                "note": self.note(project), "levels": [{k: x[k] for k in ("kind", "level", "next", "due", "locked", "why")} for x in kinds],
                "eligible": [x["kind"] for x in kinds if x["due"]],
                "rules": [{k: r[k] for k in ("id", "scope", "type", "text", "hits", "set_by")} for r in self.rules(project)],
                "limits": {"note_lines": NOTE_MAX_LINES, "line_chars": NOTE_LINE_MAX, "core": CORE_MAX, "per_set": SET_MAX}}

    def clean_rule_list(self, raw, what, scoped, privacy, project):
        if raw is None:
            return None if not scoped else []
        if not isinstance(raw, list) or len(raw) > (60 if scoped else CORE_MAX):
            raise AutonomyError(400, f"{what} must be a list of at most {60 if scoped else CORE_MAX}")
        out = []
        for i, x in enumerate(raw):
            if not isinstance(x, dict) or not one_line(x.get("text")):
                raise AutonomyError(400, f"{what}[{i}] needs text")
            r = {"text": one_line(x["text"]), "signals": x["signals"] if isinstance(x.get("signals"), int) and
                 not isinstance(x.get("signals"), bool) and 0 <= x["signals"] <= 100 else 0}
            self.check_text(r["text"], what, RULE_TEXT_MAX, privacy)
            if x.get("example") is not None:
                r["example"] = one_line(x["example"])
                self.check_text(r["example"], what + " example", EXAMPLE_MAX, privacy)
            if x.get("card_id") is not None:
                if not isinstance(x["card_id"], str) or not self.s.one("SELECT 1 FROM review_items WHERE id = ? AND project = ?",
                                                                        x["card_id"], project):
                    raise AutonomyError(400, f"{what}[{i}].card_id must be a review item of this project")
                r["card_id"] = x["card_id"]
            if scoped:
                scope = str(x.get("scope") or "").lower()
                if not SCOPE_RE.match(scope):
                    raise AutonomyError(400, f"{what}[{i}].scope must be a tag like channel:email")
                r["scope"], r["retire"] = scope, x.get("retire") is True
            out.append(r)
        return out

    def apply_nightly(self, who, project, b):
        """Apply one nightly pass. Refused (409 stale, nothing written, the stored watermark held) when it was built from inputs
        older than the stored watermark, or from an older note than the stored one (the human's edit wins)."""
        project = self.project(who, project, readers=("admin", "chief"))
        through, version = b.get("through"), b.get("note_version")
        for k, v in (("through", through), ("note_version", version)):
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                raise AutonomyError(400, f"{k} is required: the value nightly-input returned")
        privacy = self.feedback_fragments(project)
        lines = self.clean_lines(b["note"], "note", NOTE_MAX_LINES, privacy) if "note" in b else None
        core = self.clean_rule_list(b.get("core"), "core", False, privacy, project)
        scoped = self.clean_rule_list(b.get("scoped"), "scoped", True, privacy, project)
        asked = b.get("proposals") or []
        if not isinstance(asked, list) or len(asked) > len(KINDS):
            raise AutonomyError(400, "proposals must be a list of {kind, evidence}")
        summary = one_line(b.get("summary"))[:300] or None
        t = now()
        with self.s.tx():
            stored = self.watermark(project)
            if through < stored:
                raise AutonomyError(409, f"this pass read through signal {through}, older than the stored watermark {stored};"
                                         " nothing applied. Read nightly-input again.", code="stale", watermark=stored)
            top = self.s.one("SELECT MAX(id) AS m FROM autonomy_ledger WHERE project = ?", project)["m"] or 0
            if through > top:
                raise AutonomyError(400, f"through must be at most {top}, the newest signal for this project")
            self.write_note(project, self.note(project)["lines"] if lines is None else lines, version, "nightly")
            self.nightly_rules(project, core, scoped, t)
            self.s.run("INSERT INTO autonomy_nightly(project, through, applied_at, summary) VALUES(?,?,?,?)"
                       " ON CONFLICT(project) DO UPDATE SET through = excluded.through, applied_at = excluded.applied_at,"
                       " summary = excluded.summary", project, through, t, summary)
            record = {k["kind"]: k for k in self.track(project, t)}
            steps, ignored = [], []
            for p in asked:
                k = record.get(p.get("kind") if isinstance(p, dict) else None)
                if not k or not k["due"] or any(s["kind"] == k["kind"] for s in steps):
                    ignored.append(p.get("kind") if isinstance(p, dict) else None)
                    continue
                ev = one_line(p.get("evidence"))[:300]
                try:
                    self.check_text(ev, "evidence", 300, privacy)
                except AutonomyError:
                    ev = ""
                steps.append({"kind": k["kind"], "from": k["level"], "to": k["next"], "since": k["since"], "gen": k["gen"],
                              "evidence": ev or f"{k['kind']}: {k['why']}"})
            card = self.file_promotion(project, steps, t) if steps else None
        return {"ok": True, "project": project, "through": through, "note": self.note(project),
                "proposed": [s["kind"] for s in steps], "ignored": ignored, "card": card}

    # ---------------- server cards ----------------
    def file_card(self, project, key, title, ask, body, data, t):
        """File a server card (bot `autonomy`, reserved key)."""
        iid = "r" + secrets.token_hex(8)
        self.s.run("INSERT INTO review_items(id, project, bot, key, type, title, ask, body, recommendation, options, links,"
                   " requester, original_ask, serves, status, revision, created_at, updated_at, kind, autonomy)"
                   " VALUES(?,?,?,?,'decision',?,?,?,NULL,'[]','[]',?,?,?,'open',1,?,?,'direction',?)",
                   iid, project, SERVER_BOT, key, title[:200], ask[:4000], body, "earned autonomy (server)",
                   "Let agents work more on their own as they learn what the human wants.", f"{project}: agent freedom",
                   t, t, json.dumps(data))
        return iid

    def file_promotion(self, project, steps, t):
        prefix = f"{PROMOTE_PREFIX}{project}:"
        open_card = self.s.one("SELECT id FROM review_items WHERE project = ? AND bot = ? AND substr(key, 1, ?) = ?"
                               " AND status = 'open' LIMIT 1", project, SERVER_BOT, len(prefix), prefix)
        if open_card:
            return open_card["id"]
        kinds = ", ".join(s["kind"] for s in steps)
        body = "\n".join(f"- {s['kind']}: {LEVEL_LABEL[s['from']]} -> {LEVEL_LABEL[s['to']]}. {s['evidence']}" for s in steps)
        key = prefix + time.strftime("%Y%m%d", time.gmtime(t)) + ":" + secrets.token_hex(8)
        return self.file_card(project, key, f"More freedom on {project}: {kinds}",
                              f"Let agents on {project} handle {kinds} with more freedom? Approve as filed to move each one level up; "
                              "reject or request changes to keep them where they are (the evidence starts over).",
                              body + "\n\n" + YES_FREEDOM, {"steps": [{k: s[k] for k in ("kind", "from", "to", "since", "gen")} for s in steps]}, t)

    def decide_promotion(self, item, decision, who, t):
        if who["role"] != "admin":
            raise AutonomyError(403, "only the human (admin token) answers a freedom card")
        steps = (json.loads(item.get("autonomy") or "{}") or {}).get("steps") or []
        project = item["project"]
        applied, skipped = [], []
        record = {k["kind"]: k for k in self.track(project, t)}
        for s in steps:
            if s.get("kind") not in KINDS or s["kind"] in NEVER_RAISE:
                continue
            k = record[s["kind"]]
            if decision["action"] != "approve":
                self.put_level(project, s["kind"], k["level"], "human", "The human said not yet to more freedom.", t)
                continue
            if decision.get("edited_text"):
                skipped.append(s["kind"])
                continue
            # Only from the level and evidence epoch the card named, and only while the step is still earned.
            # `gen` counts every level write, so any change in between (even there and back) makes the card stale.
            same = k["level"] == s.get("from") and k["since"] == s.get("since") and k["gen"] == s.get("gen")
            if same and k["due"] and k["next"] == s.get("to"):
                self.put_level(project, s["kind"], s["to"], "human", "The human approved a freedom card.", t)
                applied.append(s["kind"])
            else:
                skipped.append(s["kind"])
        if decision["action"] == "approve":
            decision = dict(decision, applied=applied, not_applied=skipped)
            self.s.run("UPDATE review_items SET decision = ? WHERE id = ?", json.dumps(decision), item["id"])
        return decision

    # ---------------- outcome goal ----------------
    def goal(self, project):
        r = self.s.one("SELECT * FROM autonomy_goals WHERE project = ?", project)
        if not r:
            return None
        cur, target = r["current"], r["target"]
        r["confirmed"] = bool(r["confirmed"])
        r["percent"] = None if cur is None or not target else max(0, min(100, round(cur / target * 100)))
        return r

    def get_goal(self, who, project):
        project = self.project(who, project)
        return {"project": project, "goal": self.goal(project)}

    def put_goal(self, who, project, b):
        """A bot (or the human) drafts or updates the goal. A changed statement, metric, target or date is a new version and
        needs the human's yes again; a new current value alone keeps the confirmation. `ask: true` files the sign-off card."""
        project = self.project(who, project)
        v = {}
        for k, lim in (("statement", 300), ("metric", 80)):
            v[k] = one_line(b.get(k))
            if not v[k] or len(v[k]) > lim:
                raise AutonomyError(400, f"{k} is required (at most {lim} characters)")
            self.check_text(v[k], k, lim, None)
        for k in ("target", "current"):
            x = b.get(k)
            if (x is not None or k == "target") and (not isinstance(x, (int, float)) or isinstance(x, bool) or x != x):
                raise AutonomyError(400, f"{k} must be a number")
            v[k] = x
        v["target_date"] = str(b.get("target_date") or "")
        if not DATE_RE.match(v["target_date"]):
            raise AutonomyError(400, "target_date must be YYYY-MM-DD")
        by = "admin" if who["role"] == "admin" else who["bot"]
        t = now()
        card = None
        with self.s.tx():
            old = self.goal(project)
            if old and b.get("version") is not None and b["version"] != old["version"]:
                raise AutonomyError(409, "the goal changed since that version", code="stale", goal=old)
            same = old and all(old[k] == v[k] for k in ("statement", "metric", "target", "target_date"))
            if old and old["confirmed"] and not same and who["role"] == "bot":
                raise AutonomyError(403, "the human confirmed this goal; only the human or the Chief of Staff can revise it")
            if not old:
                self.s.run("INSERT INTO autonomy_goals(project, statement, metric, target, target_date, current, current_at, version,"
                           " confirmed, updated_at, updated_by) VALUES(?,?,?,?,?,?,?,1,0,?,?)", project, v["statement"], v["metric"],
                           v["target"], v["target_date"], v["current"], t if v["current"] is not None else None, t, by)
            elif same:
                if v["current"] is not None:
                    self.s.run("UPDATE autonomy_goals SET current = ?, current_at = ?, updated_at = ?, updated_by = ? WHERE project = ?",
                               v["current"], t, t, by, project)
            else:
                self.s.run("UPDATE autonomy_goals SET statement = ?, metric = ?, target = ?, target_date = ?, current = COALESCE(?, current),"
                           " version = version + 1, confirmed = 0, confirmed_at = NULL, confirmed_by = NULL, updated_at = ?, updated_by = ?"
                           " WHERE project = ?", v["statement"], v["metric"], v["target"], v["target_date"], v["current"], t, by, project)
            g = self.goal(project)
            if b.get("ask") is True and not g["confirmed"]:
                key = f"{GOAL_PREFIX}{project}:v{g['version']}"
                have = self.s.one("SELECT id FROM review_items WHERE project = ? AND bot = ? AND key = ?", project, SERVER_BOT, key)
                card = have["id"] if have else self.file_card(
                    project, key, f"Goal for {project}: {g['statement']}",
                    f"Is this the goal for {project}? {g['statement']} Measured by {g['metric']}: {g['target']:g} by {g['target_date']}.",
                    f"Drafted by {by}. Approve to confirm this exact version; any later change to it needs a new yes.",
                    {"goal_version": g["version"]}, t)
        return {"project": project, "goal": self.goal(project), **({"card": card} if card else {})}

    def confirm_goal(self, who, project, b):
        project = self.project(who, project, readers=("admin", "chief"))
        version = b.get("version")
        if not isinstance(version, int) or isinstance(version, bool):
            raise AutonomyError(400, "version is required: the goal version you confirm")
        by = "admin" if who["role"] == "admin" else f"chief:{who['bot']}"
        with self.s.tx():
            if not self.s.run("UPDATE autonomy_goals SET confirmed = 1, confirmed_at = ?, confirmed_by = ? WHERE project = ? AND version = ?",
                              now(), by, project, version).rowcount:
                raise AutonomyError(409, "no goal at that version (it changed); read it again", code="stale", goal=self.goal(project))
        return {"project": project, "goal": self.goal(project)}

    def decide_goal(self, item, decision, t):
        version = (json.loads(item.get("autonomy") or "{}") or {}).get("goal_version")
        if decision["action"] == "approve" and isinstance(version, int):
            ok = False
            if not decision.get("edited_text"):
                ok = self.s.run("UPDATE autonomy_goals SET confirmed = 1, confirmed_at = ?, confirmed_by = ? WHERE project = ? AND version = ?",
                                t, decision.get("by"), item["project"], version).rowcount
            decision = dict(decision, applied=bool(ok))
            self.s.run("UPDATE review_items SET decision = ? WHERE id = ?", json.dumps(decision), item["id"])
        return decision
