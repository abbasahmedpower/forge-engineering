"""Field failures, the risk router, and the evidence recorder."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts")
MAIN = "app/src/main/java/a/Time.kt"
TEST = "app/src/test/java/a/TimeTest.kt"


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sh("git", "init", "-q")
        self.write(".gitignore", "out/\n*.json\n")
        self.commit()

    def sh(self, *args):
        return subprocess.run(args, cwd=self.tmp.name, capture_output=True, encoding="utf-8")

    def write(self, path, text):
        full = os.path.join(self.tmp.name, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def commit(self):
        self.sh("git", "add", "-A")
        self.sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x")

    def script(self, name, *args):
        return self.sh(sys.executable, os.path.join(SCRIPTS, name), *args)


class Wiring(Repo):
    def gate(self):
        return self.script("gate.py", "--base", "HEAD").stdout

    def test_members_calling_each_other_do_not_wire_a_file(self):
        self.write(MAIN, "object Time {\n    fun capture() = 1\n    fun restore() = capture()\n}\n")
        self.write(TEST, "fun t() { Time.restore() }\n")
        self.assertIn("UNWIRED", self.gate())

    def test_unwired_type_without_functions(self):
        self.write(MAIN, "data class Time(val boot: Int)\n")
        self.assertIn("UNWIRED", self.gate())

    def test_wired_type_is_quiet(self):
        self.write("app/src/main/java/a/Use.kt", "val x = 1\n")
        self.commit()
        self.write(MAIN, "data class Time(val boot: Int)\n")
        self.write("app/src/main/java/a/Use.kt", "val x = Time(1)\n")
        self.assertNotIn("UNWIRED", self.gate())

    def test_erased_failure_reason(self):
        self.write("A.kt", "val b = port.read(id).getOrNull()\n")
        self.assertIn("ERRORERASED", self.gate())

    def test_indexed_get_or_null_is_quiet(self):
        self.write("A.kt", "val b = list.getOrNull(2)\n")
        self.assertNotIn("ERRORERASED", self.gate())


class SecondReview(Repo):
    def gate(self):
        return self.script("gate.py", "--base", "HEAD").stdout

    def router(self, path, text):
        self.write(path, text)
        return self.script("review.py", "--base", "HEAD")

    def test_unrelated_annotation_does_not_hide_unwired(self):
        self.write(MAIN, "@Suppress(\"unused\")\nobject Time {\n    @Volatile var x = 0\n}\n")
        self.assertIn("UNWIRED", self.gate())

    def test_framework_annotation_is_quiet(self):
        self.write(MAIN, "@Module\nobject Time {\n}\n")
        self.assertNotIn("UNWIRED", self.gate())

    def test_common_function_name_does_not_hide_unwired(self):
        self.write("app/src/main/java/a/Other.kt", "val y = parse(1)\n")
        self.commit()
        self.write(MAIN, "class Time\nfun parse(x: Int) = x\n")
        self.assertIn("UNWIRED", self.gate())

    def test_comments_do_not_trigger(self):
        text = "// session state may cancel the token\n/**\n * timeout, password\n */\nval label = 1 // lock\n"
        self.assertEqual(self.router("a.kt", text).returncode, 0)

    def test_test_files_do_not_trigger(self):
        self.assertEqual(self.router(TEST, "val t = System.nanoTime()\n").returncode, 0)

    def test_incident_shapes_still_trigger(self):
        for number, text in enumerate(("_state = state.copy(sessionEpoch = 0)", "scope.launch { send() }",
                                       "job.cancel()", "val accessToken = load()", "val b = read().getOrNull()")):
            path = f"f{number}.kt"
            result = self.router(path, text + "\n")
            self.assertEqual(result.returncode, 3, text)
            os.remove(os.path.join(self.tmp.name, path))

    def test_packet_inside_the_repository_is_refused(self):
        self.write("a.kt", "val a = 1\n")
        result = self.script("review.py", "--base", "HEAD", "--packet", "p.md", "--goal", "g")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "p.md")))

    def test_scripts_survive_a_windows_code_page(self):
        self.write("\u0648\u0642\u062a.kt", "val t = System.nanoTime()\n")
        result = subprocess.run([sys.executable, os.path.join(SCRIPTS, "review.py"), "--base", "HEAD"],
                                cwd=self.tmp.name, capture_output=True, encoding="utf-8",
                                env=dict(os.environ, PYTHONIOENCODING="cp1252"))
        self.assertEqual(result.returncode, 3, result.stderr)


class Review(Repo):
    def test_small_time_change_requires_review(self):
        self.write("a.kt", "val t = System.currentTimeMillis()\n")
        result = self.script("review.py", "--base", "HEAD")
        self.assertEqual(result.returncode, 3, result.stdout)
        self.assertIn("TRIGGER time", result.stdout)

    def test_removed_line_still_triggers(self):
        self.write("a.kt", "synchronized(x) {}\nval a = 1\n")
        self.commit()
        self.write("a.kt", "val a = 1\n")
        self.assertIn("TRIGGER concurrency", self.script("review.py", "--base", "HEAD").stdout)

    def test_docs_do_not_trigger(self):
        self.write("a.md", "password timeout synchronized\n")
        self.assertEqual(self.script("review.py", "--base", "HEAD").returncode, 0)

    def test_bad_base_is_not_run(self):
        self.assertEqual(self.script("review.py", "--base", "nope").returncode, 2)

    def test_packet_has_no_file_contents_and_diff_comes_last(self):
        self.write("a.kt", "val token = 1 // SENTINEL_VALUE\n")
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        target = os.path.join(outside.name, "p.md")
        self.script("review.py", "--base", "HEAD", "--packet", target, "--goal", "g")
        with open(target, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("SENTINEL_VALUE", text)
        self.assertLess(text.index("Changed files"), text.index("Only now the diff"))


class Hook(Repo):
    def test_reminds_about_review_once(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = dict(os.environ, HOME=home.name, USERPROFILE=home.name)

        def hook(mode):
            return subprocess.run([sys.executable, os.path.join(SCRIPTS, "forge_hook.py"), mode], env=env,
                                  input=json.dumps({"session_id": "s", "cwd": self.tmp.name}),
                                  capture_output=True, encoding="utf-8")

        hook("start")
        self.write("a.kt", "val t = System.nanoTime()\n")
        first = hook("stop")
        self.assertEqual(first.returncode, 2, first.stderr)
        self.assertIn("SELF_REVIEW_ONLY", first.stderr)
        self.assertEqual(hook("stop").returncode, 0)


class Evidence(Repo):
    XML = '<testsuite tests="{0}" failures="{1}" errors="0" skipped="0"/>'

    def run_case(self, code, results=True):
        self.write("tool.py", code)
        options = ["--results", "out/*.xml"] if results else []
        return self.script("evidence.py", "run", "--record", "r.json", *options, "--", sys.executable, "tool.py")

    def writes(self, tests, failures=0):
        return ("import os\nos.makedirs('out', exist_ok=True)\n"
                f"open('out/r.xml','w').write('{self.XML.format(tests, failures)}')\n")

    def expect(self, result, word):
        self.assertIn(f"RESULT: {word}", result.stdout, result.stderr)

    def test_fresh_pass(self):
        self.expect(self.run_case(self.writes(3)), "PASS")

    def test_old_xml_is_rejected(self):
        self.write("out/r.xml", self.XML.format(9, 1))
        self.expect(self.run_case("pass\n"), "STALE_OR_MISSING_RESULT")

    def test_zero_tests_is_not_a_pass(self):
        self.expect(self.run_case(self.writes(0)), "STALE_OR_MISSING_RESULT")

    def test_failures_beat_exit_zero(self):
        self.expect(self.run_case(self.writes(3, 1)), "FAIL")

    def test_up_to_date_task_is_not_a_new_run(self):
        self.expect(self.run_case("print('> Task :app:testDebugUnitTest UP-TO-DATE')\n", False),
                    "STALE_OR_MISSING_RESULT")

    def test_heap_and_os_memory_differ(self):
        for message, kind in (("java.lang.OutOfMemoryError: Java heap space", "JAVA_HEAP"),
                              ("There is insufficient memory for the Java Runtime", "OS_MEMORY")):
            result = self.run_case(f"print({message!r})\nraise SystemExit(1)\n", False)
            self.expect(result, "RESOURCE_BLOCKED")
            self.assertIn(f"resource={kind}", result.stdout)

    def test_edit_after_the_run_makes_the_record_stale(self):
        self.expect(self.run_case(self.writes(1)), "PASS")
        self.assertEqual(self.script("evidence.py", "check", "r.json").returncode, 0)
        self.write("new.kt", "val a = 1\n")
        self.expect(self.script("evidence.py", "check", "r.json"), "STALE")

    def test_identical_rewrite_with_the_old_time_is_fresh(self):
        self.write("out/r.xml", self.XML.format(1, 0))
        path = os.path.join(self.tmp.name, "out", "r.xml")
        before = os.stat(path).st_mtime_ns
        rewrite = ("import os\np = 'out/r.xml'\ntext = open(p).read()\nopen(p, 'w').write(text)\n"
                   f"os.utime(p, ns=({before}, {before}))\n")
        self.expect(self.run_case(rewrite), "PASS")

    def test_untouched_results_keep_their_time(self):
        self.write("out/r.xml", self.XML.format(1, 0))
        path = os.path.join(self.tmp.name, "out", "r.xml")
        os.utime(path, ns=(5 * 10 ** 17, 5 * 10 ** 17))
        self.expect(self.run_case("pass\n"), "STALE_OR_MISSING_RESULT")
        self.assertEqual(os.stat(path).st_mtime_ns, 5 * 10 ** 17)

    def test_compile_task_up_to_date_is_fine(self):
        self.expect(self.run_case("print('> Task :app:compileDebugUnitTestKotlin UP-TO-DATE')\n", False), "PASS")

    def test_repository_without_a_commit(self):
        self.sh("git", "update-ref", "-d", "HEAD")
        self.expect(self.run_case(self.writes(1)), "PASS")
        self.assertEqual(self.script("evidence.py", "check", "r.json").returncode, 0)

    def test_missing_command_is_not_run(self):
        result = self.script("evidence.py", "run", "--", "no-such-tool-xyz")
        self.assertEqual(result.returncode, 2, result.stdout)
        self.expect(result, "NOT_RUN")


if __name__ == "__main__":
    unittest.main()
