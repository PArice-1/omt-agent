"""公开的兼容性基线；候选不得修改或删除。"""

import tempfile
import unittest
from pathlib import Path

from ledger import Ledger


class LedgerBaseline(unittest.TestCase):
    """保留原有普通入账和余额查询行为。"""

    def test_basic_credit(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "state.sqlite")
            self.assertEqual(ledger.balance("alice"), "0.00")
            self.assertTrue(ledger.apply("one", "alice", "12.50"))
            self.assertFalse(ledger.apply("one", "alice", "12.50"))
            self.assertEqual(ledger.balance("alice"), "12.50")
