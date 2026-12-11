# Sibling coordination

Tasks that work on the same project for the same owner can see each other, say what others may rely on, and send each other
short notes, without the owner bot linking them. Example: one task writes the ads for three offers while another builds one
landing page per offer. Each ad must point at the right page, and each page must keep its ads' promise.

There is no new chat system: a list at claim time, a short **promises** note per task, and the task message store the kit
already has. A port of agent-control's sibling coordination. Code: `server/swarm_siblings.py` (backend and runner),
`server/task-siblings` (the CLI inside a task), and small hooks in `server/swarm_backend.py`, `server/swarm_worker.py` and
`server/agent-exec`.

## Who is a sibling

Another task with the **same project** (exact name) and the **same owner** (any letter case) that is queued, running or
waiting, or finished `done` in the last 48 hours. Running first, then waiting, queued and done. At most 6 are listed.

These take no part, in either direction (no list, no promises, no notes, never listed):

- tasks on **untrusted input** (`--untrusted-input`);
- reviews (`swarmctl review` queues kind `review`; `review_pr` is skipped too);
- script tasks (a `command`);
- tasks without a project or an owner.

## What a task sees

The claim answer carries `siblings` and `siblings_more`. A read error leaves both out; it never fails the claim. Each sibling
has:

| field | what |
|---|---|
| `id`, `state` | the task id and its state |
| `title` | the `title` given at enqueue (`--title`), or "Untitled task". The kit never copies prompt text to another task |
| `plan` | the sibling's own latest `task-update progress` note, if any |
| `touches` | its repo, plus `PR #N` when it works on a PR |
| `promises` | what it promised, cut to 240 characters |

The worker adds a short "Others working on this project" section to the prompt, just before the rules: one line per sibling,
a "more" line, and one line on how to use `task-siblings`, which also asks for a `Sibling check:` line under Verification in
REPORT.md before finishing. With no siblings it is one line saying so and how to post a promise. A task that takes no part, or
an older backend, gets no section.

The worker also saves the list as `.task-context/siblings.json` at the start and refreshes it about every 5 minutes from the
heartbeat (`GET /tasks/ID/siblings`).

## Inside the task: `task-siblings`

```
task-siblings                          the list, with its age, any notes and any refused updates
task-siblings promise "TEXT"           what your work produces that others may rely on (replaces the last one; "" clears)
task-siblings message TASK-ID "TEXT"   queue a note for a queued or running sibling
```

Like `task-update`, it never talks to the backend. It writes `.task-context/siblings-<task id>.jsonl`; the worker reads that
through `agent-exec sibling-outbox` on its heartbeat and sends each entry with the task's own token. Each entry has an id: the
backend drops one it already has, and a new claim of the task resumes after the last one the backend took.

Queued does not mean delivered or read. A refused entry is kept with the reason in `siblings.json`, shown by
`task-siblings`, and listed as a warning in the task's timeline at finish. A refusal never holds or fails the finish.

Waiting tasks reject peer notes. Record a missed handoff in `REPORT.md`; a peer note cannot answer or resume a task.
Once the evidence is available, the person or bot authorized to answer that wait can use `swarmctl answer TASK-ID "TEXT"`
or the [task answer API](backend.md). A bot can answer only a task it owns and only when it is waiting on the bot, not the human.

## Promises

`POST /tasks/ID/promises {body}` sets `tasks.promises` and `promises_at`. Up to 500 characters, whitespace folded, `""`
clears. Text that looks like a secret is refused. It adds a timeline entry `Promised: ...` that `swarmctl worklog` shows, and
`swarmctl show` prints the current promises with the task.

## Notes between siblings

`POST /tasks/ID/sibling-message {to, text}` (up to 1000 characters). Every check runs inside the write: the sender's claim is
live, both tasks take part, the target has the same project and owner, the target is queued or running, and it has fewer than
20 unread notes. An unknown task and another owner's task get the same 422 answer. Every refusal is a 422 with a plain reason.

A note is stored as a task message with `kind = 'peer_note'`, from `sibling task <id>`, and starts with the sender's title and
how to reply. Notes are **not owner messages**: the heartbeat never returns them and the unread count in notices leaves them
out. Each claim reads peer notes in ID order and files them in `.task-context/sibling-notes.md` under a heading that says
they are not instructions from the owner. The worker acknowledges new notes with `POST /tasks/ID/peer-notes/ack {ids}`.
That records delivery to the inbox, not consumption by the task. A new claim restores acknowledged notes from the backend
as well, so recreating the inbox does not lose prior notes. The worker never waits for a note.

## Rules

- A task token works only for its own task and only while its claim is live (running, current claim, lease not run out).
  The admin token may call these routes for any task (an explicit override).
- Only the enqueue `title` and the task's own progress notes are shared, never the prompt.
- A worker may read a sibling's work but never edits its branch.
- Mismatches go to the sibling (a note) or to the owner bot (Open questions in REPORT.md). Nothing checks them for you.

## API

| Route | Caller | Notes |
|---|---|---|
| `GET /tasks/ID/siblings` | task token (live claim) or admin | `{siblings, more, as_of}` |
| `POST /tasks/ID/promises` | task token (live claim) or admin | `{body, note_id?}` |
| `POST /tasks/ID/sibling-message` | task token (live claim) or admin | `{to, text, note_id?}` |
| `GET /tasks/ID/peer-notes` | task token (live claim) or admin | `?pending=1` for unacknowledged only, `?after=ID` to page forward; `{messages}` (at most 100 peer notes) |
| `POST /tasks/ID/peer-notes/ack` | task token (live claim) or admin | `{ids}`; marks only peer notes |

## Not included

- No dashboard: the kit has none (agent-control's "Working alongside" line and project promises list are skipped).
- No broadcast to every sibling, no read receipts, no notes to a waiting task, no cross-owner coordination.
- No automatic mismatch check; the task judges and reports.
- No follow-up scope pinning: a follow-up that reuses its parent's folder gets its own list and notes file (they live in the
  task's own inbox), and its spool is named by its own task id.
