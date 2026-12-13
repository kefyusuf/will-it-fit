"""Verify the actual sidecar and two-service Docker demo's report."""

import json
import sys
from pathlib import Path

report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
rows = report["results"]
assert report["budget_mode"] == "split" and report["probe_limit_mib"] == 128, report
assert len(rows) == 2, rows
bad, good = rows
assert (bad["budget_mib"], bad["verdict"], bad["phase"]) == (512, "failed", "workload"), bad
assert bad["services"]["app"]["oom_killed"] is True, bad
assert bad["services"]["data"]["oom_killed"] is False, bad
assert (good["budget_mib"], good["verdict"], good["phase"]) == (1024, "fit", "verify"), good
assert set(good["services"]) == {"app", "data"}, good
for row in rows:
    assert sum(info["limit_mib"] for info in row["services"].values()) == row["budget_mib"], row
for service in good["services"].values():
    assert service["pre_recreation_peak_mib"] > 0, service
