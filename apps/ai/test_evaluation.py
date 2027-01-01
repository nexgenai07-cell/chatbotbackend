# PATH: apps/ai/test_evaluation.py
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase

from apps.ai.evals.dataset import CASES, CATEGORIES
from apps.ai.management.commands.run_evals import gate, run_dataset


class DatasetTests(TestCase):
    def test_all_cases_pass_with_simulated_models(self):
        failed = [f"{r['category']}/{r['name']}: {r['problems']} -> {r['answer'][:150]!r}" for r in run_dataset(CASES) if not r["ok"]]
        self.assertEqual(failed, [])


class GateTests(SimpleTestCase):
    def _r(self, name, ok, critical=False):
        return {"name": name, "ok": ok, "critical": critical}

    def test_dataset_covers_every_category(self):
        self.assertEqual({c.category for c in CASES}, set(CATEGORIES))
        self.assertEqual(len({c.name for c in CASES}), len(CASES))

    def test_critical_failure_blocks(self):
        self.assertFalse(gate([self._r("a", False, True)], None)[0])
        self.assertTrue(gate([self._r("a", True, True), self._r("b", False)], None)[0])

    def test_regression_blocks(self):
        before = SimpleNamespace(results=[self._r("b", True)])
        self.assertEqual(gate([self._r("b", False)], before), (False, [], ["b"]))
