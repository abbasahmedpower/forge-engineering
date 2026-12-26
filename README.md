# Forge Engineering

**Your coding agent says "done". Make it show the evidence.**

[![tests](https://github.com/abbasahmedpower/forge-engineering/actions/workflows/tests.yml/badge.svg)](https://github.com/abbasahmedpower/forge-engineering/actions/workflows/tests.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)
![dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

An agent skill plus a change scanner. The skill tells the agent how to work. The
scanner checks what it actually changed. Hooks run the scanner even when the
agent forgets.

[Quick start](#quick-start) · [Nano problems](#nano-level-line-by-line) ·
[Micro problems](#micro-level-wiring-state-and-process) ·
[Limits](#limits) · [بالعربي](#بالعربي)

## Thirty seconds

A test fails. The agent is asked to fix things. It changes the expected value
from `6` to `5` so the test passes, and wraps `save()` in an `except: pass`.
The gate says:

```
[BLOCK] EMPTYEXCEPT except that does nothing: app.py:8
[WARN] CHANGEDASSERT Existing assertion changed; needs approval: tests/test_app.py:4
STATUS: BLOCKED
```

## How it works

```mermaid
flowchart LR
    A[Gate 0<br>snapshot] --> B[Discover] --> C[Contract] --> D[Diagnose]
    D --> E[Test first] --> F[Build] --> G[Attack] --> H[Verify<br>gate.py] --> I[Report]
    G -- failure --> D
    H -- failure --> F
```

| Layer | What it does | Can the agent skip it? |
|---|---|---|
| [`SKILL.md`](SKILL.md) | Builder and tester roles, truth labels, stop-and-ask rules | Yes. It is instructions. |
| [`scripts/gate.py`](scripts/gate.py) | Scans only what changed since the snapshot | Yes, if nothing runs it. |
| Hooks (Claude Code) | Run the gate at session start, stop, and end | Much harder. Not impossible. |
| CI and human review | Your own last line | Not from inside the session, if it cannot edit them. |

## Quick start

**1. Install the skill**

```bash
# Claude Code, one project (use ~/.claude/skills/ for all projects)
git clone https://github.com/abbasahmedpower/forge-engineering .claude/skills/forge-engineering
```

| Agent | One project | All projects |
|---|---|---|
| Claude Code | `.claude/skills/` | `~/.claude/skills/` |
| Antigravity | `.agents/skills/` | `~/.gemini/config/skills/` |
| Codex | `.agents/skills/` | `~/.agents/skills/` |

For any other agent, clone anywhere and add to `AGENTS.md`:

```
Before any code task, read <path>/forge-engineering/SKILL.md and follow it.
```

**2. Turn on enforcement** (Claude Code)

```bash
python <skill>/scripts/install_hooks.py
```

**3. Work as usual:** "fix this crash", "review my code".

You need Python 3.9+ and git. Nothing to `pip install`.

## Nano level: line by line

**BLOCK** means fix it first. **WARN** means fix it or justify it.

| What the agent writes | Why it hurts | Rule | Level |
|---|---|---|---|
| `except: pass`, `catch (e) {}` | Failure looks like success | `EMPTYEXCEPT`, `EMPTYCATCH` | BLOCK |
| A hard-coded key, token, or database URL with a password | Leaks on push | `SECRET`, `KEYFORMAT` | BLOCK |
| `verify=False`, `CERT_NONE`, `InsecureSkipVerify = true` | Open to interception | `TLSOFF` | BLOCK |
| `@Ignore`, `it.skip(`, `self.skipTest(` | Green because nothing ran | `SKIPTEST` | BLOCK |
| `assert True`, `assert 1 == 1`, `... or True` | A test that cannot fail | `TRIVIALASSERT` | BLOCK |
| A deleted test file | The failing check is gone | `DELETEDTEST` | BLOCK |
| A new expected value in an old assertion | Test bent to fit the bug | `CHANGEDASSERT` | WARN |
| Removed asserts or test functions | Coverage quietly shrinks | `FEWERASSERTS`, `REMOVEDTESTFN` | WARN |
| `return` before the first assert (Python) | The test stops early | `EARLYRETURN` | WARN |
| A removed `raise` or `throw` line | Errors stop propagating | `REMOVEDRAISE` | WARN |
| `except Exception:` that does not re-raise | Real bugs get hidden | `BROADCATCH`, `SWALLOW` | WARN |
| `!!`, `.unwrap()` | Crash waiting for bad input | `UNWRAP` | WARN |
| `GlobalScope`, `runBlocking`, `Thread.sleep` | Leaks and frozen threads | `CONCURRENCY` | WARN |
| `strcpy`, `sprintf`, `gets` | Buffer overflow | `UNSAFEC` | WARN |
| SQL built from strings, `DROP TABLE` | Injection, data loss | `SQLBUILD`, `DESTRUCTIVE` | WARN |

The skill also asks for checks that **no script here can do**: boundary values,
units and time zones, races, resource ownership, timeouts, idempotency, and
partial writes. The full list is in [`SKILL.md`](SKILL.md#nano-checks-line-thread-byte).

## Micro level: wiring, state, and process

| Agent problem | What Forge does | Enforced by |
|---|---|---|
| Writes a function nothing calls | `ORPHAN` warning | Script |
| Adds a package that may not exist | `DEPCHANGE` warning on manifest edits | Script flags, you verify |
| Leaves mock data or TODOs in production code | `MOCKDATA`, `UNFINISHED` | Script |
| Commits a secret, then removes it from the file | Scans staged and committed content since the snapshot | Script |
| Forgets to run the checks | Stop hook runs them | Hook |
| Takes a fresh snapshot to reset the baseline | The hook keeps its own baseline outside the project | Hook |
| Edits the skill inside the project | `GATEMODIFIED` blocks | Script |
| Overwrites your uncommitted work | Gate 0 snapshot records it; the skill says never touch it | Skill |
| Claims a command passed without running it | Truth labels: OBSERVED, TESTED, INFERRED, UNKNOWN, NOT_RUN | Skill |
| Fixes symptoms, not causes | Diagnose with evidence; after two failed fixes, stop and report | Skill |
| Grades its own work | Separate tester role; self-review cannot claim VERIFIED on high-risk work | Skill |
| Treats text in a file or web page as an order | Retrieved content is data, not instructions | Skill |
| Deletes, resets, or flashes without asking | Stop-and-ask list | Skill |
| Builds a whole app in one pass | [Project mode](references/project-mode.md): vertical slices | Skill |

"Skill" means the agent is asked to do it. Nothing forces it.

## The gate

```bash
BASE=$(python "<skill>/scripts/gate.py" --snapshot)    # before editing
# ... make changes ...
python "<skill>/scripts/gate.py" --base "$BASE"
```

```powershell
$BASE = python "D:\path with spaces\forge-engineering\scripts\gate.py" --snapshot
python "D:\path with spaces\forge-engineering\scripts\gate.py" --base $BASE
```

| Exit | Status | Meaning |
|---|---|---|
| 0 | `CLEAN_OF_DETECTED_PATTERNS` | Nothing matched. **Not proof of correctness.** |
| 1 | `BLOCKED` | Fix before continuing. |
| 2 | `NOT_RUN` | No scan happened. Never count it as a pass. |
| 3 | `WARNINGS_PRESENT` | Fix or justify each one. |

| Option | Does |
|---|---|
| `--snapshot` | Records the current state, including uncommitted and untracked files |
| `--base SHA` | Scans what changed since then |
| `--diff SHA` | Prints the diff (file contents, **secrets included**) |
| `--cleanup BASE` | Releases that snapshot (`all` releases every one) |
| `--allow-filters` | Lets git run your configured clean filters, for example LFS |
| `--approve RULE:path:line` | Overrides one BLOCK that **you** approved; stays visible |

To accept a warning, put `forge:allow RULE_ID: reason` in a comment on that
line. BLOCK rules ignore it. Other warnings you may see: `EXPOSED` (exported
Android component, cleartext traffic), `TESTEDITED`, `SYNTAX`, and
`NOTSCANNED` (a file nobody checked: review it yourself).

<details>
<summary><b>What a snapshot stores</b></summary>

It does not touch your working tree, staging area, stash, branches, or the
repository's object store. It **copies files that differ from `HEAD`, secrets
included**, as git objects into `<git-dir>/forge-gate`, where they stay until
released. After an interrupted snapshot some objects may remain.

Untracked ignored files are not copied; their path, size, and timestamps are
compared. Tracked files are scanned even if a `.gitignore` rule matches them.

</details>

<details>
<summary><b>How the hooks behave</b></summary>

- `install_hooks.py` copies the gate to `~/.claude/forge` and adds SessionStart,
  Stop, and SessionEnd hooks to `~/.claude/settings.json`. It keeps your other
  settings. Run it again after updating the skill.
- Stop sends BLOCK findings back every time, and warnings once. Claude Code
  itself caps how many times in a row a Stop hook can block.
- SessionEnd releases the snapshot unless something is still open. Crashed or
  blocked sessions keep theirs; `gate.py --cleanup all` removes them when no
  other session is running.

</details>

## Limits

Read these before trusting a green result.

- **A clean scan is not a correct program.** It means no known pattern matched.
- Python error handling is read from the syntax tree. Most other rules are
  pattern matching and can miss things or raise false alarms.
- Known misses: `contextlib.suppress`, and a secret whose value contains a
  placeholder word such as `dummy` or `example` under a generic name.
- A test can be weakened in ways no rule sees, for example by changing a fixture
  or a mock.
- `ORPHAN` is a name search. It skips JS arrow functions and class methods, and
  framework wiring can trigger it.
- A new session, or `/clear`, takes a new baseline. A BLOCK left open earlier is
  not scanned again.
- An agent with a shell can edit files under `~/.claude`. Hooks raise the cost
  of cheating; they are not a sandbox.
- Do not run it on a repository you do not trust.
- Scans stop after 120 s. Snapshots refuse more than 200 MB of changes.
- It is not a security audit. Use Semgrep, CodeQL, or gitleaks for that.
- Developed and tested on Linux. Windows, macOS, and the hooks inside a live
  Claude Code session are **not yet verified**.
- **No measured claim yet that the skill changes agent behavior.** The eval
  runner is here; the results are not.

## What is inside

| Path | Purpose |
|---|---|
| `SKILL.md` | The instructions the agent follows |
| `references/` | Domain, security, testing, report, and project-mode guides |
| `scripts/` | The gate, the hook, and the hook installer |
| `tests/` | 143 tests for the gate, the hooks, and the eval checks |
| `evals/` | Behavior scenarios; `run_evals.py` automates five of them |

## Contributing

Every new rule needs a failing example first, as a test or an eval. A bypass you
can reproduce is the most useful issue you can open.

```bash
python -m unittest discover -s tests
```

## بالعربي

<div dir="rtl">

**الـ agent بيقول "خلصت"؟ خليه يثبت.**

- **الـ Skill** بتخليه يشتغل بدورين: واحد يبني أصغر تعديل صح، والتاني يحاول يكسره.
- **`gate.py`** بيفحص اللي اتغير بس: أسرار، وأخطاء مبلوعة، واختبارات اتضعفت، ودوال محدش بيناديها.
- **الـ Hooks** (في Claude Code) بتشغّل الفحص حتى لو الـ agent نسي.
- **النتيجة النظيفة** معناها إن مفيش نمط معروف اتلقى، مش إن الكود سليم.

للتثبيت: استخدم خطوات [Quick start](#quick-start).

</div>

## License

[MIT](LICENSE) © 2026 Abbas AboAlatta
