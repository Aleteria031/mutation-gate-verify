# mutation-gate-verify

A Claude Code [Agent Skill](https://code.claude.com/docs/en/skills) that makes the agent prove a gate, checker, or regression test can actually fail before it claims "this check catches X".

When an agent writes a new check, it usually reports success because the check passes. A check that never fails proves nothing. `SKILL.md` tells the agent when to test a check this way, and what to rule out before blaming the check for a missed mutation: a cache that hides the change, a mutation that breaks syntax instead of meaning, or a check that compares two different populations.

The skill uses a small standalone tool that also works without Claude Code. It changes one piece of text in a file on purpose (a "mutation") and runs your gate command. A useful gate should fail. Then the tool puts the original bytes back and runs the gate again, and gives a verdict for each step. It works with any gate that is a shell command where exit code 0 means pass: a linter rule, a data-consistency script, a CI check, a self-test. Ordinary mutation-testing tools such as mutmut or Stryker change your product code to test your unit tests; this tool is aimed at the scripts that decide pass or fail.

## Install

Requirements: Python 3, standard library only. Tested with Python 3.14 on Windows and on Linux (WSL2); older versions and macOS have not been checked.

```
git clone https://github.com/Aleteria031/mutation-gate-verify.git
cd mutation-gate-verify
python scripts/selftest.py
```

The last command runs the built-in self-test (see [Self-test](#self-test)). It needs no files of your own.

To use it as a Claude Code skill, put the folder at `.claude/skills/mutation-gate-verify/` in your project, or at `~/.claude/skills/mutation-gate-verify/` for all projects.

## Usage

The commands below are one line each, so they paste into cmd, PowerShell, or bash. `check_totals.py`, `data.csv`, and `cases.json` are placeholders for your own files.

Run one mutation against one gate:

```
python scripts/mutation_gate.py run --gate "python check_totals.py data.csv" --file check_totals.py --find "if total != expected:" --replace "if False:" --expect-text "total mismatch"
```

The tool runs five steps and exits 1 if any step fails:

| Step | What it checks |
|---|---|
| S0 | The gate passes (exit 0) on the unchanged file. If it already fails, the result cannot be read, so the run stops. |
| S1 | The replacement really happened: `--find` matched and the file's sha256 changed on disk. |
| S2 | The gate now fails (exit not 0). With `--expect-text`, the failure output must also contain that text. |
| S3 | The original bytes are restored and the sha256 matches again. |
| S4 | The gate passes again after the restore. |

Details:

- `--find` is a literal string. Every occurrence in the file is replaced. If there is no occurrence, S1 fails.
- The gate command runs in the directory you start the tool from.
- Use `--expect-text` whenever you can. Without it, a gate that crashes for an unrelated reason (for example an import error) also counts as "caught".
- `--shell` picks the shell for the gate command: `cmd` on Windows and `bash` elsewhere by default. Use `--shell bash` for POSIX one-liners on Windows. The tool reports "command not found" separately from "gate failed", so a wrong shell is not mistaken for a failing gate.

To run many mutations against a copy of a file instead of the original, use the staged runner:

```
python scripts/staged_mutations.py --source path/to/checker.py --out tmp/checker-mut --gate "python {target} --selftest" --cases cases.json
```

`{target}` in `--gate` is replaced with the path of the copy under `--out`. Put it in quotes (`"{target}"`) if the path can contain spaces. `cases.json` is a JSON array; `name`, `find`, and `replace` are required, `expect_text` is optional:

```json
[
  {"name": "drop_total_check", "find": "if total != expected:", "replace": "if False:", "expect_text": "total mismatch"}
]
```

`name` becomes a log file name, so it must be unique and use only letters, digits, `_`, `.`, and `-`. The runner writes one log per mutant and a result table, refuses to reuse an existing output folder, and fails if the original file changed during the run.

`SKILL.md` explains how to read the results. It covers mutants that never reach the checked output (for example because a cache is keyed only on inputs) and mutants that break syntax instead of meaning. It also covers gates whose two sides count different things, for example a regenerated output compared with an older snapshot, so the gate passes or fails by luck.

## Self-test

```
python scripts/selftest.py
```

Expected: the last line is `RESULT: PASS (15/15)` and the exit code is 0. The self-test builds small fake gates in a temporary folder. Among them are a gate that never looks at its input and a replacement that changes nothing. The self-test checks that the tool flags both.

## Limitations

- The tool tries to restore the file when it finishes normally or after an error it can handle. If the process is killed, the file is not restored. Mutate a copy, or keep your own backup.
- Restoring the file does not undo other side effects of your gate command, such as markers or caches it writes.
- Only plain literal find/replace is supported. There is no automatic mutant generation.
- A caught mutation shows that the gate can fail. It does not show that the gate compares the right things. `SKILL.md` section 2 lists four manual questions for that.
- Tested with Python 3.14 on Windows (cmd, PowerShell, Git Bash) and on Linux (WSL2, self-test only). macOS is not tested.

## License

MIT. See [LICENSE](LICENSE).
