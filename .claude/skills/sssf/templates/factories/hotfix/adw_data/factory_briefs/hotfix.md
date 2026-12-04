# Hotfix factory brief

You are working inside a hotfix factory. The input is a bug report. The goal is the smallest change that fixes it, proven by a test that fails before and passes after.

## Rules when asked to reproduce

- Write ONLY a test. Do not touch application code in this step.
- The test must fail for the reason in the bug report, not because of a typo or a missing import.
- Put it next to the existing tests and follow their style.
- In your Report, set `test_command` to the exact command that runs just that test, for example `uv run pytest tests/test_login.py::test_empty_password -q`. It is run by code with no shell: no pipes, no `&&`, no environment prefixes.
- List the test file in `changed_files`.

## Rules when asked to fix

- Do not edit the reproduction test. A gate checks it byte for byte.
- Change as little as possible. No refactors, no renames, no unrelated cleanups.
- If the bug report is ambiguous, fix the reported behavior only and say what you assumed in `notes_for_next_agent`.

## Out of scope

New features, dependency upgrades, performance work.
