import json
import re
from dataclasses import dataclass
from pathlib import Path

REQUIRED = {"compose_file", "service", "budgets_mib", "ready", "workload", "verify"}


class FitError(Exception):
    """The benchmark cannot produce a trustworthy result."""


@dataclass(frozen=True)
class Benchmark:
    compose_file: Path
    service: str
    budgets_mib: list[int]
    ready: list[str]
    workload: list[str]
    verify: list[str]
    timeout_seconds: int
    service_weights: dict[str, int] | None = None
    probe_service: str | None = None


def load(path: Path) -> Benchmark:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FitError("Cannot read benchmark JSON.") from exc
    if not isinstance(data, dict):
        raise FitError("Expected a JSON object.")
    missing = REQUIRED - data.keys()
    unknown = data.keys() - REQUIRED - {"timeout_seconds", "service_weights", "probe_service"}
    if missing or unknown:
        raise FitError(f"Unexpected keys: {sorted(unknown)}; missing keys: {sorted(missing)}.")
    compose = data["compose_file"]
    if not isinstance(compose, str) or not compose or "\x00" in compose:
        raise FitError("compose_file must be a file path.")
    compose = (path.parent / compose).resolve()
    if not compose.is_file():
        raise FitError("compose_file does not exist.")
    service = data["service"]
    if not isinstance(service, str) or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]*", service):
        raise FitError("service must be a Compose service name.")
    budgets = data["budgets_mib"]
    if (not isinstance(budgets, list) or not 1 <= len(budgets) <= 8
            or any(type(n) is not int or not 64 <= n <= 32768 for n in budgets)
            or len(set(budgets)) != len(budgets)):
        raise FitError("budgets_mib must contain 1–8 unique integers from 64 to 32768.")
    commands = [data[key] for key in ("ready", "workload", "verify")]
    for key, argv in zip(("ready", "workload", "verify"), commands):
        if (not isinstance(argv, list) or not argv
                or any(not isinstance(arg, str) or "\x00" in arg for arg in argv)
                or not argv[0] or argv[0].startswith("-")):
            raise FitError(f"{key} must be a nonempty argument array with an executable first.")
    timeout = data.get("timeout_seconds", 30)
    if type(timeout) is not int or not 1 <= timeout <= 300:
        raise FitError("timeout_seconds must be an integer from 1 to 300.")
    weights = data.get("service_weights")
    probe = data.get("probe_service")
    if weights is not None:
        if (not isinstance(weights, dict) or not 2 <= len(weights) <= 8 or service not in weights
                or any(not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]*", key)
                       or type(value) is not int or not 1 <= value <= 1000 for key, value in weights.items())):
            raise FitError("service_weights must cover 2–8 named services, including service, with positive weights.")
        if (not isinstance(probe, str) or probe in weights
                or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]*", probe)):
            raise FitError("probe_service must name a separate Compose service.")
        for budget in budgets:
            budgets_for(budget, weights)
    elif probe is not None:
        raise FitError("probe_service requires service_weights.")
    return Benchmark(compose, service, sorted(budgets), *commands, timeout, weights, probe)


def budgets_for(budget_mib: int, weights: dict[str, int]) -> dict[str, int]:
    total = sum(weights.values())
    portions = {name: divmod(budget_mib * weight, total) for name, weight in weights.items()}
    allocated = {name: portions[name][0] for name in sorted(portions)}
    order = sorted(portions, key=lambda name: (-portions[name][1], name))
    for name in order[:budget_mib - sum(allocated.values())]:
        allocated[name] += 1
    if min(allocated.values()) < 64:
        raise FitError("Each service must receive at least 64 MiB in every budget.")
    return allocated


def check_model(model: dict, project: str, service: str, *,
                targets: set[str] | None = None, probe: str | None = None) -> None:
    expected = targets | {probe} if targets is not None else {service}
    if set(model.get("services", {})) != expected:
        raise FitError("The resolved Compose file must match the configured services and optional probe.")
    if model.get("name") != project:
        raise FitError("Compose did not resolve the generated project name.")
    for kind in ("networks", "volumes"):
        for key, resource in model.get(kind, {}).items():
            if (resource.get("external") or resource.get("name") != f"{project}_{key}"
                    or resource.get("driver", "local" if kind == "volumes" else "bridge")
                    != ("local" if kind == "volumes" else "bridge")
                    or resource.get("driver_opts")):
                raise FitError(f"{kind} must use project-scoped default resources.")
    if model.get("secrets") or model.get("configs"):
        raise FitError("Top-level secrets and configs are not supported.")
    if targets is not None:
        networks = model.get("networks", {})
        if set(networks) != {"default"} or networks["default"].get("internal") is not True:
            raise FitError("Stack mode requires one internal default project network.")
    for name, svc in model["services"].items():
        check_service(svc, model, targets, name == probe)


def check_service(svc: dict, model: dict, targets: set[str] | None, probe: bool) -> None:
    blocked = (
        "container_name", "ports", "privileged", "devices", "device_cgroup_rules", "cap_add",
        "pid", "ipc", "uts", "cgroup", "cgroup_parent", "volumes_from", "profiles", "post_start",
        "pre_stop", "develop", "links", "external_links", "oom_kill_disable", "scale",
        "use_api_socket", "provider", "configs", "secrets",
    )
    if any(svc.get(key) for key in blocked):
        raise FitError("The service has settings outside the isolated benchmark profile.")
    deps = svc.get("depends_on", {})
    if deps and (targets is None or probe or not set(deps) <= targets):
        raise FitError("Service dependencies must stay inside the measured stack.")
    if targets is not None:
        if svc.get("network_mode") or set(svc.get("networks", {"default": None})) != {"default"}:
            raise FitError("Stack services and the probe must use the same internal default network.")
    elif svc.get("network_mode", "none") != "none":
        raise FitError("Only default Compose networking or network_mode: none is supported.")
    if probe and svc.get("volumes"):
        raise FitError("The probe service may not mount application data.")
    if svc.get("deploy") or not svc.get("image"):
        raise FitError("Use a prebuilt image and omit deploy settings.")
    for mount in svc.get("volumes", []):
        if mount.get("type") != "volume" or mount.get("source") not in model.get("volumes", {}):
            raise FitError("Mounts must be project-owned named volumes; no bind mounts.")
