import unittest
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.agents.case_memory.service import CaseMemoryService


class CaseMemoryTests(unittest.TestCase):
    def test_empty_query(self):
        service = CaseMemoryService(MagicMock())
        result = service.retrieve("", 5)
        self.assertEqual(result["status"], "invalid_query")
        self.assertEqual(result["evidence"], [])

    def test_top_k_capped_at_10(self):
        db = MagicMock()
        db.execute.return_value.mappings.return_value.all.return_value = []
        model = MagicMock()
        model.encode.return_value = np.zeros((1, 768))
        with patch("app.agents.case_memory.service._get_model", return_value=model):
            result = CaseMemoryService(db).retrieve("water supply", 25)
        self.assertEqual(result["top_k"], 10)

    def test_model_failure_controlled(self):
        db = MagicMock()
        with patch("app.agents.case_memory.service._get_model", side_effect=MemoryError("memory")):
            result = CaseMemoryService(db).retrieve("water supply", 5)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["evidence"], [])
        self.assertFalse(result["decision_authority"])

    def test_database_failure_controlled(self):
        db = MagicMock()
        db.execute.side_effect = RuntimeError("database unavailable")
        model = MagicMock()
        model.encode.return_value = np.zeros((1, 768))
        with patch("app.agents.case_memory.service._get_model", return_value=model):
            result = CaseMemoryService(db).retrieve("water supply", 5)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["evidence"], [])

    def test_no_results(self):
        db = MagicMock()
        db.execute.return_value.mappings.return_value.all.return_value = []
        model = MagicMock()
        model.encode.return_value = np.zeros((1, 768))
        with patch("app.agents.case_memory.service._get_model", return_value=model):
            result = CaseMemoryService(db).retrieve("zzzz", 5)
        self.assertEqual(result["status"], "no_results")
        self.assertEqual(result["evidence"], [])

    def test_privacy_filter_in_sql(self):
        db = MagicMock()
        model = MagicMock()
        model.encode.return_value = np.zeros((1, 768))
        db.execute.return_value.mappings.return_value.all.return_value = []
        with patch("app.agents.case_memory.service._get_model", return_value=model):
            CaseMemoryService(db).retrieve("water supply", 5)
        sql = str(db.execute.call_args.args[0])
        self.assertIn("data->>'sensitive'", sql)
        self.assertIn("data->>'identity_hiding'", sql)


if __name__ == "__main__":
    unittest.main()
