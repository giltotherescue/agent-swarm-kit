# MCP: file and follow work from Claude Code, Cursor and other clients

The backend speaks the Model Context Protocol at `POST /mcp`. Any MCP client (Claude Code, Claude Desktop, Cursor and similar) can
file tasks, follow them, answer their questions and read Review cards with ordinary tool calls. A port of agent-control's MCP
server, with the same eight tool names and argument names, so one client config works against either. Code:
`server/swarm_mcp.py`; tests: `tests/test_mcp.py`.

## Transport and auth

- Streamable HTTP, stateless: each request is one JSON-RPC message (or a batch of up to 20) and gets one JSON answer. There is no
  SSE stream (`GET /mcp` is 405) and no session id. Protocol versions 2024-11-05, 2025-03-26, 2025-06-18 and 2025-11-25; an
  unknown `MCP-Protocol-Version` header gets 400. Notifications get 202 with no body.
- **Auth is a bus agent token only** (`Authorization: Bearer ab_<name>.<gen>.<hmac>`, see [agent-bus.md](agent-bus.md)). The admin
  token, the worker token, bot and chief keys and task tokens get 403: never put them in an MCP client. A missing or bad token
  gets 401. Rotate a leaked token with `swarmctl bus token NAME --rotate`.
- A request with an `Origin` header from another site is refused (403): only the backend's public URL (`SWARM_PUBLIC_URL`) and loopback count, never the request's own `Host`. Desktop clients send none.
- Checking the token does not update the agent's `last_seen_at`, so a person's client never makes a bot look reachable.

## Who the client acts as

The token's agent and its bot: the agent's `bot_id` (webhook agents), or else a bot registered under the agent's name or one of
its aliases. Tasks are filed as that bot, so the kit's usual rules apply: a project bot files only in projects it is bound to and
only on that project's repos. An agent whose bot is the Chief of Staff (`role: chief`) is a manager: it reads every task and card
and may file in any project. An agent with no bot can read its own tasks and cards but cannot file or answer.

Do not pin a Chief agent to a worker. The shared worker token cannot retrieve a Chief agent's bus token, even when the
Chief role comes from its name or alias, and it cannot retrieve the alert agent's or a human's agent's token either. A
manager-level agent (a Chief by name, alias or `bot_id`, the alert agent, or a human's agent) cannot use `wake tmux` at all
(409), because tmux delivery copies each message into the orchestrator queue that the worker token reads; making a bot `chief`
while one of its agents is on tmux is refused the same way. Use an admin-provisioned token on a trusted client.

Making a bot `chief` (or adding a Chief alias to an agent, or making it a human's agent) revokes the tokens of the agents tied
to it, so a token a worker fetched earlier stops working. Every agent-token request re-checks the token and freezes its
identities after reading the body, so a change in between cannot lend it the new identity.

Upgrade checklist:
- Upgrade the backend first (schema version 11), then move every Chief, alert (`SWARM_BUS_ALERT_AGENT`) and human agent
  off `wake tmux` (to `webhook` or `poll`). Heartbeats neither return nor acknowledge those agents' worker queue copies.
  Moving an agent off the old route, or retiring it (`DELETE /bus/agents/NAME`), quarantines pending copies without marking the original bus messages delivered;
  use the agent's trusted inbox or webhook to pick them up. Unlinked legacy messages on a protected agent's old
  orchestrator are also quarantined because their recipient cannot be verified. Read those with
  `swarmctl orchestrator quarantined NAME` (admin; they survive an orchestrator delete) and drop each with
  `swarmctl orchestrator discard NAME ID`.
- Manager-level stays recorded (`protected_at`): a demoted Chief, a former human agent, or a former alert agent never gets
  `wake tmux` or a worker-fetched token again. This includes agents protected solely by `SWARM_BUS_ALERT_AGENT` (default
  `chief`) after that setting points elsewhere. Register a new agent name for worker delivery. The backend marks current
  manager-level agents when it starts, so start the upgraded backend once before you change `SWARM_BUS_ALERT_AGENT`.
- If a legacy Chief was demoted and retired before the backend could mark it, the startup sweep cannot identify that
  route. Before bringing its orchestrator back into use, run `swarmctl orchestrator quarantine NAME --before UNIX_SECONDS`
  as admin with the first timestamp to keep. Use the next second after the old retirement to include the retirement
  second if you cannot distinguish messages within it. The command preserves pending, unlinked older messages for
  admin review and does not change linked messages. It cannot recall anything already handed to a supervisor.
- Rotate (`swarmctl bus token NAME --rotate`) every Chief, alert and human agent that was ever pinned to a worker: tokens
  handed out before this change are only revoked by a later promotion or alias change, or by a rotation.
- When you change `SWARM_BUS_ALERT_AGENT`, rotate the new alert agent's token at the same time.
- Upgrade orchestrator supervisors as well as the backend to enable the bounded late-receipt window for tmux route changes.

## Tools

| Tool | What it does |
| --- | --- |
| `file_task` | Queue a task, with safe defaults (below). Returns the task. |
| `get_task_status` | State, outcome, the question it waits on, PR link, the last 10 events and, with `include_report`, the report (clipped at 40,000 characters). |
| `list_tasks` | Your recent tasks, newest first, filtered by `project` and `state` (`limit` up to 50). |
| `wait_for_task` | Long-poll, default 25 s, at most 50 s, checking about once a second. `until: change` returns on new events or a state change; `until: finished` on done, failed, cancelled or waiting. Returns a `cursor`; call again with it to keep following. |
| `answer_task` | Answer a task waiting on your bot and resume it. Refused for a question waiting on the human, for any task that may push to main, and for a script task (an answer would run its command again). The check and the answer share one write. |
| `list_review_cards` | Your Review cards, newest first. `status`: open (default), changes_requested, answered, closed, current (open or changes requested), all; plus `project` and `q` (search). |
| `open_review_card` | One card in full, by id. |
| `reply_review_card` | The kit's review queue has no comments. With `outcome` (held, declined, deferred) it withdraws your own open card, with `body` as the reason. Only cards you filed: a Chief agent reads every card but withdraws only its own. Without `outcome` it returns a "not supported in the kit" tool error. |

You see tasks owned by your bot, your agent name or an alias, and cards filed as them. Another bot's task reads as "no task ...
that your token may read".

### `file_task` safe defaults

- New tasks are owned by your bot. Follow-ups inherit the parent task's owner, including when filed by a Chief agent.
  `owner` cannot be passed.
- With no `open_pr`, `push` or `follow_up` the task is **report-only**.
- Never available: `merge`, `auto_merge`, `deploy`, `push_main`, `branch`, `push_pr`, `pr_number`, `worker`, `target_worker`,
  `admin_lane`, `command` (script tasks), `owner`, `assignee`, `notify_url`, `meta`, `parent_id`, `priority`, `catalog`,
  `ask_human`. Passing one returns a tool error naming it; unknown options are refused too.
- `follow_up` must name a task you may read. It stays in that task's project and repo, and a task that may push to main or a script task (its command would run again) cannot
  be continued here. A follow-up of a waiting task answers it in place, with the same refusals as `answer_task`.
- `idempotency_key` is turned into a key derived from your agent name and the key, so a retry returns the same task and two
  agents sharing a bot never collide.
- Everything else (project binding, repos, `allow_push`, duplicates, the open-task limit) is checked by the normal enqueue.

agent-control arguments the kit has no field for (`summary`, `pr_title`, `context_prs`, `deliver_to`, its ask-the-human flag, card
paging `cursor` and short card refs) are not in the kit's tool schemas.

Responses carry a compact task shape. They never include tokens, notify URLs, event meta or lease fields.

## Setup

Get an agent token on the machine that holds the admin token. It is written to a 0600 file; the command prints only the path:

```sh
swarmctl bus register my-laptop --kind human --wake poll   # once: a dedicated agent for your own client
swarmctl bot set my-laptop                                 # a bot with the same name owns its tasks
swarmctl project set acme --bot my-laptop                  # the projects it may file in
swarmctl bus token my-laptop                               # ~/.config/swarm/agents/my-laptop.token
export SWARM_AGENT_TOKEN="$(cat ~/.config/swarm/agents/my-laptop.token)"
```

Use a dedicated agent for a person's client rather than a production bot's token.

The URL is your backend's address plus `/mcp`, for example `https://swarm.example.ts.net:8787/mcp` behind Tailscale Serve
(see [backend.md](backend.md), "Reaching the backend from your bots").

### Claude Code

```sh
claude mcp add --transport http swarm https://swarm.example.ts.net:8787/mcp \
  --header "Authorization: Bearer ${SWARM_AGENT_TOKEN}"
```

That stores the token in `~/.claude.json`. To keep it out of the file, add the server to a project's `.mcp.json` with environment
expansion instead:

```json
{
  "mcpServers": {
    "swarm": {
      "type": "http",
      "url": "https://swarm.example.ts.net:8787/mcp",
      "headers": { "Authorization": "Bearer ${SWARM_AGENT_TOKEN}" }
    }
  }
}
```

Check with `claude mcp list` (it should show `swarm ... connected`), then ask, for example, "file a report-only task in acme to
audit the checkout copy, then wait for it".

### Cursor

`~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "swarm": {
      "url": "https://swarm.example.ts.net:8787/mcp",
      "headers": { "Authorization": "Bearer ${env:SWARM_AGENT_TOKEN}" }
    }
  }
}
```

Start Cursor from a shell where `SWARM_AGENT_TOKEN` is set. The server shows under Settings, MCP with eight tools.

### Other clients

Any client that supports remote HTTP MCP servers with a custom header works. Clients that only speak stdio can use a bridge such
as `npx mcp-remote <url> --header "Authorization: Bearer ${SWARM_AGENT_TOKEN}"`. There is no OAuth flow.

Quick check with curl:

```sh
curl -s https://swarm.example.ts.net:8787/mcp -H "Authorization: Bearer $SWARM_AGENT_TOKEN" \
  -H 'content-type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

## Not done here

- Comments on Review cards (the kit's queue has none), dashboard links (the kit has no dashboard) and short card refs.
- OAuth, file attachments, and progress notifications during `wait_for_task`.
- Each `wait_for_task` holds one of the backend's connection slots (`SWARM_MAX_CONNECTIONS`, default 32) for up to 50 s. One agent holds at most 3 waits at once; further calls return at once.
