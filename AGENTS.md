# Review lessons

- When adding fields to a persisted dedupe key, normalize them before checking for duplicates and keep the old key when the new fields are absent.
- When tightening a payload used by saved routines, test their real payloads without fixture defaults and document the pre-switch steps for existing installations.
- Keep an upsert's live-row lookup and insert-only validation in the same write transaction so both use the state being changed.
- Before porting an agent-control PR, grep the kit for its surface (dashboard, gil-item, re-scope, image keys). The kit has only `swarmctl`, the review queue and the backend; when nothing matches, record the skip in CHANGELOG and do not build a new product.
- When a brief ports an agent-control reviewer or risk-tier change, check for a poller, `pr_high_risk` and a project-policy table first (grep returned none in the kit); port only the reviewer prompt and record the rest in CHANGELOG.
- When a brief names an agent-control surface the kit lacks (for example `run-task`), map it to the kit's equivalent (`agent-exec run`) and say so in CHANGELOG.
- A shared-UID cache is not a per-task credential boundary. Omit credential exceptions unless ineligible tasks cannot read the credentials. Use fresh private directories outside the checkout for launch-only configuration; never recursively clear a path selected by the checkout.
- On macOS a UID switch is not a security-session switch. Before relying on a separate task account to protect publisher credentials, check both the actual task UID and its security session and fail before claiming work if either check fails.
- A startup-only isolation check does not cover a long-running worker. When safety depends on state that can change later (a signed-in account, a security session), re-check it before each claim and drain while it fails.
- The backend's `/worker/claim` stores the `projects` each request sends (absent means `NULL`, "all"). Build every claim body, drain check-ins included, with `claim_body()` so no check-in clears the allowlist.
- A probe parser that treats bad output as "failed" must catch everything parsing can raise: `text=True` decoding raises `UnicodeDecodeError` (a `ValueError`) and `int()` rejects very long digit strings. Bound the length and catch `ValueError` inside the probe.
- Tests that fake `os.getuid()` (for example `run_loop` in `tests/test_macos.py`, which uses 501) must not reach real `pwd` lookups such as `as_agent()`: Linux CI has no such UID. Compute or patch those values before faking the UID.
- The kit has no Web Push or other lock-screen notifications (no subscriptions, sweep, digests or `display_title_auto`). It notifies only bots, through webhooks and the Agent Bus. Push-copy ports from agent-control are skip-and-record in CHANGELOG.
- A dashboard-only agent-control change often has a server half the kit can use (Cmd-K search became `GET /review/items?q=`, the work log panel became `swarmctl worklog`). Port that half and record the UI as skipped.
- When vendoring a skill or prompt from agent-control, read its examples for private projects, people or hosts; replace them with neutral ones and say so in CHANGELOG.
- The worker health guard trips only on the worker's own error text, or on the CLI's stderr when the run died within two minutes. Never feed it the agent's normal output: an agent that mentions "no space left" must not stop the worker.
- Data a heartbeat carries once (progress notes) must be read and sent under `Runner.beat_lock`: the heartbeat thread and `collect()` both beat, and without the lock they send the same notes twice.
- Compare GitHub owner/repo names without case (`Backend.project_repo` in server/swarm_backend.py) and store the project's spelling, so later exact matches agree.
