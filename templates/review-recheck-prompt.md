Recheck pull request #{{PR}} in {{REPO}}. This is review round {{ROUND}}, a recheck after fixes, not a fresh review.
{{TIER_LINE}}

The pull request is checked out in this folder. Compare it with the pull request's actual target branch; do not assume `main`.

The earlier review (task {{PRIOR}}) listed these must-fix items:

{{MUST_FIX}}

Use the supplied must-fix list as the recheck scope; do not seek other review conclusions.

Your scope:
1. For each item above, say whether it is fixed, with the path:line that shows it. Keep every unresolved supplied blocker
   in the must-fix findings. Do not reopen fixed findings without evidence of a regression.
2. Report a new issue as must fix only if it itself meets the blocking bar: security or auth, data loss or corruption,
   wrong behavior on a common path, money or entitlements, red CI, or the wrong target branch or unrelated commits.
   Explain the realistic trigger or branch mismatch in one or two sentences. Except for base and CI checks, the PR must
   introduce or materially worsen the issue; a nearby pre-existing issue alone does not block.
3. Do not raise new edge cases, races or hardening as must fix when they have no realistic blocking impact (probe-only
   interleavings, leftover hardening). List those as follow-ups (non-blocking) if they are worth keeping. A race, retry or
   interleaving that a plausible real-world trigger turns into a rule 2 problem is must fix: for example a normal payment
   retry that now charges twice. Name the trigger.

Skip nits about style, naming and preferences. Report a repeated pattern once, with representative locations in the same
finding. Keep every unresolved supplied blocker represented when grouping.

Every finding needs a file path and line (`path/to/file.ext:42`). Do not rewrite the code. Do not commit or push.

Write REPORT.md. The first line must be exactly `Verdict: PASS` when every prior must-fix item is fixed and nothing new
blocks, or `Verdict: FAIL` otherwise. Do not write a second verdict. Include a short "Summary". Then put findings under
these two headings, one list item each, and write "- None" under an empty one:

## Must-fix findings
## Follow-up findings

When the review was queued with a follow-up issue, the worker may file the follow-ups verbatim on a GitHub issue for
the PR, so write them without secrets or private context. Then write AGENT_STATUS (done).
