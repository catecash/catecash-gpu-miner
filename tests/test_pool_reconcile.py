#!/usr/bin/env python3
"""Confirm receipts only after a transaction is on the expected chain."""

from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pool_accounting import PoolLedger
from pool_reconcile import MAINNET_GENESIS, PAYMENT_CONFIRMATIONS, reconcile


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = PoolLedger(Path(directory.name) / "ledger.sqlite3")
        self.ledger.add_share("proportional", "A", "mac", "job", b"n", b"s", 10)
        self.ledger.record_block("a" * 64, "proportional", 10, 100,
                                 coinbase_txid="b" * 64)
        self.ledger.reconcile_block("a" * 64, "a" * 64, 240)
        self.sweep = self.ledger.reserve_sweep("b" * 64, 0, 100)
        self.ledger.mark_sweep_submitted(self.sweep, "c" * 64)

    def rpc(self, confirmations):
        def call(method, params):
            if method == "getblockchaininfo":
                return {"chain": "catecash-mainnet", "blocks": 250, "headers": 250}
            if method == "getblockhash":
                return MAINNET_GENESIS if params == [0] else "a" * 64
            if method == "getrawtransaction":
                return {"txid": params[0], "confirmations": confirmations}
            raise AssertionError(method)
        return call

    def test_requires_confirmation_threshold(self):
        self.assertEqual(reconcile(self.ledger, self.rpc(PAYMENT_CONFIRMATIONS - 1)), [])
        self.assertEqual(self.ledger.sweeps_to_reconcile()[0][4], "submitted")
        self.assertEqual(reconcile(self.ledger, self.rpc(PAYMENT_CONFIRMATIONS))[0][0], "sweep")
        self.assertEqual(self.ledger.sweeps_to_reconcile(), [])

    def test_wrong_network_stops_reconciliation(self):
        def call(method, params):
            if method == "getblockchaininfo":
                return {"chain": "zcash-mainnet"}
            return MAINNET_GENESIS
        with self.assertRaisesRegex(RuntimeError, "not Catecash mainnet"):
            reconcile(self.ledger, call)


if __name__ == "__main__":
    unittest.main()
