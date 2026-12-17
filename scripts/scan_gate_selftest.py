# -*- coding: utf-8 -*-
"""Positive and negative controls for scan_gate.py.

Two failures produce **the same output**. A filter can skip the needle, or the detection
rule can miss it. We test each separately because one case alone cannot show whether
the gate can tell them apart.

  False positive = The gate accepts a failed control and wrongly permits a finding of zero hits.
  False negative = The gate rejects a working scanner, making the tool unusable.

The cleanup cases in section 8 check that nothing is left behind when planting fails
partway through or when a successful scan uses a new directory for the needle. Cases
R5 to R7 check that existing files and links are never overwritten or deleted (R6 runs
on POSIX only, so the case count is one higher there).

Run `python scripts/scan_gate_selftest.py`. The last line reads `SELFTEST cases=N failed=M`.
Exit code 0 means all cases passed.
"""
import builtins
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
for _s in (sys.stdout, sys.stderr):
    try:
        getattr(_s, "reconfigure")(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

import scan_gate                                     # noqa: E402
from scan_gate import guarded_scan, REJECT           # noqa: E402

OK = []
NEEDLE = ("sub/n1.log", b"NEEDLE-7f3a")
MARK = b"NEEDLE-7f3a"


def install_summary_guard(counts):
    """Print a summary even if setup raises an exception. Return finish for normal termination.

    The mutation runner reads the summary and `[FAIL]` lines. If a crash leaves no
    summary, the runner assumes no test case changed its outcome. We use
    `sys.excepthook` because, unlike `atexit`, it skips `SystemExit` and preserves
    the intended exit code.
    """
    prev = sys.excepthook

    def hook(exc_type, exc, tb):
        prev(exc_type, exc, tb)
        try:
            cases, failed = counts()
        except Exception:
            cases, failed = 0, 0
        print("[FAIL] Test harness exception %s: %s — remaining cases did not run" % (exc_type.__name__, exc))
        print("SELFTEST cases=%d failed=%d" % (cases + 1, failed + 1))
        sys.stdout.flush()

    sys.excepthook = hook

    def finish():
        cases, failed = counts()
        print("SELFTEST cases=%d failed=%d" % (cases, failed))
        sys.stdout.flush()
        sys.exit(1 if failed else 0)

    return finish


def check(name, cond):
    OK.append((name, bool(cond)))
    print("%-56s %s" % (name, "PASS" if cond else "FAIL"))


def make_tree():
    root = tempfile.mkdtemp(prefix="scangate-")
    os.makedirs(os.path.join(root, "sub"), exist_ok=True)
    with io.open(os.path.join(root, "sub", "real.log"), "wb") as fh:
        fh.write(b"plain line\n" + MARK + b" in a real file\n")
    with io.open(os.path.join(root, "sub", "skip.tmp"), "wb") as fh:
        fh.write(b"nothing\n")
    return root


def walk(root, exts=(".log",)):
    for base, _dirs, files in os.walk(root):
        for f in files:
            if f.endswith(exts):
                yield os.path.join(base, f)


def scan_good(root):
    """Working scanner that opens .log files and looks for the marker."""
    hits = []
    for p in walk(root):
        with io.open(p, "rb") as fh:
            if MARK in fh.read():
                hits.append(os.path.relpath(p, root).replace("\\", "/"))
    return hits


def scan_filtered(root):
    """Scanner whose extension filter skips the needle by excluding .log files during traversal."""
    hits = []
    for p in walk(root, exts=(".dat",)):
        with io.open(p, "rb") as fh:
            if MARK in fh.read():
                hits.append(os.path.relpath(p, root).replace("\\", "/"))
    return hits


def scan_blind(root):
    """Scanner that opens the files but uses a faulty detection rule."""
    for p in walk(root):
        with io.open(p, "rb") as fh:
            fh.read()
    return []


def quiet(*_a, **_k):
    pass


def snapshot(root):
    out = set()
    for d, dirs, files in os.walk(root):
        for x in dirs:
            out.add(("D", os.path.relpath(os.path.join(d, x), root)))
        for x in files:
            out.add(("F", os.path.relpath(os.path.join(d, x), root)))
    return out


class _HalfWriter:
    """Simulate a partial needle write by writing one byte and then raising an exception."""

    def __init__(self, fh):
        self.fh = fh

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        self.fh.close()
        return False

    def write(self, data):
        self.fh.write(data[:1])
        raise OSError("injected write failure")


def _failing_open(path, mode="r", *a, **k):
    fh = builtins.open(path, mode, *a, **k)
    return _HalfWriter(fh) if ("w" in mode or "x" in mode) else fh


def residue_case(needles, inject_write_failure=False, scan=scan_good):
    """Run the gate and return (rc, difference between the file trees before and after the scan)."""
    root = make_tree()
    with io.open(os.path.join(root, "sub", "taken.log"), "wb") as fh:
        fh.write(b"someone else\n")
    before = snapshot(root)
    if inject_write_failure:
        scan_gate.open = _failing_open
    try:
        rc, _ = guarded_scan(scan, [root], needles, root, out=quiet)
    finally:
        if inject_write_failure:
            del scan_gate.open
    return rc, snapshot(root) ^ before


def main():
    finish = install_summary_guard(lambda: (len(OK), len([1 for _n, v in OK if not v])))
    root = make_tree()

    # 1) A working scanner passes and returns real hits. Cleanup keeps needles out of the results.
    rc, hits = guarded_scan(scan_good, [root], [NEEDLE], root, out=quiet)
    check("Working scanner passes (rc 0)", rc == 0)
    check("Two passes keep the needle out of the results",
          all("n1.log" not in h for h in hits))
    check("The real hit remains in the results", any("real.log" in h for h in hits))
    check("No needle file remains in the tree",
          not os.path.exists(os.path.join(root, "sub", "n1.log")))

    # 2) A filter skips the needle. Both failures yield hits=0, but their diagnoses must differ.
    buf = []
    rc_f, _ = guarded_scan(scan_filtered, [root], [NEEDLE], root, out=buf.append)
    txt_f = "\n".join(buf)
    check("Gate rejects a filtered-out needle (rc 2)", rc_f == REJECT)
    check("Gate reports NOT_REACHED for a skipped needle", "NOT_REACHED" in txt_f)
    check("Verdict does not implicate the detection rule", "NOT_DETECTED" not in txt_f.split("REJECT")[0])

    # 3) A faulty detection rule also yields hits=0, but calls for the opposite diagnosis.
    buf2 = []
    rc_b, _ = guarded_scan(scan_blind, [root], [NEEDLE], root, out=buf2.append)
    txt_b = "\n".join(buf2)
    check("Gate rejects a faulty detection rule (rc 2)", rc_b == REJECT)
    check("Gate reports NOT_DETECTED for a missed needle", "NOT_DETECTED" in txt_b)
    check("Gate distinguishes the two failure modes",
          ("NOT_REACHED" in txt_f) and ("NOT_DETECTED" in txt_b)
          and ("NOT_REACHED" not in txt_b.split("REJECT")[0]))

    # 4) Without needles, the scan has no controls and cannot establish zero hits.
    rc_n, _ = guarded_scan(scan_good, [root], [], root, out=quiet)
    check("Gate rejects a scan with no needles", rc_n == REJECT)

    # 5) Truncation prevents a finding of absence when the result count reaches the cap.
    rc_c, _ = guarded_scan(scan_good, [root], [NEEDLE], root, cap=1, out=quiet)
    check("Gate rejects results at the cap", rc_c == REJECT)
    rc_c2, _ = guarded_scan(scan_good, [root], [NEEDLE], root, cap=9, out=quiet)
    check("Results below the cap pass (negative control)", rc_c2 == 0)

    # 6) A needle path collision must leave the existing file intact.
    with io.open(os.path.join(root, "sub", "taken.log"), "wb") as fh:
        fh.write(b"someone else\n")
    rc_x, _ = guarded_scan(scan_good, [root], [("sub/taken.log", b"x")], root, out=quiet)
    check("Gate rejects an occupied needle path", rc_x == REJECT)
    with io.open(os.path.join(root, "sub", "taken.log"), "rb") as fh:
        check("The existing file is unchanged", fh.read() == b"someone else\n")

    # 7) With one needle per filter layer, a single failed control triggers rejection.
    rc_m, _ = guarded_scan(scan_good, [root],
                           [NEEDLE, ("sub/n2.dat", b"NEEDLE-7f3a")], root, out=quiet)
    check("Gate rejects if a filter excludes even one needle", rc_m == REJECT)

    # 8) Cleanup must leave nothing behind on any exit path.
    rc_r1, d1 = residue_case([("sub/n1.log", MARK), ("sub/taken.log", b"x")])
    check("R1 Later collision rejects scan and clears first needle", rc_r1 == REJECT and not d1)
    rc_r2, d2 = residue_case([("new/n1.log", MARK)], inject_write_failure=True)
    check("R2 Write failure rejects scan and clears file and dir", rc_r2 == REJECT and not d2)
    rc_r3, d3 = residue_case([("a/b/n1.log", MARK), ("sub/taken.log", b"x")])
    check("R3 Later collision also clears new nested directories", rc_r3 == REJECT and not d3)
    rc_r4, d4 = residue_case([("fresh/n1.log", MARK)])
    check("R4 Successful scan removes the new needle directory", rc_r4 == 0 and not d4)

    # Existing files are protected: cleanup removes only what the gate created.
    vroot = make_tree()
    victim = os.path.join(vroot, "sub", "victim.log")
    with io.open(victim, "wb") as fh:
        fh.write(b"keep me\n")
    rc_v, _ = guarded_scan(scan_good, [vroot], [("sub/missing/../victim.log", MARK)],
                           vroot, out=quiet)
    with io.open(victim, "rb") as fh:
        check("R5 A '..' needle aimed at an existing file is rejected",
              rc_v == REJECT and fh.read() == b"keep me\n")
    if os.name == "posix":                      # creating symlinks needs no privilege here
        link = os.path.join(vroot, "sub", "loop.log")
        os.symlink("loop.log", link)
        rc_l, _ = guarded_scan(scan_good, [vroot], [("sub/loop.log", MARK)], vroot, out=quiet)
        check("R6 An existing broken symlink is left in place",
              rc_l == REJECT and os.path.islink(link))

    # R7 Race: another process creates a file right after the existence check.
    #    Simulated by disabling the check; a non-exclusive create would overwrite
    #    that file and then delete it during cleanup.
    race = os.path.join(vroot, "sub", "race.log")
    with io.open(race, "wb") as fh:
        fh.write(b"created meanwhile\n")
    real_exists = os.path.exists
    os.path.exists = lambda _p: False
    try:
        rc_race, _ = guarded_scan(scan_good, [vroot], [("sub/race.log", MARK)], vroot, out=quiet)
    finally:
        os.path.exists = real_exists
    with io.open(race, "rb") as fh:
        check("R7 A file created after the check is neither overwritten nor deleted",
              rc_race == REJECT and fh.read() == b"created meanwhile\n")

    # 9) Messages go to the caller's console, whose encoding may be ASCII or a legacy
    #    code page, so every message the gate prints must be plain ASCII.
    buf3 = []
    guarded_scan(scan_good, [root], [NEEDLE], root, cap=1, out=buf3.append)
    guarded_scan(scan_good, [root], [NEEDLE], root, out=buf3.append)
    guarded_scan(scan_good, [root], [], root, out=buf3.append)
    guarded_scan(scan_good, [root], [("sub/taken.log", b"x")], root, out=buf3.append)
    msgs = buf + buf2 + buf3
    check("All gate messages are plain ASCII", len(buf3) >= 4 and all(m.isascii() for m in msgs))

    for n, v in OK:
        if not v:
            print("[FAIL] %s" % n)
    finish()


if __name__ == "__main__":
    main()
