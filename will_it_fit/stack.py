"""Split a budget across a small stack and drive it with an isolated probe."""

import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .config import Benchmark, FitError, budgets_for, check_model
from .runner import (MIB, check_caps, container_id, docker, inspect, json_output, peak, read_cgroup,
                     require, stopped_oom)

PROBE_MIB = 128


def limits(mib: int) -> dict:
    return {"mem_limit": mib * MIB, "memswap_limit": mib * MIB, "restart": "no"}


def probe_command(prefix: list[str], project: str, service: str, argv: list[str], timeout: float) -> int:
    if not re.fullmatch(r"[a-zA-Z0-9_./-]+", argv[0]):
        raise FitError("Stack probe executables must be simple names or paths.")
    proc = docker([*prefix, "run", "--rm", "--no-deps", "--pull", "never", "--interactive=false",
                   "-T", "--name", f"{project}-probe", "--entrypoint", argv[0], service, *argv[1:]], timeout)
    return proc.returncode


def check_services(row: dict, cids: dict[str, str], *, collect_peak: bool = False) -> bool:
    for name, cid in cids.items():
        info = row["services"][name]
        state = inspect(cid)
        cap = info["limit_mib"] * MIB
        check_caps(state, cap)
        running = state.get("Running") is True
        pid = state.get("Pid")
        info["running"] = running
        if stopped_oom(cid, state) or (running and read_cgroup(cid, cap, pid)):
            info["oom_killed"] = True
        if running and collect_peak:
            measured = peak(cid, pid)
            info["pre_recreation_peak_mib"] = round(measured / MIB, 2) if measured is not None else None
    killed = [name for name, info in row["services"].items() if info["oom_killed"]]
    if killed:
        row.update(verdict="failed", oom_killed=True,
                   detail=f"OOM kill recorded in: {', '.join(killed)}.")
        return False
    if not all(row["services"][name]["running"] for name in cids):
        row.update(verdict="failed", detail="A measured service stopped.")
        return False
    return True


def ready(prefix: list[str], project: str, probe: str, config: Benchmark, row: dict,
          cids: dict[str, str]) -> bool:
    deadline = time.monotonic() + config.timeout_seconds
    while (remaining := deadline - time.monotonic()) > 0:
        code = probe_command(prefix, project, probe, config.ready, min(remaining, 12))
        if not check_services(row, cids):
            return False
        if code == 0:
            return True
        if code >= 125:
            raise FitError(f"Readiness probe could not complete (exit {code}).")
        time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    row.update(verdict="failed", detail="Readiness probe did not pass before the deadline.")
    return False


def cleanup(prefix: list[str], project: str) -> None:
    """Remove a timed-out helper only if its name and project label match."""
    try:
        ids = require(docker(["ps", "-aq", "--filter", f"name=^/{project}-probe$",
                              "--filter", f"label=com.docker.compose.project={project}"]),
                      "Could not check for a remaining probe")
        if ids:
            if not re.fullmatch(r"[0-9a-f]{12,64}", ids):
                raise FitError("Could not uniquely identify the remaining probe.")
            require(docker(["rm", "--force", ids]), "Could not remove the remaining probe")
    finally:
        require(docker([*prefix, "down", "--volumes", "--timeout", "3"]), "Could not remove trial resources")


def exercise_stack(config: Benchmark, budget: int) -> dict:
    assert config.service_weights is not None and config.probe_service is not None
    probe = config.probe_service
    allocations = budgets_for(budget, config.service_weights)
    targets = list(allocations)
    project = "willitfit-" + uuid4().hex[:16]
    row = {
        "budget_mib": budget, "project": project, "phase": "prepare",
        "verdict": "inconclusive", "detail": "", "oom_killed": False,
        "pre_restart_peak_mib": None, "duration_seconds": None,
        "services": {name: {"limit_mib": cap, "oom_killed": False, "pre_recreation_peak_mib": None}
                     for name, cap in allocations.items()},
    }
    started = time.monotonic()
    with TemporaryDirectory(prefix="willitfit-stack-") as scratch:
        override = Path(scratch) / "stack.json"
        override.write_text(json.dumps({
            "services": {name: limits(cap) for name, cap in {**allocations, probe: PROBE_MIB}.items()},
            "networks": {"default": {"internal": True}},
        }), encoding="utf-8")
        prefix = ["compose", "-p", project, "-f", str(config.compose_file), "-f", str(override)]
        up = [*prefix, "up", "--detach", "--no-build", "--pull", "never"]
        clean = False
        cids: dict[str, str] = {}
        try:
            model = json_output(docker([*prefix, "config", "--format", "json"]), "Could not resolve Compose")
            check_model(model, project, config.service, targets=set(targets), probe=probe)
            clean = True
            row["phase"] = "startup"
            require(docker([*up, *targets], config.timeout_seconds), "Could not start the measured stack")
            cids = {name: container_id(prefix, name) for name in targets}
            if not check_services(row, cids) or not ready(prefix, project, probe, config, row, cids):
                return row
            row["phase"] = "workload"
            code = probe_command(prefix, project, probe, config.workload, config.timeout_seconds)
            if not check_services(row, cids, collect_peak=True):
                return row
            if code:
                if code >= 125:
                    raise FitError(f"Workload probe could not complete (exit {code}). No measured service OOM was observed.")
                row.update(verdict="failed", detail=f"Workload probe failed (exit {code}).")
                return row
            row["phase"] = "recreate"
            old = cids
            cids = {}
            require(docker([*up, "--force-recreate", "--renew-anon-volumes", *targets],
                           config.timeout_seconds + 10), "Could not recreate the measured stack")
            cids = {name: container_id(prefix, name) for name in targets}
            if any(old[name] == cid for name, cid in cids.items()):
                raise FitError("Compose did not replace all measured containers.")
            if not check_services(row, cids) or not ready(prefix, project, probe, config, row, cids):
                return row
            row["phase"] = "verify"
            code = probe_command(prefix, project, probe, config.verify, config.timeout_seconds)
            if not check_services(row, cids):
                return row
            if code >= 125:
                raise FitError(f"Verification probe could not complete (exit {code}).")
            if code:
                row.update(verdict="failed", detail=f"Verification probe failed (exit {code}).")
            else:
                row.update(verdict="fit", detail="Readiness, workload and recreation checks passed.")
        except FitError as exc:
            row["detail"] = str(exc)
            if cids:
                try:
                    check_services(row, cids)
                except FitError:
                    pass
        finally:
            if clean:
                try:
                    cleanup(prefix, project)
                except FitError:
                    row.update(phase="cleanup", verdict="inconclusive",
                               detail=f"Cleanup failed. Inspect resources for project {project}.")
            row["duration_seconds"] = round(time.monotonic() - started, 3)
    return row
