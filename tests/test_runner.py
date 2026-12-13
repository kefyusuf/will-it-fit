import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from will_it_fit.config import Benchmark, FitError, check_model
from will_it_fit.runner import exercise, run

MIB = 1024 * 1024
CID = "a" * 64
NEW_CID = "b" * 64


class ComposeContract(unittest.TestCase):
    def test_rejects_a_volume_that_would_escape_project_cleanup(self):
        with self.assertRaisesRegex(FitError, "project-scoped"):
            check_model(
                {
                    "name": "bench",
                    "services": {"app": {"image": "example"}},
                    "volumes": {"data": {"name": "existing-volume"}},
                },
                "bench",
                "app",
            )

    def test_rejects_bind_mounts(self):
        with self.assertRaisesRegex(FitError, "bind mounts"):
            check_model(
                {
                    "name": "bench",
                    "services": {"app": {"image": "example", "volumes": [{"type": "bind"}]}},
                },
                "bench",
                "app",
            )


class Trial(unittest.TestCase):
    def setUp(self):
        self.config = Benchmark(Path("compose.yaml"), "app", [512], ["ready"], ["work"], ["verify"], 1)

    def probe(self, *, limit=512, workload=0, verify=0, cleanup=0, oom=False, child_oom=False, unchanged=False):
        calls = []

        def docker(args, timeout=30):
            calls.append(args)
            if "config" in args:
                project = args[args.index("-p") + 1]
                return result(args, json.dumps({"name": project, "services": {"app": {"image": "example"}}}))
            if "ps" in args:
                return result(args, NEW_CID if not unchanged and any("--force-recreate" in call for call in calls) else CID)
            if "inspect" in args:
                return result(args, json.dumps({
                    "Memory": limit * MIB, "MemorySwap": limit * MIB,
                    "Running": not (oom and ["exec", CID, "work"] in calls),
                    "OOMKilled": oom and ["exec", CID, "work"] in calls, "RestartCount": 0,
                }))
            if "cat" in args and args[-1].endswith("memory.events"):
                count = int(child_oom and ["exec", CID, "work"] in calls)
                return result(args, f"{limit * MIB}\n0\noom_kill {count}\n")
            if args[-1] == "memory.peak":
                return result(args, str(100 * MIB))
            if args[-1] == "work":
                return result(args, code=workload)
            if args[-1] == "verify":
                return result(args, code=verify)
            if "down" in args:
                return result(args, code=cleanup)
            return result(args)

        with patch("will_it_fit.runner.docker", side_effect=docker):
            row = exercise(self.config, 512)
        return row, calls

    def test_explicit_context_overrides_host_when_checking_locality(self):
        with patch.dict("os.environ", {"DOCKER_HOST": "unix:///tmp/docker.sock",
                                       "DOCKER_CONTEXT": "remote"}, clear=True):
            with patch("will_it_fit.runner.docker", return_value=result([], "ssh://remote")) as docker:
                with self.assertRaisesRegex(FitError, "not a remote Docker endpoint"):
                    run(self.config)
        docker.assert_called_once_with(
            ["context", "inspect", "--format", "{{.Endpoints.docker.Host}}", "--", "remote"]
        )

    def test_workload_runs_before_recreate_and_data_verification(self):
        row, calls = self.probe()
        self.assertEqual(row["verdict"], "fit")
        recreate = next(i for i, args in enumerate(calls) if "--force-recreate" in args)
        self.assertIn("--renew-anon-volumes", calls[recreate])
        self.assertLess(calls.index(["exec", CID, "work"]), recreate)
        self.assertGreater(calls.index(["exec", NEW_CID, "verify"]), recreate)
        self.assertIn("--volumes", calls[-1])

    def test_mismatched_runtime_limit_is_inconclusive(self):
        row, calls = self.probe(limit=1024)
        self.assertEqual(row["verdict"], "inconclusive")
        self.assertNotIn(["exec", CID, "work"], calls)
        self.assertIn("down", calls[-1])

    def test_oom_is_not_a_fit_and_skips_restart(self):
        row, calls = self.probe(workload=137, oom=True)
        self.assertEqual((row["verdict"], row["phase"], row["oom_killed"]), ("failed", "workload", True))
        self.assertFalse(any("--force-recreate" in call for call in calls))

    def test_child_oom_is_detected_with_pid_one_running(self):
        row, _ = self.probe(workload=137, child_oom=True)
        self.assertEqual((row["verdict"], row["phase"], row["oom_killed"]), ("failed", "workload", True))

    def test_exit_137_without_evidence_does_not_claim_oom(self):
        row, _ = self.probe(workload=137)
        self.assertFalse(row["oom_killed"])
        self.assertIn("no OOM evidence", row["detail"])

    def test_unchanged_id_does_not_prove_recreation(self):
        row, calls = self.probe(unchanged=True)
        self.assertEqual((row["verdict"], row["phase"]), ("inconclusive", "recreate"))
        self.assertFalse(any(args[-1] == "verify" for args in calls))

    def test_recreate_with_lost_data_is_a_failure(self):
        row, _ = self.probe(verify=1)
        self.assertEqual((row["verdict"], row["phase"]), ("failed", "verify"))

    def test_a_missing_probe_is_inconclusive(self):
        row, _ = self.probe(workload=127)
        self.assertEqual((row["verdict"], row["phase"]), ("inconclusive", "workload"))

    def test_failed_cleanup_invalidates_trial(self):
        row, _ = self.probe(cleanup=1)
        self.assertEqual((row["verdict"], row["phase"]), ("inconclusive", "cleanup"))


def result(args, stdout="", code=0):
    return subprocess.CompletedProcess(args, code, stdout, "")
