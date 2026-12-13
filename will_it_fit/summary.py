"""Build structured and human-readable verdicts from measured rows."""


def format_budget(mib: int) -> str:
    return f"{mib // 1024} GiB" if mib % 1024 == 0 else f"{mib} MiB"


def summarize(rows: list[dict]) -> dict:
    ordered = sorted(rows, key=lambda row: row["budget_mib"])
    fit = next((row for row in ordered if row["verdict"] == "fit"), None)
    failed = next((row for row in ordered if row["verdict"] == "failed"), None)
    unknown = next((row for row in ordered if row["verdict"] == "inconclusive"), None)
    best = fit["budget_mib"] if fit else None
    peak = fit.get("pre_restart_peak_mib") if fit else None
    parts = [f"Lowest passing tested budget: {format_budget(best)}" if best else "No tested budget passed"]
    if peak is not None:
        parts.append(f"peak before recreation: {peak:g} MiB")
    if failed:
        reason = "OOM" if failed.get("oom_killed") else "check failed"
        parts.append(f"{format_budget(failed['budget_mib'])} failed during {failed['phase']} ({reason})")
    if unknown:
        parts.append(f"{format_budget(unknown['budget_mib'])} inconclusive during {unknown['phase']}")
    return {
        "lowest_passing_mib": best,
        "pre_recreation_peak_mib": peak,
        "first_failed": failed,
        "first_inconclusive": unknown,
        "text": "; ".join(parts) + ".",
    }
