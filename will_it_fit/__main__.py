import argparse
import json
import sys
from pathlib import Path

from .config import FitError, load
from .summary import summarize


def main() -> int:
    parser = argparse.ArgumentParser(description="Test a Compose workload under a memory budget.")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "run"):
        cmd = sub.add_parser(name)
        cmd.add_argument("benchmark", type=Path)
    sub.choices["run"].add_argument("--json", action="store_true", help="Print a JSON report.")
    args = parser.parse_args()
    try:
        benchmark = load(args.benchmark)
        if args.command == "validate":
            print("Configuration is valid.")
            return 0
        from .runner import run
        report = run(benchmark)
    except FitError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    report["summary"] = summarize(report["results"])
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print("Budget (MiB)  Verdict       Phase     Detail")
        for row in report["results"]:
            print(f"{row['budget_mib']:>12}  {row['verdict']:<12}  {row['phase']:<8}  {row['detail']}")
            for name, metrics in row.get("services", {}).items():
                peak = metrics["pre_recreation_peak_mib"]
                peak_text = f"{peak:g} MiB" if peak is not None else "not collected"
                oom = "; OOM kill recorded" if metrics["oom_killed"] else ""
                print(f"  {name}: cap {metrics['limit_mib']} MiB; peak {peak_text}{oom}")
        print("\n" + report["summary"]["text"])
    verdicts = {row["verdict"] for row in report["results"]}
    return 2 if "inconclusive" in verdicts else int("failed" in verdicts)


if __name__ == "__main__":
    raise SystemExit(main())
