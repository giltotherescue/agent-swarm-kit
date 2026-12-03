"""Tests for the macOS worker path that can run on Linux: the setup script (with a stand-in launchctl and no Homebrew),
the launchd plists, the launchd wrapper, the vm_stat and PATH helpers, and a real single-user run (backend, runner,
one script task) started through the same wrapper launchd uses. What cannot be tested here: launchctl itself,
Homebrew, the real Claude and Codex installers, vm_stat on a real Mac. See docs/macos-worker.md."""
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
KIT = os.path.abspath(os.path.join(HERE, ".."))
SETUP = os.path.join(KIT, "scripts", "setup-macos.sh")
sys.path.insert(0, os.path.join(KIT, "server"))
import swarm_worker as sw  # noqa: E402

loader = importlib.machinery.SourceFileLoader("agent_exec", os.path.join(KIT, "server", "agent-exec"))
spec = importlib.util.spec_from_loader("agent_exec", loader)
ax = importlib.util.module_from_spec(spec)
loader.exec_module(ax)

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               10000.
Pages active:                            200000.
Pages inactive:                           50000.
Pages speculative:                         2000.
Pages throttled:                              0.
Pages wired down:                         90000.
"""


class Helpers(unittest.TestCase):
    def test_vm_stat_available_memory(self):
        self.assertEqual(sw.parse_vm_stat(VM_STAT), (10000 + 50000 + 2000) * 16384 // (1024 * 1024))

    def test_vm_stat_garbage_is_unknown_not_zero(self):
        self.assertIsNone(sw.parse_vm_stat("nothing useful"))
        self.assertIsNone(sw.parse_vm_stat("page size of 4096 bytes\nPages free: 5.\n"))

    def test_linux_path_is_unchanged_and_mac_path_gets_homebrew_first(self):
        base = "/h/.local/bin:/h/bin:/usr/local/bin:/usr/bin:/bin"
        self.assertEqual(ax.task_path("/h", "linux"), base)
        self.assertEqual(ax.task_path("/h", "darwin", lambda d: True).split(":")[:2],
                         ["/opt/homebrew/opt/coreutils/libexec/gnubin", "/opt/homebrew/bin"])
        self.assertEqual(ax.task_path("/h", "darwin", lambda d: False), base)

    def test_timeout_falls_back_to_gtimeout_only_when_needed(self):
        self.assertEqual(ax.timeout_command("p", lambda n, path=None: "/x/" + n), "timeout")
        self.assertEqual(ax.timeout_command("p", lambda n, path=None: "/x/gtimeout" if n == "gtimeout" else None), "gtimeout")
        self.assertEqual(ax.timeout_command("p", lambda n, path=None: None), "timeout")

    def test_worker_uses_explicit_mac_security_session_and_task_user(self):
        with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(sw, "AGENT_USER", "swarmtask"), \
                mock.patch.dict(os.environ, {"SWARM_MAC_TASK_UID": "12345"}):
            self.assertEqual(sw.as_agent(), [
                "sudo", "-n", "--", "/bin/launchctl", "asuser", "12345", "/usr/bin/sudo", "-n", "-u", "swarmtask", "--",
                sw.AGENT_EXEC, "--work", sw.WORK, "--handoff", sw.HANDOFF,
            ])

    @unittest.skipUnless(sys.platform == "darwin", "uses the macOS Security framework")
    def test_agent_exec_reports_the_mac_security_session(self):
        session = subprocess.check_output([sys.executable, ax.__file__, "--mac-session-id"], text=True)
        self.assertGreater(int(session), 0)


class SessionRecheck(unittest.TestCase):
    """The worker re-checks the task account's UID and security session before every claim (swarm-launchd checks once)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for patcher in (mock.patch.object(sys, "platform", "darwin"), mock.patch.object(sw, "AGENT_USER", "swarmtask"),
                        mock.patch.dict(os.environ, {"SWARM_MAC_TASK_UID": str(os.getuid())})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def fake_run(self, publisher="101", task="202", task_exit=0):
        """subprocess.run stand-in: the publisher probe prints `publisher`; the task probe runs its real /bin/sh check
        (UID test, then the task agent-exec) with a stub agent-exec that prints `task`."""
        stub = os.path.join(self.tmp, "agent-exec")
        with open(stub, "w") as fh:
            fh.write(f'#!/bin/sh\n[ "$1" = --mac-session-id ] && echo "{task}"; exit {task_exit}\n')
        os.chmod(stub, 0o755)
        self.calls = []
        real_run = subprocess.run

        def run(cmd, **kw):
            self.calls.append(cmd)
            if cmd == [os.path.join(sw.HERE, "agent-exec"), "--mac-session-id"]:
                return subprocess.CompletedProcess(cmd, 0, publisher + "\n", "")
            prefix = sw.as_agent() + ["exec", ".", "--"]
            self.assertEqual(cmd[:len(prefix)], prefix)
            return real_run(cmd[len(prefix):], **kw)
        return mock.patch.object(sw, "AGENT_EXEC", stub), mock.patch.object(sw.subprocess, "run", run)

    def check(self, **kwargs):
        exec_patch, run_patch = self.fake_run(**kwargs)
        with exec_patch, run_patch:
            return sw.mac_isolation_ok()

    def test_passes_with_task_uid_and_a_different_session(self):
        self.assertTrue(self.check())
        self.assertEqual(self.calls[1][:6], ["sudo", "-n", "--", "/bin/launchctl", "asuser", str(os.getuid())])

    def test_fails_when_the_task_shares_the_publisher_session(self):
        self.assertFalse(self.check(task="101"))

    def test_fails_when_the_task_probe_fails_or_prints_garbage(self):
        for kwargs in ({"task_exit": 1}, {"task": "not-a-number"}, {"task": "0"}, {"task": ""}, {"publisher": "x"}):
            with self.subTest(kwargs=kwargs):
                self.assertFalse(self.check(**kwargs))

    def test_undecodable_or_oversized_probe_output_is_a_failed_probe(self):
        """Both used to raise ValueError (UnicodeDecodeError; int() past Python's digit limit) out of the check."""
        for out in (b"\xff\xfe\n", b"9" * 5000 + b"\n", b"9" * 11 + b"\n"):
            with self.subTest(out=out[:8]):
                cmd = [sys.executable, "-c", f"import sys; sys.stdout.buffer.write({out!r})"]
                self.assertIsNone(sw._session_id(cmd))
        self.assertEqual(sw._session_id([sys.executable, "-c", "print(4242)"]), 4242)

    def test_fails_when_the_job_runs_as_another_uid(self):
        with mock.patch.dict(os.environ, {"SWARM_MAC_TASK_UID": str(os.getuid() + 1)}):
            self.assertFalse(self.check())

    def test_no_check_without_a_task_account_or_off_mac(self):
        with mock.patch.object(sw.subprocess, "run", side_effect=AssertionError("no probe")):
            with mock.patch.dict(os.environ, {"SWARM_MAC_TASK_UID": ""}):
                self.assertTrue(sw.mac_isolation_ok())
            with mock.patch.object(sys, "platform", "linux"):
                self.assertTrue(sw.mac_isolation_ok())

    def run_loop(self, results, isolation=None, drain=False, projects=None, healthy=True):
        """Run main() for len(results) claim rounds with mac_isolation_ok returning each result in turn (or calling
        `isolation`), optionally with the drain file present, healthy() returning `healthy` and SWARM_WORKER_PROJECTS set to `projects`."""
        calls = []

        class Stop(Exception):
            pass

        sleeps = iter(range(len(results) - 1))

        def sleep(_):
            if next(sleeps, None) is None:
                raise Stop

        def api(method, path, body=None, **kw):
            calls.append(body)
            return {"task": None}
        with mock.patch.object(sw.os, "getuid", return_value=501), mock.patch.object(sw, "stop_leftovers"), \
                mock.patch.object(sw, "write_state"), mock.patch.object(sw, "healthy", return_value=healthy), \
                mock.patch.object(sw, "mac_isolation_ok", side_effect=isolation or results), \
                mock.patch.object(sw, "api", api), mock.patch.object(sw, "PROJECTS", projects), mock.patch.object(sw, "WAKE", False), \
                mock.patch.object(sw.time, "sleep", sleep), mock.patch.object(sw, "RUNNER_DIR", self.tmp), \
                mock.patch.object(sw, "DRAIN_FILE", os.path.join(self.tmp, "drain")), mock.patch.object(sw, "log"):
            if drain:
                open(os.path.join(self.tmp, "drain"), "w").close()
            with self.assertRaises(Stop):
                sw.main()
            if drain:
                os.remove(os.path.join(self.tmp, "drain"))
        return calls

    def test_worker_drains_instead_of_claiming_when_the_check_fails_and_resumes_after(self):
        calls = self.run_loop([False, True])
        self.assertEqual(calls[0], {"worker": sw.NAME, "draining": True})
        self.assertNotIn("draining", calls[1])

    def test_drain_check_ins_keep_the_project_allowlist(self):
        """The backend stores the allowlist each check-in sends; a drain check-in without it used to clear it."""
        want = {"worker": sw.NAME, "draining": True, "projects": ["alpha", "beta"]}
        self.assertEqual(self.run_loop([False, True], projects=" alpha, beta ,")[0], want)
        self.assertEqual(self.run_loop([None], drain=True, projects="alpha,beta"), [want])
        self.assertEqual(self.run_loop([True], healthy=False, projects="alpha,beta"), [want])
        self.assertEqual(self.run_loop([True], projects="alpha,beta")[0], {"worker": sw.NAME, "projects": ["alpha", "beta"]})
        self.assertEqual(self.run_loop([False])[0], {"worker": sw.NAME, "draining": True})

    def test_broken_probe_output_reports_draining(self):
        """Undecodable or oversized task-probe output is a failed check, so the worker sends the draining check-in
        instead of letting ValueError skip it."""
        bad = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
        for task_probe in (bad, subprocess.CompletedProcess([], 0, "9" * 5000 + "\n", "")):
            with self.subTest(task_probe=type(task_probe).__name__):
                def run(cmd, *a, _task=task_probe, **kw):
                    if cmd == [os.path.join(sw.HERE, "agent-exec"), "--mac-session-id"]:
                        return subprocess.CompletedProcess(cmd, 0, "101\n", "")
                    if isinstance(_task, Exception):
                        raise _task
                    return _task
                real_check = sw.mac_isolation_ok
                # run_loop fakes getuid() as 501, which pwd cannot resolve on Linux CI; take the prefix from the real UID.
                launch = sw.as_agent()
                with mock.patch.object(sw.subprocess, "run", run), mock.patch.object(sw, "as_agent", return_value=launch):
                    calls = self.run_loop([None], isolation=lambda: real_check())
                self.assertEqual(calls, [{"worker": sw.NAME, "draining": True}])

class SetupScript(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.home, True)
        os.makedirs(f"{self.home}/bin")
        self.calls = f"{self.home}/launchctl.calls"
        with open(f"{self.home}/bin/launchctl", "w") as fh:
            fh.write(f'#!/bin/sh\necho "$*" >> {self.calls}\n')
        os.chmod(f"{self.home}/bin/launchctl", 0o755)
        self.env = dict(os.environ, HOME=self.home, SWARM_MAC_FORCE="1", PATH=f"{self.home}/bin:" + os.environ["PATH"])

    def run_setup(self, *args, check=True):
        r = subprocess.run(["bash", SETUP, *args], capture_output=True, text=True, env=self.env, timeout=120)
        if check:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def mode(self, rel):
        return oct(os.stat(os.path.join(self.home, rel)).st_mode & 0o777)

    def test_with_backend_makes_private_files_and_four_valid_agents(self):
        self.run_setup("--with-backend")
        for rel in (".config/agent-swarm/swarm.env", ".config/agent-swarm/agent.env", ".config/agent-swarm/worker.token",
                    ".config/agent-swarm/admin.token", ".config/swarm-secrets/age.key"):
            self.assertEqual(self.mode(rel), "0o600", rel)
        agents = f"{self.home}/Library/LaunchAgents"
        wrapper = f"{self.home}/.local/lib/agent-swarm/swarm-launchd"
        plists = {}
        for name in ("worker", "sync", "cleanup", "backend"):
            with open(f"{agents}/com.agent-swarm-kit.{name}.plist", "rb") as fh:
                plists[name] = plistlib.load(fh)
            self.assertEqual(plists[name]["Label"], f"com.agent-swarm-kit.{name}")
            self.assertEqual(plists[name]["ProgramArguments"], [wrapper, name])
            self.assertTrue(plists[name]["AbandonProcessGroup"])
        self.assertTrue(plists["worker"]["KeepAlive"])
        self.assertEqual(plists["sync"]["StartInterval"], 600)
        self.assertEqual(plists["cleanup"]["StartCalendarInterval"], {"Hour": 3, "Minute": 30})
        with open(f"{self.home}/.config/agent-swarm/swarm.env") as fh:
            env = fh.read()
        self.assertIn("SWARM_TASK_SCOPE=0", env)
        self.assertIn("SWARM_BIND=127.0.0.1:8750", env)
        self.assertNotIn("SWARM_AGENT_USER", env)   # single-user mode
        self.assertTrue(os.path.islink(f"{self.home}/.local/bin/swarm-sync-secrets"))
        self.assertEqual(os.path.basename(os.readlink(f"{self.home}/.local/bin/swarm-sync-secrets")), "with-secrets")
        with open(self.calls) as fh:
            calls = fh.read()
        self.assertEqual(calls.count("bootstrap"), 4)

    def test_running_again_keeps_tokens_and_settings(self):
        self.run_setup("--with-backend")
        path = f"{self.home}/.config/agent-swarm"
        with open(f"{path}/worker.token") as fh:
            before = fh.read()
        with open(f"{path}/swarm.env", "a") as fh:
            fh.write("SWARM_MAX_PARALLEL=3\n")
        time.sleep(1.1)   # release folders are named by the second
        self.run_setup("--with-backend")
        with open(f"{path}/worker.token") as fh:
            self.assertEqual(fh.read(), before)
        with open(f"{path}/swarm.env") as fh:
            self.assertIn("SWARM_MAX_PARALLEL=3", fh.read())
        self.assertEqual(len(os.listdir(f"{self.home}/.local/share/agent-swarm-kit/releases")), 2)

    def test_second_worker_needs_url_and_token_and_copies_the_token_privately(self):
        bad = self.run_setup(check=False)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("--backend-url", bad.stderr)
        tok = f"{self.home}/given.token"
        with open(tok, "w") as fh:
            fh.write("SECRET-TOKEN-VALUE")
        r = self.run_setup("--backend-url", "https://box.example.ts.net", "--worker-token-file", tok, "--worker-name", "spare-mac")
        self.assertNotIn("SECRET-TOKEN-VALUE", r.stdout + r.stderr)
        self.assertEqual(self.mode(".config/agent-swarm/worker.token"), "0o600")
        with open(f"{self.home}/.config/agent-swarm/swarm.env") as fh:
            env = fh.read()
        self.assertIn("SWARM_URL=https://box.example.ts.net", env)
        self.assertIn("SWARM_WORKER_NAME=spare-mac", env)
        self.assertNotIn("SWARM_BIND", env)
        self.assertFalse(os.path.exists(f"{self.home}/Library/LaunchAgents/com.agent-swarm-kit.backend.plist"))

    def test_refuses_a_plain_http_backend_address_and_odd_names(self):
        tok = f"{self.home}/t"
        open(tok, "w").close()
        self.assertEqual(self.run_setup("--backend-url", "http://box.example.com", "--worker-token-file", tok, check=False).returncode, 1)
        self.assertEqual(self.run_setup("--with-backend", "--worker-name", "a b;c", check=False).returncode, 1)

    def test_uninstall_removes_agents_and_keeps_data(self):
        self.run_setup("--with-backend")
        self.run_setup("--uninstall")
        self.assertEqual(os.listdir(f"{self.home}/Library/LaunchAgents"), [])
        self.assertTrue(os.path.exists(f"{self.home}/.config/agent-swarm/worker.token"))

    def test_orchestrator_supervisor_agent_is_added_and_removed(self):
        self.assertEqual(self.run_setup("--orchestrator", "polisher", check=False).returncode, 1)  # kit not installed yet
        self.run_setup("--with-backend")
        self.assertEqual(self.run_setup("--orchestrator", "Bad Name", check=False).returncode, 1)
        self.run_setup("--orchestrator", "polisher")
        path = f"{self.home}/Library/LaunchAgents/com.agent-swarm-kit.orchestrator-polisher.plist"
        with open(path, "rb") as fh:
            agent = plistlib.load(fh)
        self.assertEqual(agent["ProgramArguments"], [f"{self.home}/.local/lib/agent-swarm/swarm-launchd", "orchestrator", "polisher"])
        self.assertTrue(agent["KeepAlive"])
        self.assertTrue(agent["AbandonProcessGroup"])   # stopping the supervisor leaves the tmux session alone
        self.run_setup("--remove-orchestrator", "polisher")
        self.assertFalse(os.path.exists(path))
        self.run_setup("--orchestrator", "polisher")
        self.run_setup("--uninstall")
        self.assertEqual(os.listdir(f"{self.home}/Library/LaunchAgents"), [])

    @unittest.skipUnless(sys.platform == "linux", "checks the Linux platform guard")
    def test_refuses_on_linux_without_the_test_switch(self):
        env = {k: v for k, v in self.env.items() if k != "SWARM_MAC_FORCE"}
        r = subprocess.run(["bash", SETUP, "--with-backend"], capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("macOS", r.stderr)


class SingleUserRun(unittest.TestCase):
    """The Mac path for real, on Linux: backend and runner started through swarm-launchd, one script task to done."""

    def test_backend_runner_and_a_script_task(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        os.makedirs(f"{home}/bin")
        with open(f"{home}/bin/launchctl", "w") as fh:
            fh.write("#!/bin/sh\nexit 0\n")
        os.chmod(f"{home}/bin/launchctl", 0o755)
        env = dict(os.environ, HOME=home, SWARM_MAC_FORCE="1", PATH=f"{home}/bin:" + os.environ["PATH"], ENQUEUE_OWNER="tester")
        for k in [k for k in env if k.startswith("SWARM_") and k != "SWARM_MAC_FORCE"]:
            del env[k]
        subprocess.run(["bash", SETUP, "--with-backend"], env=env, check=True, capture_output=True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        conf = f"{home}/.config/agent-swarm/swarm.env"
        with open(conf) as fh:
            text = fh.read().replace("127.0.0.1:8750", f"127.0.0.1:{port}")
        with open(conf, "w") as fh:
            fh.write(text)
        with open(f"{home}/.config/swarm/client.env") as fh:
            client = fh.read().replace("8750", str(port))
        with open(f"{home}/.config/swarm/client.env", "w") as fh:
            fh.write(client)
        wrapper = f"{home}/.local/lib/agent-swarm/swarm-launchd"
        env["SWARM_POLL_SECONDS"] = "1"
        procs = [subprocess.Popen([wrapper, role], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for role in ("backend", "worker")]
        self.addCleanup(lambda: [(p.terminate(), p.wait(timeout=20)) for p in procs])
        ctl = f"{home}/.local/bin/swarmctl"
        r = subprocess.run([ctl, "enqueue", "--command", "echo ok-from-single-user", "--key", "mac-test", "--title", "t", "-"],
                           input="x", capture_output=True, text=True, env=env)
        for _ in range(30):
            if r.returncode == 0:
                break
            time.sleep(1)
            r = subprocess.run([ctl, "enqueue", "--command", "echo ok-from-single-user", "--key", "mac-test", "--title", "t", "-"],
                               input="x", capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tid = r.stdout.split()[0]
        state = ""
        for _ in range(60):
            out = subprocess.run([ctl, "list"], capture_output=True, text=True, env=env).stdout
            line = [ln for ln in out.splitlines() if ln.startswith(tid)]
            state = line[0].split()[1] if line else ""
            if state in ("done", "failed"):
                break
            time.sleep(1)
        self.assertEqual(state, "done", out)


class Wrapper(unittest.TestCase):
    def isolated_wrapper(self, user=None, probe_exit=0, task_session=202, role="worker"):
        temp = tempfile.TemporaryDirectory(prefix="swarm-task-test-", dir="/tmp")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        home = root / "publisher"
        layout = root / "tasks"
        conf = home / ".config/agent-swarm"
        tools = home / ".local/bin"
        kit = home / "kit"
        for folder in (conf, tools, kit / "server", layout / "libexec", layout / "handoff/inbox", layout / "handoff/outbox"):
            folder.mkdir(parents=True)
        (layout / "handoff/outbox").chmod(0o550)
        for name in ("agent-exec", "run-agent", "swarm_cleanup.py"):
            (layout / "libexec" / name).touch(mode=0o755)
        agent_exec = kit / "server/agent-exec"
        agent_exec.write_text('#!/bin/sh\n[ "$1" = --mac-session-id ] && echo 101\n')
        agent_exec.chmod(0o755)
        (conf / "swarm.env").write_text(f"SWARM_RUNNER_DIR={home}/runner\nSWARM_WORKER_TOKEN_FILE={conf}/worker.token\n")
        (conf / "task-isolation.env").write_text(f"SWARM_AGENT_USER={user or 'swarmtask'}\nSWARM_MAC_TASK_ROOT={layout}\n")
        for name, script in {
            "id": 'case "$*" in "-u swarmtask") echo 12345;; "-Gn swarmtask") echo staff;; *) /usr/bin/id "$@";; esac',
            "sudo": f'printf "%s\\n" "$@" > "{layout}/sudo.args"; echo {task_session}; exit {probe_exit}',
            "swarm-sync-secrets": 'echo sync',
            "fakepy": 'printf "%s\\n" "$SWARM_AGENT_USER" "$SWARM_WORK_DIR" "$SWARM_HANDOFF_DIR" '
                      '"$SWARM_RUN_AGENT" "$SWARM_AGENT_CLEANUP" "$SWARM_BACKUP_DIR"',
        }.items():
            path = tools / name
            path.write_text(f"#!/bin/sh\n{script}\n")
            path.chmod(0o755)
        env = dict(os.environ, HOME=str(home), SWARM_MAC_CONF=str(conf), SWARM_MAC_KIT=str(kit),
                   SWARM_PYTHON=str(tools / "fakepy"))
        result = subprocess.run([os.path.join(KIT, "server", "macos", "swarm-launchd"), role],
                                env=env, capture_output=True, text=True)
        return result, layout

    def test_isolation_routes_worker_and_cleanup_through_separate_account(self):
        for role in ("worker", "cleanup"):
            with self.subTest(role=role):
                result, layout = self.isolated_wrapper(role=role)
                self.assertEqual(result.returncode, 0, result.stderr)
                sudo_args = (layout / "sudo.args").read_text().splitlines()
                self.assertEqual(sudo_args[:18], [
                    "-n", "--", "/bin/launchctl", "asuser", "12345", "/usr/bin/sudo", "-n", "-u", "swarmtask", "--",
                    str(layout / "libexec/agent-exec"), "--work", str(layout / "work"),
                    "--handoff", str(layout / "handoff"), "exec", ".", "--",
                ])
                self.assertEqual(result.stdout.splitlines()[-6:], [
                    "swarmtask", str(layout / "work"), str(layout / "handoff"), str(layout / "libexec/run-agent"),
                    str(layout / "libexec/swarm_cleanup.py"), str(layout / "backups"),
                ])

    def test_isolation_rejects_same_user_same_session_and_failed_permission_probe(self):
        user = subprocess.check_output(["/usr/bin/id", "-un"], text=True).strip()
        for kwargs in ({"user": user}, {"task_session": 101}, {"probe_exit": 1}):
            with self.subTest(kwargs=kwargs):
                result, _ = self.isolated_wrapper(**kwargs)
                self.assertEqual(result.returncode, 78)
                self.assertIn("task isolation check failed", result.stderr)
                self.assertNotIn("sync\n", result.stdout)

    def test_wrapper_loads_settings_puts_gnu_tools_first_and_syncs_before_the_runner(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        for d in (".config/agent-swarm", ".local/bin", "kit/server"):
            os.makedirs(f"{home}/{d}")
        with open(f"{home}/.config/agent-swarm/swarm.env", "w") as fh:
            fh.write("SWARM_MARKER=from-env-file\n")
        log = f"{home}/log"
        with open(f"{home}/.local/bin/swarm-sync-secrets", "w") as fh:
            fh.write(f'#!/bin/sh\necho "sync $*" >> {log}\n')
        with open(f"{home}/fakepy", "w") as fh:
            fh.write(f'#!/bin/sh\necho "py $* marker=$SWARM_MARKER path=$PATH" >> {log}\n')
        for f in (f"{home}/.local/bin/swarm-sync-secrets", f"{home}/fakepy"):
            os.chmod(f, 0o755)
        env = dict(os.environ, HOME=home, SWARM_MAC_KIT=f"{home}/kit", SWARM_PYTHON=f"{home}/fakepy")
        subprocess.run([os.path.join(KIT, "server", "macos", "swarm-launchd"), "worker"], env=env, check=True)
        with open(log) as fh:
            lines = fh.read().splitlines()
        self.assertEqual(lines[0], "sync --if-configured")
        self.assertIn("swarm_worker.py marker=from-env-file", lines[1])
        self.assertIn("path=" + home + "/.local/bin:/opt/homebrew/opt/coreutils/libexec/gnubin:/opt/homebrew/bin", lines[1])

    def test_wrapper_stops_when_the_secrets_sync_fails(self):
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        for d in (".config/agent-swarm", ".local/bin"):
            os.makedirs(f"{home}/{d}")
        open(f"{home}/.config/agent-swarm/swarm.env", "w").close()
        with open(f"{home}/.local/bin/swarm-sync-secrets", "w") as fh:
            fh.write("#!/bin/sh\nexit 1\n")
        os.chmod(f"{home}/.local/bin/swarm-sync-secrets", 0o755)
        r = subprocess.run([os.path.join(KIT, "server", "macos", "swarm-launchd"), "worker"],
                           env=dict(os.environ, HOME=home, SWARM_PYTHON="/bin/false"))
        self.assertEqual(r.returncode, 1)


if __name__ == "__main__":
    unittest.main()
