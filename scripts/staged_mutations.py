#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""staged_mutations.py — Run multiple mutations sequentially on a copy and write a results table.

    python staged_mutations.py --source <original file> --out <new working directory> \
        --gate "<shell command with {target} for the copy path>" --cases <cases.json> [--shell ...]

cases.json = [{"name": "case name", "find": "original", "replace": "mutation", "expect_text": "optional"}]

The runner never opens the source file for writing. It creates one copy in --out,
runs mutation_gate.py run (S0 through S4) for each mutation, and writes <name>.log
and results_<date>.md. mutation_gate.py determines each verdict.

The runner cannot prevent side effects of the gate command itself. It checks
source integrity only by comparing SHA-256 hashes after the run.

Exit codes: 0 = all mutations caught and source and copy hashes unchanged
            1 = missed mutation or changed hash
            2 = invalid arguments
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

NAME_RE = re.compile(r"^[0-9A-Za-z\uac00-\ud7a3_-][0-9A-Za-z\uac00-\ud7a3_.-]{0,63}$")  # Single filename, no path separators or leading `..`.

for _stream in (sys.stdout, sys.stderr):   # Use UTF-8 to prevent crashes on cp949 consoles.
    try:
        getattr(_stream, "reconfigure")(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ENGINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mutation_gate.py")


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def load_cases(path, reserved):
    """Read and validate cases.json. Return (None, reason) on error."""
    try:
        with open(path, encoding="utf-8-sig") as fh:
            cases = json.load(fh)
    except (OSError, ValueError) as exc:
        return None, "could not read cases file: %s" % exc
    if not isinstance(cases, list) or not cases:
        return None, "cases must be a nonempty list"
    seen = set()
    for i, c in enumerate(cases):
        if not isinstance(c, dict) or not all(isinstance(c.get(k), str) and c.get(k) for k in ("name", "find", "replace")):
            return None, "item %d: name, find, and replace must be nonempty strings" % i
        if "expect_text" in c and not isinstance(c["expect_text"], str):
            return None, "item %d: expect_text must be a string" % i
        name = c["name"]
        if not NAME_RE.match(name):
            return None, "item %d: name must be a valid single filename: %r" % (i, name)
        log = (name + ".log").lower()
        if log in seen or log in reserved:
            return None, "item %d: name conflicts with another case, the copy, or the report: %r" % (i, name)
        seen.add(log)
    return cases, ""


def main(argv=None):
    ap = argparse.ArgumentParser(prog="staged_mutations.py")
    ap.add_argument("--source", required=True, help="Original file (read-only)")
    ap.add_argument("--out", required=True, help="New working directory (must not already exist)")
    ap.add_argument("--gate", required=True, help="Shell command for the gate. {target} = path to the copy")
    ap.add_argument("--cases", required=True, help="JSON file containing the list of mutations")
    ap.add_argument("--shell", default=None, choices=["bash", "cmd", "powershell"])
    a = ap.parse_args(argv)

    if "{target}" not in a.gate:
        print("ERR --gate is missing {target} — a gate that ignores the copy will miss every mutation")
        return 2
    if not os.path.isfile(a.source):
        print("ERR source file not found: %s" % a.source)
        return 2
    if os.path.exists(a.out):   # Preserve evidence from previous runs by refusing to overwrite it.
        print("ERR output directory already exists: %s (specify a new directory)" % a.out)
        return 2
    src_dir = os.path.normcase(os.path.realpath(os.path.dirname(os.path.abspath(a.source))))
    out_real = os.path.normcase(os.path.realpath(os.path.abspath(a.out)))
    if out_real == src_dir or out_real.startswith(src_dir + os.sep):
        print("ERR output directory is inside the source directory: %s (choose a location outside it)" % a.out)
        return 2
    base = os.path.basename(a.source)
    report_name = "results_%s.md" % datetime.date.today().strftime("%Y%m%d")
    cases, why = load_cases(a.cases, {base.lower(), report_name.lower()})
    if cases is None:
        print("ERR " + why)
        return 2

    os.makedirs(a.out)
    target = os.path.join(a.out, base)
    before = sha256(a.source)
    shutil.copy2(a.source, target)
    copy_sha = sha256(target)
    gate = a.gate.replace("{target}", target)

    rows = []
    for c in cases:
        cmd = [sys.executable, ENGINE, "run", "--file", target, "--find", c["find"],
               "--replace", c["replace"], "--gate", gate, "--verbose"]
        if c.get("expect_text"):
            cmd += ["--expect-text", c["expect_text"]]
        if a.shell:
            cmd += ["--shell", a.shell]
        p = subprocess.run(cmd, capture_output=True,
                           env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        log = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
        with open(os.path.join(a.out, c["name"] + ".log"), "w", encoding="utf-8") as fh:
            fh.write(log)
        fail_step = next((ln.strip() for ln in log.splitlines() if "FAIL" in ln or "ABORT" in ln), "")
        rows.append((c["name"], "CAUGHT" if p.returncode == 0 else "FAIL", p.returncode,
                     sha256(target) == before, fail_step))

    after = sha256(a.source)
    source_ok = after == before
    ok = source_ok and all(v == "CAUGHT" and restored for _, v, _, restored, _ in rows)
    report = os.path.join(a.out, report_name)
    with open(report, "w", encoding="utf-8") as fh:
        fh.write("# Mutation results\n\n- Source: `%s`\n- Source sha256 before staging: `%s`\n- Copy sha256 immediately after staging: `%s`\n"
                 "- Source sha256 after run: `%s` (unchanged %s)\n- Mutations: %d\n- Gate: `%s`\n\n"
                 % (a.source, before, copy_sha, after, source_ok, len(rows), a.gate))
        fh.write("| Mutation | Verdict | exit | Copy restored | First failure line |\n|---|---|---|---|---|\n")
        for name, verdict, rc, restored, step in rows:
            fh.write("| %s | %s | %d | %s | %s |\n" % (name, verdict, rc, restored, step.replace("|", "/")))
    caught = sum(1 for r in rows if r[1] == "CAUGHT")
    print("RESULT: %s (CAUGHT %d/%d · source unchanged %s) -> %s"
          % ("PASS" if ok else "FAIL", caught, len(rows), source_ok, report))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
