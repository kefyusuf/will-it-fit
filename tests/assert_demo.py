"""Check the real Docker demo's JSON contract in CI."""

import json
import sys
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
expected = [
    (512, "failed", "workload", True),
    (1024, "fit", "verify", False),
    (2048, "fit", "verify", False),
]
actual = [
    (row["budget_mib"], row["verdict"], row["phase"], row["oom_killed"])
    for row in report["results"]
]
if report["schema_version"] != 1 or actual != expected:
    raise SystemExit(f"Unexpected demo results: {actual!r}")
