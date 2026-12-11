# Safety limits: caps, the outbound check and the kill switch

Safety limits cap the damage one agent mistake can do: an email to the whole list, a publish to a live site, or a bulk
change to production data. Normal work goes on as before. You hear only about actions over a cap, as one card in the
[review queue](review-queue.md). A simple port of agent-control's safety limits. Code: `server/swarm_safety.py` (backend),
`server/outbound` (the worker CLI), the runner relay in `server/swarm_worker.py`.

## Tiers

Each project has a tier, set with `swarmctl project set NAME --tier client|own` (or `PUT /projects/NAME {"tier": "own"}`).

| Tier | Meaning |
|---|---|
| `client` | Strict. Anything bulk or live gets your look first. This is the default: a project with no tier, and a task with no known project, are `client` |
| `own` | Flexible. Normal work never trips; only large batches come to you |

`--tier default` (or `"tier": null`) clears it, which means `client`.

## Caps (per task)

| Kind (`--kind`) | Counts | client | own |
|---|---|---|---|
| `send`: emails, posts, messages, DMs | people reached | 1 | 50 |
| `publish`: a live-site or production publish | publishes | 0 (every one comes to you) | no cap |
| `data`: a bulk production data change | records changed | 25 | 500 |

Change a cap for one project with `swarmctl project set NAME --cap send=200` (repeat `--cap` for more kinds; `none` means
no cap, `default` goes back to the tier's). The API takes the whole override: `PUT /projects/NAME {"safety_caps": {"send": 200}}`
(`null` = the tier's caps).

Caps count what the task declared and was allowed (or you released) so far. A held or denied request does not use up the
cap. Reading production needs no check.

## How a worker asks

Every task's rules carry one line: before any send, live publish or bulk production data change, run

    outbound check --kind send --count 120 --what "June update to the trial list"

The CLI writes the request to `.task-context/outbound-<task id>.jsonl`. The runner sends it with the task's live claim on
its next heartbeat (`POST /tasks/ID/outbound`, about 30 seconds) and writes the answer into the task's inbox, where the CLI
waits for it (up to 90 seconds). No key is handed to the task. `outbound --help` explains each answer:

| Answer | Exit | What the agent does |
|---|---|---|
| `allowed` | 0 | Within the cap, or you released it. Do exactly what was declared |
| `held` | 3 | Over the cap. One review card asks you. The agent ends blocked; when resumed it runs the same command again |
| `denied` | 4 | You said no (or the backend refused the check). The agent finishes without it and says so in REPORT.md |
| `stopped` | 4 | The kill switch is on. Same as denied |
| no answer | 5 | The worker has not sent it yet. Do not do it; run it again |

The request id is a fingerprint of the kind, the count and the text of `--what`. Extra spaces are collapsed, but case
matters, and declarations over 300 characters are refused rather than truncated. Running the same command again, also
after a resume on a new claim, reads the same request's answer. A second
check after an allowed answer says `replay`: if you already did it, do not do it again. Each new batch needs its own check.

When upgrading from the case-insensitive version, upgrade the backend and reinstall the worker's `outbound` helper before
re-running checks. Old helper requests fail closed; the new helper can still read old verdicts for exactly matching declarations.

## The card for you

An over-cap `outbound check` files one card in the review queue (`key` `safety:<request id>`, type `decision`, options
"Let it go ahead" and "Keep it stopped"). The kit has no system filer, so the card is filed as the task's owner bot; your
decision reaches that bot like any other, and the bot resumes the task (`swarmctl answer TASK_ID "..."`).
The short title names the action; the ask and original declaration carry the full text and count for the decision.

Some worker actions do not wait for approval. Review follow-up filing sends `allow_hold: false` on its outbound
declaration, so the gate denies a new over-cap declaration without filing a card or spending any allowance.

- Only **your approve** (admin token) on **that card, exactly as filed**, with no option or "Let it go ahead", releases it.
- Reject, request changes, "Keep it stopped", a decision by the Chief of Staff, or a card the bot edited or closed before
  you decided, denies it.
- An approve **with edited text** denies it too: the card covers what was declared, not your edit. The agent must declare
  the revised action with a new `outbound check` and get that card approved as filed.
- Approving any other card never releases a held request: the gate reads only the card it filed.

## Kill switch

    swarmctl safety stop --reason "a send went wrong"            # everything
    swarmctl safety stop --project acme --reason "check the list"  # one project
    swarmctl safety resume [--project acme]
    swarmctl safety status                                       # stops, held requests, each project's tier and caps

Admin or chief only (`PUT /safety/stop {"scope": "*" | "PROJECT", "stopped": true, "reason": "..."}`). A project must be
registered to get its own stop. While a stop covers a project:

- every `outbound check` answers `stopped`, even one released earlier;
- the runner's `publish-check`, read live right before each push, refuses it. The task does not end done: it waits with
  the question "Not pushed yet ...". The work is saved; answer it after you resume and the push goes ahead;
- queued tasks of that project are not claimed. Running tasks keep working; only their sends and pushes wait.

`swarmctl safety resume` deletes the row and everything goes on.

## The safety ledger

Every declaration and its answer (`gate_allowed`, `gate_held`, `gate_denied`, `gate_repeat`, `gate_stopped`), every card filed and your
answer (`card_filed`, `human_released`, `human_denied`), every stop and resume, every push the switch refused, and every
self-test go into `safety_events`. The table is append-only: the database refuses updates and deletes. Read it with
`swarmctl safety ledger [--project P] [--task ID] [--kind K] [--json]` or `GET /safety/ledger`. An auditor that compares
declared sends with what went out would read it by `id`; none is built yet.

## Self-test

`swarmctl safety selftest` (`POST /safety/selftest`) trips each guard against temporary rows and rolls them back: the
default tier, a cap that holds, a per-project override, a client publish, the kill-switch read, the push refusal, the claim
pause and the append-only ledger. It prints each check and exits non-zero if one did not fire. Run it after an update.

## What it does not do

- It is a speed bump, not a wall. A task that ignores the rule, or reaches an API directly with a runtime secret, is not
  stopped by it. The worker never sends anything outside on its own; the ledger is how you catch a send that skipped it.
- No judge task. agent-control first asks a model from the other family to weigh an over-cap request; the kit has no review
  chain for that, so every over-cap request goes straight to your card. A later port can add the judge before the card.
- No `destroy` kind and no review routing; use `data` for deletes.
- No canary deploys or automatic rollback: the kit does not deploy anything, so there is nothing to watch or roll back.
