# agent-swarm-kit

**A small team of AI helpers that keeps your projects moving while you get on with your day.** You chat
with a few Grok Bots that plan, remember and ask you only what matters. An optional always-on worker
does the long, heavy jobs for them on the Claude and ChatGPT subscriptions you already pay for. You make
decisions in one place, the review queue, instead of in chat.

> **Easiest start:** tell your Grok Bot
> *"Set me up with this repo: https://github.com/giltotherescue/agent-swarm-kit"*.
> It follows [SETUP-WITH-GROKBOT.md](SETUP-WITH-GROKBOT.md) and walks you through every step, one
> plain question at a time.

**Contents:** [What you get](#what-you-get) ·
[Why it stays cheap](#why-it-stays-cheap) ·
[How it works](#how-it-works-end-to-end) ·
[What is not in the box](#what-is-not-in-the-box) ·
[**What you need**](#what-you-need) ·
[Set it up](#set-it-up-with-your-grok-bot-recommended) ·
[Trust model](#trust-model) ·
[What is in the box](#what-is-in-the-box) ·
[Docs](#docs) ·
[The rules](#the-rules-in-one-breath) ·
[Feedback](#send-feedback) ·
[Version](#version)

## What you get

- **A Chief of Staff bot and one bot per project.** Each project bot owns its project end to end: goals,
  people, limits and follow-through. It hands focused jobs to specialists on the worker and gets the
  results back.
- **One review queue for everything that needs you.** Bots file cards (who asked, why, a recommendation).
  Filter decisions, drafts or social posts from `swarmctl rq`. You decide, and the bot that asked gets the answer.
- **A worker that does the heavy lifting (optional).** A server you rent or own runs code changes,
  research and long jobs with Claude Code or Codex, and opens draft pull requests you merge. The worker gives
  each supported job kind a short shared playbook. Code review reports put the verdict on the first line.
  If a file is only a Git LFS reference, the worker lists it as skipped instead of uploading broken media.
- **Trust that grows.** Each kind of decision starts at *Ask*. As you approve work, the swarm proposes
  moving it to *Tell* (do it, then show you with an undo) or *Silent*. You approve every step up.
- **Guardrails.** Per-project caps on sends, live publishes and production data changes, a hold card when
  a task goes over, and a kill switch.
- **A swarm that learns.** Your decisions, recorded cheaply, feed one nightly pass per project that keeps a
  short note and a few rules every new task gets.
- **A weekly goals check and a daily heartbeat.** One to three goals per project each week, and a nudge
  only when something is stuck.
- **Light rules.** Nothing goes outside, nothing is deleted, and no money is spent without your yes.

## Why it stays cheap

<img src="docs/images/coordinator-before-after.png" width="800" alt="Before: the chat bot woke for every step. Now workers carry the loop, wakes are instant, and you decide on the review queue.">

A chat bot is a costly place to run a swarm from: every status check, every review round and every
handoff wakes it and spends a turn. The biggest saving comes from moving you out of the chat. The kit
keeps the chat bot (your coordinator) out of the loop wherever it can:

- **You decide on the review queue, not in chat.** This is the main reason the coordinator gets cheaper.
  Approvals, answers and taste calls happen in one place, and the bot that asked is told directly, with no
  coordinator turn in between. A bot asks you only about money, public sends, direction and taste; it
  decides merges, fixes and small product calls itself.
- **Workers carry the work.** Tasks can wait on other tasks and check back on their own schedule, so no bot
  has to babysit them. A long job runs as a chain of short cycles on the worker. The sibling-note command
  distinguishes a queued note from delivery and points you to the answer route for a waiting task.
- **Instant wakes, not polling.** A worker claims new or answered work the moment it is queued. Bus messages
  wake a bot only when they need a reply; status-only notes wait for a digest.
  A reminder for a task waiting on a bot follows that bot's chosen notice route.
- **Status from the CLI, not from bot turns.** `swarmctl status`, `swarmctl worklog` and the bus digests
  answer "where are we?" without waking anyone.
- **Code reviews focus on what the change breaks.** Reviewers group repeated findings, keep unresolved blockers on
  rechecks, and still check the target branch and CI.
- **The worker writes the result you read.** The worker that finishes a task leaves one simple artifact (a
  short page with pictures, or a clickable HTML report for a big deliverable); the coordinator links it and
  never relays raw reports ([worker card](docs/worker-card.md#the-worker-writes-its-own-artifact)).
- **Messages to you are short.** At most five lines with one link. Besides the queue itself, the most you
  get is one short nudge a day pointing to it, and only when something new waits on you.

The private deployment this kit comes from (agent-control) goes further: its review queue is an
installable app (a PWA for computer or phone) with push notifications, which is the human's main surface
there, and a review-then-ship chain merges and deploys after a passing cross-model review and green CI.
The kit ships the engine behind it: the review queue API and CLI, the bus, wakes, guardrails and trust
levels.

## How it works, end to end

Orange outlines mark where you act. Longer versions: [how it works](docs/how-it-works.md) (pictures) and
[how it works, technical](docs/how-it-works-technical.md).

### Who does what

<img src="docs/images/who-does-what.png" width="800" alt="Four columns: you, the Chief of Staff, one project bot per project, and the worker that runs Claude Code or Codex.">

You talk to your bots. They plan, draft and keep track. The worker does the long or hard jobs and sends
each result straight back to the bot that asked. Bots and agents can also message each other by name on
the [Agent Bus](docs/agent-bus.md).

### A task's life

<img src="docs/images/task-lifecycle.png" width="800" alt="A bot queues a task with a brief, the queue waits until it can start, a worker runs it with Claude Code or Codex, and you get a report or a draft pull request.">

1. **Queue.** A bot queues a task with a brief, a project and an owner (`swarmctl enqueue`, the API, or an
   MCP client). It can [wait on other tasks](docs/task-dependencies.md) (`--needs`) or start later.
2. **Claim.** A free worker takes it at once ([event wakes](docs/event-wakes.md)). The task gets the brief,
   the standing [worker card](docs/worker-card.md) (how to work, when to stop and ask, hard rules), the
   project's own rules, its trust levels, and a short list of [other tasks on the same
   project](docs/siblings.md) with their promises.
3. **Work.** The agent posts one-line progress notes (`task-update progress`, read with
   `swarmctl worklog`). Before any send, live publish or bulk data change it asks
   [`outbound check`](docs/safety.md).
4. **Finish.** It writes REPORT.md and one status: `done` (report, and a draft pull request for code),
   `blocked` (one question for its bot, or for you), or `next` (keep going, or `check-back: 30m` to look
   again later without holding a worker).

### The review loop

<img src="docs/images/review-loop.png" width="800" alt="A bot files a card and you approve, request changes or reject. The bot that asked gets the decision (a webhook bot at once, a poll bot at its next check-in, any bot from its answered list) and answers the task waiting on you, which then picks up again.">

Anything that needs you becomes a card on the [review queue](docs/review-queue.md): a decision, copy,
creative, a pull request, or a question a task is waiting on. Every card says who asked, the original ask,
what it serves and what the bot recommends. You decide with `swarmctl rq` (or a bot does it for you when
you tell it in chat). The decision goes to the bot that filed the card: a webhook bot is woken at once, a
poll-only bot reads it at its next check-in, and any bot can read it from its answered list. Deciding a card
does not restart a task by itself; the bot answers the task that was waiting on you and it picks up again.
Bots can also file *FYI* cards for things they did at Tell level, with an undo.

<img src="docs/images/decisions-and-goals.png" width="800" alt="Bots file cards on one review queue; you approve, change, reject, snooze or drop; the answer goes back to the bot that filed the card; a weekly check sets 1 to 3 goals.">

### How work ships

<img src="docs/images/ship-path.png" width="800" alt="One branch per task, a draft pull request with your CI, an optional report-only second opinion, and you merge.">

The worker commits on the task's own branch, scans for secrets, and opens a **draft** pull request. You can
queue a second opinion from the other model family (`swarmctl review`, report only). **You merge, and your
own CI deploys.** The kit never merges or deploys for you. agent-control's automatic review-then-ship chain
is not in the kit yet: it needs a CI poller and deploy credentials the kit keeps off workers on purpose.

### Trust levels

<img src="docs/images/trust-levels.png" width="800" alt="Three levels per kind of decision: Ask, Tell and Silent. Every step up needs your yes; an undo or reject drops a level. Spending, public sends and direction move up only when you set them.">

Each project has a level per kind of decision (copy, design, merge, spend, public sends, direction):
**Ask** (file a card and wait), **Tell** (do it, then an FYI card with an undo) or **Silent** (do it and log
it). Everything starts at Ask. When your approvals add up, the server offers one step up on a card; your
approve applies exactly that step. A reject or an undo drops a level. Spending, public sends and direction
move up only when you set them. [Earned autonomy](docs/earned-autonomy.md).

### How the swarm learns

<img src="docs/images/learning-loop.png" width="800" alt="Signals are recorded as they happen, a nightly pass per project writes a short note and rules, you approve level-ups, and the next task starts with the rules.">

Every decision you make writes one ledger row (kind, outcome, card id; never your words). Once a night, a
strong-model routine reads each project's new signals and rewrites a short note (15 lines at most), keeps a
few scoped rules, and proposes level-ups the server says are earned. Your own words never become a shared
rule: a pass that copies them is refused. The next task gets the matching rules in `.task-context/rules.md`.
Use `swarmctl rules list PROJECT --due` to find active rules that need a renewal review.
An outcome goal per project (statement, metric, target, date) is confirmed only by you.

### Guardrails

<img src="docs/images/guardrails.png" width="800" alt="Declare first with outbound check, caps by project tier, over the cap the action holds for your yes, and a kill switch for all or one project that pauses new claims, pushes and checks (even under the cap) while running tasks keep working.">

- **Tiers and caps.** A project is `client` (strict, the default) or `own` (looser), with per-task caps on
  people reached, live publishes and production records changed.
- **Declare first.** A task runs `outbound check` before acting. Under the cap it goes ahead; over it, it
  holds and you get one card. Only your approve on that card releases it.
- **Kill switch.** `swarmctl safety stop [--project P]` refuses every check, even one under the cap or
  released earlier, holds pushes and pauses new claims until you resume. Running tasks keep working; only
  their checked sends and pushes wait, so a call that skips `outbound check` is not stopped by it. Every declaration, verdict and switch lands in an append-only ledger.
- **Always on.** Secret scans before every push, no merges or deploys from workers, report-only tasks for
  untrusted input, and a health guard that stops a worker claiming when its disk is full or its AI tool
  will not start. [Safety](docs/safety.md), [secrets](docs/secrets.md).

### From your own tools (MCP)

Claude Code, Cursor and other MCP clients can file, follow and answer tasks and read review cards through
`POST /mcp`, with an Agent Bus token (never the admin key). Filed tasks are report-only unless you ask for a
draft PR, and never merge, deploy or push to main. [MCP setup](docs/mcp.md).

### Which tool when

<img src="docs/images/which-tool-when.png" width="800" alt="Four routes: the bot itself, Grok Bot connectors, treg, and the worker.">

| Use | For | Examples |
| --- | --- | --- |
| **The bot itself** | Quick lookups, coordination, messages | "What did we decide about the logo?" |
| **Grok Bot connectors** | Your own accounts, quick reads and drafts | Gmail, Slack, your calendar, analytics |
| **treg** | Paid data with no subscription | Keyword and SERP data, Search Console, Google Ads |
| **The worker** | All coding, jobs over about 15 minutes, deep research, a specific model | A pricing page change, a competitor study, a second-model review |
| **A chain on the worker** | Jobs that run for days in short cycles ([long-running jobs](docs/long-running-jobs.md)) | A "polisher" that keeps fixing and testing |

More in [which tool when](docs/which-tool-when.md).

## What is not in the box

- **No dashboard or app.** The review queue, work log and status are an API plus `swarmctl`. (agent-control
  has an installable review app with push notifications; the kit does not.)
- **No automatic merge or deploy.** Workers open draft pull requests; you merge.
- **No push notifications.** Bots hear about results by webhook and on the Agent Bus.
- **No cross-model judge on held actions yet.** Over-cap holds go straight to you.

## What you need

New to all of this? This is every tool and service the kit uses, in plain words. You can start with
just a Grok Bot and add the rest later.

**Key:** ✅ Essential · 🖥️ Essential once you add a worker · ➕ Nice to have

| Tool | What it is | Why the kit uses it | Need it? |
| --- | --- | --- | --- |
| [Grok Bot](https://docs.x.ai/grok-bot/overview) | xAI's always-on AI helpers that you chat with | Your Chief of Staff and project bots live here | ✅ Essential |
| A worker computer | A computer that stays on all day (see [where to run it](#where-to-run-the-worker)) | Runs the long, heavy jobs and all coding | ➕ Nice to have (skip it at first) |
| [Ubuntu 24.04](https://ubuntu.com/download/server) | A free operating system for servers | The setup script only runs on Ubuntu (22.04 or 24.04) | 🖥️ Essential |
| [Claude subscription](https://claude.com/pricing) and [Claude Code](https://claude.com/product/claude-code) | Anthropic's AI, and its tool that writes code | The worker's main AI for coding and research | 🖥️ Essential |
| [ChatGPT subscription](https://chatgpt.com/pricing) and [Codex](https://chatgpt.com/codex) | OpenAI's AI, and its tool that writes code | Backup when Claude hits its limit, and second opinions | ➕ Nice to have |
| Codex image generation | Picture making built into Codex | Ad graphics and mockups on your ChatGPT plan, no image API key ([how](docs/model-routing.md#images)) | ➕ Nice to have |
| [Tailscale](https://tailscale.com) | A private network for your own devices | You and your bots reach the worker without opening it to the internet | 🖥️ Essential |
| [GitHub](https://github.com) | Where code lives online | The worker saves code changes there as draft pull requests for you to review | 🖥️ Essential if you have code |
| [treg](https://treg.to) | Pay per call access to paid data | SEO and contact data without a monthly plan; also reaches your Google Search Console and Google Ads | ➕ Nice to have |
| An email inbox per bot | A separate email address for one bot | Sign-ups and codes stay out of your own inbox | ➕ Nice to have |
| [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI) | A helper that spreads AI requests over several subscriptions | For heavy users who hit one plan's limits ([read the cautions first](docs/optional-services.md#cliproxyapi-advanced)) | ➕ Nice to have (advanced) |
| [Vercel](https://vercel.com) (or a similar web host) | A service that hosts websites | Puts your website online. It hosts websites, not the worker | ➕ Nice to have (only for websites) |

More on each one: [optional services](docs/optional-services.md) and [which tool when](docs/which-tool-when.md).

### Where to run the worker

The worker can be a rented cloud server, a computer in your home, or (new, simpler, less isolated) a spare Mac.

| | ☁️ Cloud server | 🏠 Computer at home | 🍎 Spare Mac (optional) |
| --- | --- | --- | --- |
| **Always on** | Yes, built for it | Yes, if you turn off sleep (and, on a laptop, sleep when the lid closes) | Yes, if it never sleeps and logs in by itself |
| **Power and internet cuts** | Not your problem | A cut stops the worker. Set it to turn back on after a power cut (a BIOS setting) | A cut stops it; set it to start up after a power cut |
| **Power bill** | Included in the price | Small for a mini PC, a bit more for an old laptop | Small for a Mac mini |
| **Reaching it from anywhere** | Tailscale | Tailscale, so there is nothing to set up on your router | Tailscale |
| **Setup** | Your bot builds it for you ([cloud-init](docs/cloud-init.md)) | Install Ubuntu first, then the same steps | One script, no `sudo` |
| **Cost** | Monthly fee (below) | Free if you already own it, or a one-time purchase | Free if you already own it |
| **Best for** | Most people | You have a spare computer, or want no monthly bill | A spare Mac you keep nothing private on |

**Operating system.** The Ubuntu path (cloud server or home computer) is the tested, fully isolated one: Ubuntu
24.04 with separate users for the jobs, the runner and the backend, and limits on each job.

**A spare Mac is an option, with a trade-off.** `scripts/setup-macos.sh` runs a worker as one user with Homebrew
and launchd, with no `sudo`. The price is isolation: there are **no separate users and no memory or CPU caps**,
jobs run as you and can read everything you can (including your GitHub login), and the hardening and lockdown
steps do not apply. Use a Mac that does nothing else, not your everyday laptop. Read
[docs/macos-worker.md](docs/macos-worker.md), which also says plainly what was tested (on Linux only) and what was not
(a real Mac). A Mac also works as a second worker next to an Ubuntu one ([multi-worker](docs/multi-worker.md)).

**Cloud servers.** Any provider with Ubuntu works. Start with 4 CPUs and 8 GB of memory
([sizing](docs/sizing-and-sandboxes.md)). Prices are from each provider's own pricing page, checked on
2026-11-18; they change, so check before you buy.

| Provider | A plan that fits | Price per month |
| --- | --- | --- |
| [DigitalOcean](https://www.digitalocean.com/pricing/droplets) | Basic Droplet, 4 CPUs, 8 GB, 160 GB disk | $48 |
| [Hetzner](https://www.hetzner.com/cloud/regular-performance) | CPX32 (Europe) or CPX31 (USA), 4 CPUs, 8 GB, 160 GB disk | €30.49 to €35.99 in Europe, €62.99 in the USA, plus VAT |
| [Akamai (Linode)](https://www.akamai.com/cloud/pricing/cpu) | Linode 8 GB shared, 4 CPUs, 160 GB disk | $48 |
| [AWS Lightsail](https://aws.amazon.com/lightsail/pricing/) | 8 GB with 2 CPUs (160 GB disk), or 8 GB with 4 CPUs (320 GB disk) | $44, or $84 for 4 CPUs |
| [boat](https://boat.dev) | Ubuntu VMs made for AI agents; "default" size, 4 CPUs, 8 GB, 51 GB disk. Turn off auto-stop (paid plan only). Europe only. Not tested with the kit yet | $0.036 an hour, so about $26 if never stopped ($20 minimum) |
| ⚙️ Advanced: [Google Cloud Compute Engine](https://cloud.google.com/products/compute) or [AWS EC2](https://aws.amazon.com/ec2/) | Powerful, but harder to set up and their bills have many parts. Try a simpler host above first | Depends on many options ([Google](https://cloud.google.com/compute/vm-instance-pricing), [AWS](https://aws.amazon.com/ec2/pricing/)) |

**A computer at home.** Any of these works once Ubuntu 24.04 is on it:

| Computer | Good | Watch out for |
| --- | --- | --- |
| An old laptop you no longer use | Free, and its battery rides out short power cuts | Turn off sleep on lid close; older ones can be slow or loud |
| A new mini PC, like a [Beelink](https://www.bee-link.com) or an Intel NUC | Small, quiet, low power | Pick one with at least 8 GB of memory and 256 GB of disk |
| A [Mac mini](https://www.apple.com/mac-mini/) | Small, quiet, low power | Works with the [Mac installer](docs/macos-worker.md), with less isolation (see above). Fine as a spare, not as your daily Mac |

## Set it up with your Grok Bot (recommended)

1. Open a chat with the Grok Bot you want as your Chief of Staff (any bot will do; it can be a new one).
2. Say: *"Set me up with this repo: https://github.com/giltotherescue/agent-swarm-kit"*. If the repo is
   private, give the bot read access first, or upload a copy of it.
3. Answer its questions. For each choice it explains the options in a sentence or two and tells you
   what it recommends. Saying "use your recommendation" is always fine.

The bot never asks you to paste a password or key into chat (it uses Grok Bot's secret request form),
and it asks before anything that costs money, like renting a server. Plan on about an hour without a
worker, or a bit longer with one: **with a worker the bot builds the server itself** through your cloud
provider's API and sets it up over Tailscale. You never open a terminal, SSH in or type `sudo`. You only
approve things in a browser: a provider token form, the Tailscale approval, and each sign-in (open a link,
maybe type a code). How it works: [docs/cloud-init.md](docs/cloud-init.md).

## Set it up by hand

Prefer to do it yourself? Two paths. You can start with the first and add a worker later; nothing has
to be redone.

### Path A: Grok Bot only (no server, about an hour)

1. Create a Chief of Staff bot. Paste [templates/chief-of-staff.md](templates/chief-of-staff.md) into its
   instructions.
2. Create one project bot. Fill in [templates/project-bot-brief.md](templates/project-bot-brief.md) as its
   brief.
3. Add the routines from [templates/routine-prompts.md](templates/routine-prompts.md): the review
   queue nudge, the nightly cleanup, the weekly goals meeting and the daily work heartbeat.
4. Read [docs/grokbot-only.md](docs/grokbot-only.md) for what works, what does not, and how to add a
   worker later.

### Path B: Grok Bot plus a worker, by hand (about half a day)

This is the manual fallback; the guided path above does it for you ([cloud-init](docs/cloud-init.md)). You will type commands on the server. The CLI (command line interface, a program you run by typing) for
the swarm is called `swarmctl`. A token is a long random password that a bot or program uses to prove who
it is. Tailscale is a private network that links your own devices, so nothing has to be open to the
whole internet.

1. Rent an Ubuntu LTS server (4 vCPU, 8 GB to start), or put Ubuntu 24.04 on a spare computer at home
   ([where to run the worker](#where-to-run-the-worker)). See [docs/worker-setup.md](docs/worker-setup.md).
2. Get the kit onto the server. If you have no copy there, download a release file, or pack your own
   copy with `git archive` and send it with `scp` (secure copy). For a private repo, use a read-only key,
   never your own GitHub login. All three ways are in
   [docs/worker-setup.md](docs/worker-setup.md), step 2.
3. If the server gave you only `root`, pick a name for your own admin user (a normal login with sudo).
   The script makes it for you with `--admin-user NAME`. Later steps turn off root login, so you need it.
4. Run the setup script:

   ```bash
   sudo bash scripts/setup-worker.sh --admin-user NAME --tailscale later
   ```

   **Heads up: without `--tailscale later` the script stops at the Tailscale step and waits** (up to
   15 minutes) until you open the link it prints and approve the server. That is fine if you are at the
   screen. With `--tailscale later` nothing waits; you join afterwards with `sudo tailscale up --ssh`.
   `--no-tailscale` skips Tailscale fully, but then public SSH can never be closed (step 7).
5. When the script has finished, [set up encrypted secrets](docs/secrets.md#set-up-the-encrypted-repo)
   even if you only have one worker. Then log in to Claude Code and Codex as the `agent` user (the user that runs
   the AI jobs), and GitHub as the `swarm-runner` user (the user that pushes code; the jobs themselves
   never get your GitHub login). Then start the worker and run the smoke test (a quick check that
   everything is in place):

   ```bash
   sudo swarmctl login codex        # prints a link and a code to open in your browser
   sudo swarmctl login claude       # prints a link; the browser then shows a code, send it with --finish
   sudo swarmctl login github       # prints a link and a code (the runner's login)
   sudo systemctl start swarm-worker
   sudo bash scripts/smoke-test.sh
   ```

   On a new box, expect `0 failed` with up to 2 warnings (GitHub login, Tailscale) until you do those.
6. Join Tailscale if you have not yet, and let your bots reach the worker. The recommended way: put
   Tailscale on your bot's computer and use Tailscale Serve on the worker, so it is never on the public
   internet ([docs/worker-setup.md](docs/worker-setup.md)). Then register each bot's own inbox
   ([templates/bot-setup-checklist.md](templates/bot-setup-checklist.md)).
7. Close public SSH (remote login from the internet) once you can log in as your admin user over
   Tailscale: `sudo bash scripts/setup-worker.sh --lockdown`.
8. Follow the [first week walkthrough](docs/first-week.md) to take one task from start to finish.

**Honest note (tested on):** version 0.3.0 passed a clean install on a fresh Ubuntu 24.04 server on
2026-11-18: setup, smoke test, admin user, firewall and SSH hardening, lockdown refusal checks, an upgrade
by running setup again, the project log, time limits and chains (with a stand-in for the model), and the
task and cleanup flow. Version 0.3.1 fixes the five small defects that run found. Not yet tested on a real
server: joining Tailscale (so the real lockdown, Tailscale Serve and Tailscale SSH), real Claude and Codex
logins and model tasks, GitHub login and repo pushes, and bot notify delivery. Version 0.5.0 adds the
cloud-init build, the `swarmctl login` helper and the Mac worker; each has tests with stand-ins, and none has
been run on a real new server or a real Mac yet (what was and was not tested is listed in
[cloud-init](docs/cloud-init.md#tested-and-not), [macos-worker](docs/macos-worker.md#tested-and-not) and the
[changelog](CHANGELOG.md)). Run `scripts/smoke-test.sh` after setup and tell us what fails.

## Trust model

This kit is for **one trusted owner** (you) running a **dedicated worker** (a server used only for this).
The bots are your own bots. It is not a shared service for strangers. Within that:

- One job on the worker cannot read or change another job.
- A project bot cannot see or act on another bot's jobs, or read another project's log.
- Jobs never hold the worker's long-lived key or your GitHub login. The worker itself pushes code and
  opens draft pull requests after checking the rules.
- Tasks working on the same project share only titles, short plans and promises, never each other's briefs.
  Tasks on untrusted input (email, tickets, scraped pages) take no part and cannot push.
- Your review comments stay on their cards. The learning loop records kinds, outcomes and ids, not your words.

Details are in [secrets](docs/secrets.md).

## What is in the box

| Folder | What it holds |
| --- | --- |
| [docs/](docs/) | How everything works and how to set it up |
| [templates/](templates/) | Bot instructions, project brief, setup checklist, routine prompts, model routing table, review prompt, task brief |
| [skills/](skills/) | Skills to give your bots: `huh` re-explains work in plain words (Why, What I did, Where things stand, What I'd do next), the shape review items should follow |
| [server/](server/) | The task tracker (with the review queue, bus, MCP endpoint, guardrails and trust levels), the worker, the worker card and example project rules (`worker-card.md`, `projects/`), `swarmctl`, the in-task helpers (`task-update`, `task-siblings`, `outbound`, `with-secrets`), cleanup, service files, the sign-in helper and the Mac launchd wrapper |
| [scripts/](scripts/) | Setup script for a fresh server, the cloud-init renderer and first-boot script, the Mac installer, smoke test, backup, disk alert, secret scanner, restart when idle |
| [config/swarm.env.example](config/swarm.env.example) | The one settings file, with placeholders only |
| [tests/](tests/) | Tests: `python3 -m unittest discover -s tests` |

Everything on the server uses only Python 3 and its standard library, with SQLite for storage. There is
no web dashboard on purpose; `swarmctl status` shows what matters on one screen. Running the task tracker
on Cloudflare instead of the worker is a design only, not built.

## Docs

Start with the concepts, then follow your path.

- **Start here:** [Set it up with your Grok Bot](SETUP-WITH-GROKBOT.md) · [Concepts](docs/concepts.md) ·
  [How it works, in pictures](docs/how-it-works.md) · [How it works, technical](docs/how-it-works-technical.md) ·
  [First week](docs/first-week.md)
- **Deciding and planning:** [Review queue](docs/review-queue.md) · [Goals and heartbeat](docs/goals-and-heartbeat.md) ·
  [Project log](docs/project-log.md) · [Activity and decisions](docs/activity-and-decisions.md) ·
  [Delegated decisions](docs/delegated-decisions.md) · [Routines](docs/routines.md) · [Approvals](docs/approvals.md)
- **Tasks and workers:** [Worker card and project rules](docs/worker-card.md) ·
  [Task dependencies and check-backs](docs/task-dependencies.md) · [Event wakes](docs/event-wakes.md) ·
  [Working alongside other tasks](docs/siblings.md) · [Long-running jobs](docs/long-running-jobs.md) ·
  [Orchestrators](docs/orchestrators.md) · [Results routing](docs/results-routing.md) · [Model routing](docs/model-routing.md) ·
  [Code review](docs/code-review.md) ·
  [Which tool when](docs/which-tool-when.md) · [Git policy](docs/git-policy.md)
- **Trust and safety:** [Earned autonomy](docs/earned-autonomy.md) · [Safety limits and kill switch](docs/safety.md) ·
  [Secrets](docs/secrets.md)
- **Connecting things:** [Agent Bus](docs/agent-bus.md) · [MCP front door](docs/mcp.md) · [Backend API](docs/backend.md) ·
  [Optional services](docs/optional-services.md)
- **Running a worker:** [Zero-touch server (cloud-init)](docs/cloud-init.md) · [Worker setup by hand](docs/worker-setup.md) ·
  [A Mac as a worker](docs/macos-worker.md) · [More than one worker](docs/multi-worker.md) ·
  [Sizing and sandboxes](docs/sizing-and-sandboxes.md) · [Usage and cost](docs/usage-and-cost.md) ·
  [Grok Bot only](docs/grokbot-only.md)
- **Keeping it running:** [Updating the kit](docs/updating-the-kit.md) · [Troubleshooting](docs/troubleshooting.md)

## The rules in one breath

Bots plan, the worker works. Results go to the bot that owns the task. Nothing goes outside, nothing is
deleted, and no money is spent without your yes; another bot's yes does not count. Secrets never go in
chat. Bots stay quiet unless something changed. Anything for you lands on the review queue, and dropping a
card is fine. Agents decide fixes and small calls; you decide money, public sends,
direction and taste.

## Send feedback

If you or your agent (Grok Bot, Claude or Codex) hit a problem, find a bug or a confusing doc, or have an
idea to make the kit better, email gilhildebrand@mail.grokbot.com. It helps to include the kit version
(from the [VERSION](VERSION) file), what you were doing, what you expected, what happened, and the exact
error text. Never include passwords, tokens, API keys or sign-in codes; redact them before you send.

## Version

See [VERSION](VERSION) and [CHANGELOG.md](CHANGELOG.md). License: [MIT](LICENSE).
