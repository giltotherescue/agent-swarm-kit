"""Worker health guard and plain failure reasons (docs/troubleshooting.md, "A worker stopped taking tasks").

Ported from agent-control's worker health guard and failure routing (2026-12-02). A full disk (ENOSPC) or an AI CLI that
will not start makes every task on a worker fail within seconds, so the worker would burn through the whole queue. When a
failed task's error text points at one of those two causes and a fresh check() confirms it, or free disk under the work
folder drops below SWARM_MIN_FREE_DISK_MB, the worker trips the guard: it stops claiming (it checks in as draining, so the
backend hands it nothing) and re-runs check() every SWARM_HEALTH_RECHECK_SECONDS. Only a passing check lets it claim again.

failure_reason() turns a failed task's outcome and error into one plain line for the owner bot's finish notice, so the
bot hears "the worker ran out of disk space" instead of a generic "failed".

Standard library only; the backend and the worker both import it.
"""
import os
import re
import shutil
import subprocess
import threading
import time

DISK_RE = re.compile(r"\bENOSPC\b|no space left on device|disk (?:is )?full|not enough (?:free )?(?:disk )?space|out of disk"
                     r"|errno 28\b", re.I)
LAUNCH_RE = re.compile(
    r"error: (?:unknown|unrecognized|invalid) option '?--|error: option '--"
    r"|(?:error|invalid|unknown|unrecognized|not allowed|not supported)[^\n]{0,80}--permission-mode"
    r"|--permission-mode[^\n]{0,80}(?:invalid|unknown|not (?:allowed|supported|recogni[sz]ed))"
    r"|\b(?:claude|codex)(?:: | )(?:command )?not found|command not found: (?:claude|codex)"
    r"|failed to (?:start|launch) (?:the )?(?:claude|codex|ai tool|provider)", re.I)
CHECKOUT_RE = re.compile(r"\bgit (?:clone|fetch)\b[^\n]{0,200}(?:failed|fatal)|fatal: (?:could not read from remote|repository "
                         r"'[^']*' not found|unable to access)", re.I)
GITHUB_RE = re.compile(r"\b(?:HTTP|status)[ :]?5\d\d\b[^\n]{0,80}github|github[^\n]{0,80}\b(?:HTTP|status)[ :]?5\d\d\b"
                       r"|secondary rate limit", re.I)

GUARD_REASONS = {"disk": "the worker ran out of disk space", "launch": "the AI tool failed to start",
                 "check": "the worker's health check is broken"}

# outcome -> plain line. Error-text classes (disk, launch, checkout, github) win over the outcome: they say why.
PLAIN_REASONS = dict(GUARD_REASONS, **{
    "checkout": "the worker could not get the code",
    "github": "GitHub was having trouble",
    "lost": "the worker stopped responding while it ran",
    "timeout": "it ran out of time",
    "no_status": "it stopped without saying whether it finished",
    "no_report": "it said done but wrote no report",
    "agent_error": "the AI tool exited with an error after it finished",
    "publish_failed": "its work could not be pushed",
    "script_failed": "the script exited with an error",
    "worker_error": "the worker hit an error while running it",
    "limit": "the AI tool hit a usage limit",
})

MIN_FREE_DISK_MB = int(os.environ.get("SWARM_MIN_FREE_DISK_MB", "1024"))
MIN_FREE_INODES = int(os.environ.get("SWARM_MIN_FREE_INODES", "2000"))
RECHECK_SECONDS = float(os.environ.get("SWARM_HEALTH_RECHECK_SECONDS", "60"))
# Flags run-agent passes that the installed CLI must still list in its --help.
CLI_FLAGS = {"claude": ("--permission-mode",), "codex": ()}


def classify(text):
    """'disk', 'launch' or None for a failed task's error text. Disk first: a full disk also breaks the CLI."""
    t = str(text or "")[-200000:]
    if DISK_RE.search(t):
        return "disk"
    if LAUNCH_RE.search(t):
        return "launch"
    return None


def failure_reason(outcome, error=""):
    """(code, plain line) for a failed task, or (None, None) when nothing more specific than "failed" is known."""
    text = str(error or "")[-200000:]
    tripped = re.search(r"worker health: (disk|launch)\b", text)  # the worker's own classification wins (see the worker)
    if tripped:
        return tripped.group(1), PLAIN_REASONS[tripped.group(1)]
    for code, pattern in (("disk", DISK_RE), ("launch", LAUNCH_RE), ("checkout", CHECKOUT_RE), ("github", GITHUB_RE)):
        if pattern.search(text):
            return code, PLAIN_REASONS[code]
    if outcome in PLAIN_REASONS:
        return outcome, PLAIN_REASONS[outcome]
    return None, None


def disk_free_mb(path):
    try:
        return shutil.disk_usage(str(path)).free // (1024 * 1024)
    except OSError:
        return None


def inodes_free(path):
    """Free inodes under path, or None when the file system does not count them (ENOSPC can mean no inodes left)."""
    try:
        st = os.statvfs(str(path))
        return st.f_favail if st.f_files else None
    except (OSError, AttributeError):
        return None


def disk_problem(work_dir, min_free_mb=None):
    """None, or the detail line when free space or inodes under work_dir are below the floor."""
    need = MIN_FREE_DISK_MB if min_free_mb is None else min_free_mb
    free = disk_free_mb(work_dir)
    if free is not None and free < need:
        return f"{free} MB free, needs {need} MB"
    inodes = inodes_free(work_dir)
    if inodes is not None and inodes < MIN_FREE_INODES:
        return f"{inodes} free inodes, needs {MIN_FREE_INODES}"
    return None


def local_probe(cli, which=shutil.which, run=subprocess.run):
    """(installed, exit code, output) of `CLI --help` on this account. Not installed: (False, None, "")."""
    exe = which(cli)
    if not exe:
        return False, None, ""
    r = run([exe, "--help"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    return True, r.returncode, (r.stdout or "") + (r.stderr or "")


def check(work_dir, min_free_mb=None, probe=local_probe):
    """None when healthy, else (reason, detail). Checks free disk under work_dir, and that each installed AI CLI starts and
    still lists the flags run-agent passes. A CLI that is not installed is not this worker's provider: skipped.
    probe(cli) -> (installed, exit code, output); the worker passes one that runs the CLI as the agent user."""
    disk = disk_problem(work_dir, min_free_mb)
    if disk:
        return "disk", disk
    for cli, flags in CLI_FLAGS.items():
        try:
            installed, code, out = probe(cli)
        except (OSError, subprocess.SubprocessError, ValueError) as e:
            return "launch", f"{cli} --help did not run: {str(e)[:120]}"
        if not installed:
            continue
        if code != 0:
            return "launch", f"{cli} --help exited {code}"
        missing = [f for f in flags if f not in (out or "")]
        if missing:
            return "launch", f"{cli} no longer accepts {' '.join(missing)}"
    return None


class Guard:
    """Thread-safe unhealthy mark. trip() stops claims; claim_ok() re-runs the checker at most every `recheck` seconds
    while tripped and clears the mark when it passes. report() is a small dict for logs and the state file."""

    def __init__(self, checker, clock=time.monotonic, recheck=None):
        self.checker, self.clock = checker, clock
        self.recheck = RECHECK_SECONDS if recheck is None else recheck
        self.lock = threading.Lock()
        self.bad = None          # (reason, detail) while unhealthy
        self.checked_at = None
        self.generation = 0      # bumped by every trip, so a check that started before it cannot clear it

    def trip(self, reason, detail=""):
        """Mark unhealthy. True when this starts an unhealthy episode (it was healthy before)."""
        with self.lock:
            first = self.bad is None
            self.bad = (reason, str(detail or "")[:200])
            self.checked_at = self.clock()  # the next check waits a full interval: the failure just happened
            self.generation += 1
            return first

    def run_check(self):
        try:
            return self.checker()
        except Exception as e:  # a broken check keeps the worker stopped rather than letting it burn the queue
            return ("check", f"health check raised {type(e).__name__}")

    def note_failure(self, text):
        """A failed task's text that points at a full disk or a broken AI tool runs the health check now; only a failing
        check trips the guard. The text alone never does: part of it comes from the task folder, which the agent controls,
        and a run can print "no space left" for reasons that are not this worker's. Returns the reason tripped, or None."""
        if not classify(text):
            return None
        result = self.run_check()
        if result is None:
            return None
        self.trip(result[0], result[1])
        return result[0]

    def claim_ok(self):
        """True when this worker may claim. While tripped, runs the check when due; a pass clears the mark."""
        with self.lock:
            if self.bad is None:
                return True
            if self.checked_at is not None and self.clock() - self.checked_at < self.recheck:
                return False
            self.checked_at = self.clock()
            gen = self.generation
        result = self.run_check()
        with self.lock:
            if gen != self.generation:   # a task tripped it while the check ran: that newer failure stands
                return False
            if result is None:
                self.bad = None
                return True
            self.bad = (result[0], str(result[1] or "")[:200])
            return False

    def report(self):
        with self.lock:
            if self.bad is None:
                return {"ok": True}
            return {"ok": False, "reason": self.bad[0], "detail": self.bad[1]}
