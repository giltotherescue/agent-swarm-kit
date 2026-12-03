# Event-driven wakes

A worker used to find new work only on its next poll (every `SWARM_POLL_SECONDS`, 20 by default). Now it waits on the
backend instead and claims the moment something may be claimable.

- `GET /worker/wake?after=N&wait=S` (worker token) returns as soon as the backend's wake counter differs from `N`, when a
  queued task's later start comes due, or after `S` seconds (at most 25). The worker then calls `/worker/claim` as before.
- The counter moves when a task is queued or re-queued (new task, answer, follow-up, `next`, check-back, reaper) and when a
  task finishes (a task that needs it may start now). An answer to a waiting task (from its bot, or from the Waiting on you
  list) re-queues it, so the work resumes right away.
- Polls stay as the fallback. A backend without wakes (its `/health` has no `wake` feature) or any wake error means the
  worker sleeps for the poll interval, exactly as before. Set `SWARM_WAKE=0` on the worker to turn wakes off.
- The counter lives in memory. A backend restart changes it, which wakes every waiting worker once.

Not ported from agent-control: GitHub webhooks as a wake source and a separate wake for messages to a running task
(messages still arrive with the next heartbeat, within about 30 seconds).
