"""Exercise failure modes with an actual Docker engine, using only synthetic data."""

import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

BASE = Path("examples/memory-import/benchmark.json").resolve()


def check(**changes):
    config = json.loads(BASE.read_text(encoding="utf-8"))
    config.update(compose_file=str(BASE.with_name("compose.yaml")), **changes)
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "trial.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-m", "will_it_fit", "run", str(path), "--json"],
            capture_output=True, text=True, timeout=120, check=False,
        )
    if proc.returncode != 1:
        raise RuntimeError(f"Expected a failed trial, got {proc.returncode}: {proc.stdout} {proc.stderr}")
    return json.loads(proc.stdout)["results"][0]


def main():
    lost = check(
        budgets_mib=[512],
        workload=["python", "-c", "from pathlib import Path; Path('/tmp/receipt').write_text('demo')"],
        verify=["python", "-c", "from pathlib import Path; raise SystemExit(not Path('/tmp/receipt').exists())"],
    )
    if (lost["phase"], lost["verdict"], lost["oom_killed"]) != ("verify", "failed", False):
        raise RuntimeError(f"The non-volume receipt was not correctly rejected: {lost}")
    child = check(
        budgets_mib=[512],
        workload=["python", "-c", "blocks = [bytes([i + 1]) * (128 * 1024 * 1024) for i in range(5)]"],
    )
    if (child["phase"], child["verdict"], child["oom_killed"]) != ("workload", "failed", True):
        raise RuntimeError(f"The workload-process OOM was not detected: {child}")
    print("Docker regressions passed: non-volume state lost; workload-process OOM detected.")


if __name__ == "__main__":
    main()
