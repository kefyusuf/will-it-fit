import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from .config import Benchmark, FitError, check_model

MIB = 1024 * 1024
CGROUP = "/sys/fs/cgroup/"
STATE = (
    '{"Memory":{{.HostConfig.Memory}},"MemorySwap":{{.HostConfig.MemorySwap}},'
    '"Running":{{.State.Running}},"OOMKilled":{{.State.OOMKilled}},"Pid":{{.State.Pid}},'
    '"RestartCount":{{.RestartCount}}}'
)


def docker(args: list[str], timeout: float = 30) -> subprocess.CompletedProcess:
    # Explicit -p and -f own project selection. Keep Docker context selection intact.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    try:
        return subprocess.run(
            ["docker", *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, env=env, check=False,
        )
    except FileNotFoundError as exc:
        raise FitError("Docker CLI is not installed or is not on PATH.") from exc
    except OSError as exc:
        raise FitError("Docker CLI could not start.") from exc
    except subprocess.TimeoutExpired as exc:
        raise FitError("Docker command timed out.") from exc


def require(result: subprocess.CompletedProcess, message: str) -> str:
    if result.returncode != 0:
        raise FitError(f"{message} (exit {result.returncode}).")
    return result.stdout.strip()


def json_output(result: subprocess.CompletedProcess, message: str) -> dict:
    try:
        data = json.loads(require(result, message))
    except ValueError as exc:
        raise FitError(f"{message}: invalid JSON.") from exc
    if not isinstance(data, dict):
        raise FitError(f"{message}: expected a JSON object.")
    return data


def inspect(cid: str) -> dict:
    return json_output(docker(["inspect", "--type", "container", "--format", STATE, cid]),
                       "Could not inspect the trial container")


OOM_SETTLE_CHECKS = 8
OOM_SETTLE_DELAY = 0.25


def oom_event(cid: str) -> bool:
    """Ask the daemon whether it emitted an OOM event for this container."""
    created = docker(["inspect", "--type", "container", "--format", "{{.Created}}", cid])
    if created.returncode != 0 or not created.stdout.strip():
        return False
    events = docker(["events", "--since", created.stdout.strip(), "--until", f"{time.time() + 1:.3f}",
                     "--filter", f"container={cid}", "--filter", "event=oom", "--format", "{{.Action}}"])
    return events.returncode == 0 and "oom" in events.stdout.split()


def stopped_oom(cid: str, state: dict) -> bool:
    """Report OOM evidence for a stopped container whose OOMKilled flag can lag behind its exit."""
    if state.get("OOMKilled"):
        return True
    if state.get("Running") is not False:
        return False
    for _ in range(OOM_SETTLE_CHECKS):
        if oom_event(cid):
            return True
        time.sleep(OOM_SETTLE_DELAY)
        if inspect(cid).get("OOMKilled"):
            return True
    return False


def check_caps(state: dict, cap: int) -> None:
    if state.get("Memory") != cap or state.get("MemorySwap") != cap:
        raise FitError("Docker did not apply the requested RAM and no-swap limits.")
    if state.get("RestartCount") != 0:
        raise FitError("Unexpected automatic restart.")


def host_cgroup(cid: str, pid: int | None) -> Path | None:
    """Find a verified native-Linux cgroup without using elevated privileges."""
    if type(pid) is not int or pid <= 0:
        return None
    try:
        lines = Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    root = Path(CGROUP).resolve()
    for line in lines:
        if not line.startswith("0::/"):
            continue
        target = (root / line[4:]).resolve()
        if target.is_relative_to(root) and any(
            part in {cid, f"docker-{cid}.scope"} for part in target.parts
        ):
            return target
    return None


def cgroup_text(cid: str, names: list[str], pid: int | None = None) -> str | None:
    native = host_cgroup(cid, pid)
    if native is not None:
        try:
            return "\n".join((native / name).read_text(encoding="utf-8").rstrip() for name in names)
        except OSError:
            pass
    result = docker(["exec", cid, "cat", *(CGROUP + name for name in names)])
    return result.stdout if result.returncode == 0 else None


def read_cgroup(cid: str, cap: int, pid: int | None = None) -> int:
    out = cgroup_text(cid, ["memory.max", "memory.swap.max", "memory.events"], pid)
    if out is None:
        raise FitError("Could not read cgroup v2 memory controls.")
    limits = out.splitlines()
    if limits[:2] != [str(cap), "0"]:
        raise FitError("cgroup v2 did not enforce the requested RAM and no-swap limits.")
    match = re.search(r"^oom_kill (\d+)$", out, re.MULTILINE)
    if not match:
        raise FitError("cgroup v2 did not report its OOM kill counter.")
    return int(match[1])


def peak(cid: str, pid: int | None = None) -> int | None:
    value = (cgroup_text(cid, ["memory.peak"], pid) or "").strip()
    return int(value) if value.isdecimal() else None


def container_id(prefix: list[str], service: str) -> str:
    cid = require(docker([*prefix, "ps", "--all", "--quiet", service]),
                  "Could not identify the trial container")
    if not re.fullmatch(r"[a-f0-9]{64}", cid):
        raise FitError("Expected exactly one trial container.")
    return cid


def wait_ready(cid: str, config: Benchmark) -> int:
    deadline = time.monotonic() + config.timeout_seconds
    while (remaining := deadline - time.monotonic()) > 0:
        if not inspect(cid).get("Running"):
            return 1
        result = docker(["exec", cid, *config.ready], min(remaining, 10))
        if result.returncode in (0, 126, 127):
            return result.returncode
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
    return 1


def exercise(config: Benchmark, budget: int) -> dict:
    project = "willitfit-" + uuid4().hex[:16]
    cap = budget * MIB
    row = {
        "budget_mib": budget, "project": project, "phase": "prepare",
        "verdict": "inconclusive", "detail": "", "oom_killed": False,
        "pre_restart_peak_mib": None, "duration_seconds": None,
    }
    started = time.monotonic()
    with TemporaryDirectory(prefix="willitfit-") as scratch:
        override = Path(scratch) / "memory.json"
        override.write_text(json.dumps({"services": {config.service: {
            "mem_limit": cap, "memswap_limit": cap, "restart": "no",
        }}}), encoding="utf-8")
        prefix = ["compose", "-p", project, "-f", str(config.compose_file), "-f", str(override)]
        clean = False
        cid = None
        try:
            model = json_output(docker([*prefix, "config", "--format", "json"]), "Could not resolve Compose")
            check_model(model, project, config.service)
            clean = True
            row["phase"] = "startup"
            require(docker([*prefix, "up", "--detach", "--no-build", "--pull", "never", config.service],
                           config.timeout_seconds), "Could not start the Compose service")
            cid = container_id(prefix, config.service)
            check_caps(inspect(cid), cap)
            code = wait_ready(cid, config)
            if code:
                return failure(row, cid, cap, code)
            if read_cgroup(cid, cap):
                return oom_failure(row)
            row["phase"] = "workload"
            code = docker(["exec", cid, *config.workload], config.timeout_seconds).returncode
            if code:
                return failure(row, cid, cap, code)
            check_caps(inspect(cid), cap)
            if read_cgroup(cid, cap):
                return oom_failure(row)
            measured = peak(cid)
            row["pre_restart_peak_mib"] = None if measured is None else round(measured / MIB, 2)
            row["phase"] = "recreate"
            old_cid = cid
            require(docker([*prefix, "up", "--detach", "--no-build", "--pull", "never",
                            "--force-recreate", "--renew-anon-volumes", config.service],
                           config.timeout_seconds + 10), "Could not recreate the trial service")
            cid = container_id(prefix, config.service)
            if cid == old_cid:
                raise FitError("Compose did not replace the trial container.")
            check_caps(inspect(cid), cap)
            code = wait_ready(cid, config)
            if code:
                return failure(row, cid, cap, code)
            if read_cgroup(cid, cap):
                return oom_failure(row)
            row["phase"] = "verify"
            code = docker(["exec", cid, *config.verify], config.timeout_seconds).returncode
            if code:
                return failure(row, cid, cap, code)
            state = inspect(cid)
            check_caps(state, cap)
            if state.get("OOMKilled") or (state.get("Running") and read_cgroup(cid, cap)):
                return oom_failure(row)
            if not state.get("Running"):
                raise FitError("The container stopped during verification.")
            row.update(verdict="fit", detail="Readiness, workload and recreation check passed.")
        except FitError as exc:
            row["detail"] = str(exc)
            if cid is not None:
                try:
                    if has_oom_evidence(cid, cap):
                        oom_failure(row)
                except FitError:
                    pass
        finally:
            if clean:
                try:
                    require(docker([*prefix, "down", "--volumes", "--timeout", "3"]),
                            "Could not remove trial resources")
                except FitError:
                    row.update(phase="cleanup", verdict="inconclusive",
                               detail=f"Cleanup failed. Inspect resources for project {project}.")
            row["duration_seconds"] = round(time.monotonic() - started, 3)
    return row


def oom_failure(row: dict) -> dict:
    row.update(verdict="failed", oom_killed=True,
               detail="Docker or cgroup v2 recorded an out-of-memory kill.")
    return row


def has_oom_evidence(cid: str, cap: int) -> bool:
    state = inspect(cid)
    # The trial stops on the first nonzero OOM count. A recreated container has a fresh cgroup.
    return bool(stopped_oom(cid, state) or (state.get("Running") and read_cgroup(cid, cap)))


def failure(row: dict, cid: str, cap: int, code: int) -> dict:
    if has_oom_evidence(cid, cap):
        return oom_failure(row)
    if code in (126, 127):
        raise FitError(f"Probe could not be invoked (exit {code}).")
    suffix = " (exit 137; no OOM evidence)." if code == 137 else f" (exit {code})."
    row.update(verdict="failed", detail=f"Probe or readiness check failed{suffix}")
    return row


def run(config: Benchmark) -> dict:
    context = os.environ.get("DOCKER_CONTEXT")
    host = None if context else os.environ.get("DOCKER_HOST")
    if not host:
        args = ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}"]
        if context:
            args.extend(["--", context])
        host = require(docker(args), "Could not identify the Docker endpoint")
    if not host.startswith(("unix://", "npipe://")):
        raise FitError("Use a local Docker socket, not a remote Docker endpoint.")
    info = require(docker(["info", "--format", "{{.OSType}} {{.CgroupVersion}} {{.MemoryLimit}} "
                                               "{{.SwapLimit}} {{.MemTotal}} {{.ServerVersion}}"]),
                   "Could not reach the local Docker daemon").split()
    if len(info) != 6 or info[:4] != ["linux", "2", "true", "true"] or not info[4].isdigit():
        raise FitError("Requires a Linux Docker engine with cgroup v2 memory and swap limits.")
    if config.service_weights is not None:
        from .stack import PROBE_MIB, exercise_stack

        execute = exercise_stack
        probe_extra_mib = PROBE_MIB
    else:
        execute = exercise
        probe_extra_mib = 0
    results = []
    for budget in config.budgets_mib:
        if (budget + probe_extra_mib) * MIB >= int(info[4]):
            results.append({"budget_mib": budget, "verdict": "inconclusive", "phase": "prepare",
                            "detail": "Requested budget leaves no headroom on the Docker host.",
                            "oom_killed": False, "pre_restart_peak_mib": None, "project": None,
                            "duration_seconds": None})
            continue
        row = execute(config, budget)
        results.append(row)
        if row["phase"] == "cleanup":
            break
    return {"schema_version": 1, "service": config.service, "requested_budgets_mib": config.budgets_mib,
            "budget_mode": "split" if config.service_weights else "single",
            "probe_limit_mib": probe_extra_mib or None,
            "docker_server_version": info[5], "docker_host_memory_mib": int(info[4]) // MIB,
            "results": results}
