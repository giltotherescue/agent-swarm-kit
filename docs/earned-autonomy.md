# Earned autonomy

Agents earn more freedom on a project as you approve their work, so you get fewer cards over time. It learns at two speeds: every answer you give is recorded at once (cheap, no model), and one nightly pass per project turns the new signals into a short note and a few rules. A small port of agent-control's earned autonomy. Code: `server/swarm_autonomy.py`; CLI: `swarmctl autonomy`, `swarmctl rules`, `swarmctl goal`.

## Levels

Each project has a level per **decision kind**: `copy`, `design`, `merge`, `spend`, `public_send` (customer-facing or public sends) and `direction`.

| Level | What an agent does |
|---|---|
| Ask | files a card and waits for you |
| Tell | does it, then a bot files an FYI card with an undo |
| Silent | does it and says so in its report |

No level set means Ask, so a new project starts at Ask for everything. `spend`, `public_send` and `direction` never move up on their own: only you set them.

```sh
swarmctl autonomy show acme              # levels, evidence in plain words, the note
swarmctl autonomy set acme copy tell     # you set any kind to any level (admin token only)
```

## Signals (recorded at once, no model)

- **Your review answers.** Every decision on a [review queue](review-queue.md) card writes one ledger row in the same transaction: project, decision kind, outcome (`approved`, `edited`, `changes`, `rejected`, `undone`), the card id. Never your note or edited text: those stay on the card. A card's kind is its `kind` field; without one, `pr` counts as merge, `copy` as copy, `creative` and `social_post` as public_send, anything else as direction (the strictest).
- **Tasks you start** (queued with the admin token): the kind of work and the task id, never the brief.
- **"They said" notes from bots**: `POST /autonomy/PROJECT/signals {"kind": "copy", "said": "approve", "count": 1, "ref": "ID"}`. No text is accepted. At most 20 per project a day. They are unverified: they never count as evidence.

A reject or an undo by you drops that kind one level at once (Silent to Tell, Tell to Ask) and its evidence starts over. Answers from the Chief of Staff on your behalf are recorded as `delegated`: they never move a level or count as evidence.

```sh
swarmctl autonomy ledger acme            # kinds, outcomes and ids; no text
```

## Evidence: when a kind may move up

The server decides, not the nightly pass. A kind is **eligible** for one step up when, since its level last changed (and within 60 days):

- you approved as-is at least: copy 6, design 8, merge 10 (twice that for Tell to Silent),
- those are at least 80% of your answers on that kind in that span, and
- you rejected or undid nothing of that kind in the last 30 days.

Any level change (yours, a drop, a freedom card, or "not yet") starts the count again.

## Tell filings and undo

An agent at Tell does the work and writes `Tell: KIND: what it did. Undo: how to undo it.` in its report. The owner bot then files an FYI card:

```sh
swarmctl rq file --project acme --key launch-headline --type fyi --kind copy --tell \
  --undo "Revert the headline commit on the site repo" --title "Changed the launch headline" \
  --requester acme-bot --original-ask "Keep the launch page fresh" --serves "acme launch"
```

Approving a Tell card as-is records an acknowledgment, not a clean approval toward more freedom. Older acknowledgments linked to Tell cards also do not count, even if the ledger still calls them approvals.

Rejecting a Tell card is your undo: the kind drops one level and the bot's decision message says "Undo asked" with the undo text. Shortcut: `swarmctl autonomy undo acme ITEM_ID`.

## The nightly pass

A Chief of Staff routine on a strong model ([routine 11](../templates/routine-prompts.md#11-nightly-learning-pass-chief-of-staff-strong-model)). Per project:

1. `GET /autonomy/PROJECT/nightly-input` (`swarmctl autonomy input`): the signals past the project's watermark (a ledger row id, at most 80 at a time), `through` (the id it reads through), the current note and its version, each kind's level, the `eligible` kinds and the active rules. No review text.
2. The pass rewrites the note in place and the rules, and proposes only eligible kinds.
3. `POST /autonomy/PROJECT/nightly` (`swarmctl autonomy apply`) with `through`, `note_version`, `note`, `core`, `scoped`, `proposals`, `summary`.

The server refuses, writes nothing and keeps the stored watermark when:

- `through` is older than the stored watermark (409 `stale`: built from older inputs),
- you edited the note after the pass read it (409 `stale_note`: your edit wins; the next pass starts from it),
- a line repeats six or more words in a row from your own review notes or edited text on that project (422 `raw_feedback`), or looks like a secret or a link (400).

Proposals for kinds that are not eligible are dropped (`ignored` in the answer). Eligible ones go on one **freedom card** in the review queue (at most one open per project), filed by the server as bot `autonomy` under a reserved `autonomy:` key that no bot or admin filing may use. Only you (admin token) can approve it as filed. Each listed kind moves up one level only from the level and evidence count the card named and only while still eligible; otherwise the decision lists it under `not_applied`. An approval with edited text is recorded without changing any levels; a revised proposal needs its own card. Reject or request changes and the evidence starts over. When fresh evidence qualifies, the nightly pass can file a new card without reopening the one you returned.

The note is at most 15 lines of 160 characters. You can rewrite it yourself: `swarmctl autonomy note acme note.txt --version N` (one line per rule).

## Layered rules

The rule list shows who maintains each rule (`human` or `nightly-autonomy`), its project and scope, and any renewal date. Kit rules do not move between projects or scopes: their registered project and scope are also their source project and source scope. A renewal date is a reminder to review a rule, not an expiry date.

- Core holds at most 15 active rules; each tag set at most 12. The nightly pass sends the whole core list (a nightly core rule it leaves out retires) and only changes for tag sets. Over a cap, the least supported nightly rules retire.
- A derived rule keeps at most a short example in the pass's own words and the card id it came from, never your words.
- Your choice wins: a rule you add, retire or restore is marked `human` and no pass changes it.

```sh
swarmctl rules list acme [--all | --due]
swarmctl rules add acme "Say customers, not users." [--scope channel:email] [--ban] [--renewal-date YYYY-MM-DD|none]
swarmctl rules retire acme RULE_ID       # or restore
```

Update the backend before using renewal flags. To renew a rule, run `rules add` with the same text, scope and type and a new date; omitting the date preserves it, while `none` clears it. The API accepts `renewal_date` as a `YYYY-MM-DD` date or `null`. `GET /autonomy/PROJECT/rules?due=1` lists only active rules due as of the current UTC date. Existing rules have no date until an admin sets one. No scheduled task retires rules based on their renewal dates.

## What workers get

At claim time the task carries `autonomy` (the levels, the note and a brief block of at most 15 lines) and `rules` (core plus the tag sets matching the task). A task's tags are the `tags` it was queued with plus `kind:KIND` for kinds its title or brief names. The worker writes the rules to `.task-context/rules.md` and puts the brief block (with one pointer line to that file) before its operating rules. Untrusted-input, command, script, review, and PR review tasks get neither.

## Outcome goal

One goal per project: statement, metric, target, target date and current value. A bot drafts it; only you (or the Chief of Staff for you) confirm it, for the exact version.

```sh
swarmctl goal set acme --statement "Grow paying customers" --metric "paying customers" --target 100 --date 2027-03-31 --ask
swarmctl goal confirm acme --version 1
```

Changing the statement, metric, target or date makes a new version that needs a new yes; a new current value alone keeps the confirmation. `--ask` files a sign-off card (server-filed); approving it as filed confirms the version it named. An approval with edited text or for a stale version is recorded without confirming the goal. A bot cannot revise a confirmed goal.

## Routes

| Route | Who | What |
|---|---|---|
| `GET /autonomy/P` | admin, chief, bound bot | levels, evidence, note, goal |
| `POST /autonomy/P/level` | admin | `{kind, level}` |
| `GET /autonomy/P/ledger` | admin, chief | signals, newest first |
| `POST /autonomy/P/signals` | admin, chief, bound bot | `{kind, said, count, ref}`, no text |
| `GET /autonomy/P/nightly-input`, `POST /autonomy/P/nightly` | admin, chief | the nightly pass |
| `PUT /autonomy/P/note` | admin | `{lines, version}` |
| `GET`/`POST /autonomy/P/rules`, `POST /autonomy/P/rules/ID` | read: admin, chief, bound bot; write: admin | layered rules |
| `GET`/`PUT /autonomy/P/goal`, `POST /autonomy/P/goal/confirm` | read and draft: admin, chief, bound bot; confirm: admin, chief | outcome goal |

## Not in the kit (compared with agent-control)

No dashboard or project page, no shared word list or lint, no cross-project lessons API, no undo-rate gate (shipped records), no review triage sort, no IMPOSSIBLE log and no weekly plan card. The nightly pass is a routine you schedule, not a task the server queues.
