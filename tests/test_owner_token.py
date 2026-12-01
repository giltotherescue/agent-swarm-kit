"""Per-owner GitHub token option: default strip, and the owner -> bundle map. The loader is a stand-in; no live secrets."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
SERVER = os.path.join(ROOT, "server")


def load(name):
    loader = importlib.machinery.SourceFileLoader(name, os.path.join(SERVER, name))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


AE = load("agent-exec")
# Stand-in loader: knows bundle names only. --check prints key names; a bundle named "nokey" has no GH_TOKEN, "gone" is missing.
FAKE = """#!/bin/sh
case "$1" in
  --check) case "$2" in gone) exit 5;; nokey) echo "nokey: OTHER";; *) echo "$2: GH_TOKEN, OTHER";; esac; exit 0;;
esac
echo "$@" >> "$FAKE_LOG"
"""


class OwnerToken(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.agent_env = os.path.join(self.tmp, "agent.env")
        self.fake = os.path.join(self.tmp, "fake-with-secrets")
        with open(self.fake, "w") as fh:
            fh.write(FAKE)
        os.chmod(self.fake, 0o755)
        self.env = {"PATH": os.environ["PATH"]}

    def conf(self, text):
        with open(self.agent_env, "w") as fh:
            fh.write(text + "\n")

    def run_cmd(self, repo):
        return AE.worker_token_command(repo, self.env, self.agent_env, ["task"], self.fake)

    def strip(self, env):
        return AE.strip_github(env, os.path.join(self.tmp, "gh-empty"))

    def test_strip_removes_tokens_and_uses_empty_config_dir(self):
        env = self.strip({"GH_TOKEN": "x", "GITHUB_TOKEN": "x", "GH_ENTERPRISE_TOKEN": "x", "GITHUB_ENTERPRISE_TOKEN": "x", "PATH": "/bin"})
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"} & set(env))
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "credential.https://github.com.helper")
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], "")
        self.assertTrue(os.path.isdir(env["GH_CONFIG_DIR"]))
        self.assertEqual(os.listdir(env["GH_CONFIG_DIR"]), [])

    def test_saved_login_in_default_gh_dir_is_not_reachable(self):
        # Synthetic saved login where gh falls back to when GH_CONFIG_DIR is unset or empty ($HOME/.config/gh).
        home = os.path.join(self.tmp, "home")
        os.makedirs(os.path.join(home, ".config", "gh"))
        with open(os.path.join(home, ".config", "gh", "hosts.yml"), "w") as fh:
            fh.write("github.com:\n  oauth_token: synthetic\n")
        env = self.strip({"HOME": home})
        cfg = os.path.realpath(env["GH_CONFIG_DIR"])
        self.assertNotEqual(cfg, os.path.realpath(os.path.join(home, ".config", "gh")))
        self.assertFalse(os.path.exists(os.path.join(cfg, "hosts.yml")))
        # A leftover from an earlier run in the same folder is cleared.
        with open(os.path.join(cfg, "hosts.yml"), "w") as fh:
            fh.write("x")
        self.strip({"HOME": home})
        self.assertEqual(os.listdir(cfg), [])

    def test_agent_env_token_is_stripped_too(self):
        self.conf("GH_TOKEN=leak\nGITHUB_ENTERPRISE_TOKEN=leak")
        env = self.strip(AE.clean_env(agent_env=self.agent_env))
        self.assertNotIn("GH_TOKEN", env)
        self.assertNotIn("GITHUB_ENTERPRISE_TOKEN", env)

    def test_unmapped_owner_stays_stripped(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=acme=gh-acme")
        self.assertEqual(self.run_cmd("other/repo"), ["task"])

    def test_no_map_no_repo_stay_stripped(self):
        self.assertEqual(self.run_cmd("acme/repo"), ["task"])  # no agent.env file at all
        self.conf("SWARM_GH_OWNER_BUNDLES=acme=gh-acme")
        self.assertEqual(self.run_cmd(None), ["task"])
        self.assertEqual(self.run_cmd(""), ["task"])

    def test_mapped_owner_loads_named_bundle_for_gh_token_only(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=other=x, Acme=gh-acme")
        for repo in ("acme/repo", "ACME/repo.git-x"):
            self.assertEqual(self.run_cmd(repo), [self.fake, "--only", "GH_TOKEN", "gh-acme", "--", "task"], repo)

    def test_malformed_repo_does_not_match(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=acme=gh-acme")
        for repo in ("acme-x/repo", "acme", "acme/a/b", "https://github.com/acme/repo", "acme/"):
            self.assertEqual(self.run_cmd(repo), ["task"], repo)

    def test_missing_bundle_fails_by_name_without_values(self):
        for bundle in ("gone", "nokey"):
            self.conf(f"SWARM_GH_OWNER_BUNDLES=acme={bundle}")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                self.run_cmd("acme/repo")
            self.assertEqual(cm.exception.code, 5)
            self.assertIn(bundle, err.getvalue())

    def test_bad_map_entries_ignored(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=a/b=x,acme=../up,ok=fine,=z")
        self.assertEqual(AE.owner_bundles(self.agent_env), {"ok": "fine"})


class RunnerPassesRepo(unittest.TestCase):
    """The runner decides from its own task record; untrusted and report-only tasks never get --token-repo."""

    def args(self, **task):
        sys.path.insert(0, SERVER)
        import swarm_worker as sw
        calls = []

        class P:
            def wait(self):
                return 0

        orig = sw.subprocess.Popen
        sw.subprocess.Popen = lambda cmd, **kw: calls.append(cmd) or P()
        try:
            w = sw.Runner.__new__(sw.Runner)
            w.task = dict({"id": "t1", "project": "p"}, **task)
            w.lost, w.workname, w.timeout, w.proc = False, "w", 60, None
            with tempfile.TemporaryDirectory() as d:
                orig_dir, sw.RUNNER_DIR = sw.RUNNER_DIR, d
                os.makedirs(os.path.join(d, "logs"))
                try:
                    w.launch(["x"])
                finally:
                    sw.RUNNER_DIR = orig_dir
        finally:
            sw.subprocess.Popen = orig
        return calls[0]

    def test_mapped_cases(self):
        self.assertIn("acme/repo", self.args(repo="acme/repo"))
        self.assertNotIn("--token-repo", self.args(repo="acme/repo", untrusted=True))
        self.assertNotIn("--token-repo", self.args(repo="acme/repo", report_only=True))
        self.assertNotIn("--token-repo", self.args())


class WithSecretsOnly(unittest.TestCase):
    def test_only_passes_one_key(self):
        d = tempfile.mkdtemp()
        os.chmod(d, 0o700)
        f = os.path.join(d, "gh.env")
        with open(f, "w") as fh:
            fh.write("GH_TOKEN=tok123\nOTHER=nope\n")
        os.chmod(f, 0o600)
        env = {"PATH": os.environ["PATH"], "HOME": d, "SWARM_SECRETS_DIR": d}
        r = subprocess.run([sys.executable, "-I", os.path.join(SERVER, "with-secrets"), "--only", "GH_TOKEN", "gh", "--", "sh", "-c",
                            'echo "${GH_TOKEN}:${OTHER-unset}"'], env=env, capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "tok123:unset", r.stderr)
        r = subprocess.run([sys.executable, "-I", os.path.join(SERVER, "with-secrets"), "--only", "MISSING", "gh", "--", "true"],
                           env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("tok123", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
