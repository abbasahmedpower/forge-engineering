#!/usr/bin/env python3
"""Run a build or test command and record whether its result is evidence for this source.

  evidence.py run [--results GLOB]... [--record FILE] [--timeout S] -- COMMAND ARG...
  evidence.py check FILE      is a saved record still valid for the current source?

PASS needs: exit 0, the source unchanged while running, and, when --results is given,
JUnit XML written by this run with at least one test and no failure or error.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

RESOURCES = (
    ("JAVA_HEAP", r"Java heap space"),
    ("GC_OVERHEAD", r"GC overhead limit exceeded"),
    ("HEAP_RESERVATION", r"Could not reserve enough space"),
    ("METASPACE", r"OutOfMemoryError: Metaspace"),
    ("DIRECT_MEMORY", r"Direct buffer memory"),
    ("OS_MEMORY", r"native memory allocation|insufficient memory for the Java Runtime|paging file is too small"
                  r"|unable to create (?:new )?native thread|Cannot allocate memory"),
    ("DISK", r"No space left on device|not enough space on the disk"),
)
# Test execution tasks only: compileDebugUnitTestKotlin being up to date is normal.
REUSED = re.compile(r"^> Task \S*:(?:test|test\w*UnitTest|jvmTest|jsTest|allTests|integrationTest|\w*AndroidTest)"
                    r" (?:UP-TO-DATE|FROM-CACHE|NO-SOURCE)\s*$", re.M)


# As in gate.py: hashing the source must not run repository hooks or rewrite the index.
GIT_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull]


def git_run(args, cwd=None):
    try:
        return subprocess.run(["git", *GIT_SAFE, *args], cwd=cwd, capture_output=True, timeout=120,
                              env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except subprocess.TimeoutExpired as e:
        raise OSError("git timed out") from e


def git(*args, cwd=None):
    p = git_run(args, cwd)
    if p.returncode:
        raise OSError("git " + args[0] + " failed: " + p.stderr.decode("utf-8", "replace").strip())
    return p.stdout


def fingerprint(skip=()):
    """Hash of HEAD, tracked changes, and untracked (not ignored) files."""
    root = git("rev-parse", "--show-toplevel").decode().strip()
    digest = hashlib.sha256()
    listed = ["--others"]
    if git_run(["rev-parse", "--verify", "-q", "HEAD"], root).returncode:
        listed.append("--cached")  # no commit yet: hash every file that would be in the first one
    else:
        digest.update(git("rev-parse", "HEAD", cwd=root))
        digest.update(git("diff", "HEAD", "--binary", "--no-ext-diff", "--no-textconv", cwd=root))
    for raw in sorted(git("ls-files", "-z", *listed, "--exclude-standard", cwd=root).split(b"\0")):
        path = os.path.join(root, os.fsdecode(raw))
        if not raw or os.path.realpath(path) in skip or not os.path.isfile(path):
            continue
        digest.update(raw + b"\0")
        with open(path, "rb") as fh:
            digest.update(hashlib.sha256(fh.read()).digest())
    return digest.hexdigest()


def matches(patterns):
    return {os.path.realpath(p) for pattern in patterns for p in glob.glob(pattern, recursive=True)
            if os.path.isfile(p)}


def read_results(paths):
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for path in paths:
        root = ET.parse(path).getroot()
        suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
        if not suites:
            raise ET.ParseError(f"no testsuite in {path}")
        for suite in suites:
            for key in totals:
                totals[key] += int(suite.get(key, 0))
    return totals


OLD = 10 ** 9  # one second after 1970: no run writes this modification time


def backdate(paths):
    """Mark existing results as old, so any rewrite shows, however fast and even if identical.

    Comparing times or hashes cannot see an identical rewrite within one timer tick.
    Returns the original times, to restore on files the run did not touch.
    """
    original = {}
    for path in paths:
        info = os.stat(path)
        os.utime(path, ns=(info.st_atime_ns, OLD))
        original[path] = (info.st_atime_ns, info.st_mtime_ns)
    return original


def run(args):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        raise OSError("no command given after --")
    record_path = os.path.realpath(args.record) if args.record else None
    before_files = matches(args.results)
    skip = set(before_files) | ({record_path} if record_path else set())
    source = fingerprint(skip)
    started = datetime.now(timezone.utc).isoformat()
    original = backdate(before_files)
    try:
        code, output = None, ""
        executable = shutil.which(command[0]) or command[0]
        with tempfile.TemporaryFile() as log:
            try:
                code = subprocess.run([executable, *command[1:]], stdout=log, stderr=subprocess.STDOUT,
                                      stdin=subprocess.DEVNULL, timeout=args.timeout).returncode
            except (OSError, subprocess.TimeoutExpired) as e:
                output = str(e)
            log.seek(0)
            output += log.read().decode("utf-8", "replace")
        after_files = matches(args.results)
        # "Written by this run" = new, or no longer backdated. No clock comparison.
        fresh = sorted(p for p in after_files if p not in original or os.stat(p).st_mtime_ns != OLD)
        stale = sorted(after_files - set(fresh))
    finally:
        for path, times in original.items():
            if os.path.isfile(path) and os.stat(path).st_mtime_ns == OLD:
                os.utime(path, ns=times)
    finished = datetime.now(timezone.utc).isoformat()
    totals, problem = None, ""
    try:
        totals = read_results(fresh) if fresh else None
    except (ET.ParseError, OSError, ValueError) as e:
        problem = str(e)
    resource = next((name for name, pattern in RESOURCES if re.search(pattern, output)), None)
    changed = fingerprint(skip | after_files) != source

    if code is None:
        result = "NOT_RUN"
    elif totals and (totals["failures"] or totals["errors"]):
        result = "FAIL"
    elif code != 0:
        result = "RESOURCE_BLOCKED" if resource else "FAIL"
    elif changed:
        result = "SOURCE_CHANGED"
    elif args.results and (not totals or totals["tests"] - totals["skipped"] <= 0 or problem or stale):
        result = "STALE_OR_MISSING_RESULT"
    elif REUSED.search(output):
        result = "STALE_OR_MISSING_RESULT"
    else:
        result = "PASS"

    record = {"result": result, "command": command, "cwd": os.getcwd(), "exit_code": code,
              "started_at_utc": started, "finished_at_utc": finished, "fingerprint": source,
              "tests": totals, "fresh_artifacts": fresh, "stale_artifacts": stale,
              "resource": resource, "problem": problem}
    if record_path:
        with open(record_path, "w", encoding="utf-8") as fh:
            json.dump(record, fh, indent=2)
    print(output[-4000:])
    print(f"RESULT: {result} exit={code} tests={totals} fresh={len(fresh)} stale={len(stale)}"
          + (f" resource={resource}" if resource else ""))
    return 0 if result == "PASS" else 2 if result == "NOT_RUN" else 1


def check(args):
    with open(args.file, encoding="utf-8") as fh:
        record = json.load(fh)
    skip = {os.path.realpath(args.file), *record["fresh_artifacts"], *record["stale_artifacts"]}
    current = fingerprint(skip) == record["fingerprint"]
    print(f"RESULT: {record['result'] if current else 'STALE (source changed since this run)'}")
    return 0 if current and record["result"] == "PASS" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    one = sub.add_parser("run")
    one.add_argument("--results", action="append", default=[])
    one.add_argument("--record")
    one.add_argument("--timeout", type=float, default=1800)
    one.add_argument("command", nargs=argparse.REMAINDER)
    two = sub.add_parser("check")
    two.add_argument("file")
    args = parser.parse_args()
    try:
        return run(args) if args.mode == "run" else check(args)
    except (OSError, ValueError, KeyError) as e:
        print(f"RESULT: NOT_RUN ({e})")
        return 2


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
