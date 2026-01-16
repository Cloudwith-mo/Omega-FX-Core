from __future__ import annotations

import os
import tempfile
import unittest

from omega.execution.ledger import ExecutionLedger


class TestIdempotency(unittest.TestCase):
    def test_ledger_persists_idempotency_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "ledger.jsonl")
            ledger = ExecutionLedger(path)
            self.assertFalse(ledger.seen("intent_1"))
            ledger.record(idempotency_key="intent_1", intent_id="intent_1", status="submitted")
            self.assertTrue(ledger.seen("intent_1"))

            ledger2 = ExecutionLedger(path)
            self.assertTrue(ledger2.seen("intent_1"))
