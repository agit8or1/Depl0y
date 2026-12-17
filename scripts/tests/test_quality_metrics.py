"""scripts/quality/metrics.py: the debt ratchet and its failure states.

    python3 -m pytest -q scripts/tests/test_quality_metrics.py
"""
import importlib.util
import json
import unittest
from pathlib import Path
from unittest import mock

PATH = Path(__file__).resolve().parents[1] / "quality" / "metrics.py"
spec = importlib.util.spec_from_file_location("quality_metrics", PATH)
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


class Compare(unittest.TestCase):
    def test_states(self):
        rows = {r[0]: r[3] for r in metrics.compare(
            {"same": 3, "lower": 1, "grew": 5, "new": 2, "missing": None},
            {"same": 3, "lower": 2, "grew": 4, "missing": 7})}
        self.assertEqual(rows, {"same": "PASS", "lower": "PASS", "grew": "FAIL",
                                "new": "WARNING", "missing": "UNAVAILABLE"})


class Main(unittest.TestCase):
    def run_main(self, values, *argv):
        with mock.patch.object(metrics, "measure", return_value=values), \
                mock.patch("sys.argv", ["metrics.py", *argv]), \
                mock.patch("builtins.print"):
            return metrics.main()

    def baseline(self):
        return json.loads(metrics.BASELINE.read_text())["metrics"]

    def test_unavailable_tool_is_never_a_pass(self):
        values = dict(self.baseline(), ruff_bugbear=None)
        self.assertEqual(self.run_main(values), 2)
        self.assertEqual(self.run_main(values, "--check"), 2)

    def test_growth_fails_only_with_check(self):
        values = dict(self.baseline())
        values["bandit_medium_high"] += 1
        self.assertEqual(self.run_main(values), 0)
        self.assertEqual(self.run_main(values, "--check"), 1)

    def test_baseline_passes(self):
        self.assertEqual(self.run_main(dict(self.baseline()), "--check"), 0)

    def test_no_baseline_written_from_a_partial_scan(self):
        text = metrics.BASELINE.read_text()
        values = dict(self.baseline(), complex_functions=None)
        with mock.patch.object(metrics, "BASELINE") as fake:
            fake.exists.return_value = True
            fake.read_text.return_value = text
            self.assertEqual(self.run_main(values, "--write-baseline"), 2)
            fake.write_text.assert_not_called()

    def test_baseline_covers_every_metric(self):
        names = set(metrics.RUFF_DEBT) | {"bandit_low", "bandit_medium_high", "complex_functions",
                                          "max_cyclomatic_complexity", "large_python_modules",
                                          "large_vue_components"}
        self.assertEqual(set(self.baseline()), names)


if __name__ == "__main__":
    unittest.main()
