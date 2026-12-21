---
name: mutation-gate-verify
effort: high
description: 'Prove that a gate, checker, or regression test actually catches a regression by planting a deliberate mutation. Use right after creating a gate or changing its decision logic, and before claiming "this gate catches X", "positive control passed", or "I added a regression test". Also use before writing a new mutant or rehearsal script (a runner already exists, see section 3.2). Triggers: "mutation check", "does this gate really catch it", "run a positive control", "break it on purpose", "can I trust this checker?".'
---

# mutation-gate-verify: prove that a gate works

This skill does not invent pass/fail criteria. It checks whether an existing gate can fail when it should.

Tool: `python scripts/mutation_gate.py run ...` (paths are relative to this skill folder).

**Lazy-load pointer**: if you are extracting a new gate and need to design its self-test cell list, read `references/control-cell-design.md` first (four cell classes P/N/Z/E, how to build N cells per axis, four fixture byte-fidelity rules, the five-step procedure). To measure a single existing gate, skip it and go to section 1.

## Ways gate verification goes wrong

| # | Failure mode | What the tool does |
|---|---|---|
| 1 | **Mutation not applied**: an escaping bug left the file unchanged, and the gate output "11 passed" was read as success | **S1** proves the change landed by a sha256 change. No change means immediate FAIL |
| 2 | **Blind gate**: the mutation is in place but the gate does not catch it (the test was not looking at what it claims to judge) | **S2** requires exit != 0. Exit 0 means FAIL |
| 3 | **Gate measures the wrong thing**: it does catch things, but **its two sides come from different populations**, so pass or fail is luck | **Cannot be automated. The manual "same population" gate in section 2 is mandatory** |
| 4 | **The mutant is wrong**: the gate is fine but the mutation design is off, leaving MISSED or false CAUGHT | **Section 1.1**. This is not a gate defect; misreading it leads to tearing down a working gate |
| 5 | **The mutant never reaches the output**: it ran, but a cache, tracking state, or leftover artifact erased its effect, giving MISSED | **Section 1.2, three reachability questions**. Looks the same as 4 (both MISSED). 4 is "that line never ran"; 5 is "it ran but the result did not change" |

Mode 3 is the most dangerous. Suppose a data-consistency gate compares counts from two different sampling lineages (say, a regenerated pipeline output of 1,208 vs a frozen snapshot of 1,200). The gap happens to be 0.67%, so it passes. A mutation test would also pass, because the gate does catch things. **Running only checks 1 and 2 will never reveal mode 3.**

## 1. Automatic cycle (modes 1 and 2)

```
python scripts/mutation_gate.py run \
  --gate "<one-line shell command for the gate; exit 0 = GREEN>" \
  --file "<file to mutate>" \
  --find "<original literal>" --replace "<mutated literal>" \
  [--expect-text "<text the failing output must contain>"] [--shell bash|cmd|powershell] [--verbose]
```

Five steps. Any mismatch gives exit 1:

| Step | Requirement | On mismatch |
|---|---|---|
| **S0** negative control | Gate exits 0 on the original | ABORT: if it is already RED, the mutation result cannot be interpreted |
| **S1** proof of application | `--find` matches at least once, sha256 changes after replacement, and the change is on disk | FAIL: mode 1 |
| **S2** positive control | Gate exits != 0 (and contains `--expect-text` if given) | FAIL: mode 2 |
| **S3** restore | Original bytes restored, sha256 matches | FAIL: prints the manual recovery path |
| **S4** recheck | Gate exits 0 again after restore | FAIL: side effects remain |

- **`finally` restore scope**: restore is attempted on normal completion and on handled exceptions. Restore after a forced kill or process abort is not guaranteed.
- **Use `--expect-text` whenever possible.** Looking only at exit != 0 reads "died for another reason" as success (dependency errors and import failures also exit != 0). For block/allow gates (guards, scanners, classification rules), put both a violating input and a similar legitimate boundary input in the `--gate` command, so S0 also confirms the gate does not block valid input.
- **Prefer testing a copy.** If you test only a copy, record that the scope and the real (canonical) run were not checked. Mutate the canonical file only when allowed: confirm ownership and scope, keep a byte backup outside the harness, and compare bytes and hash against the backup afterwards. If someone else may be editing the target concurrently, test a copy.

### Shell dialects

`--shell` defaults to the platform shell (`cmd` on Windows).

- A POSIX one-liner gate (`ls | grep`, `/dev/null`) **must use `--shell bash`**. cmd.exe reads it as a total failure (a false negative that keeps already-resolved items).
- Conversely, on some Windows setups Git Bash cannot find `python` or even the absolute `sys.executable` path (rc 127). With bash as the default, **every gate would look "already RED"**.
- So S0 reports "command not found" (rc 127/9009 or a shell message) **separately from "the gate is RED"**. If you see that line, check `--shell` before touching the gate.

## 1.1 Before reading MISSED as a gate defect, inspect the mutant (mode 4)

| Symptom | Real cause | How to tell |
|---|---|---|
| **MISSED**: sha changed, but zero failing cells | **Unreachable anchor**. You mutated an inner branch that an outer guard folds first, so the target cell's execution **never reaches** that line | Check that the mutated line is actually evaluated on that cell's path. Nested guards must **all** be opened (example: in `if ($outer) { ... if ($inner) {`, making only `$inner` true does nothing while `$outer` is false) |
| **Every cell MISMATCH**: the whole harness is red, not just the targeted cell | **Syntax breakage**. Cutting half of a string concatenation, bracket, or quote stops the target script from running at all | This is breakage, not a control. **Replace whole lines** so syntax stays valid and only meaning changes |
| **False CAUGHT**: exit != 0, read as caught | Same syntax breakage, but in a **single-verdict gate** the failure reason is not visible | Use `--expect-text` (section 1). For a multi-cell harness, look at the **set of failing cells**, not the exit code |
| **MISSED**: zero failing cells and **no summary line** | **Harness crash**. If cell setup (fixture lookup, file open) raises, no summary line is printed and remaining cells do not run. A runner that counts failing cells sees "nothing flipped", which looks like a surviving mutant | Make the summary line a **precondition of the verdict** (below) |

### A run without a summary line is not comparable: it is ERR

```python
hit = (failed == expect) and rc == 1 and (summary is not None)   # summary = match of the "SELFTEST cases=..." line
```

If `summary is None`, do not count it as MISSED; count it separately as **ERR (harness)**. Without this line you do not merely risk tearing down a working gate; you **pass a broken gate as green**.

On the harness side, hook `sys.excepthook` so a summary line is printed even on a crash. Do not use `atexit` for this: it also fires on `sys.exit(2)` (harness ERR) and blurs the distinction between "target missing" and "gate broken". Keep the runner-side precondition anyway, because the hook itself can go missing.

### Expect a set match, not "exactly one"

Write down the expected set of failing cells per mutant and compare it exactly with the observed set. Several cells can fail together when they depend on the same filter. An unexpected failure of every cell should also be checked for syntax breakage.

Prove **each cell's independent necessity** with its own mutant. If cells F4 and F5 fail together, add a mutant that kills only F4; only then is F4 shown not to be a shadow of F5.

## 1.2 Three reachability questions before you start: does the mutant **reach the output**? (mode 5)

Real case: a mutant that deleted an entire gate still produced zero findings. The cause was neither the gate nor the mutant but a **check cache**: `cache_key = f"full:{inputs_hash}"` hashed only the inputs, **not the checker source**. Changing the source left the key unchanged, so the previous result was returned. Re-running with the cache disabled turned 0 into 1: **CAUGHT**.

Ask three questions first. If the answer to any of them is "I don't know", find out before running mutations.

1. **Does the cache see the source?** Does the target pipeline have a result cache, memoization, or incremental build? If so, **does its key include a hash of the checker source?** A key that hashes only inputs erases mutants by design. Decide by **turning it off and running once more** (`*_CACHE_ENABLED=0`, delete the cache directory, `--no-cache`), not by reading code. If the value changes, the cache was eating your trigger.
2. **Is the trigger target already processed?** If the mutant affects only "newly arrived" items (gitignore, tracking state, marker consumption, queues), **items that are already tracked or consumed cannot trigger it**. Example: measuring a gitignore axis is void if every target file is already tracked; the axis comes alive only after planting **new untracked probes**.
3. **Does the verdict read output from this run?** Is the log, marker, or JSON the gate reads from **this run**, or left over from an earlier one? Compare timestamps or hashes before and after. Gate effectiveness = detection power × **delivery**; prove judgment and delivery separately.

**Reporting**: if one of the three questions explains a `MISSED`, it is **neither a gate defect nor a mutant defect**. Record `BLOCKED(reach)`, disable the blocking layer, and use the re-run value as the verdict. Do not conclude "this gate cannot catch it" without that re-run.

### Scope of retroactive re-checks: directional, not exhaustive

Re-check only verdicts that ended in `MISSED` or concluded "this gate cannot catch it" **and** whose target pipeline has a cache or incremental layer. Do not re-check verdicts that ended in `CAUGHT`. The trigger is **discovering a cache layer**, not a date: when you newly find a result cache somewhere, re-check only that area's past `MISSED` verdicts.

## 2. Same-population check: manual gate (mode 3, do not skip)

Even if the automatic cycle passes, **a gate is not verified unless it passes these four questions.** Apply them without exception whenever a gate compares, aggregates, or uses a threshold.

1. **Do both sides come from the same source?** Same scan, same snapshot, same filter? If the lineage differs (for example a regenerated pipeline output vs a frozen copy), the comparison is not a consistency check.
2. **Do both sides count the same population?** If one side excludes missing values and the other includes them, the gap is a missingness rate, not a size change.
3. **Is the threshold in the unit of that axis?** A threshold set for gaps must not be reused on a missingness axis (example: a 2% gap threshold applied to a missingness rate of 3% produces a false alarm).
4. **Are the axes independent?** If shaking one axis logically makes another fire, write self-test expectations as **required/allowed pairs** (catch a missing target axis, but allow the companion firing).

**How to run it**: for each comparison in the gate, actually print `(source file, producing step, N, filter condition)` for both sides and write them side by side. Do not substitute code reading; mismatched lineages like the ones above only show up once the real values are printed.

## 3. Self-test

```
python scripts/selftest.py
```

Control cells (the count is published by the `RESULT: PASS (n/n)` line, not hard-coded here): normal path (C1), restore cases (C2, C4, C12), **blind gate detection** (C3), ABORT when already RED (C5), **no-op replacement detection** (C6, a stand-in for mode 1), `--find` not found (C7), **reason check both ways** (C8 mismatch FAIL / C9 match PASS), missing file (C10), command-not-found branch (C11), blocking an unusable shell (C13), staged runner (C15). Read the current count by running it.

C3 and C6 are this tool's **positive controls**: remove the guards and blind gates and unapplied mutations pass unnoticed.

## 3.1 Example results

| Gate | Mutation | Result |
|---|---|---|
| A data-classification checker whose gate is its own self-test | Tolerance constant `0.10` -> `0.99` | **PASS**: the self-test catches the collapse of two axes. Manual questions 4/4 |
| A byte-integrity check between a ledger CSV and the files it lists | One recorded byte count `1000` -> `1001` | **PASS**: catches the mismatch between the recorded size and the real file. 4/4 |
| A log-entry checker comparing a header grade with body grades | Header grade `(A)` -> `(D)` | **FAIL, not caught**: entries with two or more grade lines fall back to `MANUAL` (exit 0), so a header opposite to every body line still passes. **Question 2 pinpoints it**: one value on the left vs N values on the right cannot be compared as a set. Fix: compare the header with the **last** grade line |

- Side effect: a gate that writes an "ok" marker on PASS will have that marker's mtime changed, because the cycle runs the gate three times (S0, S2, S4).
- **Use the gate's own self-test as the gate and mutate the checker body** when the data is binary (for example xlsx): if you cannot replace a literal in the data, replace the rule.

## 3.2 Staging and mutation skeleton: fixed work folder and creation order

**Work folder**: a scratch folder such as `tmp/<task>-<YYYYMMDD>/`, one subfolder per item. Never inside the canonical folder.

| Order | File | What it does | How to create |
|---|---|---|---|
| 1 | `staging/` | Copy of the canonical file. Record the canonical sha256 before loading and the copy's sha256 right after | For rehearsals, copy by hand and put both values in the `rehearse.py` output JSON. For mutations, the runner below makes the copy and writes both values plus the canonical sha256 after the run at the top of `result_<date>.md` |
| 2 | `rehearse.py` | Apply a change to the copy, revert, re-apply. Emit one JSON with the verdict and sha256 at all three points and check two things: revert sha256 = sha256 right after loading, and re-apply verdict = first-apply verdict | Target-specific, so there is no skeleton file. Two arguments `<target folder> <output json>`, cleanup in `finally`. Exit 1 if either check fails |
| 3 | `cases.json` | Mutant list `[{"name","find","replace","expect_text"}]`. Write the expected failure for each mutant as in section 1.1. `name` is a single file name without path separators (letters, digits, `_.-`, up to 64 characters) and must be unique | Write by hand |
| 4 | `<name>.log`, `result_<date>.md` | S0-S4 log per mutant and the result table (verdict, exit, copy restored, first failing line) | Written by `staged_mutations.py` |

```
python scripts/staged_mutations.py \
  --source "<canonical file>" --out "tmp/<task>-<YYYYMMDD>/<item>/mut" \
  --gate "<one-line gate command; {target} is replaced by the copy path>" --cases cases.json [--shell bash|cmd|powershell]
```

- The runner is a thin wrapper that calls `mutation_gate.py run` per mutant. Verdicts follow the five steps of section 1, and exit 0 means "every mutant caught and canonical/copy sha unchanged".
- Rejected with exit 2 (argument error): `--out` already exists (preserves previous evidence), `--out` is inside the canonical folder, `cases.json` cannot be read or is malformed, a `name` breaks the rule, or names are duplicated.
- `{target}` in `--gate` is plain string substitution. For paths with spaces or non-ASCII characters, the caller quotes it as `"{target}"`.
- **Limit of copy testing**: the runner never opens the canonical file for writing, but it cannot stop side effects of the gate command. Canonical invariance is checked only by comparing sha256 after the run; if it changed, exit 1. The runner proves "the gate logic catches it"; whether the canonical file is actually wired to that gate is measured separately with one direct canonical mutation (section 1).
- Read `FAIL` rows in `result_<date>.md` against section 1.1 (mutant defects) and section 1.2 (reachability) before treating them as gate defects.
- Self-check: `selftest.py` cell C15 covers all-caught exit 0, blind gate exit 1, existing folder exit 2, mixed caught/missed exit 1 with both rows written, path-escaping `name`, broken JSON, and output inside the canonical folder exit 2, a gate that modifies the canonical file exit 1, and sha256 values in the result table.

## 4. Boundaries

- **This is not "verify before claiming".** That kind of check asks, *right before publishing*, "did you re-run the evidence?". This skill asks *whether the gate that produces that evidence is valid at all*. If you created or changed a gate while completing a claim, route it through this skill.
- **Fixing** gates is out of scope: this skill only judges effectiveness. On FAIL, the gate's author fixes the cause.
- If the target file may be edited concurrently by another session or person, avoid mutating the canonical file, fall back to a copy, and record that limit in the result.
