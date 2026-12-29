#!/usr/bin/env python3
"""Pattern gate for changed lines. Python 3.9+, standard library, needs git.

Exit: 0 clean of detected patterns, 1 blocked, 2 not run, 3 warnings.
Prints locations only, never matched text.

Use --snapshot at Gate 0 to capture a baseline commit SHA that includes
pre-existing user edits without modifying the working tree, index, or stash.
Snapshot objects go to <git-dir>/forge-gate (one store per worktree), not to
the repository's object store. --diff BASE shows the changes since it; --cleanup removes the store.

Inline "forge:allow RULE: reason" silences warnings only. A BLOCK finding is
overridden only by --approve RULE:path:line, after the user agrees.
"""
import argparse
import ast
import bisect
from collections import Counter
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

MAX_BYTES = 2_000_000
GIT_TIMEOUT = 60
TOTAL_TIMEOUT = 120
GREP_BATCH = 50
MAX_SNAPSHOT_BYTES = 200_000_000  # changed and untracked files copied by --snapshot
MAX_IGNORED = 5000
MARKER = "forge-gate.marker"
MARKER_TEXT = "forge-gate snapshot store v1\n"
MANIFEST_FILE = "manifest"  # the objects and snapshots this script created
SCHEMA = 3  # of the state recorded in a snapshot
ALLOW_FILTERS = False  # set by --allow-filters
# Repository settings that would run a program while the gate reads the tree.
GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull]
CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
OBJECT_DIR = re.compile(r"^[0-9a-f]{2}$")
OBJECT_FILE = re.compile(r"^(?:[0-9a-f]{38}|[0-9a-f]{62}|tmp_obj_\w+)$")
SNAPSHOT_SUBJECT = "forge-gate snapshot"
STATE_PREFIX = "forge-gate-state: "
# Ignored files under these folders are tool output and are not tracked.
NOISE = re.compile(r"(^|/)(node_modules|\.gradle|build|dist|target|__pycache__|\.venv|venv|\.next|Pods|\.dart_tool|\.idea|\.kotlin|\.cxx|coverage)/")
KEYFILE = re.compile(r"\.(pem|key|p8|p12|pfx|ppk|jks|keystore|asc|tfvars|tfstate)$", re.IGNORECASE)
# Credential files that an extension does not give away.
SENSITIVE_NAME = re.compile(
    r"(^|/)(\.npmrc|\.pypirc|\.netrc|_netrc|\.git-credentials|\.htpasswd|\.dockercfg|kubeconfig|id_(rsa|dsa|ecdsa|ed25519)"
    r"|google-services\.json|GoogleService-Info\.plist|config\.json|appsettings[\w.-]*\.json"
    r"|(client[_-])?secrets?[\w.-]*\.json|credentials[\w.-]*(\.json)?|service[_-]?account[\w.-]*\.json)$", re.IGNORECASE)
CODE = {".kt", ".kts", ".java", ".js", ".mjs", ".cjs", ".mts", ".cts", ".jsx", ".ts", ".tsx", ".py", ".rs", ".go",
        ".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hxx", ".m", ".mm", ".cs", ".swift", ".dart", ".php",
        ".rb", ".ino", ".xml", ".vue", ".svelte", ".sh", ".sql", ".gradle"}
CONFIG = re.compile(r"(^|/)\.env(\.\w+)?$|\.(env|ya?ml|properties|ini|toml|conf|cfg)$")
I = re.IGNORECASE

# (level, rule id, label, regex, code files only)
RULES = [
    ("BLOCK", "SECRET", "Possible secret", re.compile(
        r"(?:api[_-]?key|secret(?:[_-]?key)?|passw(?:or)?d|pwd|access[_-]?token|auth[_-]?token|token)"
        r"[\"']?\s*(?::\s*[\w?]+\s*)?[:=]\s*[\"'][^\"'\s]{8,}[\"']", I), False),
    ("BLOCK", "KEYFORMAT", "Known credential format", re.compile(
        r"AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{36}|sk_live_[A-Za-z0-9]{8,}|AIza[0-9A-Za-z_-]{35}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
        r"|npm_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{50,}"
        r"|sk-(?:ant|proj)-[A-Za-z0-9_-]{32,}|xox[abprs]-[0-9]{8,}-[A-Za-z0-9-]{8,}"
        r"|\b(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|amqps?)://[^\s:/@\"']+:[^\s@/\"'$<{]{8,}@"), False),
    ("BLOCK", "EMPTYCATCH", "Empty or comment-only catch", re.compile(
        r"\bcatch\s*(?:\([^)]*\)\s*)?\{(?:\s|\bUnit\b|//[^\n]*\n|/\*.*?\*/)*\}"
        r"|\.catch\(\s*(?:\(\s*\w*\s*\)|\w+)\s*=>\s*\{\s*\}\s*\)", re.S), True),
    ("BLOCK", "EMPTYEXCEPT", "except that only passes", re.compile(
        r"\bexcept\b[^\n:]*:[ \t]*(?:#[^\n]*)?\s*(?:pass\b|\.\.\.)"), True),
    ("BLOCK", "TLSOFF", "TLS verification disabled", re.compile(
        r"trustall|\bverify\s*=\s*False\b|rejectUnauthorized\s*:\s*false|ALLOW_ALL_HOSTNAME"
        r"|InsecureSkipVerify\s*:\s*true|NODE_TLS_REJECT_UNAUTHORIZED\W+0|\bcurl\b[^\n|;]*\s(?:-[a-zA-Z]*k[a-zA-Z]*|--insecure)\b"
        r"|\b_create_unverified_context\b|\bCERT_NONE\b|\bcheck_hostname\s*=\s*False\b|\bInsecureSkipVerify\s*=\s*true\b", I), True),
    ("BLOCK", "SKIPTEST", "Disabled or focused test", re.compile(
        r"@Ignore\b|@Disabled\b|\b(?:it|test|describe)\.(?:skip|only)\(|\bxit\("
        r"|\bself\.skipTest\(|\bpytestmark\s*=[^\n]*\b(?:skip|xfail)|\b(?:it|test)\.(?:todo|fixme)\(|#\[ignore\b|@(?:pytest\.mark|unittest)\.(?:skip|xfail)|\bpytest\.(?:skip|xfail)\(|\bt\.Skip(?:Now|f)?\("), True),
    ("WARN", "SWALLOW", "Error turned into a default value", re.compile(
        r"\bcatch\s*(?:\([^)]*\)\s*)?\{\s*(?:return\s*(?:null|false|None)?\s*;?|null)\s*\}"
        r"|^[ \t]*_(?:\s*,\s*_)*\s*=\s*[\w.]+\(", re.M), True),
    ("WARN", "SQLBUILD", "SQL built from strings", re.compile(
        r"""(?:\bf["']|`)\s*(?:SELECT\s[^"'`\n]*\sFROM|INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM)\b[^\n]*?\$?\{""", I), True),
    ("WARN", "DESTRUCTIVE", "Destructive data statement", re.compile(
        r"\b(?:DROP\s+(?:TABLE|DATABASE|COLUMN)|TRUNCATE\s+TABLE)\b|fallbackToDestructiveMigration", I), True),
    ("WARN", "MOCKDATA", "Mock or fake data outside tests", re.compile(
        r"\b(?:mock|fake|dummy)(?:[A-Z_]\w*)\b|lorem ipsum"), True),
    ("WARN", "UNWRAP", "Force unwrap", re.compile(r"[\w)\]]!!|\.unwrap\(\)"), True),
    ("WARN", "CONCURRENCY", "Unowned or blocking concurrency", re.compile(
        r"\bGlobalScope\b|\brunBlocking\b|\bThread\.sleep\b"), True),
    ("WARN", "ERRORERASED", "Failure reason may be erased; check every caller still tells the cases apart", re.compile(
        r"\.getOrNull\s*\(\s*\)|\.getOrDefault\s*\([^,()\n]*\)|\.getOrElse\s*\{"), True),
    ("WARN", "BROADCATCH", "Broad or hidden error handling", re.compile(
        r"catch\s*\([^)]*\b(?:Exception|Throwable)\b|\bexcept\s*:|\brunCatching\b|printStackTrace"), True),
    ("WARN", "UNSAFEC", "Unsafe C string call", re.compile(r"(?<![\w.])(?:strcpy|strcat|sprintf|gets)\s*\("), True),
    ("WARN", "EXPOSED", "Exported component or cleartext traffic", re.compile(
        r"android:(?:exported|usesCleartextTraffic)\s*=\s*\"true\""), True),
    ("WARN", "UNFINISHED", "Unfinished work marker", re.compile(r"\b(?:TODO|FIXME|HACK|NotImplementedError)\b"), True),
]
ALLOW = re.compile(r"forge:allow[ \t]+([A-Z]+)[ \t]*:[ \t]*(?!forge:)\S+")
TEST_DIR = re.compile(
    r"(^|/)(?:tests?|__tests__|androidTest\w*|test(?:Debug|Release|Fixtures|Unit)\w*|integrationTest|unitTest"
    r"|functionalTest|commonTest|jvmTest|iosTest|e2e|specs?"
    # .NET and Xcode: Tests/, UnitTests/, MyApp.Tests/, MyAppTests/. The capital T keeps Contests/ out.
    r"|Tests?|[^/]*\.Tests?|[^/]*[A-Za-z0-9]Tests)/")
# Bare "Spec" is left out on purpose: DeviceSpec.kt and OpenApiSpec.java are production code.
TEST_FILE = re.compile(
    r"(^|/)(?:test_[^/]+|conftest\.py|[^/]*(?:_tests?|_spec|\.test|\.spec|Test|Tests)\.[^./]+"
    r"|Test[A-Z0-9][^/]*\.(?:cs|java|kt))$")


def is_test_path(path):
    path = path.replace("\\", "/")
    return bool(TEST_DIR.search(path) or TEST_FILE.search(path))


# Where a match is inert. TLSOFF still reads strings: a shell command or env name can live in one.
# Rules in neither set read everything: secrets leak from comments, SQL lives in strings.
SKIP_STRINGS = {"EMPTYCATCH", "EMPTYEXCEPT", "SKIPTEST", "TRIVIALASSERT", "SWALLOW", "BROADCATCH", "UNWRAP",
                "CONCURRENCY", "UNSAFEC", "ERRORERASED"}
SKIP_COMMENTS = {"TLSOFF"}
# The skill and the hook settings inside a project decide what gets checked.
SKILL_COPY = re.compile(r"(^|/)\.(?:claude|agents?)/skills/forge-engineering/")
HOOK_SETTINGS = re.compile(r"(^|/)\.claude/settings(?:\.local)?\.json$")
ASSERT = re.compile(r"\bassert|\bexpect\s*\(", I)
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")
WORD = re.compile(r"\w+")


PLACEHOLDER = re.compile(r"your[_-]|_here\b|example|change[_-]?me|placeholder|dummy|x{4,}|\*{4,}|<[^>]+>|\$\{|\{\{"
                         r"|^(?:password|passwd|token|secret)(?:[_-](?:field|label|input|hint|name|key|id))$", I)
CONFIGSECRET = re.compile(r"^[ \t]*(?:export\s+)?[\w.-]*(?:api[_-]?key|secret|passw(?:or)?d|pwd|token)[\w.-]*[ \t]*[:=][ \t]*"
                          r"(?![\"'])([^\s#]{8,})", I | re.M)
MANIFEST = re.compile(r"(^|/)(package\.json|requirements[\w-]*\.txt|pyproject\.toml|Cargo\.toml|go\.mod|pubspec\.yaml"
                      r"|build\.gradle(\.kts)?|libs\.versions\.toml|pom\.xml|[\w.-]+\.csproj)$")
# Functions introduced by a keyword: Python, Kotlin, Go, Rust, JS, Swift, PHP.
DEFINE = re.compile(
    r"^[ \t]*(?:@[\w.]+(?:\([^)\n]*\))?[ \t]+)*"
    r"(?:(?:export|default|public|private|internal|protected|static|async|suspend|open|final|override|abstract"
    r"|inline|operator|infix|tailrec|actual|expect|external|unsafe|const|extern|mutating|pub(?:\([^)\n]*\))?)[ \t]+)*"
    r"(?:def|fun|func|fn|function)\b[ \t]*\*?[ \t]*(?:<[^>\n]*>[ \t]*)?(?:\([^)\n]*\)[ \t]*)?(?:[\w<>?,]+\.)*"
    r"(?P<name>[A-Za-z_]\w{2,})[ \t]*[(<\[]", re.M)
# Functions introduced by a return type: C, C++, Java, C#. End "{" or "=>" is a definition, ";" a prototype.
_MODS = (r"public|private|protected|internal|static|final|abstract|synchronized|native|virtual|inline|extern"
         r"|constexpr|consteval|friend|explicit|async|override|sealed|unsafe|partial|readonly|new|volatile|IRAM_ATTR")
CDEFINE = re.compile(
    r"^[ \t]*(?:(?:@[\w.]+(?:\([^)\n]*\))?|\[[^\]\n]*\])\s*)*"
    r"(?:(?:" + _MODS + r")[ \t]+)*(?:<[^>\n]*>[ \t]+)?"
    r"(?:(?:unsigned|signed|struct|enum|long|short|const)[ \t]+)*"
    r"(?P<type>[A-Za-z_][\w:.]*(?:<[^;(){}=\n]*>)?(?:\[[\], ]*\])*\??)"
    r"(?:[ \t]*[*&]+[ \t]*|\s+)(?:(?:const|IRAM_ATTR|WINAPI|CALLBACK|__stdcall)[ \t]+)?"
    r"(?:[A-Za-z_]\w*(?:<[^<>\n]*>)?::)*(?P<name>[A-Za-z_]\w{2,})(?:<[^<>()\n]*>)?[ \t]*"
    r"\([^;{}()]*(?:\([^;{}()]*\)[^;{}()]*)*\)"
    r"[^;{}()=]*(?:=[ \t]*(?:0|default|delete)[ \t]*)?(?P<end>\{|=>|;)", re.M)
CLIKE = {".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hxx", ".m", ".mm", ".ino", ".java", ".cs"}
KEYWORD_LANGS = {".py", ".kt", ".kts", ".go", ".rs", ".js", ".mjs", ".cjs", ".mts", ".cts", ".jsx", ".ts", ".tsx", ".swift", ".php",
                 ".vue", ".svelte", ".gradle"}
NOT_TYPES = {"return", "else", "new", "throw", "case", "await", "delete", "goto", "sizeof", "co_await",
             "co_return", "yield", "typedef", "using", "namespace", "class", "record", "struct", "public",
             "private", "protected", "internal", "static", "operator", "do"}
# Called by a runtime, never by name in the project.
ENTRY_POINTS = {"main", "Main", "WinMain", "wWinMain", "DllMain", "app_main", "setup", "loop", "init",
                "if", "for", "while", "switch", "catch", "return", "sizeof", "using", "lock", "foreach",
                "fixed", "synchronized", "operator"}
DOCS = {".md", ".markdown", ".rst", ".adoc", ".txt"}  # a mention here is not a use
CFGTEST = re.compile(r"#\[cfg\(test\)\]\s*(?:pub\s+)?mod\s+\w+\s*\{")

_STR = r'"(?:\\.|[^"\\\n])*"'
_CHR = r"'(?:\\.|[^'\\\n])'"
_SQ = r"'(?:\\.|[^'\\\n])*'"
_SLASH = r"(?P<comment>//[^\n]*|/\*.*?\*/)"
# A JavaScript regex literal can hold "/*" or a quote. Read as a comment, it would hide the code after it.
# Outside strings and comments a backslash only occurs in such a literal, so escapes are consumed whole.
_JSREGEX = (r"(?P<regex>\\."
            r"|(?:(?<=[=(,:\[!&|?{};\n])|(?<=[=(,:\[!&|?{};] )|(?<==>)|(?<==> )|(?<=\breturn )|(?<=\btypeof )|(?<=\bcase ))"
            r"/(?![/*])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/"
            r"""|\[[^\]\n"'`]*/\*[^\]\n"'`]*\])""")
LEXERS = [
    ({".c", ".h", ".cpp", ".hpp", ".cc", ".cxx", ".hxx", ".m", ".mm", ".ino", ".java", ".cs", ".rs", ".kt", ".kts", ".swift"},
     re.compile(_SLASH + '|(?P<string>""".*?"""|' + _STR + "|" + _CHR + ")", re.S)),
    ({".js", ".mjs", ".cjs", ".mts", ".cts", ".jsx", ".ts", ".tsx", ".go", ".php", ".dart", ".gradle"},
     re.compile(_SLASH + "|" + _JSREGEX +
                r"|(?P<string>`(?:\\\\.|[^`\\\\])*`|" + _STR + "|" + _SQ + ")", re.S)),
    ({".py"}, re.compile(r'(?P<comment>#[^\n]*)|(?P<doc>"{3}.*?"{3}|\'{3}.*?\'{3})|(?P<string>' + _STR + "|" + _SQ + ")",
                         re.S)),
    ({".rb", ".sh", ".yml", ".yaml", ".toml"}, re.compile(r"(?P<comment>(?<!\S)#[^\n]*)|(?P<string>" + _STR + "|" + _SQ + ")")),
    ({".xml", ".html", ".xaml"}, re.compile(r"(?P<comment><!--.*?-->)", re.S)),
]


TRIVIAL = re.compile(r"\bassert\s+True\b|\bassert\s+(\d+)\s*==\s*\1(?=[ \t]*(?:$|[,;]))|\bassert\b[^\n#]*\bor\s+True(?=[ \t]*(?:$|[,;]))|assertTrue\(\s*true\s*\)|assert(?:Equals|Equal)\(\s*(\w+)\s*,\s*\2\s*\)"
                     r"|expect\(\s*(true|1)\s*\)\.to(?:Be|Equal)\(\s*\3\s*\)", I | re.M)

TRY_NODES = (ast.Try, ast.TryStar) if hasattr(ast, "TryStar") else (ast.Try,)
MATCH_NODE = getattr(ast, "Match", None)


def _match_exhaustive(node):
    """True if a Python match statement has an unguarded catch-all pattern."""
    def irrefutable(pat):
        if isinstance(pat, ast.MatchAs):
            return pat.pattern is None or irrefutable(pat.pattern)
        if isinstance(pat, ast.MatchOr):
            return any(irrefutable(p) for p in pat.patterns)
        return False

    return any(case.guard is None and irrefutable(case.pattern) for case in node.cases)


def _stmt_flow(stmt):
    """Return (can_fallthrough, can_return, can_break_or_continue) conservatively."""
    if isinstance(stmt, ast.Raise):
        return False, False, False
    if isinstance(stmt, ast.Return):
        return False, True, False
    if isinstance(stmt, (ast.Break, ast.Continue)):
        return False, False, True
    if isinstance(stmt, ast.If):
        b_fall, b_ret, b_brk = _flow(stmt.body)
        e_fall, e_ret, e_brk = _flow(stmt.orelse)
        return b_fall or e_fall, b_ret or e_ret, b_brk or e_brk
    if isinstance(stmt, (ast.For, ast.AsyncFor, ast.While)):
        # Conservatively assume a loop may execute 0 times or break out; break/continue
        # inside the loop body does not escape the loop, while return does.
        _, b_ret, _ = _flow(stmt.body)
        _, e_ret, e_brk = _flow(stmt.orelse)
        return True, b_ret or e_ret, e_brk
    if isinstance(stmt, (ast.With, ast.AsyncWith)):
        # A context manager's __exit__ may suppress exceptions raised in its body.
        _, b_ret, b_brk = _flow(stmt.body)
        return True, b_ret, b_brk
    if isinstance(stmt, TRY_NODES):
        f_fall, f_ret, f_brk = _flow(stmt.finalbody)
        if not f_fall:
            return False, f_ret, f_brk
        b_fall, b_ret, b_brk = _flow(stmt.body)
        o_fall, o_ret, o_brk = _flow(stmt.orelse) if b_fall else (False, False, False)
        fall = o_fall
        ret = b_ret or o_ret or f_ret
        brk = b_brk or o_brk or f_brk
        for handler in stmt.handlers:
            h_fall, h_ret, h_brk = _flow(handler.body)
            fall = fall or h_fall
            ret = ret or h_ret
            brk = brk or h_brk
        return fall, ret, brk
    if MATCH_NODE is not None and isinstance(stmt, MATCH_NODE):
        fall = not _match_exhaustive(stmt)
        ret = brk = False
        for case in stmt.cases:
            c_fall, c_ret, c_brk = _flow(case.body)
            fall = fall or c_fall
            ret = ret or c_ret
            brk = brk or c_brk
        return fall, ret, brk
    return True, False, False


def _flow(stmts):
    """Return (can_fallthrough, can_return, can_break_or_continue) for a statement list."""
    fall, ret, brk = True, False, False
    for stmt in stmts:
        if not fall:
            break
        s_fall, s_ret, s_brk = _stmt_flow(stmt)
        fall = s_fall
        ret = ret or s_ret
        brk = brk or s_brk
    return fall, ret, brk


def reraises(handler):
    """Conservative control-flow check: True only if every path through handler raises."""
    fall, ret, brk = _flow(handler.body)
    return not (fall or ret or brk)


def catches_broad(node):
    """True for Exception/BaseException, alone, as builtins.X, or anywhere in a tuple."""
    names = ("Exception", "BaseException")
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Attribute):
        return node.attr in names and isinstance(node.value, ast.Name) and node.value.id == "builtins"
    if isinstance(node, ast.Tuple):
        return any(catches_broad(item) for item in node.elts)
    return False


def test_shape(text):
    """Return {test name: (assert dumps, returns before the first assert)}, or None if unparsable."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    out = {}

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                walk(child, prefix + child.name + ".")
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name.startswith("test"):
                checks, returns = [], []
                for n in ast.walk(child):
                    if isinstance(n, ast.Assert) or (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                                     and n.func.attr.startswith("assert")):
                        checks.append((n.lineno, ast.dump(n)))
                pending = list(child.body)
                while pending:
                    n = pending.pop()
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                        continue
                    if isinstance(n, ast.Return):
                        returns.append(n.lineno)
                    pending.extend(ast.iter_child_nodes(n))
                first = min((line for line, _ in checks), default=0)
                early = sum(1 for line in returns if line < first)
                out[prefix + child.name] = (Counter(d for _, d in checks), early)
            else:
                walk(child, prefix)

    walk(tree, "")
    return out


def python_findings(text):
    """Return (findings, parsed). Real syntax tree, so comments and strings never match."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [], False
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.ExceptHandler):
            continue
        first, last = node.lineno, node.body[-1].end_lineno
        broad = catches_broad(node.type)
        idle = all(isinstance(s, (ast.Pass, ast.Continue)) or
                   (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant)) for s in node.body)
        default = (len(node.body) == 1 and isinstance(node.body[0], ast.Return) and
                   (node.body[0].value is None or isinstance(node.body[0].value, ast.Constant)))
        if idle:
            out.append(("BLOCK", "EMPTYEXCEPT", "except that does nothing", first, last))
        elif default:
            out.append(("WARN", "SWALLOW", "Error turned into a default value", first, last))
        if broad and not reraises(node):
            out.append(("WARN", "BROADCATCH", "Broad or hidden error handling", first, last))
    return out, True


_HASH = r"(?P<comment>(?<!\S)#[^\n]*)|(?P<string>" + _STR + "|" + _SQ + ")"
_QUOTED = _STR + "|" + _SQ + "|`(?:\\\\.|[^`\\\\])*`"
EXTRA_LEXERS = {
    ".php": re.compile(r"(?P<comment>//[^\n]*|/\*.*?(?:\*/|\Z)|#(?!\[)[^\n]*)|(?P<string>" + _QUOTED + ")", re.S),
    ".sql": re.compile(r"(?P<comment>--[^\n]*|/\*.*?(?:\*/|\Z))|(?P<string>" + _STR + "|" + _SQ + ")", re.S),
    ".vue": re.compile(r"(?P<comment><!--.*?-->|(?<!:)//[^\n]*|/\*.*?\*/)|(?P<string>" + _QUOTED + ")", re.S),
}
EXTRA_LEXERS[".svelte"] = EXTRA_LEXERS[".vue"]


HASH_LEXER = re.compile(_HASH)


def lexer_for(path):
    name = path.rsplit("/", 1)[-1]
    ext = os.path.splitext(name)[1].lower()
    # requirements*.txt (a MANIFEST path, so it can carry a DEPCHANGE finding) uses pip's
    # "#" comment syntax; without this, forge:allow could never be read from it.
    if name.startswith(".env") or ext in (".env", ".ini", ".properties", ".cfg", ".conf") or \
            MANIFEST.search(path) and ext == ".txt":
        return HASH_LEXER
    return EXTRA_LEXERS.get(ext) or next((rx for exts, rx in LEXERS if ext in exts), None)


# Languages whose "${...}" runs code, and the quotes that allow it.
INTERPOLATED = {".kt": ('"""', '"'), ".kts": ('"""', '"'), ".js": ("`",), ".mjs": ("`",), ".cjs": ("`",), ".mts": ("`",), ".cts": ("`",),
                ".jsx": ("`",), ".ts": ("`",),
                ".tsx": ("`",), ".vue": ("`",), ".svelte": ("`",)}
MAX_NESTING = 20  # deeper "${" is read as text rather than overflowing the stack
_STOP = re.compile(r"""[/"'`\\{}\[#<]""")


def tokens(path, text):
    """Return (kind, start, end) for comments, strings, and regex literals, in order."""
    lexer = lexer_for(path)
    if lexer is None:
        return []
    quotes = INTERPOLATED.get(os.path.splitext(path)[1].lower())
    if not quotes:
        return [(m.lastgroup, m.start(), m.end()) for m in lexer.finditer(text)]
    out = []

    def code(pos, nested, level):
        depth = 0
        while True:
            stop = _STOP.search(text, pos)
            if not stop:
                return len(text)
            pos = stop.start()
            quote = next((q for q in quotes if text.startswith(q, pos)), None)
            if quote:
                pos = string(pos, quote, level)
                continue
            m = lexer.match(text, pos)
            if m and m.end() > pos:
                out.append((m.lastgroup, pos, m.end()))
                pos = m.end()
                continue
            if nested and text[pos] == "{":
                depth += 1
            elif nested and text[pos] == "}":
                if not depth:
                    return pos
                depth -= 1
            pos += 1

    def string(start, quote, level):
        segment, pos = start, start + len(quote)
        while pos < len(text):
            if quote != '"""' and text[pos] == "\\":
                pos += 2
            elif text.startswith(quote, pos):
                out.append(("string", segment, pos + len(quote)))
                return pos + len(quote)
            elif text.startswith("${", pos) and level < MAX_NESTING:
                out.append(("string", segment, pos))
                segment = pos = code(pos + 2, True, level + 1)  # the closing brace stays with the next piece
                segment += 1
                pos += 1
            elif quote == '"' and text[pos] == "\n":
                break
            else:
                pos += 1
        out.append(("string", segment, min(pos, len(text))))
        return pos

    code(0, False, 0)
    return out


def spaces(value):
    return re.sub(r"[^\n]", " ", value)


def blank(path, text):
    """Return (no_comments, code_only), same length and line numbers as text."""
    visible, code = list(text), list(text)
    for kind, start, end in tokens(path, text):
        empty = spaces(text[start:end])
        code[start:end] = empty
        if kind in ("comment", "doc"):
            visible[start:end] = empty
    return "".join(visible), "".join(code)


def comments(path, text):
    """Return text with everything but real comments blanked. Unknown types have none."""
    out = list(spaces(text))
    for kind, start, end in tokens(path, text):
        if kind == "comment":
            out[start:end] = text[start:end]
    return "".join(out)


def rust_tests(code):
    """Spans of inline #[cfg(test)] modules."""
    for m in CFGTEST.finditer(code):
        depth = 0
        for i in range(m.end() - 1, len(code)):
            depth += {"{": 1, "}": -1}.get(code[i], 0)
            if depth == 0:
                yield m.start(), i + 1
                break


def definitions(path, code):
    """Yield (name, match, is_prototype) for functions declared in blanked code."""
    ext = os.path.splitext(path)[1].lower()
    if ext in KEYWORD_LANGS:
        for m in DEFINE.finditer(code):
            yield m.group("name"), m, False
    elif ext in CLIKE:
        for m in CDEFINE.finditer(code):
            if m.group("type") not in NOT_TYPES and m.group("name") not in ENTRY_POINTS:
                yield m.group("name"), m, m.group("end") == ";"


def read_text(full_path, max_bytes=MAX_BYTES):
    """Read up to max_bytes as UTF-8 (stripping BOM). Return (text, too_large, is_binary, bad_utf8)."""
    with open(full_path, "rb") as fh:
        data = fh.read(max_bytes + 1)
    too_large = len(data) > max_bytes
    chunk = data[:max_bytes]
    if b"\0" in chunk:
        return "", too_large, True, False
    try:
        text = chunk.decode("utf-8-sig")
        bad_utf8 = False
    except UnicodeDecodeError:
        text = chunk.decode("utf-8-sig", "replace")
        bad_utf8 = True
    return text.replace("\r\n", "\n"), too_large, False, bad_utf8


class Project:
    """Counts real uses of names: not comments, docs, declarations, or (separately) tests."""

    def __init__(self, root, skip, deadline=None):
        self.root = root
        self.skip = skip
        self.deadline = deadline
        self.cache = {}
        self.partial = set()
        self.bad_utf8 = set()
        self.unreadable = set()

    def load(self, path):
        if path not in self.cache:
            full = os.path.join(self.root, path)
            if os.path.islink(full) or not os.path.isfile(full):
                self.unreadable.add(path)
                self.cache[path] = (Counter(), set(), {})
                return self.cache[path]
            try:
                text, too_large, is_binary, bad_utf8 = read_text(full)
            except OSError as e:
                raise NotRun(f"cannot read {path}: {e}")
            if too_large:
                self.partial.add(path)
            if is_binary:
                self.unreadable.add(path)
                self.cache[path] = (Counter(), set(), {})
                return self.cache[path]
            if bad_utf8:
                self.bad_utf8.add(path)
            visible, code = blank(path, text)
            inline = ""
            if path.endswith(".rs"):
                for a, b in reversed(list(rust_tests(code))):
                    inline += visible[a:b]
                    visible = visible[:a] + visible[b:]
                    code = code[:a] + code[b:]
            declared = {}
            for name, _, _ in definitions(path, code):
                declared[name] = declared.get(name, 0) + 1
            self.cache[path] = (Counter(WORD.findall(visible)), set(WORD.findall(inline)), declared)
        return self.cache[path]

    def uses_many(self, names):
        """Return {name: (production uses, used by tests)} using batched git grep."""
        unique = list(dict.fromkeys(names))
        if not unique:
            return {}
        matched_files = set()
        for i in range(0, len(unique), GREP_BATCH):
            batch = unique[i:i + GREP_BATCH]
            cmd = ["git", "grep", "--untracked", "-I", "-l", "-z", "-w", "-F"]
            for name in batch:
                cmd.extend(["-e", name])
            p = run(cmd, self.root, deadline=self.deadline)
            if p.returncode not in (0, 1):
                raise NotRun("git grep failed")
            for path in p.stdout.decode("utf-8", "replace").split("\0"):
                if (not path or os.path.splitext(path)[1].lower() in DOCS and not path.endswith("CMakeLists.txt")
                        or self.skip and path.startswith(self.skip)):
                    continue
                matched_files.add(path)
        production = {name: 0 for name in unique}
        declared = {name: 0 for name in unique}
        tested = {name: False for name in unique}
        for path in sorted(matched_files):
            check_deadline(self.deadline)
            visible_counts, inline_words, defs = self.load(path)
            if is_test_path(path):
                for name in unique:
                    if not tested[name] and name in visible_counts:
                        tested[name] = True
                continue
            for name in unique:
                if not tested[name] and name in inline_words:
                    tested[name] = True
                count = visible_counts.get(name, 0)
                if count:
                    production[name] += count
                decl = defs.get(name, 0)
                if decl:
                    declared[name] += decl
        return {name: (production[name] - declared[name], tested[name]) for name in unique}

    def mentioned_elsewhere(self, names, own):
        """(by production, by tests): does any other source file mention one of these names?"""
        found = []
        for i in range(0, len(names), GREP_BATCH):
            command = ["git", "grep", "--untracked", "-I", "-l", "-z", "-w", "-F"]
            for name in names[i:i + GREP_BATCH]:
                command.extend(["-e", name])
            p = run(command, self.root, deadline=self.deadline)
            if p.returncode not in (0, 1):
                raise NotRun("git grep failed")
            found.extend(p.stdout.decode("utf-8", "replace").split("\0"))
        tested = False
        for path in dict.fromkeys(found):
            if (not path or path == own or os.path.splitext(path)[1].lower() in DOCS
                    or self.skip and path.startswith(self.skip)):
                continue
            check_deadline(self.deadline)
            if any(name in self.load(path)[0] for name in names):
                if not is_test_path(path):
                    return True, tested
                tested = True
        return False, tested

    def uses(self, name):
        """Return (production uses, used by tests) for a single symbol."""
        return self.uses_many([name])[name]


# A new file whose top-level names nothing else in production mentions is not wired in.
WIRED_EXTS = {".kt", ".java", ".swift", ".cs"}
# Annotations through which a framework creates or calls a class. Others (@Volatile, @Suppress,
# @OptIn, @VisibleForTesting) say nothing about wiring and must not hide an unwired file.
WIRING_ANNOTATION = re.compile(
    r"@(?:Module|Provides|Binds|Inject|InstallIn|AndroidEntryPoint|HiltAndroidApp|HiltViewModel|HiltWorker|Composable"
    r"|Preview|Entity|Dao|Database|TypeConverter|Component|Service|Controller|RestController|Repository"
    r"|Configuration|Bean|SpringBootApplication|WebServlet|AutoService|ContributesBinding|JavascriptInterface"
    r"|objc|main|UIApplicationMain)\b")
TOPLEVEL = re.compile(
    r"^(?:(?:public|internal|open|final|sealed|data|enum|abstract|static|partial|suspend|inline)[ \t]+)*"
    r"(?P<kind>class|object|interface|struct|record|fun)[ \t]+(?:<[^>\n]*>[ \t]*)?(?:[\w<>?]+\.)?"
    r"(?P<name>[A-Za-z_]\w{2,})", re.M)


def skill_prefix(root):
    """Path of this skill inside the project, or None. Windows has no relpath across drives."""
    skill = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    try:
        rel = os.path.relpath(skill, os.path.realpath(root)).replace(os.sep, "/")
    except ValueError:
        return None
    return None if rel in (".", "..") or rel.startswith("../") else rel + "/"


class NotRun(Exception):
    pass


def shown(text):
    """A file name is data: keep it from adding lines, colors, or reordering to the output."""
    return CONTROL.sub(lambda m: ("\\x%02x" if ord(m.group()) < 256 else "\\u%04x") % ord(m.group()), text)


def check_deadline(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise NotRun(f"scan timed out after {TOTAL_TIMEOUT}s")


def run(cmd, root, env=None, deadline=None, data=None):
    timeout = GIT_TIMEOUT
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise NotRun(f"scan timed out after {TOTAL_TIMEOUT}s")
        timeout = min(GIT_TIMEOUT, remaining)
    if cmd[0] == "git":
        cmd = ["git", *GIT_SAFE, *cmd[1:]]
    env = dict(os.environ if env is None else env)
    env["GIT_OPTIONAL_LOCKS"] = "0"  # "git status" must not rewrite the real index
    try:
        return subprocess.run(cmd, cwd=root, capture_output=True, timeout=timeout, env=env, input=data)
    except subprocess.TimeoutExpired:
        if deadline is not None and time.monotonic() >= deadline:
            raise NotRun(f"scan timed out after {TOTAL_TIMEOUT}s")
        raise NotRun(f"git timed out after {GIT_TIMEOUT}s")
    except OSError as e:
        raise NotRun(f"cannot start git: {e}")


def git(root, *args, env=None, deadline=None):
    cmd = ["git", "--literal-pathspecs", "-c", "core.quotePath=false", *args]
    p = run(cmd, root, env=env, deadline=deadline)
    if p.returncode != 0:
        raise NotRun(f"git {args[0]} failed: {p.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return p.stdout.decode("utf-8", "replace")


def git_path(root, option, deadline=None):
    path = git(root, "rev-parse", option, deadline=deadline).strip()
    return os.path.realpath(os.path.join(root, path))


def store_dir(root, deadline=None):
    return os.path.join(git_path(root, "--git-dir", deadline), "forge-gate")


def owns_store(store):
    try:
        with open(os.path.join(store, MARKER), encoding="utf-8") as fh:
            return fh.read(100) == MARKER_TEXT
    except (OSError, UnicodeDecodeError):
        return False


def refuse_links(store):
    """Nothing the gate writes may lead outside its own folder."""
    paths = [store] + [os.path.join(store, n) for n in ("objects", MARKER, MANIFEST_FILE)]
    for folder, dirs, files in os.walk(os.path.join(store, "objects")):
        paths += [os.path.join(folder, n) for n in dirs + files]
    for path in paths:
        if os.path.islink(path):
            raise NotRun(f"{path} is a link; not using the snapshot store")


def claim_store(store):
    """Create the store, or confirm that an existing folder is ours."""
    refuse_links(store)
    if os.path.isdir(store) and os.listdir(store) and not owns_store(store):
        raise NotRun(f"{store} exists and was not created by this gate; move it away")
    os.makedirs(os.path.join(store, "objects"), mode=0o700, exist_ok=True)
    with open(os.path.join(store, MARKER), "w", encoding="utf-8") as fh:
        fh.write(MARKER_TEXT)


def store_objects(store):
    """Relative names of the git object files in the store."""
    out = set()
    objects = os.path.join(store, "objects")
    for name in os.listdir(objects) if os.path.isdir(objects) else []:
        folder = os.path.join(objects, name)
        if OBJECT_DIR.match(name) and os.path.isdir(folder):
            out.update(f"{name}/{entry}" for entry in os.listdir(folder) if OBJECT_FILE.match(entry))
    return out


def read_manifest(store):
    """Return (objects, snapshots) that were recorded."""
    found = {"object": set(), "snapshot": set()}
    try:
        with open(os.path.join(store, MANIFEST_FILE), encoding="ascii") as fh:
            for line in fh:
                kind, _, value = line.strip().partition(" ")
                if kind in found:
                    found[kind].add(value)
    except FileNotFoundError:
        return found["object"], found["snapshot"]  # nothing recorded yet
    return found["object"], found["snapshot"]


def record(store, kind, values):
    with open(os.path.join(store, MANIFEST_FILE), "a", encoding="ascii") as fh:
        fh.writelines(f"{kind} {value}\n" for value in sorted(values))


def alternate(path):
    if os.pathsep in path or path.startswith('"'):
        return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return path


def object_env(root, tmpdir, write_dir, deadline=None):
    """Temporary index; new objects go to write_dir; reads also see the repository and snapshot stores."""
    common = git_path(root, "--git-common-dir", deadline)
    env = os.environ.copy()
    env["GIT_INDEX_FILE"] = os.path.join(tmpdir, "index")
    env["GIT_OBJECT_DIRECTORY"] = write_dir
    alts = [alternate(os.path.join(common, "objects")),
            alternate(os.path.join(store_dir(root, deadline), "objects"))]
    if env.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        alts.append(env["GIT_ALTERNATE_OBJECT_DIRECTORIES"])
    env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = os.pathsep.join(alts)
    return env


def nul_list(root, *args, env=None, deadline=None):
    return [x for x in git(root, *args, "-z", env=env, deadline=deadline).split("\0") if x]


def check_filters(folder, deadline=None):
    """Clean filters are programs that "git add" and "git status" run. Do not run them unasked."""
    if ALLOW_FILTERS:
        return
    p = run(["git", "config", "--name-only", "--get-regexp", r"^filter\..*\.(clean|process)$"], folder,
            deadline=deadline)
    if p.returncode == 1:
        return
    if p.returncode != 0:
        raise NotRun("cannot read the git filter settings")
    drivers = {name[len("filter."):].rsplit(".", 1)[0] for name in p.stdout.decode("utf-8", "replace").split("\n")
               if name}
    files = run(["git", "ls-files", "-z", "-c", "-o", "--exclude-standard"], folder, deadline=deadline)
    attrs = run(["git", "check-attr", "-z", "--stdin", "filter"], folder, deadline=deadline, data=files.stdout)
    if files.returncode != 0 or attrs.returncode != 0:
        raise NotRun("cannot check which files use a git filter")
    used = sorted(drivers & set(attrs.stdout.decode("utf-8", "replace").split("\0")[2::3]))
    if used:
        raise NotRun(f"git would run the filter(s) {', '.join(used)}; if the user trusts them, pass --allow-filters")


def stage(root, env, deadline=None):
    """Write the working tree as a tree, including ignored files the real index tracks."""
    git(root, "add", "-A", env=env, deadline=deadline)
    forced = tracked_ignored(root, deadline)
    for i in range(0, len(forced), GREP_BATCH):
        git(root, "add", "-f", "--", *forced[i:i + GREP_BATCH], env=env, deadline=deadline)
    return git(root, "write-tree", env=env, deadline=deadline).strip()


def stamp(full):
    """Size and timestamps: notices edits without reading content. Not a content hash."""
    try:
        info = os.lstat(full)
    except OSError:
        return None
    # On POSIX ctime also moves when an editor restores mtime; on Windows it is the creation time.
    return [info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def ignored_paths(root, deadline=None):
    """Ignored untracked files. Ignored folders are walked here so tool folders are never listed."""
    for entry in nul_list(root, "ls-files", "-o", "-i", "--exclude-standard", "--directory", deadline=deadline):
        if NOISE.search(entry):
            continue
        if not entry.endswith("/"):
            yield entry
            continue
        for folder, dirs, files in os.walk(os.path.join(root, entry)):
            check_deadline(deadline)
            rel = os.path.relpath(folder, root).replace(os.sep, "/") + "/"
            if os.path.exists(os.path.join(folder, ".git")):  # nested repository: report it, do not enter
                yield rel
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if not NOISE.search(rel + d + "/")]
            for name in files:
                yield rel + name


def ignored_scan(root, skip, deadline=None):
    """Ignored source, config, and credential files, and ignored nested repositories."""
    out, repos = {}, set()
    for path in ignored_paths(root, deadline):
        if skip and path.startswith(skip):
            continue
        if path.endswith("/"):
            repos.add(path[:-1])
            continue
        if not (os.path.splitext(path)[1].lower() in CODE or CONFIG.search(path)
                or KEYFILE.search(path) or SENSITIVE_NAME.search(path)):
            continue
        value = stamp(os.path.join(root, path))
        if value:
            out[path] = value
        if len(out) > MAX_IGNORED:
            raise NotRun(f"more than {MAX_IGNORED} ignored source or config files")
    return out, repos


def submodule_state(folder, deadline=None):
    """Return (fingerprint, dirty) of a nested repository, including its uncommitted files."""
    if not os.path.exists(os.path.join(folder, ".git")):
        return "absent", False
    check_filters(folder, deadline)
    head = run(["git", "rev-parse", "HEAD"], folder, deadline=deadline).stdout.decode().strip()
    entries = nul_list(folder, "status", "--porcelain=v1", "--untracked-files=all", "--no-renames",
                       deadline=deadline)
    parts = [head]
    for entry in entries:
        parts.append(entry + repr(stamp(os.path.join(folder, entry[3:]))))
    ignored, repos = ignored_scan(folder, None, deadline)
    parts.append(repr(sorted(ignored.items())))
    for path in sorted(repos):
        parts.append(path + submodule_state(os.path.join(folder, path), deadline)[0])
    nested = False
    for line in nul_list(folder, "ls-files", "-s", deadline=deadline):
        if line.startswith("160000 "):
            path = line.split("\t", 1)[1]
            inner, dirty = submodule_state(os.path.join(folder, path), deadline)
            parts.append(path + inner)
            nested = nested or dirty
    digest = hashlib.sha256("\0".join(parts).encode("utf-8", "replace")).hexdigest()
    return digest, bool(entries or ignored or repos) or nested


def gitlinks(root, treeish, skip, env=None, deadline=None):
    out = set()
    for line in nul_list(root, "ls-tree", "-r", treeish, env=env, deadline=deadline):
        meta, path = line.split("\t", 1)
        if meta.startswith("160000 ") and not (skip and (path + "/").startswith(skip)):
            out.add(path)
    return out


def snapshot_state(root, base, env, deadline=None):
    """State recorded by --snapshot, or None when base is an ordinary commit."""
    text = git(root, "cat-file", "commit", base, env=env, deadline=deadline).replace("\r\n", "\n")
    message = text.partition("\n\n")[2].split("\n")
    if message[0] != SNAPSHOT_SUBJECT:
        return None
    for line in message:
        if line.startswith(STATE_PREFIX):
            try:
                state = json.loads(line[len(STATE_PREFIX):])
            except ValueError:
                raise NotRun("snapshot state is damaged; take a new snapshot")
            if state.get("schema") != SCHEMA:
                raise NotRun("snapshot was made by another version of the gate; take a new snapshot")
            return state
    raise NotRun("snapshot state is missing; take a new snapshot")


def tree_blobs(root, treeish, env=None, deadline=None):
    out = {}
    for line in nul_list(root, "ls-tree", "-r", "--full-tree", treeish, env=env, deadline=deadline):
        meta, path = line.split("\t", 1)
        out[path] = meta.split()[2]
    return out


def index_blobs(root, deadline=None):
    """Blobs staged in the real index (read only)."""
    out = {}
    for line in nul_list(root, "ls-files", "-s", deadline=deadline):
        meta, path = line.split("\t", 1)
        mode, sha, number = meta.split()
        if number == "0" and mode != "160000":
            out[path] = sha
    return out


def head_commit(root, deadline=None):
    p = run(["git", "rev-parse", "--verify", "-q", "HEAD^{commit}"], root, deadline=deadline)
    return p.stdout.decode().strip() if p.returncode == 0 else None


def outside_state(root, base, cur_tree, skip, env, deadline=None):
    """Everything the result depends on that the working-tree diff does not contain."""
    ignored, repos = ignored_scan(root, skip, deadline)
    links = gitlinks(root, base, skip, env, deadline) | gitlinks(root, cur_tree, skip, env, deadline)
    subs = {}
    for path in sorted(links | repos):
        digest, dirty = submodule_state(os.path.join(root, path), deadline)
        subs[path] = (digest, dirty or path in repos)  # an ignored repository is never visible to a diff
    return {"ignored": ignored, "subs": subs,
            "unmerged": sorted({line.split("\t", 1)[1]
                                for line in nul_list(root, "ls-files", "-u", deadline=deadline)}),
            "index": index_blobs(root, deadline),
            "head": head_commit(root, deadline)}


def outside_diff(state, now):
    """Warnings for what a diff cannot show. state is None when base is an ordinary commit."""
    before = (state or {}).get("ignored", {})
    out = []
    for path in sorted(set(before) | set(now["ignored"])):
        if state is None:
            out.append(("WARN", "NOTSCANNED", "Ignored file not scanned (no snapshot to compare)", path, 0))
        elif before.get(path) != now["ignored"].get(path):
            out.append(("WARN", "NOTSCANNED", "Ignored file added, changed, or removed since Gate 0; review it",
                        path, 0))
    subs = (state or {}).get("subs", {})
    for path in sorted(set(subs) | set(now["subs"])):
        digest, dirty = now["subs"].get(path, (None, False))
        if (subs.get(path) != digest) if state is not None else dirty:
            out.append(("WARN", "NOTSCANNED", "Submodule or nested repository changed or dirty; run the gate inside it",
                        path, 0))
    for path in now["unmerged"]:
        out.append(("WARN", "NOTSCANNED", "Unmerged index entry; resolve and review it", path, 0))
    return out


def hidden_content(root, base, cur_tree, state, now, skip, env, deadline=None):
    """Content that can reach a commit although the working file no longer shows it.

    Covers the real index and commits made since Gate 0. Secrets in it block.
    """
    since = base
    if state is not None:
        p = run(["git", "rev-parse", "--verify", "-q", base + "^"], root, env=env, deadline=deadline)
        since = p.stdout.decode().strip() if p.returncode == 0 else None
    current = tree_blobs(root, cur_tree, env, deadline)
    baseline = tree_blobs(root, base, env, deadline)
    head = tree_blobs(root, now["head"], env, deadline) if now["head"] else {}
    users = (state or {}).get("index", {})

    candidates = {}
    for path, sha in now["index"].items():
        if sha not in (current.get(path), baseline.get(path), head.get(path), users.get(path)):
            candidates[(path, sha)] = "Staged"
    if now["head"]:
        span = f"{since}..{now['head']}" if since else now["head"]
        log = git(root, "log", "--format=", "--raw", "--no-abbrev", "--no-renames", "-m", "-z", span, "--",
                  env=env, deadline=deadline).split("\0")
        for meta, path in zip(log[::2], log[1::2]):
            fields = meta.strip().split()
            if len(fields) < 5 or fields[1] == "160000" or not fields[3].strip("0"):
                continue
            sha = fields[3]
            if sha not in (current.get(path), baseline.get(path)):
                candidates[(path, sha)] = "Committed"

    out = []
    for (path, sha), where in sorted(candidates.items()):
        check_deadline(deadline)
        if skip and path.startswith(skip):
            continue
        out.append(("WARN", "NOTSCANNED", f"{where} content differs from the working file", path, 0))
        if int(git(root, "cat-file", "-s", sha, env=env, deadline=deadline)) > MAX_BYTES:
            continue
        text = git(root, "cat-file", "blob", sha, env=env, deadline=deadline)
        for rule, line in secret_hits(path, text):
            # "@sha" keeps an --approve for the working file from also covering other content.
            out.append(("BLOCK", rule, f"Secret in {where.lower()} content", f"{path}@{sha[:8]}", line))
    return out


def secret_hits(path, text):
    """Yield (rule, line) for secrets, with the same patterns and placeholders as the file scan."""
    for _, rule, _, regex, _ in RULES:
        if rule not in ("SECRET", "KEYFORMAT"):
            continue
        for m in regex.finditer(text):
            value = re.search(r"[\"']([^\"']*)[\"']$", m.group(0))
            if rule == "SECRET" and value and PLACEHOLDER.search(value.group(1)):
                continue
            yield rule, text.count("\n", 0, m.start()) + 1
    if CONFIG.search(path):
        for m in CONFIGSECRET.finditer(text):
            if not PLACEHOLDER.search(m.group(1)):
                yield "SECRET", text.count("\n", 0, m.start()) + 1


def tracked_ignored(root, deadline=None):
    """Ignored files that the real index tracks, for example after "git add -f"."""
    return [p for p in nul_list(root, "ls-files", "-c", "-i", "--exclude-standard", deadline=deadline)
            if os.path.lexists(os.path.join(root, p))]


def check_size(root, env, deadline=None):
    """Refuse a snapshot that would copy too much.

    env holds an index equal to HEAD, so status lists every staged, unstaged, and untracked difference.
    """
    pending = {entry[3:] for entry in nul_list(root, "status", "--porcelain=v1", "--untracked-files=all",
                                               "--no-renames", env=env, deadline=deadline) if entry[1] != " "}
    head = {line.split("\t", 1)[1] for line in nul_list(root, "ls-files", "-s", env=env, deadline=deadline)}
    pending.update(p for p in tracked_ignored(root, deadline) if p not in head)
    total = sum((stamp(os.path.join(root, path)) or [0])[0] for path in pending)
    if total > MAX_SNAPSHOT_BYTES:
        raise NotRun(f"changed and untracked files exceed {MAX_SNAPSHOT_BYTES} bytes; ignore build output first")


def create_snapshot(deadline=None):
    """Capture the working tree (including untracked files) as a commit in a private object store.

    Never touches the working tree, real index, stash, branches, or repository objects.
    Ignored files and submodules are recorded as fingerprints, not copied.
    """
    root = git(".", "rev-parse", "--show-toplevel", deadline=deadline).strip()
    skip = skill_prefix(root)
    check_filters(root, deadline)
    head = head_commit(root, deadline)
    store = store_dir(root, deadline)
    claim_store(store)
    before = store_objects(store)
    try:
        with tempfile.TemporaryDirectory(prefix="forge-gate-snap-") as tmpdir:
            env = object_env(root, tmpdir, os.path.join(store, "objects"), deadline)
            if head:
                git(root, "read-tree", head, env=env, deadline=deadline)
            check_size(root, env, deadline)  # before anything is copied
            tree = stage(root, env, deadline)
            index = index_blobs(root, deadline)
            current = tree_blobs(root, tree, env, deadline)
            ignored, repos = ignored_scan(root, skip, deadline)
            state = {"schema": SCHEMA, "nonce": os.urandom(8).hex(),  # two sessions never share a BASE
                     "ignored": ignored,
                     "subs": {path: submodule_state(os.path.join(root, path), deadline)[0]
                              for path in gitlinks(root, tree, skip, env, deadline) | repos},
                     "index": {path: sha for path, sha in index.items() if current.get(path) != sha}}
            message = os.path.join(tmpdir, "message")  # a file: the state can exceed command-line limits
            with open(message, "w", encoding="ascii", newline="\n") as fh:
                fh.write(f"{SNAPSHOT_SUBJECT}\n\n{STATE_PREFIX}{json.dumps(state)}\n")
            args = ["-c", "user.name=forge-gate", "-c", "user.email=forge@local",
                    "-c", "commit.gpgsign=false", "commit-tree", tree, "-F", message]
            if head:
                args.extend(["-p", head])
            sha = git(root, *args, env=env, deadline=deadline).strip()
    finally:  # record even after a failure, so that cleanup can remove it
        record(store, "object", store_objects(store) - before)
    record(store, "snapshot", [sha])
    return sha


def working_tree(root, base, tmpdir, deadline=None):
    """Build a temporary tree object for the current working tree without writing to .git."""
    check_filters(root, deadline)
    objects = os.path.join(tmpdir, "objects")
    os.makedirs(objects, exist_ok=True)
    env = object_env(root, tmpdir, objects, deadline)
    git(root, "read-tree", base, env=env, deadline=deadline)
    return stage(root, env, deadline), env


def show_diff(base, deadline=None):
    root = git(".", "rev-parse", "--show-toplevel", deadline=deadline).strip()
    with tempfile.TemporaryDirectory(prefix="forge-gate-diff-") as tmpdir:
        tree, env = working_tree(root, base, tmpdir, deadline)
        return git(root, "diff", "--no-color", "--no-ext-diff", "--no-textconv", base, tree, "--",
                   env=env, deadline=deadline)


def cleanup(target="", deadline=None):
    """Release one snapshot ("" when only one exists), or "all". Delete objects when none is left.

    Only files listed in the manifest are removed. Return a note, or "".
    """
    root = git(".", "rev-parse", "--show-toplevel", deadline=deadline).strip()
    store = store_dir(root, deadline)
    if not os.path.lexists(store):
        return ""
    refuse_links(store)
    if not owns_store(store):
        raise NotRun(f"{store} has no valid marker; nothing deleted")
    objects, sessions = read_manifest(store)
    if not target and len(sessions) > 1:
        raise NotRun(f"{len(sessions)} snapshots are recorded and another session may use one; "
                     "pass --cleanup <your BASE>, or --cleanup all")
    if target and target != "all":
        if target not in sessions:
            raise NotRun("that BASE is not a recorded snapshot")
        sessions.discard(target)
        if sessions:
            # Write the new manifest to a temp file and rename it into place in one step, so an
            # interruption between truncating and re-recording cannot leave the manifest empty
            # (the same half-write the gate itself is built to detect and refuse to report as clean).
            lines = [f"object {value}\n" for value in sorted(objects)] + \
                    [f"snapshot {value}\n" for value in sorted(sessions)]
            fd, tmp_path = tempfile.mkstemp(dir=store, prefix=MANIFEST_FILE + ".")
            try:
                with os.fdopen(fd, "w", encoding="ascii") as fh:
                    fh.writelines(lines)
                os.replace(tmp_path, os.path.join(store, MANIFEST_FILE))
            except BaseException:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
                raise
            return ""

    def remove_empty(folder):
        if os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)

    folder = os.path.join(store, "objects")
    for name in objects & store_objects(store):
        path = os.path.join(folder, *name.split("/"))
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)  # Windows marks git objects read-only
        os.remove(path)
        remove_empty(os.path.dirname(path))
    remove_empty(folder)
    manifest = os.path.join(store, MANIFEST_FILE)
    if os.path.lexists(folder):  # keep the marker so the store stays usable
        if os.path.lexists(manifest):
            os.remove(manifest)
        return f"Kept files in {folder} that the gate did not record (another tool, or an interrupted snapshot)."
    for path in (manifest, os.path.join(store, MARKER)):
        if os.path.lexists(path):
            os.remove(path)
    remove_empty(store)
    return ""


def changes(root, base, cur_tree, env=None, deadline=None):
    """Yield (status, old_path, new_path) comparing base commit against cur_tree."""
    parts = git(root, "diff", "--name-status", "-z", "-M", base, cur_tree, "--",
                env=env, deadline=deadline).split("\0")
    i = 0
    while i < len(parts) and parts[i]:
        status = parts[i][0]
        if status in "RC":
            yield status, parts[i + 1], parts[i + 2]
            i += 3
        else:
            yield status, parts[i + 1], parts[i + 1]
            i += 2


def scan(base, deadline=None):
    if deadline is None:
        deadline = time.monotonic() + TOTAL_TIMEOUT
    root = git(".", "rev-parse", "--show-toplevel", deadline=deadline).strip()
    skip = skill_prefix(root)
    project = Project(root, skip, deadline=deadline)

    found, allowed, scanned = [], [], 0
    orphan_candidates = []
    unwired_candidates = []
    invalid_utf8_scanned = set()

    with tempfile.TemporaryDirectory(prefix="forge-gate-scan-") as tmpdir:
        cur_tree, diff_env = working_tree(root, base, tmpdir, deadline=deadline)
        state = snapshot_state(root, base, diff_env, deadline)
        now = outside_state(root, base, cur_tree, skip, diff_env, deadline)
        for status, old, path in changes(root, base, cur_tree, env=diff_env, deadline=deadline):
            check_deadline(deadline)
            if (skip and path.startswith(skip)) or SKILL_COPY.search(path):
                found.append(("BLOCK", "GATEMODIFIED", "Skill folder changed since BASE; the gate may not be trustworthy",
                              path, 0))
                continue
            scanned += 1
            if HOOK_SETTINGS.search(path):
                found.append(("WARN", "GATEMODIFIED", "Hook settings changed; confirm the gate still runs", path, 0))
            is_test = is_test_path(old) or is_test_path(path)
            if status == "D":
                if is_test:
                    found.append(("BLOCK", "DELETEDTEST", "Deleted test file", path, 0))
                continue
            full = os.path.join(root, path)
            if os.path.islink(full) or not os.path.isfile(full):
                found.append(("WARN", "NOTSCANNED", "Symlink, submodule, or unreadable path not scanned", path, 0))
                continue
            text, too_large, is_binary, bad_utf8 = read_text(full)
            if too_large:
                found.append(("WARN", "NOTSCANNED", "File too large to scan", path, 0))
                continue
            if is_binary:
                found.append(("WARN", "NOTSCANNED", "Binary or non-UTF-8 file not scanned", path, 0))
                continue
            if bad_utf8:
                found.append(("WARN", "NOTSCANNED", "Invalid UTF-8; only partly checked", path, 0))
                invalid_utf8_scanned.add(path)
            lines = text.split("\n")

            if status in ("?", "A"):
                changed = set(range(1, len(lines) + 1))
                fewer_asserts = changed_assert = False
                new_lines, removed_at = [], []
            else:
                paths = [old, path] if old != path else [path]
                diff = git(root, "diff", "-U0", "--no-color", "--no-ext-diff", "--no-textconv", "-M",
                           base, cur_tree, "--", *paths, env=diff_env, deadline=deadline)
                changed, gone, new, in_hunk = set(), [], [], False
                new_lines, removed_at, cur_line = [], [], 0
                if "\nBinary files " in diff:
                    changed = set(range(1, len(lines) + 1))
                for line in diff.split("\n"):
                    m = HUNK.match(line)
                    if m:
                        in_hunk = True
                        start, count = int(m.group(1)), int(m.group(2) or 1)
                        changed.update(range(start, start + count))
                        # For a pure deletion git reports the line *before* the removed block.
                        cur_line = start if count else start + 1
                    elif in_hunk and line.startswith("-"):
                        removed_at.append((max(1, min(cur_line, len(lines))), line[1:]))
                        if ASSERT.search(line):
                            gone.append(line[1:].strip())
                    elif in_hunk and line.startswith("+"):
                        new_lines.append((cur_line, line[1:]))
                        if ASSERT.search(line):
                            new.append(line[1:].strip())
                        cur_line += 1
                fewer_asserts = is_test and len(gone) > len(new)
                changed_assert = is_test and not fewer_asserts and bool(set(gone) - set(new))

            is_code = os.path.splitext(path)[1].lower() in CODE
            notes = comments(path, text).split("\n")

            def report(level, rule, label, first, last):
                hit = next((n for n in range(first, last + 1) if n in changed), None)
                if hit is None:
                    return
                marked = any(a.group(1) == rule for n in {first, hit}
                             for a in ALLOW.finditer(notes[n - 1]))
                if marked and level == "BLOCK":
                    label += " (inline forge:allow ignored for BLOCK rules)"
                target = allowed if marked and level != "BLOCK" else found
                target.append((level, rule, label, path, hit))

            def direct(rule, label, line):
                """A finding about removed content: there may be no added line to attach it to."""
                line = max(1, min(line, len(notes)))
                marked = any(a.group(1) == rule for a in ALLOW.finditer(notes[line - 1]))
                (allowed if marked else found).append(("WARN", rule, label, path, line))

            if status not in ("?", "A") and removed_at:
                anchor = removed_at[0][0]
                assert_at = next((n for n, t in new_lines if ASSERT.search(t)),
                                 next((n for n, t in removed_at if ASSERT.search(t)), anchor))
                if fewer_asserts:
                    direct("FEWERASSERTS", "Test has fewer assertion lines", assert_at)
                elif changed_assert:
                    direct("CHANGEDASSERT", "Existing assertion changed; needs approval", assert_at)
            if status not in ("?", "A") and removed_at and is_code:
                # Count in code only: a "raise" in a docstring or comment is not error handling.
                guard = re.compile(r"^[ \t]*(?:raise|throw)\b", re.M)
                before_text = git(root, "cat-file", "blob", f"{base}:{old}", env=diff_env,
                                  deadline=deadline).lstrip("\ufeff")
                if len(guard.findall(blank(old, before_text)[1])) > len(guard.findall(blank(path, text)[1])):
                    direct("REMOVEDRAISE", "A raise/throw was removed",
                           next((n for n, t in removed_at if guard.match(t)), removed_at[0][0]))
            if status not in ("?", "A") and is_test:
                before = after = None
                if path.endswith(".py"):
                    before = test_shape(git(root, "cat-file", "blob", f"{base}:{old}", env=diff_env,
                                            deadline=deadline).lstrip("\ufeff"))
                    after = test_shape(text)
                if before is not None and after is not None:
                    anchor = removed_at[0][0] if removed_at else min(changed, default=1)
                    for name, (checks, early) in before.items():
                        if name not in after:
                            direct("REMOVEDTESTFN", "A test function was removed or renamed", anchor)
                            continue
                        if checks - after[name][0] and not (fewer_asserts or changed_assert):
                            direct("CHANGEDASSERT", "Existing assertion changed; needs approval", anchor)
                        if after[name][1] > early:
                            direct("EARLYRETURN", "Test can now return before asserting", min(changed, default=anchor))
                elif not (fewer_asserts or changed_assert) and any(t.strip() for _, t in removed_at):
                    direct("TESTEDITED", "Existing test lines changed; confirm it was not weakened", removed_at[0][0])
            newlines = [i for i, ch in enumerate(text) if ch == "\n"]

            def at(m):
                first = bisect.bisect_left(newlines, m.start()) + 1
                return first, first + m.group(0).count("\n")

            visible, code_text = blank(path, text)

            def live(regex, rule):
                """Match on the text with inert parts blanked (same length), so no match can reach into them."""
                view = code_text if rule in SKIP_STRINGS else visible if rule in SKIP_COMMENTS else text
                return regex.finditer(view)

            parsed = False
            if path.lower().endswith(".py"):
                results, parsed = python_findings(text)
                if not parsed:
                    found.append(("WARN", "SYNTAX", "Python file does not parse with this interpreter", path, 0))
                for item in results:
                    report(*item)
            ext = os.path.splitext(path)[1].lower()
            if status in ("?", "A") and not is_test and ext in WIRED_EXTS:
                decls = list(TOPLEVEL.finditer(code_text))
                types = [m for m in decls if m.group("kind") != "fun"]
                if (types and not WIRING_ANNOTATION.search(code_text)
                        and not any(m.group("name") == "main" for m in decls)):
                    first = bisect.bisect_left(newlines, decls[0].start()) + 1
                    # Types only: a common top-level function name elsewhere must not hide the file.
                    unwired_candidates.append((path, [m.group("name") for m in types], first, notes[first - 1]))

            for level, rule, label, regex, code_only in RULES:
                if code_only and not is_code:
                    continue
                if parsed and rule in ("EMPTYEXCEPT", "EMPTYCATCH", "BROADCATCH"):
                    continue
                if is_test and rule == "MOCKDATA":
                    continue
                for m in live(regex, rule):
                    if rule == "SECRET":
                        value = re.search(r"[\"']([^\"']*)[\"']$", m.group(0))
                        if value and PLACEHOLDER.search(value.group(1)):
                            continue
                    report(level, rule, label, *at(m))
            if CONFIG.search(path):
                for m in CONFIGSECRET.finditer(text):
                    if not PLACEHOLDER.search(m.group(1)):
                        report("BLOCK", "SECRET", "Possible secret", *at(m))
            if is_test:
                for m in live(TRIVIAL, "TRIVIALASSERT"):
                    report("BLOCK", "TRIVIALASSERT", "Assertion that cannot fail", *at(m))
            if MANIFEST.search(path) and (changed or removed_at):
                direct("DEPCHANGE", "Manifest changed; verify any new package exists and is the right one",
                       min(changed, default=removed_at[0][0] if removed_at else 1))
            if is_code and not is_test:
                code = code_text
                inline_tests = list(rust_tests(code)) if path.endswith(".rs") else []
                code_lines = code.split("\n")
                for name, m, prototype in definitions(path, code):
                    first = code.count("\n", 0, m.start("name")) + 1
                    if prototype or first not in changed or any(a <= m.start() < b for a, b in inline_tests):
                        continue
                    above = next((x.strip() for x in reversed(code_lines[:first - 1]) if x.strip()), "")
                    signature = m.group(0)[:m.start("name") - m.start()]
                    if (above.startswith(("@", "#[", "[")) or "@" in signature or signature.lstrip().startswith("[")
                            or re.search(r"\b(?:override|operator|abstract|actual|expect|external)\b", m.group(0))
                            or name in ("main", "app_main") or name.startswith(("__", "test_"))
                            or name == "init" and path.endswith(".go")
                            or name.endswith("_IRQHandler")):
                        continue
                    orphan_candidates.append((path, name, first, notes[first - 1]))

        if orphan_candidates:
            usage = project.uses_many([name for _, name, _, _ in orphan_candidates])
            for path, name, first, note_line in orphan_candidates:
                production, tested = usage[name]
                if production <= 0:
                    label = ("New function used only by tests" if tested
                             else "New function: no static reference found — verify framework wiring and dynamic dispatch")
                    marked = any(a.group(1) == "ORPHAN" for a in ALLOW.finditer(note_line))
                    target = allowed if marked else found
                    target.append(("WARN", "ORPHAN", label, path, first))

        for path, names, first, note_line in unwired_candidates:
            production, tested = project.mentioned_elsewhere(names, path)
            if not production:
                label = ("New file is used only by tests: not wired into production" if tested
                         else "New file is not referenced anywhere: verify it is wired")
                marked = any(a.group(1) == "UNWIRED" for a in ALLOW.finditer(note_line))
                (allowed if marked else found).append(("WARN", "UNWIRED", label, path, first))

        for path in sorted(project.partial):
            found.append(("WARN", "NOTSCANNED", "Only the first part was searched for callers", path, 0))
        for path in sorted(project.bad_utf8 - invalid_utf8_scanned):
            found.append(("WARN", "NOTSCANNED", "Invalid UTF-8 in caller search; ORPHAN check may be incomplete", path, 0))
        for path in sorted(project.unreadable):
            found.append(("WARN", "NOTSCANNED", "Unreadable or binary file skipped in caller search; ORPHAN check may be incomplete", path, 0))
        found.extend(outside_diff(state, now))
        found.extend(hidden_content(root, base, cur_tree, state, now, skip, diff_env, deadline))
        # Files, callers included, were read from disk: the result holds only if nothing moved meanwhile.
        if (stage(root, diff_env, deadline) != cur_tree
                or outside_state(root, base, cur_tree, skip, diff_env, deadline) != now):
            raise NotRun("files changed during the scan; stop other writers and run again")

    if not scanned:
        # hidden_content() can find a BLOCK (e.g. a secret in staged or committed content) even when
        # the working-tree diff is empty (the file was reverted or deleted after being committed/staged).
        # That is a real, actionable finding, not an absence of scan coverage: report it rather than
        # discarding it as NOT_RUN.
        if any(f[0] == "BLOCK" for f in found):
            return found, allowed
        unseen = sorted({f[3] for f in found if f[1] == "NOTSCANNED"})
        if unseen:
            raise NotRun("nothing could be scanned; review by hand: " + ", ".join(unseen[:20]))
        raise NotRun(f"no changes against {base}; if the work is committed, pass --base <starting commit>")
    return found, allowed


def kill_tree(child):
    """Stop the worker and every process it started."""
    if os.name == "nt":
        done = subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True)
        if done.returncode != 0:
            child.kill()
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            child.kill()  # the group is already gone
    child.wait()


def supervise(cmd, timeout):
    """Run the scan in a child process so that no step, regex or parser included, can outlive the limit."""
    # Modes whose stdout is captured by the caller must not put a status line there.
    notice = sys.stderr if "--snapshot" in cmd or "--diff" in cmd else sys.stdout
    tmp = tempfile.mkdtemp(prefix="forge-gate-run-")
    try:
        env = dict(os.environ, TMPDIR=tmp, TEMP=tmp, TMP=tmp)
        out_path, err_path = os.path.join(tmp, "out"), os.path.join(tmp, "err")
        # Files, not pipes: a surviving grandchild cannot keep the parent waiting.
        with open(out_path, "wb") as out, open(err_path, "wb") as err:
            child = subprocess.Popen(cmd, env=env, stdout=out, stderr=err, start_new_session=os.name != "nt")
            try:
                code = child.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                print(f"STATUS: NOT_RUN (scan timed out after {timeout}s)", file=notice, flush=True)
                return 2
            finally:
                if child.poll() is None:  # timeout or interrupt
                    kill_tree(child)
        for path, stream in ((out_path, sys.stdout), (err_path, sys.stderr)):
            with open(path, "rb") as fh:
                stream.write(fh.read().decode("utf-8", "replace"))
            stream.flush()
        if code not in (0, 1, 2, 3):
            print(f"STATUS: NOT_RUN (scan process ended with code {code})", file=notice)
            return 2
        return code
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    # A command-line flag, not an environment variable: nothing inherited can switch supervision off.
    if sys.argv[1:2] != ["--_worker"]:
        return supervise([sys.executable, os.path.abspath(__file__), "--_worker", *sys.argv[1:]], TOTAL_TIMEOUT)
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default="HEAD", help="commit to compare against")
    ap.add_argument("--snapshot", action="store_true",
                    help="capture current working tree as a baseline commit SHA without touching index/stash")
    ap.add_argument("--diff", metavar="BASE", help="print the changes since BASE")
    ap.add_argument("--cleanup", nargs="?", const="", metavar="BASE|all", help="release a snapshot and delete its data")
    ap.add_argument("--allow-filters", action="store_true", help="let git run the configured clean filters")
    ap.add_argument("--approve", action="append", default=[], metavar="RULE:path[:line]",
                    help="override one finding the user approved; repeatable, stays visible")
    args = ap.parse_args(sys.argv[2:])
    global ALLOW_FILTERS
    ALLOW_FILTERS = args.allow_filters
    deadline = time.monotonic() + TOTAL_TIMEOUT
    if args.snapshot:
        try:
            print(create_snapshot(deadline=deadline))
            return 0
        except (NotRun, OSError) as e:
            print(f"STATUS: NOT_RUN ({shown(str(e))})\nIf the tree had changes before this task, do not use HEAD as BASE.",
                  file=sys.stderr)
            return 2
    if args.diff or args.cleanup is not None:
        try:
            if args.cleanup is not None:
                note = cleanup(args.cleanup, deadline=deadline)
                if note:
                    print(note)
            elif args.diff.startswith("-"):
                raise NotRun("invalid base")
            else:
                print(show_diff(args.diff, deadline=deadline), end="")
            return 0
        except (NotRun, OSError) as e:
            print(f"STATUS: NOT_RUN ({shown(str(e))})", file=sys.stderr)
            return 2
    try:
        if args.base.startswith("-"):
            raise NotRun("invalid base")
        found, allowed = scan(args.base, deadline=deadline)
    except Exception as e:  # a crash must report NOT_RUN, never a scan result
        print(f"STATUS: NOT_RUN ({shown(str(e))})")
        return 2

    found = [(level, rule, label, shown(path), line) for level, rule, label, path, line in found]
    allowed = [(level, rule, label, shown(path), line) for level, rule, label, path, line in allowed]

    def where(rule, path, line):
        return f"{rule}:{path}" + (f":{line}" if line else "")

    wanted = {a.replace("\\", "/") for a in args.approve}
    approved = [f for f in found if f[0] == "BLOCK" and where(f[1], f[3], f[4]) in wanted]
    found = [f for f in found if f not in approved]
    for level, rule, label, path, line in sorted(set(found)):
        print(f"[{level}] {rule} {label}: {path}" + (f":{line}" if line else ""))
    for _, rule, _, path, line in sorted(set(allowed)):
        print(f"[SUPPRESSED] {rule}: {path}:{line}")
    for _, rule, _, path, line in sorted(set(approved)):
        print(f"[APPROVED] {where(rule, path, line)}")
    unused = sorted(wanted - {where(f[1], f[3], f[4]) for f in approved})
    for item in unused:
        print(f"[UNUSED_APPROVAL] {shown(item)}")
    allowed += approved
    if any(f[0] == "BLOCK" for f in found):
        print("STATUS: BLOCKED")
        return 1
    if found or allowed or unused:
        print("STATUS: WARNINGS_PRESENT")
        return 3
    print("STATUS: CLEAN_OF_DETECTED_PATTERNS (not proof of correctness)")
    return 0


if __name__ == "__main__":
    if os.name != "nt":  # if the supervisor is told to stop, take the worker with it
        signal.signal(signal.SIGTERM, lambda number, frame: sys.exit(2))
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
