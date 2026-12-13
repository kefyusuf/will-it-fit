# Contributing

Keep user-facing messages, documentation, issue reports and pull requests in English. Make focused changes with a regression test for each changed behavior.

- Run `python3 -m unittest discover -s tests -v` for CLI validation and orchestration tests.
- When changing Docker behavior, run the example through Docker, save the JSON output and verify it with `python3 tests/assert_demo.py report.json`.
- Describe the tested engine, workload, budgets and result in performance reports. Do not publish secrets, private traces or production data.
- For a bug report, include the CLI exit code, the failed phase, and the smallest synthetic example that reproduces it.
