# Control cell design: what to catch with negative controls

> The automatic cycle in SKILL.md section 1 runs **one cell** (S0 negative, then S2 positive). This document covers the step before that: **what goes into the cell list itself**.
> Use it when extracting a gate from a prose judgment into an exit-code script, or when adding cells to an existing self-test.
> Every rule here comes from observed failures in real gates (four gates of an unattended loop). Do not extend it with generic advice.

## 0. Why the cell list comes before mutation

Mutation proves that **the cells you have are valid**. Missing cells are not under test, so a missing cell passes silently next to "3/3 CAUGHT". Real case: the first version of a backstop gate had only P1 (exists) and P2 (absent) and passed every mutation. **An implementation that ignored the date axis and counted any `_digest.md` still passed P2**, because the fixture had no neighbouring dates when today's file was absent. Only adding N1 separated them.

## 1. Four cell classes (all from real cases)

| Class | What it catches | Example |
|---|---|---|
| **P: positive** | The intended branch fires when the condition holds | P1: today's digest exists, so SKIP |
| **N: wrong-axis negative** | Supplies a value that is **wrong on the axis**, not merely **absent** | **N1: only a neighbouring date's `_digest.md` exists, so RUN**. Plain absence (P2) lets an axis-ignoring implementation pass |
| **Z: boundary artifact** | "Exists" may hide a size or content axis | P3: a 0-byte digest, so RUN. A run that created the file and then died is not a valid record |
| **E: harness failure** | Which branch "cannot judge" folds into | E1: archive directory missing, so ERR 2. Folding it into RUN would write a new digest over an empty state |

### How to build N cells per axis

- **Date or version axis**: a fixture where only a neighbouring value exists (yesterday or tomorrow, only `v1` or only `v2`)
- **Path or repository axis**: place a file with the same name in a path owned by something else (nested repositories: without a repository-root lookup, a gate reads only the outer log and reports "no commits" for the nested one, the **opposite** of the truth)
- **Field axis**: **a pair that differs in exactly one field**. Only such a pair shows whether the decision logic reads that field
- **Reference-time axis**: a cell with a shifted reference time. Example: using the moment the marker is written as the reference makes an mtime signal collapse to a constant "unchanged"; the correct reference is the previous run's log time

## 2. Fixtures must have the byte shape of the real thing

**Self-detected case**: once a loader started rewriting a marker file, the harness failed 12 cells with `Unexpected UTF-8 BOM`. The cause was the fixture, not the gate: fixtures were written without a BOM, while the **real marker always had a BOM** (written by PowerShell `Set-Content -Encoding UTF8`). Switching fixtures to `utf-8-sig` fixed it.

Four things a cell must match with the real artifact:

1. **Encoding and BOM**: check what the producer writes (PowerShell 5.1 `Set-Content -Encoding UTF8` writes a BOM; Python `open(..., 'w')` does not)
2. **Line endings**: CRLF or LF. They matter directly for byte-comparison and hash gates
3. **Field presence**: if the real artifact has an optional field and the fixture drops it, that field's path is untested
4. **Size range**: Z cells (0 bytes, very large) must stay within the real range

If the fixture differs from the real thing, you tested **the fixture**, not the gate. That pass is not evidence.

## 3. Procedure to finalize the cell list (five steps)

1. **Enumerate branches**: list every exit code the gate can return (for example 0=SKIP, 10=RUN, 2=ERR). At least one P cell per branch.
2. **Extract axes**: name each axis the decision reads (date, path, field, time, size). One N cell per axis.
3. **Boundary artifacts**: for each axis, a Z cell for "exists but empty or at the extreme".
4. **Harness failure**: an E cell for each state where judging is impossible. **Never fold ERR into RUN or SKIP**; doing so disguises a failure as a normal branch.
5. **Mutation mapping**: for each cell, write one mutation that makes exactly that cell FAIL. A cell with no matching mutation is either a **duplicate** or a sign that the decision does not read that axis.

## 4. Preventing self-test drift

If the cell list runs against a **copy** of the checker, the copy drifts toward the weaker side, and that direction is a misdiagnosis. Two ways to avoid it:

- **Run an extracted block**: cut the target block out of the original by marker comments and execute it directly. There is no copy, so drift is impossible by design, and **if the marker disappears the test exits 2** (blocking silent non-verification).
- **Share common functions**: if two scheduled jobs make the same judgment, keep the function in one file and import or dot-source it instead of copying it.

## 5. Boundaries

- This document covers **cell design** only. Whether a cell actually catches regressions is section 1 of SKILL.md (automatic cycle); whether both sides of a comparison are the same population is section 2 (four manual questions).
- More cells are not always better: drop a cell that has no matching mutation (step 5 of section 3). The number of passing cells is not evidence.
