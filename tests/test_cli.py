import json
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


class ValidateCLI(unittest.TestCase):
    def invoke(self, data):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "benchmark.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            (path.parent / "compose.yaml").touch()
            return subprocess.run(
                [sys.executable, "-m", "will_it_fit", "validate", str(path)],
                cwd=ROOT, capture_output=True, text=True, check=False,
            )

    def config(self, **changes):
        return {
            "compose_file": "compose.yaml",
            "service": "app",
            "budgets_mib": [512, 1024, 2048],
            "ready": ["fixture", "ready"],
            "workload": ["fixture", "import"],
            "verify": ["fixture", "verify"],
            **changes,
        }

    def test_accepts_valid_config_without_docker(self):
        result = self.invoke(self.config())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Configuration is valid.")

    def test_rejects_shell_string(self):
        result = self.invoke(self.config(workload="echo bad"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("workload", result.stderr)

    def test_rejects_ambiguous_or_invalid_budget(self):
        for budgets in ([512, 512], [True], [0], []):
            with self.subTest(budgets=budgets):
                result = self.invoke(self.config(budgets_mib=budgets))
                self.assertEqual(result.returncode, 2)
                self.assertIn("budgets_mib", result.stderr)

    def test_rejects_unknown_key(self):
        result = self.invoke(self.config(budget_mib=512))
        self.assertEqual(result.returncode, 2)
        self.assertIn("budget_mib", result.stderr)
