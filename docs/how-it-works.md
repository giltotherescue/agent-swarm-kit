# How it works, in pictures

The long version of the diagrams in the [README](../README.md#how-it-works-end-to-end):
the first four topics have the short picture, then a step-by-step swimlane; the rest have the short picture only. Orange outlines are the only places
you act, and dashed cards are the "model gets stuck" loop.
For flow charts and states, see [how-it-works-technical.md](how-it-works-technical.md).

## Who does what

![Four columns: you, the Chief of Staff, one project bot per project, and the worker that runs Claude Code or Codex.](images/who-does-what.png)

![Who does what on a normal day, in swimlanes: you decide on the review queue, the project bot queues a task, the worker does it, a draft PR, and the result goes straight back to the bot that asked.](images/who-does-what-steps.png)

You talk to your Grok Bots: a Chief of Staff plus one bot per project. They plan, draft and keep
track. The worker is a rented server that does the long or hard jobs with Claude or Codex, and
sends the result back to the bot that asked.

## A request's journey

![You ask, the bot plans, the worker does it, you review a draft pull request.](images/request-journey.png)

![A request's journey in swimlanes: ask, brief, queue, claim, work, publish, draft PR, notify, check, merge, with a dashed loop for when the model gets stuck.](images/request-journey-steps.png)

You ask your website bot to refresh the pricing page. The bot writes up the job, the worker does it
with Claude or Codex, and the result goes straight back to that same bot. The bot checks it and
sends you one short message with a link. If the worker gets stuck on a question, the bot answers it,
or asks you if only you can decide. More in [results-routing.md](results-routing.md).

## Where decisions land

![Bots file cards on one review queue, you decide there, the answer goes back to the bot that asked, and a weekly goals check sets 1 to 3 goals per project.](images/decisions-and-goals.png)

![Where decisions land in swimlanes: cards are filed during the day, you decide on the review queue, and the answer goes back to the bot or task that asked; the weekly goals check runs once a week.](images/decisions-and-goals-steps.png)

Anything that needs you goes on one "Waiting on you" list or the [review queue](review-queue.md). Once a
day, at a time you pick, the Chief of Staff sends one short nudge only when something new waits on you
(new asks and [delegated calls](delegated-decisions.md) you can overrule). It points you to the list,
where you decide: answer, approve, request changes, reject, snooze or drop. No change means no message.
Once a week the Chief of Staff runs a goals meeting: what each
project got done, and one to three clear goals for next week. Between meetings each project bot
checks its goals daily and stays quiet unless a goal is at risk. More in
[approvals.md](approvals.md) and [goals-and-heartbeat.md](goals-and-heartbeat.md).

## Which tool when

![Four routes: the bot itself, Grok Bot connectors, treg, and the worker.](images/which-tool-when.png)

![Which tool when in swimlanes: the questions a bot weighs (is it code or long, does it use your own account, does it need paid data) and the route each answer leads to; otherwise the bot does it itself.](images/which-tool-when-steps.png)

The swimlane shows the questions a bot weighs for each ask, not a fixed checklist. Grok Bot
connectors for your own accounts. treg for paid data without a subscription, and for some of your
private tools like Search Console and Google Ads. The worker for all coding and anything
long; when a worker task needs one of your tools, it uses an API key from your encrypted secrets. The full guide is
[which-tool-when.md](which-tool-when.md).

## Why it stays cheap

![Before: the chat bot woke for every step. Now workers carry the loop, wakes are instant, and you decide on the review queue.](images/coordinator-before-after.png)

A chat bot that sits in every step (every status check, review round and handoff) spends a turn each time.
The kit moves that work off it: tasks wait on each other and check back on their own, workers wake the
moment work is ready, status comes from `swarmctl` and bus digests, and you decide on the review queue
instead of in chat. The bot wakes only when a message needs it.

## A task's life

![A bot queues a task with a brief, the queue waits until it can start, a worker runs it with Claude Code or Codex, and you get a report or a draft pull request.](images/task-lifecycle.png)

A task can wait on other tasks or start later ([task-dependencies.md](task-dependencies.md)). A worker
claims it the moment it is ready ([event-wakes.md](event-wakes.md)) and runs it with the brief, the
[worker card](worker-card.md), the project's rules and trust levels, and a list of [sibling
tasks](siblings.md). It ends with a report, a draft pull request, a question, or a check-back.

## The review loop

![A bot files a card and you approve, request changes or reject. The bot that asked gets the decision (a webhook bot at once, a poll bot at its next check-in, any bot from its answered list) and answers the task waiting on you, which then picks up again.](images/review-loop.png)

See [review-queue.md](review-queue.md).

## How work ships

![One branch per task, a draft pull request with your CI, an optional report-only second opinion, and you merge.](images/ship-path.png)

Workers never merge or deploy. A second opinion from the other model family is a report-only task
(`swarmctl review`). See [git-policy.md](git-policy.md).

## Trust levels

![Three levels per kind of decision: Ask, Tell and Silent. Every step up needs your yes; an undo or reject drops a level. Spending, public sends and direction move up only when you set them.](images/trust-levels.png)

See [earned-autonomy.md](earned-autonomy.md).

## How the swarm learns

![Signals are recorded as they happen, a nightly pass per project writes a short note and rules, you approve level-ups, and the next task starts with the rules.](images/learning-loop.png)

See [earned-autonomy.md](earned-autonomy.md#the-nightly-pass).

## Guardrails

![Declare first with outbound check, caps by project tier, over the cap the action holds for your yes, and a kill switch for all or one project that pauses new claims, pushes and checks (even under the cap) while running tasks keep working.](images/guardrails.png)

See [safety.md](safety.md).
