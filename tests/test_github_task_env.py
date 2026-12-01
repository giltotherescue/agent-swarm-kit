"""Exercise the GitHub environment of real agent-exec launches without live credentials."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


AGENT_EXEC = Path(__file__).resolve().parents[1] / "server" / "agent-exec"
TOKEN_VARS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
PROBE = """
import json, os, stat, sys
from pathlib import Path

config = Path(os.environ['GH_CONFIG_DIR'])
print(json.dumps({
    'config': str(config.resolve()), 'mode': stat.S_IMODE(config.stat().st_mode),
    'files': sorted(os.listdir(config)),
    'tokens': [key for key in sys.argv[4:] if key in os.environ],
    'git_config': [os.environ[key] for key in ('GIT_CONFIG_COUNT', 'GIT_CONFIG_KEY_0', 'GIT_CONFIG_VALUE_0')],
}))
(config / 'created-by-task').write_text('config')
(config / 'outside').symlink_to(sys.argv[2], target_is_directory=True)
sys.exit(int(sys.argv[3]))
"""


class GithubTaskEnv(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.work = self.root / "work"
        self.checkout = self.work / "checkout"
        self.checkout.mkdir(parents=True)
        self.context = self.checkout / ".task-context"
        self.config_home = self.root / "xdg-config"
        self.saved_login = self.config_home / "gh" / "hosts.yml"
        self.saved_login.parent.mkdir(parents=True)
        self.saved_login.write_text("github.com:\n  oauth_token: synthetic\n")
        self.agent_env = self.root / "agent.env"
        self.agent_env.write_text("\n".join([
            *(f"{key}=synthetic" for key in TOKEN_VARS), f"XDG_CONFIG_HOME={self.config_home}",
            f"GH_CONFIG_DIR={self.saved_login.parent}", f"TMPDIR={self.checkout}",
        ]))

    def launch(self, exit_code=0):
        result = subprocess.run([
            sys.executable, "-I", str(AGENT_EXEC), "--work", str(self.work), "--handoff", str(self.root / "handoff"),
            "run", "t1", self.checkout.name, "--timeout", "10", "--agent-env", str(self.agent_env), "--",
            sys.executable, "-c", PROBE, "probe", str(self.saved_login.parent), str(exit_code), *TOKEN_VARS,
        ], env=dict(os.environ, TMPDIR=str(self.checkout)), capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, exit_code, result.stderr)
        launch = json.loads(result.stdout)
        self.assertEqual(Path(launch["config"]).parent, Path("/tmp").resolve())
        self.assertEqual(launch["mode"], stat.S_IRWXU)
        self.assertEqual(launch["files"], [])
        self.assertFalse(Path(launch["config"]).exists())
        self.assertEqual(self.saved_login.read_text(), "github.com:\n  oauth_token: synthetic\n")
        return launch

    def test_separate_empty_config_per_launch_and_no_tokens(self):
        self.context.mkdir()
        first = self.launch()
        second = self.launch(exit_code=7)
        self.assertNotEqual(first["config"], second["config"])
        self.assertEqual(first["tokens"], [])
        self.assertEqual(first["git_config"], ["1", "credential.https://github.com.helper", ""])

    def test_checkout_gh_empty_symlink_does_not_touch_target(self):
        self.context.mkdir()
        old_config = self.context / "gh-empty"
        old_config.symlink_to(self.saved_login.parent, target_is_directory=True)
        self.launch()
        self.assertTrue(old_config.is_symlink())

    def test_checkout_context_symlink_does_not_touch_target(self):
        external = self.root / "external"
        old_config = external / "gh-empty"
        old_config.mkdir(parents=True)
        sentinel = old_config / "keep"
        sentinel.write_text("untouched")
        self.context.symlink_to(external, target_is_directory=True)
        self.launch()
        self.assertTrue(self.context.is_symlink())
        self.assertEqual(sentinel.read_text(), "untouched")


if __name__ == "__main__":
    unittest.main()
