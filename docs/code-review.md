# Code review

Every pull request (PR) that gets reviewed is reviewed by the **other model family**: code Claude wrote gets a Codex
review, and code Codex wrote gets a Claude review. Different models miss different things. Each bot runs this loop
itself: it queues the review, fixes what blocks, and ships under its own standing rules, without waiting for you to
chase each PR.

This page is the kit's port of the review policy the owner approved on 2026-11-25 (agent-control has the same rules).
The pieces are `swarmctl review`, `swarmctl review-tier`, the two prompts in `templates/` (`review-prompt.md`,
`review-recheck-prompt.md`), the policy module `server/swarm_codereview.py`, and a few lines in the worker.

## Who reviews

| Wrote it | Reviews it |
| --- | --- |
| Claude (opus, sonnet) | Codex, `SWARM_REVIEW_CODEX_MODEL` (ordinary) or `SWARM_REVIEW_CODEX_HIGH_MODEL` (high risk) |
| Codex (any model) | Claude, `SWARM_REVIEW_CLAUDE_MODEL` (default `opus`) |

Pass the task that wrote the PR and `swarmctl` picks for you:

```bash
swarmctl review -r you/app --pr-number 12 --dev-task TASK_ID --owner app-bot
```

It uses the provider that actually ran last on that task, so if a usage-limit fallback switched families mid-task, the
family that did **not** write the final commit reviews. `--author-provider claude|codex` works when there is no task;
`-P` and `-m` still override everything. The model settings live in `/etc/agent-swarm/swarm.env` on the worker (and in
the bot's environment for `swarmctl`). Out of the box both Codex settings are `default`; set the high-risk one to your
strongest Codex model.

The author family is recorded on the review's marker. A recheck keeps the same independent reviewer, `-P` naming the
author's family is refused, a worker refuses to run a marked review on the author's family, and a usage limit on a
marked review does not fall back to the other family (`SWARM_FALLBACK_PROVIDER`); it finishes as a normal limit and is
retried later.

PR review tasks do not inherit the parent task's workspace, session, report, artifacts, or work bundle. A recheck
starts in a fresh workspace and model session on each claim, even if an older worker saved inherited context on the
recheck itself. It gets the original must-fix brief and owner answers, not a saved next-step note. This keeps the worker from feeding one reviewer's
conclusions into another review. Explicit attachments and messages to the review task are unchanged.

## Risk tiers

| Tier | What | Review | Rounds (cap) |
| --- | --- | --- | --- |
| **high** | anything that can touch auth or security, deletion or retention, money or entitlements, or production data. That includes backup and restore scripts, billing webhooks, migrations, and agent skills or linters that can publish, charge, delete, or grant access. | full, opposite family, high-risk model. Green CI does not skip it. | 3 |
| **ordinary** | ordinary UI, copy and application code | light: one opposite-family pass, no loop | 2 |
| **none** | typo, changelog, comment-only or docs-only changes that cannot publish, charge, delete or change access | not required when CI is green. A bot may still ask for a light review if it is unsure. | 2 if asked |

The tier comes from the changed paths: path words such as `auth`, `session`, `billing`, `stripe`, `webhook`,
`migrations`, `delete`, `retention`, `backup`, `restore`, `deploy` or `publish`, plus `*.sql`. A prose file (`.md`,
`.txt`, changelog) is never high on its words alone, except a skill (`SKILL.md`, or under `skills/`), because a skill is
something an agent runs; a skill about charging, access, admin or customers is high. Operational text is never
docs-only, whatever its extension: dependency lists (`requirements*.txt`, `constraints*.txt`), skills, files under
`prompts/`, `templates/`, or `.github/`, and agent instructions (`AGENTS.md`, `CLAUDE.md`) are at least ordinary by
default. The comment-only shortcut does not apply to operational paths: a Markdown heading can be part of a prompt.

- **Check before you queue:** `gh pr diff 12 --name-only | swarmctl review-tier --author-provider claude` prints the
  tier, the reason, the cap and the reviewer. `none` with green CI means you can skip the review.
- **Override:** `swarmctl review --risk high` (or `ordinary`) when you know better than the paths. A high-risk path
  cannot be overridden down to `none`.
- **Add your own high-risk paths:** `SWARM_REVIEW_HIGH_RISK_PATHS=infra/*,ops/**` (comma-separated globs) on the worker.
- When you do not pass `--risk`, the worker sets the tier from the PR's diff on the host before the review runs, and
  writes it at the end of the report under "Review policy".

## What blocks a PR

A finding is **must fix** only when it is security or auth, data loss or corruption (including a failed deletion of
data that should have been removed), wrong behavior on a common path, money or entitlements, or red CI. Judge the
impact, not the mechanism: a race, retry or interleaving still blocks if a plausible real-world trigger can leak data,
lose or corrupt data, take or grant money or access, skip auth, or break a common user or operator action. A blocking
finding names that trigger in one or two sentences.

Apart from base and CI checks, a new blocker must be introduced or materially worsened by the PR. Skip style, naming and
preference nits. Keep substantive non-blocking issues as **follow-ups**; they do not start another fix round. Report a
repeated pattern once with representative locations.

The reviewer writes them under two headings in REPORT.md, `## Must-fix findings` and `## Follow-up findings`, each item
with a `path:line`.

## Rounds and rechecks

One full review per PR. After fixes, queue a recheck of that review:

```bash
swarmctl review --recheck REVIEW_TASK_ID --owner app-bot
```

The recheck gets only the earlier must-fix items. It verifies each one, keeps every unresolved blocker, and does not
reopen a fixed one without evidence of a regression. New findings still have to meet the blocking bar to fail the PR.
Both reviews use the PR's actual target branch; a wrong base or unrelated commits
from another branch block the PR. If the base cannot be checked, say so under Risks checked rather than assuming `main`.
A recheck may not raise new edge cases, races or hardening as blockers when they have no
realistic blocking impact; a race or retry with a plausible real-world trigger that meets the bar (a normal payment
retry that now charges twice) is still must fix, with the trigger named. `swarmctl` refuses a
recheck when the next round would pass the cap, and when the earlier review is not done or its report has no
`## Must-fix findings` section (the result is unavailable; re-run it). When the earlier review had no must-fix items,
`swarmctl` says "Ship it" only if the report is an explicit pass (every `## Must-fix findings` section is exactly
`- None`, the first line is exactly `Verdict: PASS`, there is no second verdict, and the report does not contradict the
pass), the PR is open, not a draft, and GitHub reports it mergeable with its branch rules satisfied
(merge state `CLEAN` or `HAS_HOOKS`, no changes requested or review still required), the reviewed commit is still the
PR's head, and CI on it passed with at least one check that actually succeeded (all skipped or neutral is not a pass;
pending or failing is a no). It asks `gh pr view`. Otherwise it says why and gives no ship advice.
Saved reports with the old prose format remain readable but no longer qualify for ship advice. Run a new review rather
than editing a saved report to qualify.

A recheck uses the earlier review's project, repository and PR; passing a different one is an error. It inherits the
earlier review's restrictions: untrusted input stays untrusted, and a review queued without `--followup-issue` gives a
recheck that keeps its residuals in the report. A projectless review cannot pass on its publishing opt-in. A project bot
cannot recheck a projectless review; it can queue a fresh review in its own project instead.

## When the cap is hit

Ordinary PRs get two rounds (the first review plus one recheck). High-risk PRs get three. At the cap the bot does one
of two things:

- **ship** with the residual non-blocking items recorded (in the review report, or on the follow-up issue below when
  opted in), only once a review with no
  must-fix items covers the PR's current head and CI is green, or
- **retire** the PR and close it with the reason written on it.

It files a Waiting on you item only if the choice between shipping and retiring truly needs you. Parked is not a resting
state, and a cap hit is not a reason to ask you by default. If a review task past the cap reaches the worker anyway, the
worker finishes it as done without running a model and says why; no Waiting on you item is created.

## Where follow-ups go

The review session has no GitHub access, so with the opt-in below the **worker** files follow-ups on the host after the
review finishes: it creates an issue in the same repo titled `PR #N review follow-ups: <first item>`, or comments on
an existing open follow-up issue under the same GitHub account. It does not create a label or post a separate comment
on the PR. The issue link is at the end of the review report under "Review policy". If `gh` fails, the report says so
and the follow-ups are still in the report; file the issue by hand.

Filing the issue sends model-written text verbatim with the worker's GitHub credentials, so it is off by default and
happens only when the caller opts in with `swarmctl review --followup-issue`. Without it the residuals stay in the
report. A recheck in the same named project keeps an opted-in parent's choice (pass `--no-followup-issue` to drop it)
and never adds one. A generic task follow-up is off by default and requires a fresh opt-in. The
opt-in is stored on the task (`review_followups`), not read from the prompt, so text a recheck quotes from an earlier
report cannot turn it on; a task without it does not publish. `--followup-issue` is refused with `--extra`, because the
reviewer could quote that context into the issue. The worker never files for a task queued with untrusted input,
because the report may quote a private ticket or email.

Before sending, the worker scans the follow-ups for secrets. If it cannot load usable patterns (`config/secret-patterns.txt`
or `SWARM_SECRET_PATTERNS_FILE`), it keeps the follow-ups in the report. It declares one `publish` to the outbound gate
([safety.md](safety.md)) with the task's live claim, naming the repo, PR, item count and a digest of the exact items. The
worker sends only on a fresh `allowed` answer. A replay confirms an earlier authorization, not a successful GitHub write,
so the worker reports uncertainty and does not send again. If the publish would exceed the project's cap (including
the default `client` cap of 0), the gate denies it without creating an approval card: the review won't wait for one.
The kill switch, a lost claim or a gate error also keep the items in the report. Upgrade the backend before the worker;
older backends may still create a card. A fine-grained token needs **Issues: read and write** on the repository for this.

If a bot will really do the work later, it may also queue a follow-up task on the same branch. Do not leave residuals
only in a review report, and do not put them on the Waiting on you list unless you have to decide something.

## Older reviews

A review queued without `swarmctl review` (a raw `POST /tasks` with `kind: review`) has no policy marker: the worker
runs it as before, with only the path:line format check.
