#!/usr/bin/env python3
"""Pick how much of the test suite a pull request needs (used by .github/workflows/tests.yml).

Reads changed paths on stdin, NUL-separated as `git diff -z` writes them, and prints two lines for $GITHUB_OUTPUT:

    mode=full            any change outside SKIPPABLE, or an empty or unreadable list: run the whole suite
    mode=docs            only skippable docs changed: run just the test files that name one of them
    tests=test_a test_b  those test modules (empty when no test names a changed file)

Many tests pin the wording of docs (README, setup guides, docs pages, templates), so a docs-only change still runs
every test file that mentions a changed file's name anywhere, docstrings included. That errs toward running more.
The job reports success either way, because ship advice needs a successful check on the PR head.

    git diff --no-renames --name-only -z HEAD^1 HEAD | python3 scripts/ci_docs_only.py

Paths are used byte for byte: never trim them. ` docs/a.md` (leading space) is a different file from `docs/a.md`
and is not a doc. Without -z, Git quotes unusual names and ends each with a newline, so one path per line would
need unquoting; NUL-separated output needs none.
"""
import fnmatch
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Paths a change may touch and still skip the full suite. `*` stays inside one directory. Never add source,
# tests, scripts, templates (swarmctl reads them), server/ (the worker reads its card there), skills, the
# workflow, VERSION, or anything packaging needs.
SKIPPABLE = (
    "CHANGELOG.md",
    "LICENSE",
    "AGENTS.md",
    "README.md",
    "SETUP-WITH-GROKBOT.md",
    "docs/*.md",
    "docs/images/*.png",
    "docs/images/src/README.md",
    "docs/images/src/prompts/*.txt",
    "docs/images/src/strips/*.webp",
    "docs/images/src/logos/*.svg",
)


def skippable(path):
    for pat in SKIPPABLE:
        head = pat.split("*")[0]
        if fnmatch.fnmatchcase(path, pat) and "/" not in path[len(head):]:
            return True
    return False


def tests_naming(paths, root=ROOT):
    """Test modules (tests/test*.py) whose text contains the file name of any changed path."""
    names = {os.path.basename(p) for p in paths}
    tests = os.path.join(root, "tests")
    hits = []
    for fn in sorted(os.listdir(tests)):
        if fn.startswith("test") and fn.endswith(".py"):
            with open(os.path.join(tests, fn), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            if any(n in text for n in names):
                hits.append(fn[:-3])
    return hits


def plan(paths, root=ROOT):
    paths = [p for p in paths if p]  # only empty entries (the trailing NUL) are dropped; whitespace is part of a name
    if not paths or not all(skippable(p) for p in paths):
        return "full", []
    return "docs", tests_naming(paths, root)


def read_paths(data):
    """Split `git diff -z` output (bytes) into paths. Undecodable bytes raise, which runs the whole suite."""
    return data.decode("utf-8").split("\0")


def main(stdin=sys.stdin.buffer, out=sys.stdout):
    try:
        mode, tests = plan(read_paths(stdin.read()))
    except Exception as exc:  # any doubt runs the whole suite
        print(f"ci_docs_only: {exc!r}; running the whole suite", file=sys.stderr)
        mode, tests = "full", []
    out.write(f"mode={mode}\ntests={' '.join(tests)}\n")


if __name__ == "__main__":
    main()
