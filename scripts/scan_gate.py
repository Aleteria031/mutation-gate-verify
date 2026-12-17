# -*- coding: utf-8 -*-
"""scan_gate.py - Check whether a one-off exhaustive scan can support a finding of zero hits.

Why
---
In a single session, we rewrote a one-off scanner several times. When the full scan
ran for a long time without producing output, we narrowed its scope. We then reported
zero hits without a positive control. We only finished once we planted a needle
(a sample file) **within the scan scope**. This function enforces a rule that had
previously relied on manual checks. A finding of zero hits requires a positive control.
One-off scanners rarely have a control corpus, so the gate requires no fixed corpus.

What the gate blocks
--------------------
Two control failures produce **the same output**.

  - A filter skips the needle because its extension is outside the allowlist -> hits=0
  - The detection rule is wrong                                             -> hits=0

It's easy to dismiss either failure as a **known limitation** of the scan method.
That can make an incomplete search look complete. The gate distinguishes the two.

  NOT_REACHED  - The scanner **never opened** the needle. Fix traversal or filtering.
  NOT_DETECTED - The scanner opened the needle but missed it. Only then suspect the detection rule.

In both cases, and when results reach the cap (TRUNCATED), the gate rejects the
measurement (rc 2). Its sole purpose is to
prevent a scanner from reporting zero hits when the evidence cannot support that conclusion.

Usage
-----
    import sys; sys.path.insert(0, "<repo>/scripts")
    from scan_gate import guarded_scan

    rc, hits = guarded_scan(
        scan_fn=my_scan,              # scan_fn(target) -> iterable of hits convertible to str
        targets=[root],               # Passed to scan_fn one at a time
        needles=[("sub/dir/n1.log", b"NEEDLE-7f3a")],   # Match the target files!
        root=root,                    # Plant needles here, within the scan scope
        cap=None,                     # Result limit, if any. Reaching it triggers TRUNCATED.
    )
    if rc:                            # rc 2 means rejection. Do not report zero hits.
        raise SystemExit(rc)

**The caller chooses the needle's characteristics.** A default needle could differ
from the targets in extension, directory depth, or container type. That would test
the filter instead of the detector. The control could pass every time and give false
assurance. If the scanner applies several layers of filtering (extensions, symbolic
links, compressed archives), provide one needle per layer.

Cleanup
-------
The gate removes the needles and any directories it created for them after a successful
scan, a rejection, or a failure partway through planting. It leaves existing files and
directories intact. If cleanup fails, the gate prints the remaining paths and rejects the scan.

Limitations
-----------
- The gate uses `open` audit events to tell whether the scanner reached a needle.
  `open()` and `os.open()` raise it (an `mmap` made after `open()` counts too). It
  misses reads in an external process (`subprocess`) or inside C libraries that open
  files themselves, and reports NOT_REACHED. This is a false positive. Such scanners
  need another way to prove that they reached the needle.
- Python **does not allow audit hooks to be removed**. Once installed, the hook stays
  for the lifetime of the process. A flag toggles recording. This is acceptable for
  a one-off scanner process.
- The gate counts a needle as detected if the string representation of a hit contains
  the needle's path or filename. If your scanner represents hits differently, pass
  a conversion function as `hit_repr`.
"""
import os
import sys

REJECT = 2                      # Measurement rejected. The scan cannot support a finding of zero hits.
_OPENED = set()
_RECORDING = [False]
_HOOK_INSTALLED = [False]


def _audit(event, args):
    if not _RECORDING[0] or event != "open":
        return
    p = args[0]
    if isinstance(p, bytes):
        p = p.decode("utf-8", "replace")
    if isinstance(p, str):
        try:
            _OPENED.add(os.path.realpath(p))
        except OSError:
            pass


def _record_on():
    if not _HOOK_INSTALLED[0]:
        sys.addaudithook(_audit)    # Cannot be removed. See Limitations above.
        _HOOK_INSTALLED[0] = True
    _OPENED.clear()
    _RECORDING[0] = True


def _record_off():
    _RECORDING[0] = False
    return set(_OPENED)


def _makedirs_tracked(d, made):
    """Create missing directories down to d, parents first, appending each one to made.

    Appending to the caller's list as we go keeps directories already created on the
    cleanup list even if creating a deeper one fails.
    """
    missing = []
    cur = os.path.abspath(d)
    while not os.path.isdir(cur):
        missing.append(cur)
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    for p in reversed(missing):
        os.mkdir(p)
        made.append(p)


def _sweep(paths, dirs=()):
    """Clean up and return any paths left behind, since they could affect the next scan.

    paths lists the needle files. dirs lists new directories in parent-first order.
    Remove directories deepest first, and only if empty.
    """
    left = []
    for p in paths:
        try:
            os.remove(p)
        except OSError:
            if os.path.exists(p):
                left.append(p)
    for d in reversed(list(dirs)):
        try:
            os.rmdir(d)
        except OSError:
            if os.path.exists(d):
                left.append(d)
    return left


def _plant(root, needles):
    """Plant needles and return (resolved file paths, new directories). Never overwrite existing files.

    On failure, remove planted needles, partial files, and new directories, then re-raise.
    """
    planted = []
    made_dirs = []
    try:
        for rel, blob in needles:
            p = os.path.join(root, rel)
            if os.path.exists(p):
                raise FileExistsError("A file already exists at the needle path: %s" % p)
            d = os.path.dirname(p)
            if d:
                _makedirs_tracked(d, made_dirs)
            # Exclusive create ("xb"): if a file or link (even a broken one) is already
            # there, or another process creates one right after the check above, this
            # raises FileExistsError. Nothing is overwritten, so no one else's file can
            # end up on the cleanup list. Track the path after creating it and before
            # writing: partial files are cleaned up, and a path that was never created is
            # never tracked. (Tracking before creation let a needle like
            # "missing/../victim" resolve to an existing file and delete it.)
            with open(p, "xb") as fh:
                planted.append(os.path.realpath(p))
                fh.write(blob)
    except BaseException as e:
        left = _sweep(planted, made_dirs)
        if left and isinstance(e, OSError):
            raise OSError("%s; cleanup also failed. Remove these paths manually: %s" % (e, ", ".join(left))) from e
        raise
    return planted, made_dirs


def _run(scan_fn, targets, hit_repr):
    hits = []
    for t in targets:
        for h in (scan_fn(t) or []):
            hits.append(hit_repr(h))
    return hits


def guarded_scan(scan_fn, targets, needles, root, cap=None, out=print,
                 hit_repr=str):
    """Check the needles, then scan the targets. Return (REJECT, []) if the gate fails.

    The first pass checks the controls with the needles in place. After cleanup,
    the second pass scans the actual targets. Subtracting needle hits from a single
    pass can silently give the wrong result if the scanner aggregates or deduplicates hits.
    """
    if not needles:
        out("REJECT: No needles supplied. A scan without controls cannot establish zero hits.")
        return REJECT, []

    try:
        planted, made_dirs = _plant(root, needles)
    except OSError as e:
        out("REJECT: Could not plant needles - %s" % e)
        return REJECT, []

    try:
        _record_on()
        try:
            gate_hits = _run(scan_fn, targets, hit_repr)
        finally:
            opened = _record_off()
    finally:
        left = _sweep(planted, made_dirs)

    if left:
        out("REJECT: Needle cleanup failed. Remove these paths and rerun the scan: %s" % ", ".join(left))
        return REJECT, []

    out("== Needle controls: %d" % len(planted))
    bad = False
    for path, (rel, _blob) in zip(planted, needles):
        reached = path in opened
        found = any((rel in h) or (os.path.basename(rel) in h) for h in gate_hits)
        if reached and found:
            verdict = "OK          "
        elif not reached:
            verdict = "NOT_REACHED "
            bad = True
        else:
            verdict = "NOT_DETECTED"
            bad = True
        out("  %s %s" % (verdict, rel))
    if bad:
        out("\nREJECT: A control failed. The scanner is unreliable, so the gate cannot draw a conclusion.")
        out("  NOT_REACHED  = Traversal or filtering skipped the needle. Leave the detection rule alone.")
        out("  NOT_DETECTED = The scanner opened the needle but missed it. Only then suspect the detection rule.")
        out("  The scanner opened %d files." % len(opened))
        return REJECT, []

    hits = _run(scan_fn, targets, hit_repr)
    if cap is not None and len(hits) >= cap:
        out("\nREJECT: TRUNCATED - The hit count (%d) reached the cap (%d). A truncated list "
            "cannot establish absence." % (len(hits), cap))
        return REJECT, hits
    out("\nControls passed - hits=%d. If the count is zero, you can report zero hits." % len(hits))
    return 0, hits


if __name__ == "__main__":
    sys.stderr.write(__doc__ + "\n")
    sys.exit(0)
