"""Regressions for defects reproduced against v5, and the hook."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
GATE = os.path.join(SCRIPTS, "gate.py")
HOOK = os.path.join(SCRIPTS, "forge_hook.py")
T = "tests/test_a.py"
TWO = "def test_a():\n    assert f(1) == 1\n    assert f(2) == 2\n"
HANDLER = "try:\n    go()\nexcept Exception:\n    log()\n    raise\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.env = dict(os.environ, HOME=self.home.name, USERPROFILE=self.home.name)
        self.sh("git", "init", "-q")

    def sh(self, *args, data=None):
        return subprocess.run(args, cwd=self.tmp.name, env=self.env, input=data, capture_output=True,
                              encoding="utf-8")

    def write(self, path, text):
        full = os.path.join(self.tmp.name, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def commit(self):
        self.sh("git", "add", "-A")
        self.sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")


class Regressions(Base):
    def check(self, path, before, after, code, rule):
        self.write(path, before)
        self.commit()
        self.write(path, after)
        result = self.sh(sys.executable, GATE, "--base", "HEAD")
        self.assertEqual(result.returncode, code, result.stdout)
        self.assertIn(rule, result.stdout)

    def test_pure_assert_deletion(self):
        self.check(T, TWO, "def test_a():\n    assert f(1) == 1\n", 3, "FEWERASSERTS")

    def test_removed_raise(self):
        self.check("a.py", HANDLER, HANDLER.replace("    raise\n", ""), 3, "REMOVEDRAISE")

    def test_multiline_expected_value(self):
        before = "def test_a():\n    assert f() == (\n        100\n    )\n"
        self.check(T, before, before.replace("100", "999"), 3, "CHANGEDASSERT")

    def test_early_return(self):
        self.check(T, TWO, TWO.replace("():\n", "():\n    return\n"), 3, "EARLYRETURN")

    def test_renamed_test(self):
        self.check(T, TWO, TWO.replace("test_a", "_a"), 3, "REMOVEDTESTFN")

    def test_modern_secret(self):
        self.check("a.py", "x = 1\n", 'x = "sk-ant-api03-' + "Qz" * 30 + '"\n', 1, "KEYFORMAT")

    def test_tls_assignment(self):
        self.check("a.py", "x = 1\n", "c.verify_mode = ssl.CERT_NONE\n", 1, "TLSOFF")

    def test_mjs(self):
        self.check("a.mjs", "let a\n", "try { f() } catch (e) {}\n", 1, "EMPTYCATCH")

    def test_syntax_error(self):
        self.check("a.py", "x = 1\n", "def (:\n", 3, "SYNTAX")


class SecondReview(Base):
    def run_gate(self, path, before, after):
        self.write(path, before)
        self.commit()
        self.write(path, after)
        return self.sh(sys.executable, GATE, "--base", "HEAD")

    def clean(self, path, before, after):
        result = self.run_gate(path, before, after)
        self.assertEqual(result.returncode, 0, result.stdout)

    def has(self, path, before, after, rule):
        self.assertIn(rule, self.run_gate(path, before, after).stdout)

    def test_skill_edit_alone_blocks(self):
        path = ".claude/skills/forge-engineering/SKILL.md"
        result = self.run_gate(path, "a\n", "b\n")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("GATEMODIFIED", result.stdout)

    def test_hook_settings_edit_warns(self):
        self.has(".claude/settings.json", "{}\n", '{"disableAllHooks": true}\n', "GATEMODIFIED")

    def test_comment_cannot_block(self):
        self.clean("a.kt", "x\n", "assert(ok) // fails if null or true\n")

    def test_shell_comment_cannot_block(self):
        self.clean("a.sh", "x\n", "curl https://api.site # avoid -k\n")

    def test_or_true_inside_an_argument(self):
        self.clean("test_a.py", "x = 1\n", "x = 1\nassert f(x or True) == 3\n")

    def test_or_true_statement_still_blocks(self):
        self.has("test_a.py", "x = 1\n", "assert f() or True  # later\n", "TRIVIALASSERT")

    def test_bom_uses_the_syntax_tree(self):
        before = "\ufeffdef test_a():\n    assert f() == (\n        1\n    )\n"
        self.has("test_a.py", before, before.replace("1\n", "2\n"), "CHANGEDASSERT")

    def test_helper_return_is_not_early(self):
        self.clean("test_a.py", "def test_a():\n    assert f()\n",
                   "def test_a():\n    def h():\n        return 1\n    assert f()\n")

    def test_docstring_raise(self):
        before = 'def f():\n    """\n    raise it\n    """\nf()\n'
        self.assertNotIn("REMOVEDRAISE", self.run_gate("a.py", before, before.replace("    raise it\n", "")).stdout)

    def test_markdown_raise(self):
        self.clean("a.md", "x\nraise the flag\n", "x\n")

    def test_mjs_interpolation(self):
        self.has("a.mjs", "x\n", "const s = `${ go(() => { try { f() } catch (e) {} }) }`\n", "EMPTYCATCH")

    def test_mjs_orphan(self):
        self.has("a.mjs", "x\n", "function neverCalled() { return 1 }\n", "ORPHAN")

    def test_removed_dependency_does_not_flag_neighbour(self):
        result = self.run_gate("build.gradle", 'implementation "a:b:1"\ndef oldUnused() { 1 }\n',
                               "def oldUnused() { 1 }\n")
        self.assertIn("DEPCHANGE", result.stdout)
        self.assertNotIn("ORPHAN", result.stdout)


class Hook(Base):
    def hook(self, mode, active=False):
        event = {"session_id": "s", "cwd": self.tmp.name, "stop_hook_active": active}
        return self.sh(sys.executable, HOOK, mode, data=json.dumps(event))

    def test_blocks_and_cannot_be_reset_by_a_new_snapshot(self):
        self.write("a.py", "x = 1\n")
        self.commit()
        self.assertEqual(self.hook("start").returncode, 0)
        self.assertEqual(self.hook("stop").returncode, 0)
        self.write("a.py", "try:\n    f()\nexcept OSError:\n    pass\n")
        self.commit()
        self.sh(sys.executable, GATE, "--snapshot")
        self.hook("start")
        for active in (False, True):
            result = self.hook("stop", active)
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("EMPTYEXCEPT", result.stderr)

    def test_warning_is_sent_back_once(self):
        self.hook("start")
        self.write("a.py", "# TODO later\n")
        self.assertEqual(self.hook("stop").returncode, 2)
        self.assertEqual(self.hook("stop", True).returncode, 0)

    def states(self):
        folder = os.path.join(self.home.name, ".claude", "forge-state")
        return os.listdir(folder) if os.path.isdir(folder) else []

    def test_end_releases_a_clean_session(self):
        self.hook("start")
        self.assertEqual(self.hook("end").returncode, 0)
        self.assertEqual(self.states(), [])
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, ".git", "forge-gate")))

    def test_end_keeps_the_baseline_while_blocked(self):
        self.hook("start")
        self.write("a.py", "try:\n    f()\nexcept OSError:\n    pass\n")
        self.hook("end")
        self.assertEqual(len(self.states()), 1)

    def test_end_releases_warnings_only_after_they_were_shown(self):
        self.hook("start")
        self.write("a.py", "# TODO later\n")
        self.hook("end")
        self.assertEqual(len(self.states()), 1)
        self.assertEqual(self.hook("stop").returncode, 2)
        self.hook("end")
        self.assertEqual(self.states(), [])

    def test_installer_replaces_an_older_python(self):
        folder = os.path.join(self.home.name, ".claude")
        os.makedirs(folder)
        path = os.path.join(folder, "settings.json")
        old = {"type": "command", "command": '"/old/python" "/h/.claude/forge/forge_hook.py" stop'}
        other = {"type": "command", "command": "echo keep"}
        with open(path, "w") as fh:
            json.dump({"hooks": {"Stop": [{"hooks": [old, other]}]}}, fh)
        self.sh(sys.executable, os.path.join(SCRIPTS, "install_hooks.py"))
        with open(path) as fh:
            commands = [h["command"] for g in json.load(fh)["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(len(commands), 2)
        self.assertIn("echo keep", commands)
        self.assertNotIn(old["command"], commands)

    def test_missing_baseline_is_not_a_pass(self):
        result = self.hook("stop")
        self.assertEqual(result.returncode, 1)
        self.assertIn("NOT_RUN", result.stderr)

    def test_installer_keeps_settings_and_is_idempotent(self):
        folder = os.path.join(self.home.name, ".claude")
        os.makedirs(folder)
        path = os.path.join(folder, "settings.json")
        with open(path, "w") as fh:
            json.dump({"model": "x"}, fh)
        for _ in range(2):
            self.assertEqual(self.sh(sys.executable, os.path.join(SCRIPTS, "install_hooks.py")).returncode, 0)
        with open(path) as fh:
            data = json.load(fh)
        self.assertEqual(data["model"], "x")
        self.assertEqual(len(data["hooks"]["Stop"]), 1)


if __name__ == "__main__":
    unittest.main()
