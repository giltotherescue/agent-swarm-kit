# The worker card

Every worker run ends with the same standing rules: [`server/worker-card.md`](../server/worker-card.md). Its first
line names its version ("Worker card v1"). The brief sets the goal; the card sets the limits the brief cannot lift.

The card has five parts:

- **How to work.** Aim high, own the outcome, prove "done" with evidence, say plainly what you could not check.
- **When to stop and ask.** Irreversible steps, anything outside the task's rights, two readings of the brief that lead to
  different results, or another task's files.
- **Hard rules.** No secrets in output, no sign-ups or spending, no force-push, merge or deploy, nothing sent outside
  without the human's yes, `outbound check` before any send or production change.
- **Other tasks on this project.** Stay on your own branch, read and post promises with `task-siblings`
  ([siblings.md](siblings.md)).
- **The finish contract.** The publishing rule for this task, the REPORT.md headings and AGENT_STATUS (`done`,
  `blocked`, `next`, or `next` with `check-back: 15m ...`).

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
- The worker log records which card and overlay each run got: `worker card v1, project overlay site`.
- `python3 server/swarm_worker.py --print-prompt PROJECT` prints the rendered card for a project.
- Bump the version on the card's first line when a rule's meaning changes.
