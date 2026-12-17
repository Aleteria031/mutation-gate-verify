#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""mutation_gate.py — Verify that a gate detects a regression using mutation testing.

Cycle: negative control (S0) -> verify mutation (S1) -> positive control (S2)
       -> restore (S3) -> recheck (S4).
Exit 1 if any step fails. Always restore the original file, even on exceptions.

    python mutation_gate.py run --gate "<shell command>" --file <path> \
        --find "<original>" --replace "<mutation>" [--expect-text "<failure message fragment>"]

Design rationale based on two observed failures:
  1. Broken escaping prevented the mutation from reaching the file, yet the gate's
     "11 passed" was interpreted as success. S1 first verifies that the mutation
     actually took effect by checking for a change in SHA-256.
  2. The gate missed an applied mutation because the test did not inspect the
     relevant condition. S2 requires a nonzero exit code. `--expect-text` also
     checks whether the gate failed for the expected reason.
"""
import argparse
import hashlib
import os
import shutil
import subprocess
import sys

# Protect this process's output streams. A crash in the gate verifier invalidates
# the entire control experiment. An em dash in emit() once interrupted the first
# run on a cp949 console with
# `UnicodeEncodeError: 'cp949' codec can't encode character '—'`.
# The env.setdefault("PYTHONIOENCODING", ...) call in run_gate() below affects
# only the child process. A scanner once missed this issue because it interpreted
# that assignment as protection for the current process.
for _stream in (sys.stdout, sys.stderr):
    try:
        getattr(_stream, "reconfigure")(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):   # Non-TTY wrapper or Python < 3.7
        pass

WIN = os.name == "nt"


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


DEFAULT_SHELL = "cmd" if WIN else "bash"
NOT_FOUND_RCS = (127, 9009)  # bash: command not found · cmd: command not found


_BASH_CACHE = []


def _git_bash():
    """Select the shell for `--shell bash`. Do not blindly invoke `bash` from PATH.

    `shutil.which("bash")` may return a WSL launcher. Both the System32 launcher
    and `%LOCALAPPDATA%\\Microsoft\\WindowsApps\\bash.EXE` can start WSL
    (`uname -a` reports microsoft-standard-WSL2). Paths such as `C:/...` do
    not exist there, so every gate command returns a nonzero exit code.
    This can produce false verdicts such as "already RED" (S0) or "mutation
    missed". Stop here because a verifier that silently reports an incorrect
    verdict defeats its purpose.

    An earlier note attributed exit 127 for sys.executable to Git Bash.
    The 2026-07-29 `handoff-checkpoint` investigation identified the same
    underlying issue and remedy. The shell being invoked was WSL.
    """
    if _BASH_CACHE:
        return _BASH_CACHE[0]
    me = os.path.abspath(__file__).replace("\\", "/")
    # An explicit override is exclusive. If the selected shell fails the probe,
    # do not silently switch to another shell. The verdict must reflect the
    # shell selected by the operator.
    override = os.environ.get("CLAUDE_GIT_BASH")
    cands = (override,) if override else (
        r"C:\Program Files\Git\bin\bash.exe",
        r"C:\Program Files\Git\usr\bin\bash.exe",
        shutil.which("bash"))
    for cand in cands:
        if not cand or not os.path.isfile(cand):
            continue
        try:
            probe = subprocess.run([cand, "-c", "test -f '%s'" % me],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   timeout=20)
        except Exception:
            continue
        if probe.returncode == 0:      # Accept only shells that can access Windows paths.
            _BASH_CACHE.append(cand)
            return cand
    raise SystemExit(
        "ERR: --shell bash requested, but no POSIX shell can access Windows paths. "
        "Aborting because the verdict would be invalid."
        " Install Git Bash or set CLAUDE_GIT_BASH (WSL bash is rejected because it cannot access C:/).")


def run_gate(cmd, shell_kind):
    """Run the gate once and return (returncode, combined output).

    Select the shell dialect explicitly. The default is the platform's native
    shell (cmd on Windows). Use `--shell bash` for POSIX one-liners involving
    constructs such as `ls | grep` or `/dev/null`. cmd.exe treats these checks
    as failures, which caused a false negative in the 2026-07-25
    handoff-checkpoint investigation.

    The reverse problem was also observed. The bash resolved in that environment
    could locate neither `python` nor the absolute path to `sys.executable`
    (exit 127). Making bash the default would make every gate appear to be
    "already RED". S0 therefore reports exit codes 127 and 9009 separately.
    """
    env = dict(os.environ)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if shell_kind == "cmd":
        # Passing an argv list to cmd can strip the outer quotes from
        # `/c "a" "b"` and corrupt the command. An observed gate then failed
        # with "not recognized as an internal or external command", which S0
        # misdiagnosed as "already RED". shell=True passes the command string
        # directly to COMSPEC and avoids this quoting rule.
        # The usual shell=True lint warning does not apply here. The operator
        # supplies `--gate` as a shell command, and interpreting it is the
        # purpose of this tool. This path does not accept arbitrary input.
        p = subprocess.run(cmd, shell=True, capture_output=True, env=env)
    elif shell_kind == "bash":
        p = subprocess.run([_git_bash(), "-c", cmd], capture_output=True, env=env)
    elif shell_kind == "powershell":
        p = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, env=env)
    else:
        raise SystemExit("unknown --shell: %s" % shell_kind)
    return p.returncode, _decode(p.stdout) + _decode(p.stderr)


def _decode(raw):
    """Decode console output. cmd uses an OEM code page (cp949 for Korean),
    so assuming UTF-8 can corrupt the output.
    """
    if not raw:
        return ""
    for enc in ("utf-8", "cp949", "mbcs"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def looks_not_found(rc, out):
    """Distinguish a missing gate command from a gate that is already RED."""
    if rc in NOT_FOUND_RCS:
        return True
    # Preserve localized Windows command lookup diagnostics.
    markers = ("not recognized", "command not found", "cannot be recognized",
               "\ub0b4\ubd80 \ub610\ub294 \uc678\ubd80 \uba85\ub839",
               "\ubc30\uce58 \ud30c\uc77c\uc774 \uc544\ub2d9\ub2c8\ub2e4",
               "\ucc3e\uc744 \uc218 \uc5c6")
    return rc != 0 and any(m in out for m in markers)


def emit(step, verdict, detail):
    print("%-4s %-6s %s" % (step, verdict, detail))


def cmd_run(a):
    if not os.path.isfile(a.file):
        emit("S1", "FAIL", "target file not found: %s" % a.file)
        return 1

    with open(a.file, "rb") as fh:
        original = fh.read()
    sha_before = hashlib.sha256(original).hexdigest()

    # S0 negative control — an already RED gate makes mutation results uninterpretable.
    rc, out = run_gate(a.gate, a.shell)
    if looks_not_found(rc, out):
        emit("S0", "ABORT", "shell (%s) could not find the gate command (exit %d) — "
                            "gate status unknown. Check --shell" % (a.shell, rc))
        print(out[-600:].strip())
        return 1
    if rc != 0:
        emit("S0", "ABORT", "gate already RED before mutation (exit %d) — make it GREEN first" % rc)
        if a.verbose:
            print(out[-2000:])
        return 1
    emit("S0", "PASS", "negative control — exit 0 on the original file")

    failed = None
    try:
        # S1 verify the mutation — did the replacement actually change the bytes?
        find_b = a.find.encode("utf-8")
        repl_b = a.replace.encode("utf-8")
        hits = original.count(find_b)
        if hits == 0:
            emit("S1", "FAIL", "--find string not present in file (0 matches) — cannot apply mutation")
            return 1
        mutated = original.replace(find_b, repl_b)
        sha_mut = hashlib.sha256(mutated).hexdigest()
        if sha_mut == sha_before:
            emit("S1", "FAIL", "sha256 unchanged after replacement — mutation was not applied (--find == --replace?)")
            return 1
        with open(a.file, "wb") as fh:
            fh.write(mutated)
        if sha256(a.file) != sha_mut:
            emit("S1", "FAIL", "hash mismatch after write — failed to persist mutation to disk")
            failed = True
            return 1
        emit("S1", "PASS", "mutation verified — %d replacements, sha256 %s -> %s" % (hits, sha_before[:12], sha_mut[:12]))

        # S2 positive control — does the gate detect this regression?
        rc, out = run_gate(a.gate, a.shell)
        if rc == 0:
            emit("S2", "FAIL", "gate missed the mutation (exit 0) — it does not check the affected condition")
            failed = True
            if a.verbose:
                print(out[-2000:])
            return 1
        if a.expect_text and a.expect_text not in out:
            emit("S2", "FAIL", "exit %d but expected text missing — the gate may have failed for another reason: %r" % (rc, a.expect_text))
            failed = True
            if a.verbose:
                print(out[-2000:])
            return 1
        detail = "positive control — exit %d" % rc
        if a.expect_text:
            detail += " · expected text confirmed"
        emit("S2", "PASS", detail)
    finally:
        # S3 restore the original file, including on exceptions and early returns.
        with open(a.file, "wb") as fh:
            fh.write(original)
        if sha256(a.file) == sha_before:
            emit("S3", "PASS", "restored — sha256 %s recovered" % sha_before[:12])
        else:
            emit("S3", "FAIL", "restoration failed — manual recovery required: %s" % a.file)
            failed = True

    if failed:
        return 1

    # S4 recheck after restoration — is the gate GREEN again?
    rc, out = run_gate(a.gate, a.shell)
    if rc != 0:
        emit("S4", "FAIL", "gate RED after restoration (exit %d) — side effects remain" % rc)
        if a.verbose:
            print(out[-2000:])
        return 1
    emit("S4", "PASS", "exit 0 after restoration")
    print("RESULT: PASS (the gate detects this regression)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Verify gate effectiveness through mutation testing")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="Run one mutation cycle")
    r.add_argument("--gate", required=True, help="Shell command that runs the gate (exit 0 = GREEN)")
    r.add_argument("--file", required=True, help="File to mutate")
    r.add_argument("--find", required=True, help="Original text to replace (literal)")
    r.add_argument("--replace", required=True, help="Replacement text (literal)")
    r.add_argument("--expect-text", default=None, help="Text required in the gate's failure output")
    r.add_argument("--shell", default=DEFAULT_SHELL, choices=["bash", "cmd", "powershell"],
                   help="Shell for the gate (default %s). Specify bash for POSIX one-liners" % DEFAULT_SHELL)
    r.add_argument("--verbose", action="store_true", help="Show the tail of the gate output on failure")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        return cmd_run(a)
    return 2


if __name__ == "__main__":
    sys.exit(main())
