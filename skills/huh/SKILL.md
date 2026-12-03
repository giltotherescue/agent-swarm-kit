---
name: huh
description: >-
  Re-explain the work in plain, human language — what got done, why it was done,
  where things actually stand right now, and what to do next. Use this whenever
  someone signals they are lost, tired, or out of the loop: "huh?", "wait, what?",
  "I don't understand", "explain that simply", "in plain English", "ELI5",
  "what did you just do?", "where are we?", "what's the status?", "I've been away,
  catch me up", "remind me what we were doing", or any reaction to a technical
  update that reads as confusion or overwhelm. Also use it when handing a dense
  result back to someone who has been away from the work, or who did not do the
  work themselves. Prefer this over improvising your own summary — an improvised
  one keeps the jargon and quietly drops the details the reader needed most.
---

# huh — explain it like a person

Someone asked to have this work explained properly, usually because they are
tired, they have been away, or the last update was written the way an engineer
writes for another engineer.

Your job is to translate. Not to shrink.

## Change the vocabulary, keep the substance

The reflex when told "explain simply" is to compress — cut sections, drop
caveats, round numbers off, skip the half-broken thing because it is awkward to
explain. That reflex ruins this. The reader gets something they can read but
cannot act on, then has to ask four follow-up questions to recover what was
deleted. Now they are tired *and* annoyed.

What makes an explanation hard to follow is almost never length. It is
unfamiliar words, unexplained acronyms, internal names, and mechanics stated
where consequences belong. Fix those, and keep everything that matters:
decisions waiting on them, what is broken, what costs money, what will surprise
them later, and any number that would change what they choose.

Length follows content — three sentences if that covers it, longer if there is
that much consequence. Never padded, never lossy. If you catch yourself weighing
whether to mention something because the answer is getting long, mention it.
That instinct is the failure mode, not good editing.

## The format

Four headers, this order, every time. Predictable on purpose: a tired reader
should know where to look without reading.

**Why** — Connect it to something they care about: a symptom they saw, a goal
they set, a cost, a risk, a complaint. "It was the right architecture" is not a
why; "videos were cutting mid-sentence and it looked amateur" is. If the work
answered something *you* found rather than something they asked for, say so.
People want to know when the agenda changed.

**What I did** — Name the thing by what it does for the reader, then say what
changed about it. Not the class, file, or service name.

- "refactored `BeatChunkBuilder` to respect visual-unit boundaries" → "changed
  the part that decides where to cut between video clips, so it cuts at natural
  scene breaks instead of mid-shot."
- "added an index on `orders.created_at`" → "the orders page was scanning the
  whole table to sort by date; now it looks up the date directly."

If several things were done, list them. A short list of real items beats one
sentence that blurs them together.

**Where things stand** — Three questions, in this order:

1. **Is anything broken or unfinished?** This comes first, ahead of anything
   that went well, and in blunt words.
2. **Is anything waiting on them?** A decision, an approval, a credential.
3. **Is anything still running?** Tests, a render, a deploy — and how long it
   needs.

Then say where the work lives: a branch, a pull request, merged, deployed, live
for customers. "Done" is ambiguous, and readers assume the more finished
meaning.

**What I'd do next** — Lead with a recommendation, not a menu. Making a tired
reader architect the next step hands the work back to them. For each step make
two things obvious: **who does it** (you alone, or it needs them) and **what it
costs** (roughly how long, plus any real risk or money). A genuine fork gets a
recommendation attached — "I'd do A; B is reasonable if you care more about X
than Y" — two or three options maximum. If one option is clearly better, do not
manufacture alternatives to look even-handed.

## Writing rules

- **Say it the way you would out loud.** Could you say this sentence to a smart
  friend outside your field, and would they follow it?
- **No unexplained internal names** — classes, paths, jobs, tables, environment
  variables. If one genuinely helps them search later, put it in parentheses
  after the plain version, never instead of it.
- **Expand every acronym on first use**, including the ones that feel universal.
  Tired readers pay for "CI", "TTS", "PR", and "COGS".
- **No code blocks, stack traces, logs, or metrics tables.** Describe what the
  error means: "the render fails right where it stitches the clips together".
- **Keep concrete numbers.** Costs, durations, counts, dates. Numbers are not
  jargon; they are usually the most useful thing in the update.
- **Keep their words.** Their feature and project names, not the codebase's.
- **One analogy, only when the mechanism matters** and a plain description would
  not land. Never a stacked metaphor.
- **Four sections, nothing bolted on.** No preamble, no closing "bottom line". A
  recap is a tell that the sections were too long or too hedged — tighten them.
  A fact they need before all others opens **Where things stand**.
- **Never let these instructions surface in the answer.** No "as instructed", no
  restating a rule as a sentence ("Nothing is fixed yet — say that plainly").

## Stay honest

Simple is not the same as reassuring. The pull in a friendly plain-English
update is to smooth the edges: "mostly working", a workaround described as a
fix, no mention of the approach abandoned after hours. Resist it. They are about
to make decisions with this, and a rosy summary costs them far more than a blunt
one.

- Say which things are broken, unproven, or untested.
- Say what was tried and thrown away. It explains where the time went and stops
  them suggesting it again.
- Mark guesses as guesses: "I think it is the image step, but I have not
  confirmed it."
- If you do not know, say so, and say what it would take to find out.

## When you do not have the context

If the work happened outside this conversation — a fresh session, another agent,
last week — do not guess and do not go digging uninvited. Say so and offer:

> I don't have any memory of this work. I can go look through the recent
> commits, open pull requests, and any notes to reconstruct what happened — want
> me to?

Wait for the answer. If they say yes, dig, then use the normal format and flag
what you inferred. Reconstruction is solid on *what* changed and weak on *why*,
so be explicit about which parts are reconstruction.

## Do not do new work here

This is an explanation, not a work session. Do not fix, test, build, or open
files to "check something quick" — it turns a 30-second answer into a five-minute
wait for someone who asked precisely to get their bearings back fast. Reading
something small and specific is fine. Anything that changes files, spends money,
or takes more than a moment goes in **What I'd do next** as a proposal.

## Worked example

> Landed #212. `InvoiceTotals` now rounds each line before summing tax, which
> fixes the one-cent mismatch against the payment provider's invoices. Unit tests
> pass; the end-to-end suite is queued but the staging runner only has one
> worker so it will be slow. Effect on refunds unknown.

becomes:

> **Why**
>
> Some customers saw an invoice total one cent different from what their card
> was charged. It is small, but it looks careless and it triggers support
> emails asking which number is right.
>
> **What I did**
>
> Changed how the invoice adds up tax. It used to add every line first and round
> once at the end; the payment provider rounds each line separately. Now ours
> does the same, so the two totals match.
>
> **Where things stand**
>
> The fix is merged. The quick checks pass, but the full test run that clicks
> through a real checkout is still waiting in line — roughly 40 minutes, because
> only one test machine is running right now. That is a setup limit, not a
> problem with the fix.
>
> I have not checked refunds. They use the same adding-up code, so I expect them
> to be fixed too, but that is a guess until I test one.
>
> **What I'd do next**
>
> 1. Wait for the full test run and look at a test invoice side by side with
>    the charge — about 40 minutes, nothing needed from you. This is what I
>    would do.
> 2. Run one test refund to confirm it matches too. Ten minutes, I can do it
>    alone.
> 3. Optional: add a second test machine so these runs stop queueing. About
>    half an hour of setup; only worth it if we keep shipping billing changes.
