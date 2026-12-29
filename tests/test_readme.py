"""The README's marked examples are claims; run each one through the gate."""
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
GATE = os.path.join(ROOT, "scripts", "gate.py")
MARKED = re.compile(r"<!-- (before|gate|clean): (?:([A-Z]+) )?(\S+) -->\n```\w*\n(.*?)\n```", re.S)


def examples():
    with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
        before = {}
        for kind, rule, path, code in MARKED.findall(fh.read().replace("\r\n", "\n")):
            if kind == "before":
                before[path] = code + "\n"
                continue
            # With a "before" the example is an edit of that file; otherwise it is a new file.
            old = before.pop(path, None)
            yield kind, rule, path, old, code + "\n"


class ReadmeExamples(unittest.TestCase):
    def scan(self, path, old, new):
        with tempfile.TemporaryDirectory() as repo:
            def git(*args):
                subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo,
                               check=True, capture_output=True)

            def write(text, name=path):
                with open(os.path.join(repo, name), "w", encoding="utf-8") as fh:
                    fh.write(text)

            git("init", "-q")
            write("x\n", ".keep")
            if old is not None:
                write(old)
            git("add", "-A")
            git("commit", "-qm", "x")
            write(new)
            return subprocess.run([sys.executable, GATE, "--base", "HEAD"], cwd=repo, capture_output=True,
                                  encoding="utf-8")

    def test_every_example(self):
        found = list(examples())
        self.assertGreaterEqual(len(found), 20, "README markers were lost")
        for kind, rule, path, old, new in found:
            with self.subTest(kind=kind, rule=rule, path=path, code=new):
                result = self.scan(path, old, new)
                if kind == "gate":
                    self.assertIn(rule, result.stdout)
                else:
                    self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
    unittest.main()
