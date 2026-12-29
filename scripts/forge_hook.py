#!/usr/bin/env python3
"""Claude Code hook that runs the gate whether or not the agent remembers to.

  forge_hook.py start   (SessionStart) take the baseline, once per session and repository
  forge_hook.py stop    (Stop)         scan against it; exit 2 sends the findings back to the agent
  forge_hook.py end     (SessionEnd)   release the baseline, but only if nothing is left unreported

The baseline SHA lives outside the project, so re-running --snapshot does not reset it.
This raises the cost of skipping the gate. It is not a sandbox: an agent with a shell can
still edit these files, and Claude Code ends the turn after repeated Stop blocks. Keep CI.
"""
import hashlib
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
GATE = os.path.join(HERE, "gate.py")


def call(root, *args):
    """Run a command. returncode None means it could not run at all."""
    try:
        return subprocess.run(args, cwd=root, capture_output=True, encoding="utf-8", errors="replace",
                              timeout=150)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(args, None, "", str(e))


def passed(scan, output):
    return scan.returncode == 0 or (scan.returncode == 2 and "STATUS: NOT_RUN (no changes against" in output)


def digest(output):
    return hashlib.sha256(output.encode("utf-8", "replace")).hexdigest()


def remove(*paths):
    for path in paths:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def review_notice(root, base, state):
    """Remind once per set of triggers. The hook cannot tell whether a review was independent."""
    router = call(root, sys.executable, os.path.join(HERE, "review.py"), "--base", base)
    if router.returncode != 3:
        return ""
    flags = " ".join(sorted(line.split()[1] for line in router.stdout.splitlines() if line.startswith("TRIGGER ")))
    seen = state + ".review"
    if os.path.exists(seen):
        with open(seen, encoding="ascii") as fh:
            if fh.read() == flags:
                return ""
    with open(seen, "w", encoding="ascii") as fh:
        fh.write(flags)
    return (f"forge: this change touches {flags}. It needs a fresh-context review "
            "(references/review.md). If you cannot run one, report ReviewStatus: SELF_REVIEW_ONLY.")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("start", "stop", "end"):
        print("usage: forge_hook.py start|stop|end", file=sys.stderr)
        return 1
    try:
        event = json.load(sys.stdin.buffer)  # UTF-8 whatever the console code page is
    except ValueError:
        print("forge: hook input is not JSON; gate NOT_RUN", file=sys.stderr)
        return 1
    top = call(event.get("cwd") or ".", "git", "rev-parse", "--show-toplevel")
    if top.returncode is None:
        print(f"forge: cannot run git, gate NOT_RUN. {top.stderr}", file=sys.stderr)
        return 1
    if top.returncode:
        return 0  # not a git repository
    root = top.stdout.strip()
    key = hashlib.sha256(f"{event.get('session_id', '')}|{root}".encode()).hexdigest()[:32]
    folder = os.path.join(os.path.expanduser("~"), ".claude", "forge-state")
    state = os.path.join(folder, key)

    if mode == "start":
        if os.path.exists(state):
            return 0  # resume or compaction: keep the first baseline
        snap = call(root, sys.executable, GATE, "--snapshot")
        if snap.returncode:
            print(f"forge: no baseline, gate is NOT_RUN. {snap.stderr.strip()}")
            return 0
        os.makedirs(folder, exist_ok=True)
        with open(state, "w", encoding="ascii") as fh:
            fh.write(snap.stdout.strip())
        return 0

    try:
        with open(state, encoding="ascii") as fh:
            base = fh.read().strip()
    except OSError:
        if mode == "end":
            return 0
        print("forge: no baseline for this session; gate NOT_RUN", file=sys.stderr)
        return 1
    scan = call(root, sys.executable, GATE, "--base", base)
    output = (scan.stdout + scan.stderr).strip()
    seen = state + ".seen"  # hash of the last warnings the agent was shown
    if mode == "end":
        reported = False
        if scan.returncode == 3:
            try:
                with open(seen, encoding="ascii") as fh:
                    reported = fh.read() == digest(output)
            except OSError:
                reported = False
        # Keep the baseline while a BLOCK, a NOT_RUN, or an unreported warning is open.
        if passed(scan, output) or reported:
            released = call(root, sys.executable, GATE, "--cleanup", base)
            if released.returncode == 0:
                remove(state, seen, state + ".review")
        return 0
    notice = "" if event.get("stop_hook_active") else review_notice(root, base, state)
    if passed(scan, output):
        if notice:
            print(notice, file=sys.stderr)
            return 2
        return 0
    if notice:
        print(notice, file=sys.stderr)
    if scan.returncode == 3:
        with open(seen, "w", encoding="ascii") as fh:
            fh.write(digest(output))
    print(f"forge gate (run by hook):\n{output[:6000]}\n"
          "Fix each BLOCK. Fix or justify each warning to the user. NOT_RUN is not a pass. "
          "Do not add forge:allow or --approve on your own.", file=sys.stderr)
    # BLOCKED keeps blocking; warnings and NOT_RUN are sent back once.
    return 2 if scan.returncode == 1 or not event.get("stop_hook_active") else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
