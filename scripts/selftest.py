#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""selftest.py — Regression tests for mutation_gate.py.

Use synthetic gates to exercise five branches, restoration, and positive controls.

Run: python scripts/selftest.py
"""
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tempfile

# Unattended Windows PowerShell 5.1 sessions can use cp949, causing a
# UnicodeEncodeError as soon as an unrepresentable character is printed.
# Use reconfigure instead of wrapping the stream again with io.TextIOWrapper.
# Garbage collection of a wrapper can close the underlying buffer and cause
# `ValueError: I/O operation on closed file`.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "mutation_gate.py")

RESULTS = []

# C14 only — the child run injects exactly one deliberately failing cell.
# The parent checks the child's exit code and RESULT line to verify that a
# failing cell actually causes the harness to report FAIL.
INJECT_FAIL = os.environ.get("MUTGATE_SELFTEST_INJECT_FAIL") == "1"


def cell(name, ok, detail=""):
    RESULTS.append((name, ok, detail))
    print("%-4s %s%s" % ("PASS" if ok else "FAIL", name, (" — " + detail) if detail else ""))


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def run_tool(args, env_extra=None):
    p = subprocess.run([sys.executable, TOOL] + args, capture_output=True,
                       env=dict(os.environ, PYTHONIOENCODING="utf-8", **(env_extra or {})))
    out = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
    return p.returncode, out


def write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def shpath(p):
    """Return a path accepted directly by the platform's default shell.

    Windows uses cmd by default, so retain native paths. See the comments in
    mutation_gate.run_gate for why Git Bash is not the default. The bash
    resolved in that environment failed to locate the absolute path to
    `sys.executable` (exit 127).
    """
    return p if os.name == "nt" else p.replace("\\", "/")


def main():
    if INJECT_FAIL:                       # C14 child run — inject one deliberately failing cell.
        cell("INJECTED", False, "deliberately failing cell (C14 injection)")
        # Run the remaining cells and aggregation through the normal code path.
        # This lets C14 test whether aggregation actually changes the verdict.
        # A separate branch would invalidate that check.

    td = tempfile.mkdtemp(prefix="mutgate-selftest-")
    try:
        target = os.path.join(td, "config.txt")
        write(target, "threshold = 10\nmode = strict\n")
        sha0 = sha(target)

        # Working gate — exit 0 only when threshold is 10.
        good = os.path.join(td, "gate_good.py")
        write(good, "import io,sys\n"
                    "t=io.open(sys.argv[1],encoding='utf-8').read()\n"
                    "if 'threshold = 10' in t: sys.exit(0)\n"
                    "print('THRESHOLD DRIFT detected'); sys.exit(1)\n")
        # Blind gate — always exit 0.
        blind = os.path.join(td, "gate_blind.py")
        write(blind, "import sys; print('all checks passed'); sys.exit(0)\n")
        # Gate that is already RED.
        red = os.path.join(td, "gate_red.py")
        write(red, "import sys; print('broken'); sys.exit(1)\n")

        py = shpath(sys.executable)
        g_good = '"%s" "%s" "%s"' % (py, shpath(good), shpath(target))
        g_blind = '"%s" "%s"' % (py, shpath(blind))
        g_red = '"%s" "%s"' % (py, shpath(red))

        base = ["run", "--file", target, "--find", "threshold = 10", "--replace", "threshold = 99"]

        # C1 success path — the gate catches the mutation -> exit 0, all five steps PASS.
        rc, out = run_tool(base + ["--gate", g_good])
        cell("C1", rc == 0 and "RESULT: PASS" in out and out.count("PASS") >= 5,
             "working gate exit=%d" % rc)

        # C2 restoration — was the file restored byte for byte?
        cell("C2", sha(target) == sha0, "sha256 restored")

        # C3 blind gate — S2 must FAIL, demonstrating that the guard is effective.
        rc, out = run_tool(base + ["--gate", g_blind])
        cell("C3", rc == 1 and "S2" in out and "missed the mutation" in out, "blind gate detected exit=%d" % rc)

        # C4 verify restoration after a blind gate fails (the finally path).
        cell("C4", sha(target) == sha0, "restored on failure path")

        # C5 already RED — ABORT because the mutation result cannot be interpreted.
        rc, out = run_tool(base + ["--gate", g_red])
        cell("C5", rc == 1 and "ABORT" in out and "already RED" in out, "already RED ABORT exit=%d" % rc)

        # C6 mutation verification guard — find == replace leaves the bytes unchanged and must FAIL.
        #     This simulates a mutation that failed to take effect because of broken escaping.
        rc, out = run_tool(["run", "--file", target, "--find", "threshold = 10",
                            "--replace", "threshold = 10", "--gate", g_good])
        cell("C6", rc == 1 and "S1" in out and "mutation was not applied" in out, "unchanged replacement detected exit=%d" % rc)

        # C7 missing --find text — the mutation cannot be applied.
        rc, out = run_tool(["run", "--file", target, "--find", "NOT_PRESENT_XYZ",
                            "--replace", "X", "--gate", g_good])
        cell("C7", rc == 1 and "0 matches" in out, "missing find text detected exit=%d" % rc)

        # C8 --expect-text mismatch — the gate failed, possibly for another reason.
        rc, out = run_tool(base + ["--gate", g_good, "--expect-text", "NEVER_PRINTED_STRING"])
        cell("C8", rc == 1 and "expected text missing" in out, "failure reason check exit=%d" % rc)

        # C9 --expect-text match — the gate failed for the expected reason.
        rc, out = run_tool(base + ["--gate", g_good, "--expect-text", "THRESHOLD DRIFT"])
        cell("C9", rc == 0 and "expected text confirmed" in out, "failure reason matched exit=%d" % rc)

        # C10 missing target file.
        rc, out = run_tool(["run", "--file", os.path.join(td, "nope.txt"), "--find", "a",
                            "--replace", "b", "--gate", g_good])
        cell("C10", rc == 1 and "target file not found" in out, "missing file exit=%d" % rc)

        # C11 missing shell command — report it separately to avoid a false "already RED" diagnosis.
        rc, out = run_tool(base + ["--gate", "no_such_command_xyz --flag"])
        cell("C11", rc == 1 and "could not find the gate command" in out, "127/9009 branch exit=%d" % rc)

        # C13 shell capability probe — abort if the selected `--shell bash` cannot access Windows paths.
        #     Invoking `bash` directly from PATH can select a WSL launcher. Every gate then returns
        #     a nonzero exit code, producing false verdicts such as "already RED" (S0) or
        #     "mutation missed". The 2026-07-29 handoff-checkpoint investigation identified
        #     the same issue. A failed probe must produce a diagnostic.
        rc, out = run_tool(base + ["--gate", g_good, "--shell", "bash"],
                           env_extra={"CLAUDE_GIT_BASH": sys.executable})
        cell("C13", rc != 0 and "no POSIX shell" in out, "incompatible shell rejected exit=%d" % rc)

        # C14 harness false-positive check, added 2026-08-28. The other cells test whether
        #     the gate detects a mutation. None previously verified the harness's own
        #     aggregation. If `ok == len(RESULTS)` breaks, a failing cell could still yield
        #     RESULT: PASS and silently turn a nightly run green.
        #     Inject one deliberately failing cell into a child process and verify that
        #     both RESULT and the exit code change. The harness itself serves as the
        #     fixture, keeping the control effective even after the tested artifact is fixed.
        if not INJECT_FAIL:
            p = subprocess.run([sys.executable, os.path.abspath(__file__)],
                               capture_output=True,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8",
                                        MUTGATE_SELFTEST_INJECT_FAIL="1"))
            child = p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace")
            cell("C14", p.returncode == 1 and "RESULT: FAIL" in child
                 and "FAIL INJECTED" in child,
                 "injected failure changes aggregate verdict to FAIL exit=%d" % p.returncode)

        # C15 staged_mutations.py runner (2026-11-11, implementation plan C97).
        #     Apply mutations to a copy and write a results table. All caught -> exit 0,
        #     blind gate -> exit 1, existing output directory -> exit 2.
        #     The independent Astra review on 2026-11-11 added mixed results (caught
        #     and missed, exit 1 with both rows), path traversal in a name, malformed
        #     JSON, and output inside the source directory (each exit 2).
        staged = os.path.join(HERE, "staged_mutations.py")
        src_dir = os.path.join(td, "src")
        os.makedirs(src_dir)
        source = os.path.join(src_dir, "config.txt")
        shutil.copy2(target, source)
        thr = ('{"name": "thr", "find": "threshold = 10", "replace": "threshold = 99",'
               ' "expect_text": "THRESHOLD DRIFT"}')
        cases_ok, cases_mix, cases_esc, cases_bad = (os.path.join(td, n) for n in
                                                     ("c_ok.json", "c_mix.json", "c_esc.json", "c_bad.json"))
        write(cases_ok, "[%s]" % thr)
        write(cases_mix, '[%s, {"name": "mode", "find": "mode = strict", "replace": "mode = lax"}]' % thr)
        write(cases_esc, '[{"name": "../evil", "find": "threshold = 10", "replace": "threshold = 99"}]')
        write(cases_bad, '[{"name": "thr",')

        def run_staged(out_dir, gate, cases):
            p = subprocess.run([sys.executable, staged, "--source", source, "--out", out_dir,
                                "--gate", gate, "--cases", cases], capture_output=True,
                               env=dict(os.environ, PYTHONIOENCODING="utf-8"))
            return p.returncode

        def report_text(out_dir):
            names = [n for n in os.listdir(out_dir) if n.startswith("results_")] if os.path.isdir(out_dir) else []
            return open(os.path.join(out_dir, names[0]), encoding="utf-8").read() if names else ""

        g_tpl = '"%s" "%s" "{target}"' % (py, shpath(good))
        out1 = os.path.join(td, "run1")
        rc1 = run_staged(out1, g_tpl, cases_ok)
        made = sha0 in report_text(out1)   # The report must contain the actual SHA-256 value.
        rc2 = run_staged(os.path.join(td, "run2"), g_blind + ' "{target}"', cases_ok)
        rc3 = run_staged(out1, g_tpl, cases_ok)
        out4 = os.path.join(td, "run4")
        rc4 = run_staged(out4, g_tpl, cases_mix)
        rep4 = report_text(out4)
        mixed = "| thr | CAUGHT" in rep4 and "| mode | FAIL" in rep4
        rc5 = run_staged(os.path.join(td, "run5"), g_tpl, cases_esc)
        escaped = os.path.exists(os.path.join(td, "evil.log"))
        rc6 = run_staged(os.path.join(td, "run6"), g_tpl, cases_bad)
        rc7 = run_staged(os.path.join(src_dir, "run7"), g_tpl, cases_ok)
        # If a gate modifies the source as a side effect, exit 1 even when all mutations are caught.
        dirty = os.path.join(td, "dirty_gate.py")
        write(dirty, "import sys\nopen(%r, 'a').write('x')\n"   # Match the good gate's diagnostic to isolate source modification as the cause of exit 1.
                     "if 'threshold = 10' in open(sys.argv[1]).read(): sys.exit(0)\n"
                     "print('THRESHOLD DRIFT detected'); sys.exit(1)\n" % source)
        rc8 = run_staged(os.path.join(td, "run8"), '"%s" "%s" "{target}"' % (py, shpath(dirty)), cases_ok)
        src_touched = sha(source) != sha0
        shutil.copy2(target, source)
        cell("C15", rc1 == 0 and made and rc2 == 1 and rc3 == 2 and rc4 == 1 and mixed
             and rc5 == 2 and not escaped and rc6 == 2 and rc7 == 2 and rc8 == 1 and src_touched
             and sha(source) == sha0,
             "staged runner caught=%d blind=%d existing_dir=%d mixed=%d(both rows %s) traversal=%d malformed_json=%d source_dir=%d "
             "source_modified=%d sha_recorded=%s" % (rc1, rc2, rc3, rc4, mixed, rc5, rc6, rc7, rc8, made))

        # C12 final restoration check — the original must remain intact after all cases.
        cell("C12", sha(target) == sha0, "sha256 unchanged after all cases")
    finally:
        shutil.rmtree(td, ignore_errors=True)

    ok = sum(1 for _, o, _ in RESULTS if o)
    print("RESULT: %s (%d/%d)" % ("PASS" if ok == len(RESULTS) else "FAIL", ok, len(RESULTS)))
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
