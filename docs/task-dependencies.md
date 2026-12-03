# Task dependencies and check-backs

Two small gates on the queue. Nothing has to wake a gated task by hand: the worker takes it as soon as the gate opens.

## Needs: a task that waits on other tasks

```sh
swarmctl enqueue brief.md -p site --owner site-bot --needs t2026...-aaaaaa,t2026...-bbbbbb
```

- Up to 10 task ids (`needs` on `POST /tasks`). Each must exist in the same project and be one you can read. Needs never
  change after enqueue, so no loop can form.
- The task stays `queued` until every needed task is `done`.
- A needed task that **fails** fails the waiting task too ("Did not start: needed task X failed."), and its owner is told.
  A needed task that is **cancelled** or missing cancels the waiting task quietly. A needed task that is **waiting** on a
  question keeps it waiting.
- Task reads show `blocked_on: [{id, title, state}]` instead of the raw list; `swarmctl list` shows
  `[waiting on <title> and N more]`. A prerequisite with another owner or project shows only as "another task".
  The task's "queued" event records only how many tasks it waits on, never their ids.

## Check-backs: "look at this again in N minutes"

- **A task asks for one itself.** AGENT_STATUS `next` with a second line `check-back: 15m <what to check>` (also
  `check back in 2h`; a unit is required; 1 minute to 24 hours). The same task is queued again after that delay and
  resumes in the same folder and session. No worker slot is held while it waits.
- **At enqueue.** `swarmctl enqueue --after-minutes 30` (`run_after_minutes`, up to 7 days).
- Shown as `check_back_at` on task reads and `[checks back at 15:40]` in `swarmctl list`.
- Each check-back is another claim. A task may check back until it has been claimed 12 times (or its `max_attempts`, if
  higher); then it waits for its owner like any task that hits its attempt cap.
- A follow-up that answers a waiting task in place cannot add needs or a later start.

## Not included

- No editing dependencies after enqueue, no dependency graph view, no "any of" conditions.
- agent-control can follow a failed prerequisite to its replacement task; the kit has no replacement link, so a failed
  prerequisite always fails the waiter. Queue a new task with the new needs instead.
