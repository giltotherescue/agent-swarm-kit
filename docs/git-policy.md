# Git policy: submodule pins are never auto-committed

The stock kit worker never commits leftover work: it publishes only the commits the agent made itself, and warns
about uncommitted files. The only places the kit commits for someone are the project-log export folders: the
backend's weekly export (`git_commit` in `server/swarm_backend.py`) and `swarmctl log export --dir DIR --git`
(`git_commit` in `server/swarmctl`). Both go through `commit_leftover` in `server/swarm_gitlink.py`, which never
stages submodule gitlinks, and both always pass `allow_gitlink=False`; no task setting changes that. git's own
output is captured; the CLI prints only the redacted skip note, and on a failure a redacted error and exit code 1.

`commit_leftover` works in a copy of the index. It runs `git add -A`, then unstages every staged entry whose index
mode is 160000 on either side (added, modified, deleted), found from `git diff --cached --raw -z`, so it does not
depend on `.gitmodules`. The pin stays modified in the worktree. If only pins remain, no commit is made. The
caller's real index is replaced only after a successful commit, so any failure leaves it exactly as it was.
The commit is made with plumbing (`git write-tree` from that index, `git commit-tree`, then `git update-ref HEAD`
as a compare-and-swap on the old HEAD), so repository hooks (pre-commit, post-commit, reference-transaction and the
rest) never run for it: a hook cannot stage the skipped pin, and a slow hook cannot time out after HEAD moved. If HEAD
moved meanwhile, nothing is published and HEAD and the index are left as they are.

It fails closed (raises, commits nothing, leaves the index alone) when:

- a pin was replaced by a directory of files (`engine` becomes `engine/new.txt`): unstaging the pin would unstage
  those files too, so commit that change explicitly;
- a pin and an ordinary file or symlink share a path (the pin `engine` replaced by a staged file `engine`, or the
  other way round): resetting it would silently unstage the file, so commit that change explicitly;
- unstaging changed any other staged path, or a gitlink is still staged on the re-scan right before the commit;
- any git command fails or runs longer than 60 seconds. Its stderr is redacted in full first and only then cut to
  the last 300 characters.

The scan forces `--ignore-submodules=none` (a `diff.ignoreSubmodules=all` or `submodule.<name>.ignore=all` cannot
hide a pin), reads raw filename bytes and uses literal pathspecs.

## Redaction

Every gitlink field (path, old sha, new sha) and every log or error line that names one is redacted at its source
and again in the backend, on the full value before it is cut: the secret patterns in `config/secret-patterns.txt`
become `[redacted]`, and key=value secrets (agent-control's rule: a key containing API_KEY, TOKEN, SECRET, PASSWORD
or PASSWD, then `=` or `:`) become `KEY=[redacted]`. A value whose redacted form does not fit its limit (200
characters for a path, 12 for a sha) becomes `[redacted]` whole. A token-shaped path never gets a notice rejected.

## Reporting a skip

A worker (or other caller) that skips pins reports them on `POST /tasks/ID/finish` as
`gitlink_skipped: [{path, old, new}]` (at most 200 entries) and `gitlink_skipped_count` (the true total). The
stock worker forwards these only if its collector supplies them, sanitized first. The backend sanitizes again, then:

- stores the list and the count on the task (`gitlink_skipped`, `gitlink_skipped_count` in `GET /tasks/ID`). An
  explicit observation replaces the earlier one, including on a resumed claim (waiting, answer, finish): a list
  replaces it, and an explicit `[]` clears the list, the count and the note. Omitting `gitlink_skipped` keeps what
  was stored and puts its note into the current report, also when the resumed run uploaded a fresh REPORT.md just
  before finishing. A replayed finish of the same claim changes nothing;
- adds a `publish` event;
- keeps exactly one note ("gitlink pin not committed") in the task's stored REPORT.md, creating it if the run left
  none, on success and on publish failures alike. The note sits between `<!-- swarm:gitlink-skip-note -->` and
  `<!-- /swarm:gitlink-skip-note -->`; a later observation replaces it (or removes it, and removes a report that
  held only the note). Only a generated block identifies it: each marker alone on its own line, start before end
  (or, for notes written before the end marker existed, the start marker line followed by the one generated note
  line). A marker quoted inline or in backticks, the note's wording in prose, or a start marker with no end marker
  is report text and is never removed;
- adds `gitlink_skipped` (at most 10 entries) and `gitlink_skipped_count` (the true total) to finish notices, on the
  bus and on the legacy webhook. A bus notice also gets a `WARNING:` line ahead of the report excerpt.

## Intentional pin bumps

Commit an intentional submodule pin bump explicitly, in a commit the agent (or you) makes; published commits are
never filtered.

`swarmctl enqueue --allow-gitlink` stores `allow_gitlink: true` on the task. The API takes a JSON boolean, 0/1, or
the strings true/false/1/0/yes/no (any case): `true`, `1`, `"true"`, `"1"` and `"yes"` opt in, `false`, `0`,
`"false"`, `"0"`, `"no"` and `""` do not, and anything else is refused with a 400. A follow-up inherits the parent's
value only when it omits the field; an explicit value, JSON `false` included, overrides it. An explicit JSON `null`
is refused with a 400, on a new task and on a follow-up. It is
metadata for a worker that auto-commits on a task's behalf; the stock kit has no such worker, so the flag does not by
itself commit anything. `AGENT_ALLOW_GITLINK=1` is read only by callers of `commit_leftover` that pass no explicit
setting; the stock export passes `False`.

## Test base variable

For a project listed in `SWARM_TASK_BASE_ENV` (default `clozy=CLOZY_TEST_BASE`; format `project=NAME,project2=NAME2`; set it empty to turn this off), the runner puts `NAME=origin/<PR base>` in the task's environment, so test scripts can narrow to changed files. The branch is the task's `--base`, else its parent's base, else `origin/main`. A name that is not a plain branch name falls back to `origin/main`. A variable already set in `agent.env` is not replaced. A target PR's live base is only known at publish time, so it is not used.

## GitHub credentials in a task

By default a task has no GitHub credentials, and the host sign-in is never used. `agent-exec run` starts every task with
`GH_CONFIG_DIR` pointing at an explicit empty folder (`.task-context/gh-empty` in the work folder, emptied at each start; an
unset or empty value would make `gh` fall back to `~/.config/gh`), no `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN` or
`GITHUB_ENTERPRISE_TOKEN` (even if `agent.env` sets one), and an empty credential helper for github.com. The runner publishes;
the task does not push.

**Needs a separate OS user.** That strip only hides the sign-in from a task running as a different user. On the single-user
Mac worker (`docs/macos-worker.md`, publisher signed in at `~/.config/gh`) or any worker where `agent` is also the publisher, a
task can read the saved login directly, so no isolation is possible there: do not use single-user mode with a login you
mind sharing. On Linux the login lives under `/var/lib/swarm-runner`, readable by `swarm-runner` only.

The only exception is a per-owner token map. In the root-owned `/etc/agent-swarm/agent.env` (Linux; `~/.config/agent-swarm/agent.env`
on the Mac worker) set

```
SWARM_GH_OWNER_BUNDLES=acme=gh-acme-worker,other-org=gh-other-worker
```

(`GitHub owner=secrets bundle name`, case-insensitive owner). The runner passes the task's own repo (from its task record, never
the work folder's `origin`, which a task can change) only for tasks that are neither `untrusted` nor `report-only`. If that repo's
owner is in the map, `agent-exec` runs the task through `with-secrets --only GH_TOKEN BUNDLE --`, so the task gets `GH_TOKEN`
and nothing else from that bundle. Untrusted tasks, report-only tasks, unmapped owners, tasks with no repo, or no map at all stay
fully stripped. `GH_CONFIG_DIR` stays an empty folder in every case.

The bundle is an ordinary runtime bundle (see [secrets](secrets.md)) that must contain `GH_TOKEN`. **Make it a read-only
fine-grained token** (contents: read, limited to that owner's repos): the publisher still does every push and PR, so a task
needs no write access, and a write-capable token would let a task bypass the publisher's checks. The kit cannot check the
token's scope. **Honest limit:** runtime bundles are synced into one cache owned by the shared `agent` user, so any task on that
worker can run `with-secrets BUNDLE` and read the token, mapped owner or not. The map decides what a task gets by default, not who
can read the bundle. If that matters, give the mapped owner its own worker.

If a configured bundle is not synced on the worker or has no `GH_TOKEN`, the task does not start; the error names the bundle,
never a value. The kit never prints, logs or writes the token to a file. Before turning this on for an existing install: add the
bundle to `runtime-bundles`, run `swarm-sync-secrets`, check with `with-secrets --check NAME`, then set the map. Remove the line
to return to no credentials.
