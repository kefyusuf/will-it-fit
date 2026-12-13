# Will It Fit?

Test whether a Docker Compose app or stack finishes your workload within a memory budget and still reads its data after its containers are replaced.

Will It Fit? checks readiness, runs a workload you define, and verifies the result in newly created containers. It enforces memory limits with swap disabled and distinguishes a recorded out-of-memory (OOM) kill from a probe failure or an inconclusive run.

**Status:** Experimental. Results describe the workload and environment tested, not the minimum RAM for a production VPS.

## Quickstart

Use Python 3.11+ and the Docker Compose v2 plugin (`docker compose`) with a local Linux Docker engine that supports cgroup v2 memory and swap limits. Docker Desktop must use Linux containers. The engine needs more than 2 GiB for all three default test budgets.

Check the engine first. This command must print `2`; on a cgroup v1 host the tool stops with exit code `2` before running any trial:

```sh
docker info --format '{{.CgroupVersion}}'
```

Clone the repository, then build and run the single-service demo. No Python packages are required:

```sh
git clone https://github.com/kefyusuf/will-it-fit-release.git
cd will-it-fit-release
docker compose -f examples/memory-import/compose.yaml build
python3 -m will_it_fit run examples/memory-import/benchmark.json
```

The synthetic importer starts at 512 MiB but runs out of memory during import. At 1 and 2 GiB it finishes, and the receipt in its named volume survives replacement. The matrix exits with code `1` because one budget failed. Add `--json` for the structured report.

To install the command from this checkout, run `pipx install .`, then use `will-it-fit` in place of `python3 -m will_it_fit`. The package is not published to a registry. On a fresh Ubuntu or Debian host, pipx may be missing, and its command directory may not be on `PATH` yet:

```sh
sudo apt install pipx
pipx ensurepath   # then open a new shell
pipx install .
```

## Measured example: HTTP app + Redis

The [Docker benchmark in CI](https://github.com/kefyusuf/will-it-fit-release/actions/workflows/ci.yml) used a distroless Python app, Redis and a separate curl container:

| Budget for both services | Per-service limit | Observed result |
| --- | --- | --- |
| 512 MiB | 256 MiB | The app was OOM-killed during import. Redis stayed running. |
| 1 GiB | 512 MiB | The import finished, and the receipt was verified after both containers were recreated. |

These are **separate per-service limits**, not a shared memory pool. Unused memory in one service cannot be borrowed by the other. The isolated probe has its own 128 MiB limit, which is outside the tested budget but still costs host memory.

Reproduce the [stack example](examples/app-redis/benchmark.json) on a native Linux host:

```sh
docker compose -f examples/app-redis/compose.yaml pull data probe
docker compose -f examples/app-redis/compose.yaml build app
python3 -m will_it_fit run examples/app-redis/benchmark.json --json
```

This run also exits with code `1`, because the 512 MiB budget is expected to fail.

## Test your own project

Start with the [probe templates](examples/templates/README.md) or the [stack benchmark](examples/app-redis/benchmark.json). Use a dedicated Compose file, prebuilt images and project-owned named volumes. Write three argument arrays:

- **ready** checks whether the service can accept work.
- **workload** performs a representative operation and checks its result.
- **verify** checks that the result is still readable after container replacement.

In single-service mode, probes run inside the test container. In stack mode, set `service_weights` to divide the budget and `probe_service` to run your probes separately on the same internal network. No shell is inserted around the arrays. Validate the configuration before running it:

```sh
python3 -m will_it_fit validate path/to/benchmark.json
```

Use only trusted local Compose files and images, without production credentials or data. Each budget starts with fresh project-owned state. The tool tries to remove that state after the run and reports cleanup failures as inconclusive.

## Methodology and report

| Exit | Meaning |
| --- | --- |
| 0 | Every tested budget passed. |
| 1 | At least one tested budget failed; none was inconclusive. |
| 2 | Invalid input, unsupported environment, or at least one inconclusive trial. |

Single-service images need `cat` to read cgroup controls. Stack mode can read verified host cgroups on native Linux, including for distroless images. If host reads are unavailable, as on Docker Desktop, each measured image must provide `cat` or the trial is inconclusive. Distroless images on Docker Desktop therefore report inconclusive. Reports omit raw probe output and container logs.

Each recreation keeps project-owned named volumes and renews anonymous volumes. An image that declares `VOLUME` (for example `postgres`) keeps its data only if the Compose file mounts a named volume at that path. Without one, verification fails after recreation.

Read the [measurement methodology](docs/methodology.md) for limits, peak interpretation, and cleanup behavior. The [contributing guide](CONTRIBUTING.md) describes the test suite. Licensed under [MIT](LICENSE).
