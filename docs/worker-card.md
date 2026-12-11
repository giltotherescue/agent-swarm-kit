# The worker card

Every worker run ends with the same standing rules: [`server/worker-card.md`](../server/worker-card.md). Its first
line names its version ("Worker card v2"). The brief sets the goal; the card sets the limits the brief cannot lift.

The card has six parts:

- **How to work.** Aim high, own the outcome, prove "done" with evidence, say plainly what you could not check.
- **When to stop and ask.** Irreversible steps, anything outside the task's rights, two readings of the brief that lead to
  different results, or another task's files.
- **Hard rules.** No secrets in output, no sign-ups or spending, no force-push, merge or deploy, nothing sent outside
  without the human's yes, `outbound check` before any send or production change.
- **Other tasks on this project.** Stay on your own branch, read and post promises with `task-siblings`
  ([siblings.md](siblings.md)).
- **Records and messages.** Read `.task-context/messages.md` between steps, post milestones with `task-update progress`,
  and use `check-back: 15m ...` to look at something again later.
- **The finish contract.** The publishing rule for this task, the REPORT.md headings, the human-readable artifact
  (below) and AGENT_STATUS (`done`, `blocked`, `next`, or `next` with `check-back: 15m ...`).

## The worker writes its own artifact

Intended behavior (card v2): the worker that finishes a task writes the simple, human-digestible result itself, in
`artifacts/`. A small result is a short page in plain words with a picture or diagram where it helps; a big deliverable
is a clickable, self-contained HTML report or micro-site (`artifacts/index.html`). When several tasks feed one result,
the coordinator queues one more task, a report-writer worker, that reads their reports and writes the single rollup
artifact. Coordinators link artifacts and never relay raw REPORT.md text to the human; the review queue card links the
artifact too ([review-queue.md](review-queue.md#link-the-artifact-not-the-report)).

Today only the card asks for it. The engine side (serving `artifacts/index.html` from the backend, the report-writer
task template and the card link) is ported from agent-control later.

The worker skips Git LFS pointers in `artifacts/` and lists them in `ARTIFACTS-NOTE.txt`. A pointer is a reference,
not the media itself. Fetch the real file in an authorized checkout before collecting it again. Other artifacts
and the task report are still uploaded. Check the complete bytes being uploaded, not just the opening line,
so files that quote a pointer are not skipped.

## Files on resume

The worker rebuilds `.task-context/attachments/` and `.task-context/parent/` from the current inbox on each
launch, including when a follow-up reuses a folder. Copy anything you intend to keep into your work or artifacts;
the generated copies are replaced. The worker stops preparation if it cannot refresh these folders safely,
rather than starting with old files. It does not follow symlinks or delete nested directories there.

## Shared job guidance

The worker attaches one short [job skill](../skills/README.md) by explicit task kind, both at launch and on resume.
It does not infer a skill from the brief, install tools or grant permissions. Project overlays and the worker card
still supply the rules the task must follow.

## Project overlays

A project can add its own hard rules: put them in `server/projects/<name>.md`. The worker picks the overlay by the
task's project first, then by the repo name without its owner (`acme/site` → `site.md`). Names are lowercased; no file
means no overlay. The overlay is placed between the card and the finish contract.

[`server/projects/example.md`](../server/projects/example.md) shows the shape with fictional rules. Keep overlays short:
a worker reads them on every run. Put the project's tier, repo, voice rules and test command there; keep secrets out.

To keep overlays outside the kit checkout, set `SWARM_PROJECT_OVERLAYS=/path/to/projects` in the worker's environment.
`SWARM_WORKER_CARD` points at a different card the same way.

## Checks

- A missing card fails the prompt build, so a run never starts without its finish contract.
- The worker log records which card and overlay each run got: `worker card v2, project overlay site`.
- `python3 server/swarm_worker.py --print-prompt PROJECT` prints the rendered card for a project.
- Bump the version on the card's first line when a rule's meaning changes.
