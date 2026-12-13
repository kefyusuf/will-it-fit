import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from will_it_fit.config import FitError, budgets_for, check_model, load
from will_it_fit.stack import check_services

MIB = 1024 * 1024
APP = "a" * 64
DATA = "d" * 64


class StackConfig(unittest.TestCase):
    def model(self):
        return {
            "name": "demo", "services": {
                "app": {"image": "app", "depends_on": {"data": {"condition": "service_started"}}},
                "data": {"image": "data"},
                "probe": {"image": "probe"},
            },
            "networks": {"default": {"name": "demo_default", "internal": True}},
        }

    def test_allocates_exact_budget_in_mib(self):
        weights = {"db": 1, "app": 2}
        self.assertEqual(budgets_for(512, weights), {"app": 341, "db": 171})

    def test_refuses_too_small_service_budget(self):
        with self.assertRaisesRegex(FitError, "64 MiB"):
            budgets_for(512, {"db": 999, "app": 1})

    def test_accepts_managed_dependency_and_probe(self):
        check_model(self.model(), "demo", "app", targets={"app", "data"}, probe="probe")

    def test_rejects_dependencies_on_probe(self):
        model = self.model()
        model["services"]["app"]["depends_on"]["probe"] = {}
        with self.assertRaisesRegex(FitError, "dependencies"):
            check_model(model, "demo", "app", targets={"app", "data"}, probe="probe")

    def test_rejects_non_internal_stack_network(self):
        model = self.model()
        model["networks"]["default"]["internal"] = False
        with self.assertRaisesRegex(FitError, "internal"):
            check_model(model, "demo", "app", targets={"app", "data"}, probe="probe")

    def test_requires_probe_to_be_separate_for_split_budgets(self):
        config = {
            "compose_file": "compose.yaml", "service": "app", "budgets_mib": [512],
            "ready": ["ready"], "workload": ["work"], "verify": ["verify"],
            "service_weights": {"app": 2, "db": 1}, "probe_service": "db",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "compose.yaml").touch()
            (root / "config.json").write_text(json.dumps(config))
            with self.assertRaisesRegex(FitError, "probe_service"):
                load(root / "config.json")


class StoppedServiceOOM(unittest.TestCase):
    """The daemon can record an exit before it sets OOMKilled, so a stopped service is rechecked."""

    def check(self, *, event=False, late_flag=False):
        inspected = {APP: 0}

        def docker(args, timeout=30):
            cid = args[-1]
            if args[:1] == ["events"]:
                return result(args, "oom\n" if event and f"container={APP}" in args else "")
            if "{{.Created}}" in args:
                return result(args, "2026-12-12T10:54:30.123456789Z")
            if args[:1] == ["inspect"]:
                stopped = cid == APP
                if stopped:
                    inspected[APP] += 1
                return result(args, json.dumps({
                    "Memory": 256 * MIB, "MemorySwap": 256 * MIB, "Running": not stopped,
                    "OOMKilled": stopped and late_flag and inspected[APP] > 1, "Pid": 0, "RestartCount": 0,
                }))
            if args[:2] == ["exec", DATA]:
                return result(args, f"{256 * MIB}\n0\noom_kill 0\n")
            return result(args, code=1)

        row = {"services": {name: {"limit_mib": 256, "oom_killed": False, "pre_recreation_peak_mib": None}
                            for name in ("app", "data")}}
        with patch("will_it_fit.runner.docker", side_effect=docker), \
                patch("will_it_fit.runner.OOM_SETTLE_DELAY", 0):
            passed = check_services(row, {"app": APP, "data": DATA})
        return passed, row

    def test_oom_event_after_exit_is_reported_as_oom(self):
        passed, row = self.check(event=True)
        self.assertFalse(passed)
        self.assertTrue(row["oom_killed"])
        self.assertTrue(row["services"]["app"]["oom_killed"])
        self.assertFalse(row["services"]["data"]["oom_killed"])

    def test_late_oomkilled_flag_is_reported_as_oom(self):
        passed, row = self.check(late_flag=True)
        self.assertFalse(passed)
        self.assertEqual(row["detail"], "OOM kill recorded in: app.")

    def test_stop_without_oom_evidence_is_not_called_an_oom(self):
        passed, row = self.check()
        self.assertFalse(passed)
        self.assertFalse(row.get("oom_killed", False))
        self.assertEqual(row["detail"], "A measured service stopped.")


def result(args, stdout="", code=0):
    return subprocess.CompletedProcess(args, code, stdout, "")
