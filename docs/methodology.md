# Measurement methodology

## Trial sequence

1. Render the Compose model with a randomly named project. Reject unsupported settings before starting a service.
2. Set Docker's RAM limit and set the combined RAM+swap limit to the same number of bytes, which disables swap. Disable automatic restarts.
3. Start one service from an already available image. Verify Docker's configured limits and the kernel's cgroup v2 memory/swap limits.
4. Run readiness and workload probes inside the service container. Capture cgroup `memory.peak` if the kernel exposes it. A workload can fail without an OOM; report an OOM only when Docker or cgroup counters provide evidence.
5. Recreate the container and require a different ID. Keep project-owned named volumes and renew anonymous volumes. Wait for readiness, recheck the limits, then run verification. A file written only to the old container does not qualify as persistent.
6. Remove the trial's Compose project and volumes. Treat cleanup failure as inconclusive and stop the matrix.

RAM budgets are in MiB (1 MiB = 1,048,576 bytes). The pre-recreation peak includes startup, the workload and in-container probe overhead; it is not RSS or a sampled average. A null peak means it could not be collected. The report keeps the legacy JSON key `pre_restart_peak_mib` for compatibility. Trial duration includes orchestration and teardown, not just workload time.

## Scope and safety

This is an application memory experiment, not a complete virtual machine, cloud pricing tool, host sizing recommendation, load generator or security boundary. It does not test CPU limits, production data volumes, concurrency beyond the supplied probe, power-loss or host recovery, repeated trials, availability or spare capacity. OS, Docker daemon and other applications still need separate memory.

Use local Linux containers, trusted test images and explicit test-only commands. The runner does not build or pull images or mount existing volumes. It rejects host ports, bind mounts, external resources and several privileged/runtime options. A Docker socket still confers significant host access; a local, dedicated daemon is best. Do not run this tool on untrusted repositories or attach production data. Docker/host failure or a forcibly interrupted run can leave temporary project resources: review them by the `project` field before cleanup.

## References

- [Docker Compose container specification](https://docs.docker.com/reference/compose-file/container-spec/)
- [Docker runtime metrics and cgroups](https://docs.docker.com/engine/containers/runmetrics/)
- [Docker Compose up](https://docs.docker.com/reference/cli/docker/compose/up/)

## Split-budget stack mode

A benchmark may declare `service_weights` (at least two measured services, including the existing `service` field) and a different `probe_service`. Memory is split in whole MiB; remaining MiB are allocated by largest fractional remainder, with service-name tie breaking. All targets have at least 64 MiB, enforced no-swap limits, and fresh project state per trial.

This mode does not implement a shared parent cgroup or a full VM RAM cap. The split can fail even when another allocation would fit. Report the configured limit, observed pre-recreation peak (when available), and OOM evidence separately for each service. Per-service peaks need not happen at the same instant and are not summed into a whole-stack peak.

Probes run as short-lived, prebuilt Compose containers with a 128 MiB limit outside the targets on an internal default project network. Only the measured services are started and recreated. One isolated probe service shares the network but not volumes. There are no published ports or external services. The probe consumes host memory, though its memory is not charged against the targets.

On native Linux, the runner reads host cgroup files only when the inspected PID resolves to a cgroup whose path identifies the same container. Otherwise, it tries `cat` inside the measured container. If limits cannot be verified by either route, the trial cannot pass. This allows tooling-free targets on native Linux without changing permissions or starting privileged containers.
