import importlib.util
import io
import ntpath
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

GATE = os.path.join(os.path.dirname(__file__), "..", "scripts", "gate.py")


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self.git("init", "-q")
        self.write("A.kt", "fun a() {}\nval old = x!!\n")
        self.write("src/test/FooTest.kt", "fun t() {\n assertEquals(1, f())\n}\n")
        self.commit()

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *a):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a],
                       cwd=self.dir, check=True, capture_output=True)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def write(self, path, text):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def gate(self, *args, cwd=None):
        p = subprocess.run([sys.executable, GATE, *args], cwd=cwd or self.dir, capture_output=True,
                           text=True, encoding="utf-8", timeout=60)
        return p.returncode, p.stdout

    def test_clean_and_legacy_lines_ignored(self):
        self.write("A.kt", "fun a() {}\nval old = x!!\nfun b() {}\n")
        self.assertEqual(self.gate()[0], 0)

    def test_multiline_empty_catch(self):
        self.write("A.kt", "try { f() } catch (e: Exception) {\n    // ignore\n}\n")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertIn("EMPTYCATCH", out)

    def test_promise_empty_catch(self):
        self.write("d.js", "load().catch((e) => {});\n")
        self.assertIn("EMPTYCATCH", self.gate()[1])

    def test_python_except_pass_with_space_and_arabic_path(self):
        self.write("مجلد ما/b.py", "try:\n    f()\nexcept ValueError:\n    pass\n")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertIn("EMPTYEXCEPT", out)

    def test_secret_value_not_echoed(self):
        value = "abcd" + "efgh1234"
        self.write("c.json", '{"api_key": "%s"}\n' % value)
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertNotIn(value, out)

    def test_warning_exit_code(self):
        self.write("A.kt", "val y = z!!\n")
        self.assertEqual(self.gate()[0], 3)

    def test_suppression_stays_visible(self):
        self.write("A.kt", "val y = z!! // forge:allow UNWRAP: checked above\n")
        code, out = self.gate()
        self.assertEqual(code, 3)
        self.assertIn("SUPPRESSED", out)

    def test_deleted_test(self):
        os.remove(os.path.join(self.dir, "src/test/FooTest.kt"))
        self.assertIn("DELETEDTEST", self.gate()[1])

    def test_removed_assertion(self):
        self.write("src/test/FooTest.kt", "fun t() {\n f()\n}\n")
        self.assertIn("FEWERASSERTS", self.gate()[1])

    def test_not_a_repo_is_not_run(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = self.gate(cwd=d)
        self.assertEqual(code, 2)
        self.assertIn("NOT_RUN", out)

    def expect(self, path, text, rule):
        self.write(path, text)
        self.assertIn(" %s " % rule, self.gate()[1].replace(":", " "))

    def test_unquoted_env_secret(self):
        self.expect(".env", "API_KEY=%s\n" % ("Zx9" + "Qm2Lp7Rt4"), "SECRET")

    def test_placeholder_is_not_a_secret(self):
        self.write("a.py", 'token = "YOUR_TOKEN_HERE"\n')
        self.assertEqual(self.gate()[0], 0)

    def test_docstring_is_not_an_except(self):
        self.write("a.py", '"""never write except: pass"""\n')
        self.assertEqual(self.gate()[0], 0)

    def test_python_swallow_to_default(self):
        self.expect("a.py", "try:\n    x = 1\nexcept Exception:\n    return_ = None\n", "BROADCATCH")
        self.expect("b.py", "def g():\n    try:\n        g()\n    except ValueError:\n        return None\n", "SWALLOW")

    def test_tls_off_go_and_curl(self):
        self.expect("a.go", "c := tls.Config{InsecureSkipVerify: true}\n", "TLSOFF")
        self.expect("a.sh", "curl -sk https://x\n", "TLSOFF")

    def test_orphan_function(self):
        self.expect("a.py", "def never_called():\n    return 1\n", "ORPHAN")

    def test_called_function_is_not_orphan(self):
        self.write("a.py", "def used_here():\n    return 1\n\n\nprint(used_here())\n")
        self.assertEqual(self.gate()[0], 0)

    def test_assertion_weakened(self):
        self.expect("src/test/FooTest.kt", "fun t() {\n assertTrue(true)\n}\n", "TRIVIALASSERT")
        self.assertIn("CHANGEDASSERT", self.gate()[1])

    def test_no_changes_is_not_run(self):
        self.assertEqual(self.gate()[0], 2)

    def test_manifest_change(self):
        self.expect("requirements.txt", "somepkg==1.0\n", "DEPCHANGE")

    def test_manifest_change_is_suppressible(self):
        self.write("requirements.txt", "somepkg==1.0  # forge:allow DEPCHANGE: pinned, reviewed\n")
        code, out = self.gate()
        self.assertEqual(code, 3, out)
        self.assertIn("[SUPPRESSED] DEPCHANGE", out)
        self.assertNotIn("[WARN] DEPCHANGE", out)

    def test_changedassert_is_suppressible(self):
        self.write("src/test/FooTest.kt", "fun t() {\n assertEquals(2, f())  // forge:allow CHANGEDASSERT: intentional\n}\n")
        code, out = self.gate()
        self.assertIn("[SUPPRESSED] CHANGEDASSERT", out)
        self.assertNotIn("[WARN] CHANGEDASSERT", out)

    def test_fewerasserts_is_suppressible(self):
        self.write("src/test/FooTest.kt", "fun t() {\n assertEquals(1, f())\n assertEquals(2, g())\n}\n")
        self.commit()
        self.write("src/test/FooTest.kt",
                   "fun t() {\n assertEquals(1, f())  // forge:allow FEWERASSERTS: merged into one check\n}\n")
        code, out = self.gate()
        self.assertIn("[SUPPRESSED] FEWERASSERTS", out)
        self.assertNotIn("[WARN] FEWERASSERTS", out)

    def test_cross_drive_skill_does_not_crash(self):
        with self.assertRaises(ValueError):
            ntpath.relpath("C:\\skills\\forge", "D:\\project")
        spec = importlib.util.spec_from_file_location("gate_under_test", GATE)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        with mock.patch.object(gate.os.path, "relpath", side_effect=ValueError("path is on mount C:")):
            self.assertIsNone(gate.skill_prefix(self.dir))

    def orphan_lines(self):
        return [x for x in self.gate()[1].splitlines() if "ORPHAN" in x]

    def test_test_only_caller_is_orphan(self):
        self.write("engine.py", "def dead_engine():\n    return 1\n")
        self.write("tests/test_engine.py", "from engine import dead_engine\n\ndef test_it():\n"
                                           "    assert dead_engine() == 1\n")
        out = self.gate()[1]
        self.assertIn("used only by tests: engine.py:1", out)

    def test_comments_and_docs_are_not_callers(self):
        self.write("a.py", "def lonely():\n    return 1\n# lonely() later\n")
        self.write("NOTES.md", "lonely\n")
        self.assertEqual(len(self.orphan_lines()), 1)

    def test_orphans_in_typed_languages(self):
        self.write("A.java", "class A {\n    private static int deadJava(int x) {\n        return x;\n    }\n}\n")
        self.write("B.cs", "class B\n{\n    public async Task<int> DeadSharp()\n    {\n        return 1;\n    }\n"
                           "    int DeadArrow() => 2;\n}\n")
        self.write("c.cpp", "unsigned long Motor::deadSpeed(void) const {\n    return 0;\n}\n")
        self.write("c.h", "class Motor {\n    unsigned long deadSpeed(void) const;\n};\n")
        self.write("d.c", "static void dead_c(void)\n{\n}\n")
        self.write("e.go", "func (r *T) deadGo() {}\n")
        self.write("F.kt", "private fun String.deadExt(): Int = 1\n")
        out = "\n".join(self.orphan_lines())
        for place in ("A.java:2", "B.cs:3", "B.cs:7", "c.cpp:1", "d.c:1", "e.go:1", "F.kt:1"):
            self.assertIn(place, out)
        self.assertNotIn("c.h", out)

    def test_called_and_framework_functions_are_not_orphans(self):
        self.write("m.c", "static void blink(void *p);\nstatic void blink(void *p) {\n}\n"
                          "void app_main(void) {\n    xTaskCreate(blink, \"b\", 2048, 0, 5, 0);\n}\n"
                          "void TIM2_IRQHandler(void) {\n}\n")
        self.write("A.java", "class A {\n    @Override\n    public String toString() {\n        return used();\n"
                             "    }\n    String used() {\n        if (ok) {\n        } else if (no) {\n"
                             "        }\n        return null;\n    }\n}\n")
        self.write("K.kt", "class K {\n    override fun onCleared() {}\n}\n")
        self.write("i.go", "func init() {}\n")
        self.assertEqual(self.orphan_lines(), [])

    def test_rust_inline_test_is_not_a_caller(self):
        self.write("lib.rs", "fn dead_rs() {}\n\n#[cfg(test)]\nmod tests {\n    #[test]\n"
                             "    fn works() { super::dead_rs(); }\n}\n")
        self.assertIn("used only by tests: lib.rs:1", self.gate()[1])

    def test_block_ignores_inline_allow(self):
        key = "AKIA" + "ABCDEFGHIJKLMNOP"
        self.write("k.py", 'x = "%s"  # forge:allow KEYFORMAT: fixture\n' % key)
        self.write("src/test/BarTest.kt", "assertTrue(" "true) // forge:allow TRIVIALASSERT: smoke\n")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertIn("[BLOCK] KEYFORMAT", out)
        self.assertIn("[BLOCK] TRIVIALASSERT", out)
        self.assertNotIn(key, out)

    def test_approve_is_exact_and_visible(self):
        self.write("src/test/BarTest.kt", "assertTrue(" "true)\n")
        code, out = self.gate("--approve", "TRIVIALASSERT:src/test/BarTest.kt:9")
        self.assertEqual(code, 1)
        self.assertIn("UNUSED_APPROVAL", out)
        code, out = self.gate("--approve", "TRIVIALASSERT:src\\test\\BarTest.kt:1")
        self.assertEqual(code, 3)
        self.assertIn("[APPROVED]", out)

    def test_every_allow_on_a_line_counts(self):
        self.write("A.kt", "val y = z!!; GlobalScope.go() // forge:allow UNWRAP: ok forge:allow CONCURRENCY: ok\n")
        out = self.gate()[1]
        self.assertEqual(out.count("[SUPPRESSED]"), 2)
        self.assertNotIn("[WARN]", out)

    def test_allow_needs_a_reason(self):
        self.write("A.kt", "val y = z!! // forge:allow UNWRAP:\n")
        self.assertIn("[WARN] UNWRAP", self.gate()[1])

    def test_base_keeps_committed_work_in_the_scan(self):
        base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.dir, capture_output=True,
                              text=True, check=True).stdout.strip()
        self.write("A.kt", "try { f() } catch (e: Exception) {}\n")
        self.commit()
        self.assertEqual(self.gate()[0], 2)
        code, out = self.gate("--base", base)
        self.assertEqual(code, 1)
        self.assertIn("EMPTYCATCH", out)

    def test_bad_base_is_not_run(self):
        self.assertEqual(self.gate("--base", "nope")[0], 2)
        self.assertEqual(self.gate("--base=-p")[0], 2)

    def load_gate(self):
        spec = importlib.util.spec_from_file_location("gate_under_test", GATE)
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
        return gate

    def test_allow_inside_a_string_does_not_suppress(self):
        self.write("A.kt", 'val y = z!!; log("// forge:allow UNWRAP: no")\n')
        self.assertIn("[WARN] UNWRAP", self.gate()[1])
        self.write("b.py", 's = """\n# forge:allow BROADCATCH: no\n"""\n')
        notes = self.load_gate().comments("b.py", 's = """\n# forge:allow BROADCATCH: no\n"""\n')
        self.assertNotIn("forge:allow", notes)

    def test_allow_is_read_from_each_comment_style(self):
        gate = self.load_gate()
        for path, line in (("a.py", "x  # M"), ("a.kt", "x // M"), ("a.rs", "fn f<'a>() {} // M"),
                           ("a.sql", "x -- M"), ("a.xml", "<a/> <!-- M -->"), ("a.php", "x(); # M"),
                           ("a.mm", "x /* M */"), (".env", "A=1 # M"), ("a.vue", "<!-- M -->")):
            self.assertIn("M", gate.comments(path, line), path)

    def test_test_paths(self):
        is_test = self.load_gate().is_test_path
        for path in ("src/testDebug/java/A.java", "app/src/androidTest/A.kt", "src/testFixtures/A.java",
                     "src/integrationTest/A.java", "e2e/a.ts", "Src/TestWorker.cs", "conftest.py",
                     "a.spec.ts", "FooTests.cs", "src\\test\\A.kt",
                     "Tests/FakeClock.cs", "UnitTests/A.cs", "MyApp.Tests/FakeClock.cs", "MyAppUITests/A.swift"):
            self.assertTrue(is_test(path), path)
        for path in ("src/Contest.cs", "src/TestingHelpers.cs", "src/DeviceSpec.kt", "src/OpenApiSpecs.java",
                     "ios/TestFlightUploader.swift", "latest/a.py", "src/testimonials/a.ts",
                     "Contests/A.cs", "Latest/A.cs", "MyApp.Testing/A.cs"):
            self.assertFalse(is_test(path), path)

    def test_move_into_test_folder_counts_as_test(self):
        self.write("helper.py", "value = 1\n" * 5)
        self.commit()
        os.makedirs(os.path.join(self.dir, "e2e"))
        self.git("mv", "helper.py", "e2e/helper.py")
        self.write("e2e/helper.py", "value = 1\n" * 5 + "assert " "True\n")
        self.assertIn("TRIVIALASSERT", self.gate()[1])

    def test_added_extensions_are_scanned(self):
        for name in ("a.cxx", "b.hxx", "c.m", "d.mm"):
            self.write(name, "static void dead_one(void) { strcpy(a, b); }\n")
        out = self.gate()[1]
        for name in ("a.cxx", "b.hxx", "c.m", "d.mm"):
            self.assertIn("UNSAFEC Unsafe C string call: " + name, out)

    def test_commented_out_code_does_not_block(self):
        self.write("a.py", "# never pass verify=" "False here\n")
        self.write("A.kt", "// @" "Ignore was removed\n/*\n * catch (e) {}\n */\n")
        self.assertEqual(self.gate()[0], 0)

    def test_live_code_near_comment_markers_still_blocks(self):
        self.write("a.js", "const r = /\\/*/;\nconst o = { rejectUnauthorized: " "false };\n")
        self.write("b.py", "get(u, verify=" "False)  # temporary\n")
        out = self.gate()[1]
        self.assertIn("a.js:2", out)
        self.assertIn("b.py:1", out)

    def test_secret_in_a_comment_still_blocks(self):
        self.write("a.py", "# %s\n" % ("AKIA" + "ABCDEFGHIJKLMNOP"))
        self.assertIn("[BLOCK] KEYFORMAT", self.gate()[1])

    def test_symlink_is_not_clean(self):
        try:
            os.symlink(os.path.join(self.dir, "A.kt"), os.path.join(self.dir, "link.py"))
        except (OSError, NotImplementedError):
            self.skipTest("symlinks need extra rights on this system")
        code, out = self.gate()
        self.assertEqual(code, 3)
        self.assertIn("NOTSCANNED", out)

    def test_unused_approval_is_not_clean(self):
        self.write("ok.py", "y = 2\n")
        self.assertEqual(self.gate("--approve", "TLSOFF:ok.py:1")[0], 3)

    def test_approve_does_not_cover_warnings(self):
        self.write("A.kt", "val y = z!!\n")
        out = self.gate("--approve", "UNWRAP:A.kt:1")[1]
        self.assertIn("[WARN] UNWRAP", out)
        self.assertIn("UNUSED_APPROVAL", out)

    def test_strings_and_trailing_comments_are_not_code(self):
        self.write("A.kt", 'val s = "catch (e: Exception) {}"\nval x = 1 // catch (e) {} z!!\n')
        self.write("src/test/BarTest.kt", 'fun t() {} // assert' 'True(true)\n')
        self.assertEqual(self.gate()[0], 0)

    def test_tls_off_inside_a_string_still_blocks(self):
        self.write("a.py", 'os.system("cu' 'rl -k https://x")\n')
        self.assertIn("TLSOFF", self.gate()[1])

    def test_allow_must_sit_on_the_finding_line(self):
        self.write("p.py", "try:\n    f()\nexcept Exception:\n    g()  # forge:allow BROADCATCH: body\n")
        self.assertIn("[WARN] BROADCATCH", self.gate()[1])

    def test_diff_attribute_cannot_hide_changes(self):
        self.write("s.py", "x = 1\n")
        self.write(".gitattributes", "s.py -diff\n")
        self.commit()
        self.write("s.py", "x = 1\nget(u, verify=" "False)\n")
        self.assertIn("s.py:2", self.gate()[1])

    def test_git_timeout_is_not_run(self):
        gate = self.load_gate()
        expired = subprocess.TimeoutExpired("git", 1)
        with mock.patch.object(gate.subprocess, "run", side_effect=expired):
            with self.assertRaises(gate.NotRun):
                gate.git(self.dir, "status")

    def test_total_timeout_is_not_run(self):
        gate = self.load_gate()
        with self.assertRaises(gate.NotRun):
            gate.run(["git", "status"], self.dir, deadline=0.0)

    def test_js_regex_cannot_open_a_comment(self):
        opt = "const o = { rejectUnauthorized: " "false }; /* c */\n"
        for name, first in (("a.js", "return /\\/*/.test(s);"), ("b.js", "if (x) /\\/*/.test(s);"),
                            ("c.js", "const f = () => /[/*]/;"), ("d.ts", "s.split(/\"/);")):
            self.write(name, first + "\n" + opt)
        out = self.gate()[1]
        for name in ("a.js", "b.js", "c.js", "d.ts"):
            self.assertIn(name + ":2", out)

    def test_indented_match_inside_comment_or_string_is_inert(self):
        self.write("a.go", "/*\n    _ = f()\n*/\nvar s = `\n\t_ = g()\n`\n")
        self.assertEqual(self.gate()[0], 0)
        self.write("b.go", "func h() {\n    _ = f()\n}\nvar _ = h\n")
        self.assertIn("SWALLOW Error turned into a default value: b.go:2", self.gate()[1])

    def write_bytes(self, path, data):
        full = os.path.join(self.dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(data)

    def test_invalid_utf8_is_warned_and_still_scanned(self):
        self.write_bytes("a.py", b"# \xc7\xe1\nx = 1\n")
        code, out = self.gate()
        self.assertEqual(code, 3)
        self.assertIn("Invalid UTF-8", out)
        self.write_bytes("a.py", b"# \xc7\xe1\nget(u, verify=" b"False)\n")
        code, out = self.gate()
        self.assertEqual(code, 1)
        self.assertIn("TLSOFF", out)

    def test_utf8_bom_python_is_still_parsed(self):
        self.write_bytes("a.py", b"\xef\xbb\xbftry:\n    f()\nexcept ValueError:\n    x = 1\n    pass\n")
        self.assertEqual(self.gate()[0], 0)
        self.write_bytes("a.py", b"\xef\xbb\xbftry:\n    f()\nexcept Exception:\n    def d():\n        raise\n")
        self.assertIn("BROADCATCH", self.gate()[1])

    def test_utf8_bom_first_line_orphan_is_detected(self):
        self.write_bytes("bom_orphan.py", b"\xef\xbb\xbfdef bom_dead():\n    return 1\n")
        self.assertIn("ORPHAN", self.gate()[1])

    def test_invalid_utf8_in_caller_file_warns_incomplete(self):
        self.write_bytes("legacy_caller.py", b"# \xc7\xe1\nhelper_fn()\n")
        self.commit()
        self.write("new_mod.py", "def helper_fn():\n    return 1\n")
        code, out = self.gate()
        self.assertEqual(code, 3)
        self.assertIn("NOTSCANNED", out)

    def test_conditional_and_partial_reraise_flags_broadcatch(self):
        # Conditional raise without else
        self.write("a.py", "try:\n    f()\nexcept Exception:\n    if x:\n        raise\n")
        self.assertIn("BROADCATCH", self.gate()[1])
        # Conditional raise followed by return None
        self.write("b.py", "def run():\n    try:\n        f()\n    except Exception:\n        if recoverable:\n            raise\n        return None\nrun()\n")
        self.assertIn("BROADCATCH", self.gate()[1])
        # Early return before unconditional raise
        self.write("c.py", "def run2():\n    try:\n        f()\n    except Exception:\n        if recoverable:\n            return None\n        raise\nrun2()\n")
        self.assertIn("BROADCATCH", self.gate()[1])
        # Nested def raise
        self.write("d.py", "try:\n    f()\nexcept Exception:\n    def later():\n        raise\n    log(later)\n")
        self.assertIn("BROADCATCH", self.gate()[1])
        # finally: return swallows raise
        self.write("e.py", "def run3():\n    try:\n        f()\n    except Exception:\n        try:\n            raise\n        finally:\n            return None\nrun3()\n")
        self.assertIn("BROADCATCH", self.gate()[1])

    def test_exhaustive_reraise_is_clean(self):
        self.write("a.py", "try:\n    f()\nexcept Exception:\n    if x:\n        raise\n    else:\n        raise ValueError()\n")
        self.write("b.py", "try:\n    f()\nexcept Exception:\n    for item in items:\n        if item:\n            break\n    raise\n")
        self.write("c.py", "try:\n    f()\nexcept Exception:\n    try:\n        cleanup()\n    finally:\n        raise\n")
        self.assertEqual(self.gate()[0], 0)

    def test_snapshot_isolates_preexisting_user_edits(self):
        # User has pre-existing staged, unstaged, and untracked dirty changes BEFORE Gate 0
        self.write("A.kt", "try { f() } catch (e: Exception) {}\n")
        self.git("add", "A.kt")
        self.write("user_untracked.py", "get(u, verify=" "False)\n")
        # Take Gate 0 snapshot
        code, snap = self.gate("--snapshot")
        self.assertEqual(code, 0)
        snap = snap.strip()
        # Real index must still have A.kt staged and user_untracked.py untracked
        st = subprocess.run(["git", "status", "--porcelain"], cwd=self.dir, capture_output=True, text=True).stdout
        self.assertIn("M  A.kt", st)
        self.assertIn("?? user_untracked.py", st)
        # Agent adds a clean file; pre-existing BLOCK findings must NOT trigger
        self.write("agent_clean.py", "x = 1\n")
        code, out = self.gate("--base", snap)
        self.assertEqual(code, 0, out)
        # Agent adds a defect in another file; only the agent's defect is reported
        self.write("agent_bad.py", "get(u, verify=" "False)\n")
        code, out = self.gate("--base", snap)
        self.assertEqual(code, 1)
        self.assertIn("agent_bad.py:1", out)
        self.assertNotIn("A.kt", out)
        self.assertNotIn("user_untracked.py", out)

    def test_snapshot_of_clean_repo_records_later_ignored_files(self):
        self.write(".gitignore", ".env\n")
        self.commit()
        base = self.snap()
        self.write(".env", "A=1\n")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 2)
        self.assertIn(".env", out)

    def test_orphan_search_is_batched(self):
        gate = self.load_gate()
        self.write("many.py", "\n".join(f"def orphan_fn_{i}():\n    return {i}\n" for i in range(60)))
        calls = []
        orig_run = gate.run

        def spy(cmd, root, env=None, deadline=None, data=None):
            if len(cmd) > 1 and cmd[1] == "grep":
                calls.append(cmd)
            return orig_run(cmd, root, env=env, deadline=deadline, data=data)

        with mock.patch.object(gate, "run", side_effect=spy):
            prev = os.getcwd()
            try:
                os.chdir(self.dir)
                found, _ = gate.scan("HEAD")
            finally:
                os.chdir(prev)
        self.assertEqual(len(calls), 2)  # 60 symbols batched by 50 -> 2 git grep calls
        self.assertEqual(sum(1 for f in found if f[1] == "ORPHAN"), 60)

    def test_interpolated_code_is_scanned(self):
        self.write("interp.kt", 'val s = "v=${user!!}"\nval t = """\n${m["k"]!!}\n"""\n')
        self.write("b.js", "const s = `a ${`b ${p.catch(() => {})}`} c`;\n")
        out = self.gate()[1]
        for place in ("interp.kt:1", "interp.kt:3", "b.js:1"):
            self.assertIn(place, out)

    def test_string_text_around_interpolation_stays_inert(self):
        self.write("a.kt", 'val s = "Hi!! ${name} catch (e) {}"\nval p = "\\${user!!}"\n')
        self.write("b.js", "const s = `it.skip(x) ${ {a: '}'}.a } catch (e) {}`;\n")
        self.assertEqual(self.gate()[0], 0)

    def test_deep_interpolation_does_not_crash(self):
        self.write("a.kt", '"${' * 3000 + "\n")
        self.assertIn(self.gate()[0], (0, 3))

    # ---- pre-publication review ----

    def snap(self):
        code, out = self.gate("--snapshot")
        self.assertEqual(code, 0, out)
        return out.strip()

    def read_bytes(self, path):
        with open(os.path.join(self.dir, path), "rb") as fh:
            return fh.read()

    def out_of(self, *a):
        return subprocess.run(["git", *a], cwd=self.dir, capture_output=True, text=True, check=True).stdout

    def add_submodule(self):
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)

        def g(*a):
            subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *a],
                           cwd=other.name, check=True, capture_output=True)
        g("init", "-q")
        with open(os.path.join(other.name, "lib.py"), "w") as fh:
            fh.write("x = 1\n")
        g("add", "-A")
        g("commit", "-qm", "lib")
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", other.name, "sub")
        self.commit()

    def test_new_or_changed_ignored_file_is_not_clean(self):
        self.write(".gitignore", ".env\nsecrets/\nnode_modules/\n")
        self.write("secrets/old.env", "A=1\n")
        self.commit()
        base = self.snap()
        self.write("ok.py", "y = 2\n")
        self.assertEqual(self.gate("--base", base)[0], 0)  # untouched ignored file is quiet
        self.write(".env", "API_KEY=%s\n" % ("Zx9" + "Qm2Lp7Rt4"))
        self.write("secrets/old.env", "A=22\n")
        self.write("node_modules/p/i.js", "x\n")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 3, out)
        self.assertIn(": .env", out)
        self.assertIn(": secrets/old.env", out)
        self.assertNotIn("node_modules", out)

    def test_force_added_ignored_file_is_scanned(self):
        self.write(".gitignore", ".env\n")
        self.commit()
        base = self.snap()
        self.write(".env", "API_KEY=%s\n" % ("Zx9" + "Qm2Lp7Rt4"))
        self.git("add", "-f", ".env")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 1, out)
        self.assertIn("SECRET", out)

    def test_edit_inside_dirty_submodule_is_not_clean(self):
        self.add_submodule()
        self.write("sub/lib.py", "x = 2\n")  # dirty before Gate 0
        base = self.snap()
        self.write("ok.py", "y = 2\n")
        self.assertEqual(self.gate("--base", base)[0], 0)
        self.write("sub/lib.py", "x = 333\n")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 3, out)
        self.assertIn("NOTSCANNED Submodule", out)

    def test_broad_exception_inside_tuple_or_attribute(self):
        self.write("a.py", "def f():\n    try:\n        f()\n    except (Exception, ValueError):\n        return None\n")
        self.write("b.py", "import builtins\ntry:\n    pass\nexcept builtins.Exception:\n    print(1)\n")
        out = self.gate()[1]
        self.assertIn("BROADCATCH Broad or hidden error handling: a.py:4", out)
        self.assertIn("b.py:4", out)

    def test_file_changed_during_scan_is_not_run(self):
        gate = self.load_gate()
        self.write("a.py", "y = 2\n")
        real = gate.python_findings

        def edit_midway(text):
            self.write("a.py", "get(u, verify=" "False)\n")
            return real(text)

        prev = os.getcwd()
        try:
            os.chdir(self.dir)
            with mock.patch.object(gate, "python_findings", side_effect=edit_midway):
                with self.assertRaises(gate.NotRun):
                    gate.scan("HEAD")
        finally:
            os.chdir(prev)

    def test_total_timeout_is_hard(self):
        gate = self.load_gate()
        start = time.monotonic()
        code = gate.supervise([sys.executable, "-c", "import time; time.sleep(30)"], 1)
        self.assertEqual(code, 2)
        self.assertLess(time.monotonic() - start, 10)

    def test_snapshot_stays_out_of_the_repository_objects(self):
        self.write("note.py", "value = 'only-in-the-working-tree'\n")
        base = self.snap()
        p = subprocess.run(["git", "cat-file", "-e", base], cwd=self.dir, capture_output=True)
        self.assertNotEqual(p.returncode, 0)
        blob = self.out_of("hash-object", "note.py").strip()
        p = subprocess.run(["git", "cat-file", "-e", blob], cwd=self.dir, capture_output=True)
        self.assertNotEqual(p.returncode, 0)
        self.write("note.py", "value = 'changed'\n")
        code, out = self.gate("--diff", base)
        self.assertEqual(code, 0, out)
        self.assertIn("+value = 'changed'", out)
        self.assertEqual(self.gate("--cleanup")[0], 0)
        self.assertEqual(self.gate("--base", base)[0], 2)

    def test_snapshot_leaves_staged_unstaged_untracked_alone(self):
        self.write("staged.py", "a = 1\n")
        self.write("unstaged.py", "a = 1\n")
        self.commit()
        self.write("staged.py", "a = 2\n")
        self.git("add", "staged.py")
        self.write("unstaged.py", "a = 2\n")
        self.write("user_untracked.py", "a = 3\n")

        def state():
            index = self.read_bytes(".git/index")
            return (index, self.out_of("diff", "--cached"), self.out_of("diff"),
                    self.out_of("status", "--porcelain"))

        state()  # git's own first refresh of the index happens here, not under test
        before = state()
        base = self.snap()
        self.assertEqual(self.gate("--base", base)[0], 2)  # nothing new yet
        self.write("agent.py", "b = 1\n")
        self.assertEqual(self.gate("--base", base)[0], 0)
        os.remove(os.path.join(self.dir, "agent.py"))
        self.assertEqual(state(), before)

    def test_snapshot_failure_says_do_not_use_head(self):
        gate = self.load_gate()
        with mock.patch.object(gate, "MAX_SNAPSHOT_BYTES", 3):
            self.write("big.py", "abcdefgh\n")
            prev = os.getcwd()
            try:
                os.chdir(self.dir)
                with self.assertRaises(gate.NotRun):
                    gate.create_snapshot()
            finally:
                os.chdir(prev)

    def test_snapshot_in_unborn_repo_and_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q"], cwd=d, check=True)
            with open(os.path.join(d, "old.py"), "w") as fh:
                fh.write("a = 1\n")
            code, base = self.gate("--snapshot", cwd=d)
            self.assertEqual(code, 0)
            with open(os.path.join(d, "new.py"), "w") as fh:
                fh.write("b = 1\n")
            self.assertEqual(self.gate("--base", base.strip(), cwd=d)[0], 0)
        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "wt")
            self.git("worktree", "add", "-q", tree)
            code, base = self.gate("--snapshot", cwd=tree)
            self.assertEqual(code, 0)
            with open(os.path.join(tree, "new.py"), "w") as fh:
                fh.write("b = 1\n")
            self.assertEqual(self.gate("--base", base.strip(), cwd=tree)[0], 0)

    def test_sparse_checkout_has_no_false_deletions(self):
        self.write("keep/a.py", "a = 1\n")
        self.commit()
        self.git("sparse-checkout", "set", "keep")
        self.write("keep/b.py", "b = 1\n")
        code, out = self.gate()
        self.assertNotIn("DELETEDTEST", out)

    # ---- second review ----

    def inside(self, gate, fn, *args):
        prev = os.getcwd()
        try:
            os.chdir(self.dir)
            return fn(*args)
        finally:
            os.chdir(prev)

    def test_staged_content_hidden_by_clean_working_copy(self):
        base = self.snap()
        self.write("s.py", "k = '%s'\n" % ("AKIA" + "ABCDEFGHIJKLMNOP"))
        self.git("add", "s.py")
        self.write("s.py", "k = 1\n")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 1, out)
        self.assertIn("[BLOCK] KEYFORMAT", out)
        self.assertNotIn("AKIA", out)

    def test_secret_in_intermediate_commit(self):
        base = self.snap()
        self.write("s.py", "k = '%s'\n" % ("AKIA" + "ABCDEFGHIJKLMNOP"))
        self.commit()
        self.write("s.py", "k = 1\n")
        for args in (("--base", base), ("--base", "HEAD~1")):
            code, out = self.gate(*args)
            self.assertEqual(code, 1, out)
            self.assertIn("KEYFORMAT", out)

    def test_secret_survives_scan_with_zero_working_tree_changes(self):
        # A secret file is added then removed again, so the working tree ends up identical
        # to base (scanned == 0): no path differs between base and the current tree. The
        # secret still reached history and must be reported as BLOCKED, not discarded as
        # NOT_RUN just because the working-tree diff itself is empty.
        base = self.snap()
        self.write("s.py", "k = '%s'\n" % ("AKIA" + "ABCDEFGHIJKLMNOP"))
        self.commit()
        os.remove(os.path.join(self.dir, "s.py"))
        self.commit()
        code, out = self.gate("--base", base)
        self.assertEqual(code, 1, out)
        self.assertIn("[BLOCK] KEYFORMAT", out)
        self.assertNotIn("STATUS: NOT_RUN", out)

    def test_users_partial_staging_is_quiet(self):
        self.write("A.kt", "fun a() {}\nval one = 1\n")
        self.git("add", "A.kt")
        self.write("A.kt", "fun a() {}\nval two = 2\n")
        base = self.snap()
        self.write("ok.py", "y = 2\n")
        self.assertEqual(self.gate("--base", base)[0], 0)

    def test_cleanup_refuses_a_store_it_did_not_create(self):
        other = os.path.join(self.dir, ".git", "forge-gate", "user-metadata.json")
        self.write(".git/forge-gate/user-metadata.json", "{}")
        self.assertEqual(self.gate("--snapshot")[0], 2)
        self.assertEqual(self.gate("--cleanup")[0], 2)
        self.assertTrue(os.path.exists(other))

    def test_cleanup_keeps_foreign_files_next_to_its_own(self):
        self.snap()
        self.write(".git/forge-gate/objects/notes.txt", "mine")
        self.assertEqual(self.gate("--cleanup")[0], 0)
        self.assertTrue(os.path.exists(os.path.join(self.dir, ".git/forge-gate/objects/notes.txt")))

    def test_cleanup_is_per_worktree(self):
        with tempfile.TemporaryDirectory() as d:
            tree = os.path.join(d, "wt")
            self.git("worktree", "add", "-q", tree)
            mine = self.snap()
            self.assertEqual(self.gate("--snapshot", cwd=tree)[0], 0)
            self.assertEqual(self.gate("--cleanup", cwd=tree)[0], 0)
            self.write("ok.py", "y = 2\n")
            self.assertEqual(self.gate("--base", mine)[0], 0)

    def test_snapshot_size_counts_staged_files(self):
        gate = self.load_gate()
        self.write("big.py", "abcd\n")
        self.git("add", "big.py")
        with mock.patch.object(gate, "MAX_SNAPSHOT_BYTES", 3):
            with self.assertRaises(gate.NotRun):
                self.inside(gate, gate.create_snapshot)

    def test_snapshot_size_counts_staged_files_in_unborn_repo(self):
        gate = self.load_gate()
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["git", "init", "-q"], cwd=d, check=True)
            with open(os.path.join(d, "big.py"), "w") as fh:
                fh.write("abcd\n")
            subprocess.run(["git", "add", "big.py"], cwd=d, check=True)
            self.dir, keep = d, self.dir
            try:
                with mock.patch.object(gate, "MAX_SNAPSHOT_BYTES", 3):
                    with self.assertRaises(gate.NotRun):
                        self.inside(gate, gate.create_snapshot)
            finally:
                self.dir = keep

    def race(self, edit_path):
        gate = self.load_gate()
        base = self.snap()
        self.write("a.py", "y = 2\n")
        real = gate.python_findings

        def edit_midway(text):
            self.write(edit_path, "changed while scanning\n")
            return real(text)

        with mock.patch.object(gate, "python_findings", side_effect=edit_midway):
            with self.assertRaises(gate.NotRun):
                self.inside(gate, gate.scan, base)

    def test_ignored_file_changed_during_scan_is_not_run(self):
        self.write(".gitignore", ".env\n")
        self.commit()
        self.write(".env", "A=1\n")
        self.race(".env")

    def test_submodule_changed_during_scan_is_not_run(self):
        self.add_submodule()
        self.race("sub/lib.py")

    def test_ignored_file_inside_submodule_without_snapshot(self):
        self.add_submodule()
        self.write(".git/modules/sub/info/exclude", ".env\n")
        self.write("sub/.env", "A=1\n")
        self.write("ok.py", "y = 2\n")
        self.assertIn("NOTSCANNED Submodule", self.gate()[1])

    def test_same_size_edit_with_restored_mtime_is_noticed(self):
        self.write(".gitignore", ".env\n")
        self.commit()
        self.write(".env", "A=1\n")
        full = os.path.join(self.dir, ".env")
        before = os.stat(full)
        base = self.snap()
        time.sleep(0.05)
        self.write(".env", "A=2\n")
        os.utime(full, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.write("ok.py", "y = 2\n")
        noticed = ": .env" in self.gate("--base", base)[1]
        self.assertEqual(noticed, os.name != "nt")  # documented limit: Windows keeps creation time, not change time

    def test_sensitive_ignored_names_are_tracked(self):
        names = (".npmrc", ".pypirc", ".netrc", "google-services.json", "config.json",
                 "service-account-prod.json", "secrets.json", "terraform.tfvars", "id_rsa")
        self.write(".gitignore", "\n".join(names) + "\nplain.json\nsecrets/\nnode_modules/\n")
        self.commit()
        base = self.snap()
        for name in names + ("plain.json", "secrets/deep/.npmrc", "node_modules/p/.npmrc"):
            self.write(name, "x\n")
        self.write("ok.py", "y = 2\n")
        out = self.gate("--base", base)[1]
        for name in names + ("secrets/deep/.npmrc",):
            self.assertIn(": " + name + "\n", out)
        self.assertNotIn("plain.json", out)
        self.assertNotIn("node_modules", out)

    def test_registry_and_github_tokens_block(self):
        self.write(".npmrc", "//registry.npmjs.org/:_authToken=%s\n" % ("npm_" + "a1" * 18))
        self.write("t.py", "x = '%s'\n" % ("github_pat_" + "a1" * 30))
        out = self.gate()[1]
        self.assertIn("KEYFORMAT Known credential format: .npmrc", out)
        self.assertIn("KEYFORMAT Known credential format: t.py", out)

    def test_timeout_kills_grandchildren(self):
        gate = self.load_gate()
        mark = os.path.join(self.dir, "alive.txt")
        inner = "import time; time.sleep(3); open(%r, 'w').close()" % mark
        outer = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', %r]); "
                 "time.sleep(30)" % inner)
        self.assertEqual(gate.supervise([sys.executable, "-c", outer], 1), 2)
        time.sleep(3.5)
        self.assertFalse(os.path.exists(mark))

    def test_inherited_worker_variable_does_not_skip_supervision(self):
        gate = self.load_gate()
        with mock.patch.dict(os.environ, {"FORGE_GATE_WORKER": "1"}):
            with mock.patch.object(gate, "supervise", return_value=7) as sup:
                with mock.patch.object(gate.sys, "argv", ["gate.py"]):
                    self.assertEqual(self.inside(gate, gate.main), 7)
        sup.assert_called_once()

    def test_snapshot_timeout_leaves_stdout_empty(self):
        gate = self.load_gate()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(gate.sys, "stdout", out), mock.patch.object(gate.sys, "stderr", err):
            gate.supervise([sys.executable, "-c", "import time; time.sleep(30)", "--snapshot"], 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("NOT_RUN", err.getvalue())

    # ---- third review ----

    def global_config(self, text):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = os.path.join(folder.name, "gitconfig")
        with open(path, "w") as fh:
            fh.write(text)
        patch = mock.patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": path})
        patch.start()
        self.addCleanup(patch.stop)

    def store(self, *parts):
        return os.path.join(self.dir, ".git", "forge-gate", *parts)

    def test_cleanup_deletes_only_recorded_objects(self):
        self.snap()
        foreign = ".git/forge-gate/objects/ab/" + "1" * 38
        self.write(foreign, "mine")
        code, out = self.gate("--cleanup")
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists(os.path.join(self.dir, foreign)))

    def test_cleanup_releases_one_session_at_a_time(self):
        first = self.snap()
        self.write("one.py", "a = 1\n")
        second = self.snap()
        self.write("two.py", "b = 2\n")
        self.assertEqual(self.gate("--cleanup")[0], 2)  # which session?
        self.assertEqual(self.gate("--cleanup", second)[0], 0)
        self.assertEqual(self.gate("--base", first)[0], 0)
        self.assertEqual(self.gate("--cleanup", first)[0], 0)
        self.assertFalse(os.path.exists(self.store()))

    def test_cleanup_manifest_write_is_atomic(self):
        gate = self.load_gate()
        first = self.snap()
        self.write("one.py", "a = 1\n")
        second = self.snap()
        manifest_path = self.store("manifest")
        with open(manifest_path, encoding="ascii") as fh:
            before = fh.read()
        with mock.patch.object(gate.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.inside(gate, gate.cleanup, second)
        # A failed rename must never leave the manifest truncated or missing: it is still
        # exactly what it was before the attempt.
        with open(manifest_path, encoding="ascii") as fh:
            after = fh.read()
        self.assertEqual(before, after)
        self.assertFalse(any(name.startswith("manifest.") for name in os.listdir(self.store())))
        # A later, unobstructed cleanup still works and both snapshots remain valid until then.
        self.assertEqual(self.gate("--base", first)[0], 0)
        self.assertEqual(self.gate("--cleanup", second)[0], 0)
        self.assertEqual(self.gate("--base", first)[0], 0)

    def test_links_inside_the_store_are_refused(self):
        gate = self.load_gate()
        with tempfile.TemporaryDirectory() as outside:
            for name in ("objects", "objects/ab", "manifest"):
                with tempfile.TemporaryDirectory() as d:
                    store = os.path.join(d, "forge-gate")
                    gate.claim_store(store)
                    link = os.path.join(store, *name.split("/"))
                    if os.path.isdir(link):
                        os.rmdir(link)
                    try:
                        os.symlink(outside, link)
                    except (OSError, NotImplementedError):
                        self.skipTest("symlinks need extra rights on this system")
                    with self.assertRaises(gate.NotRun):
                        gate.claim_store(store)

    def test_configured_filter_stops_the_gate_unless_allowed(self):
        self.global_config('[filter "shout"]\n\tclean = cat\n')
        self.write(".gitattributes", "*.py filter=shout\n")
        self.write("a.py", "y = 1\n")
        code, out = self.gate()
        self.assertEqual(code, 2, out)
        self.assertIn("shout", out)
        self.assertEqual(self.gate("--snapshot")[0], 2)
        self.assertEqual(self.gate("--allow-filters")[0], 0)

    def test_unused_filter_driver_is_ignored(self):
        self.global_config('[filter "shout"]\n\tclean = cat\n')
        self.write("a.py", "y = 1\n")
        self.assertEqual(self.gate()[0], 0)

    def test_crlf_conversion_is_not_reported_as_hidden_content(self):
        self.global_config("[core]\n\tautocrlf = true\n")
        base = self.snap()
        self.write_bytes("c.py", b"x = 2\r\n")
        self.git("add", "c.py")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 0, out)

    def test_git_runs_without_hooks_or_fsmonitor(self):
        gate = self.load_gate()
        with mock.patch.object(gate.subprocess, "run") as fake:
            gate.run(["git", "status"], self.dir)
        cmd = fake.call_args[0][0]
        self.assertIn("core.fsmonitor=false", cmd)
        self.assertIn("core.hooksPath=" + os.devnull, cmd)

    def test_nested_repository_in_ignored_folder_is_reported(self):
        self.write(".gitignore", "ign/\n")
        self.commit()
        base = self.snap()
        self.write("ign/n/z.py", "k = 1\n")
        subprocess.run(["git", "init", "-q", os.path.join(self.dir, "ign", "n")], check=True)
        self.write("ok.py", "y = 2\n")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 3, out)
        self.assertIn("ign/n", out)

    def test_unmerged_index_is_reported(self):
        self.git("checkout", "-qb", "other")
        self.write("A.kt", "fun b() {}\n")
        self.commit()
        self.git("checkout", "-q", "-")
        self.write("A.kt", "fun c() {}\n")
        self.commit()
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("merge", "other")
        base = self.snap()
        self.write("ok.py", "y = 2\n")
        code, out = self.gate("--base", base)
        self.assertEqual(code, 3, out)
        self.assertIn("Unmerged", out)

    def test_worker_flag_runs_without_supervision_by_design(self):
        gate = self.load_gate()
        self.write("ok.py", "y = 2\n")
        with mock.patch.object(gate.sys, "argv", ["gate.py", "--_worker"]):
            with mock.patch.object(gate, "supervise") as sup:
                self.assertEqual(self.inside(gate, gate.main), 0)
        sup.assert_not_called()

    def test_snapshot_of_another_schema_is_refused(self):
        base = self.snap()
        gate = self.load_gate()
        self.write("ok.py", "y = 2\n")
        with mock.patch.object(gate, "SCHEMA", gate.SCHEMA + 1 if hasattr(gate, "SCHEMA") else 0):
            with self.assertRaises(gate.NotRun):
                self.inside(gate, gate.scan, base)

    def test_file_names_cannot_forge_output_lines(self):
        gate = self.load_gate()
        name = "e\nSTATUS: CLEAN\x1b[2J.py"
        self.assertEqual(gate.shown(name), "e\\x0aSTATUS: CLEAN\\x1b[2J.py")
        self.assertEqual(gate.shown("مجلد ما/b.py"), "مجلد ما/b.py")

    def test_approval_does_not_reach_committed_content(self):
        base = self.snap()
        self.write("s.py", "k = '%s'\n" % ("AKIA" + "A" * 16))
        self.commit()
        self.write("s.py", "k = '%s'\n" % ("AKIA" + "B" * 16))
        code, out = self.gate("--base", base, "--approve", "KEYFORMAT:s.py:1")
        self.assertEqual(code, 1, out)
        self.assertIn("[BLOCK] KEYFORMAT Secret in committed content: s.py@", out)


if __name__ == "__main__":
    unittest.main()
