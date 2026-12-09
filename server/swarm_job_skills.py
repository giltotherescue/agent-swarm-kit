"""Generic job guidance shipped with the kit, selected by task kind."""

RULES = {
    "code-change": "Reproduce the problem where possible. Fix the smallest path that owns it and add a test that fails before the fix.",
    "code-review": "Compare the reviewed head with the PR's actual base. Tie each blocker to a concrete failure and distinguish missing evidence from a reproduced defect.",
    "research-evidence": "Separate observed facts, inferences and missing inputs. Date claims that can change and say how to verify them again.",
    "work-planning": "Name the outcome, dependency and proof of completion for each step. Say which steps are waiting on a decision.",
    "operations": "Read current state before recommending action. Record who owns recovery and what proves it; a recommendation does not authorize production changes.",
}

BY_KIND = {
    "code": "code-change",
    "review": "code-review",
    "research": "research-evidence",
    "question": "research-evidence",
    "reality-check": "research-evidence",
    "planning": "work-planning",
    "ops": "operations",
}


def prompt_block(task):
    skill = BY_KIND.get(task.get("kind"))
    if not skill or task.get("command"):
        return ""
    return (f"\n\n## Shared job skill\n\n- {skill}: {RULES[skill]}\n\n"
            "In REPORT.md add a `Skills used:` line with what the skill produced, or why you skipped it.")
