import unittest

from will_it_fit.summary import summarize


class Summary(unittest.TestCase):
    def test_mentions_inconclusive_lower_budget_and_oom(self):
        report = summarize([
            {"verdict": "inconclusive", "budget_mib": 256, "phase": "prepare", "detail": "Host"},
            {"verdict": "failed", "budget_mib": 512, "phase": "workload", "oom_killed": True, "detail": "OOM"},
            {"verdict": "fit", "budget_mib": 1024, "pre_restart_peak_mib": 672.25},
            {"verdict": "fit", "budget_mib": 2048},
        ])
        self.assertEqual(report["lowest_passing_mib"], 1024)
        self.assertEqual(report["first_failed"]["phase"], "workload")
        self.assertEqual(report["first_inconclusive"]["budget_mib"], 256)
        self.assertIn("Lowest passing tested budget: 1 GiB", report["text"])
        self.assertIn("512 MiB failed during workload (OOM)", report["text"])
        self.assertIn("256 MiB inconclusive", report["text"])
        self.assertIn("672.25 MiB", report["text"])
        self.assertNotIn("Fits from", report["text"])

    def test_no_pass_does_not_claim_a_minimum(self):
        result = summarize([{"verdict": "failed", "budget_mib": 512, "phase": "verify", "detail": "Missing"}])
        self.assertIsNone(result["lowest_passing_mib"])
        self.assertIn("No tested budget passed", result["text"])
