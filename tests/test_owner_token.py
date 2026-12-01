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

    def repo(self, url):
        wd = tempfile.mkdtemp(dir=self.tmp)
        subprocess.run(["git", "init", "-q", wd], check=True)
        if url:
            subprocess.run(["git", "-C", wd, "remote", "add", "origin", url], check=True)
        return wd

    def conf(self, text):
        with open(self.agent_env, "w") as fh:
            fh.write(text + "\n")

    def run_cmd(self, wd):
        return AE.worker_token_command(wd, self.env, self.agent_env, ["task"], self.fake)

    def test_strip_removes_tokens_and_empties_config_dir(self):
        env = AE.strip_github({"GH_TOKEN": "x", "GITHUB_TOKEN": "x", "GH_ENTERPRISE_TOKEN": "x", "PATH": "/bin"})
        self.assertEqual(env["GH_CONFIG_DIR"], "")
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN"} & set(env))
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "credential.https://github.com.helper")
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], "")

    def test_agent_env_token_is_stripped_too(self):
        self.conf("GH_TOKEN=leak")
        env = AE.strip_github(AE.clean_env(agent_env=self.agent_env))
        self.assertNotIn("GH_TOKEN", env)

    def test_unmapped_owner_stays_stripped(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=acme=gh-acme")
        self.assertEqual(self.run_cmd(self.repo("https://github.com/other/repo.git")), ["task"])

    def test_no_map_no_repo_no_remote_stay_stripped(self):
        wd = self.repo("https://github.com/acme/repo.git")
        self.assertEqual(self.run_cmd(wd), ["task"])  # no agent.env file at all
        self.conf("SWARM_GH_OWNER_BUNDLES=acme=gh-acme")
        self.assertEqual(self.run_cmd(self.repo(None)), ["task"])
        self.assertEqual(AE.worker_token_command(tempfile.mkdtemp(dir=self.tmp), self.env, self.agent_env, ["task"], self.fake), ["task"])

    def test_mapped_owner_loads_named_bundle_for_gh_token_only(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=other=x, Acme=gh-acme")
        for url in ("https://github.com/acme/repo.git", "git@github.com:ACME/repo.git", "https://github.com/acme/repo"):
            self.assertEqual(self.run_cmd(self.repo(url)), [self.fake, "--only", "GH_TOKEN", "gh-acme", "--", "task"], url)

    def test_lookalike_hosts_and_owners_do_not_match(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=acme=gh-acme")
        for url in ("https://evil.com/acme/repo.git", "https://github.com.evil.com/acme/repo", "https://github.com/acme-x/repo"):
            self.assertEqual(self.run_cmd(self.repo(url)), ["task"], url)

    def test_missing_bundle_fails_by_name_without_values(self):
        for bundle in ("gone", "nokey"):
            self.conf(f"SWARM_GH_OWNER_BUNDLES=acme={bundle}")
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
                self.run_cmd(self.repo("https://github.com/acme/repo.git"))
            self.assertEqual(cm.exception.code, 5)
            self.assertIn(bundle, err.getvalue())

    def test_bad_map_entries_ignored(self):
        self.conf("SWARM_GH_OWNER_BUNDLES=a/b=x,acme=../up,ok=fine,=z")
        self.assertEqual(AE.owner_bundles(self.agent_env), {"ok": "fine"})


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
