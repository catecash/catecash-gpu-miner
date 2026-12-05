#!/usr/bin/env python3
"""Check separate reward plans, exact rounding, maturity, and reorg effects."""

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pool_accounting import PoolLedger, coinbase_reward_atoms
from smoke_solo import COINBASE


class PoolAccountingTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "ledger.sqlite3"
        self.ledger = PoolLedger(self.path)

    def share(self, plan, address, number):
        nonce = number.to_bytes(32, "little")
        return self.ledger.add_share(plan, address, "mac", "job", nonce, b"solution", 10)

    def test_proportional_rounds_and_matures_exactly(self):
        self.share("proportional", "A", 1)
        self.share("proportional", "A", 2)
        self.share("proportional", "B", 3)
        self.share("pplns", "C", 4)
        self.assertEqual(self.ledger.record_block("a" * 64, "proportional", 10, 100), {"A": 67, "B": 33})
        self.assertEqual(self.ledger.balance_atoms("A"), 0)
        self.assertEqual(self.ledger.reconcile_block("a" * 64, "a" * 64, 239), "pending")
        self.assertEqual(self.ledger.reconcile_block("a" * 64, "a" * 64, 240), "mature")
        self.assertEqual(self.ledger.balance_atoms("A"), 67)
        self.assertEqual(self.ledger.reconcile_block("a" * 64, "b" * 64, 0), "orphaned")
        self.assertEqual(self.ledger.balance_atoms("A"), 0)

    def test_plans_have_separate_rounds(self):
        self.share("proportional", "A", 1)
        self.share("pplns", "B", 2)
        self.share("pplns", "C", 3)
        self.assertEqual(self.ledger.record_block("a" * 64, "proportional", 10, 10), {"A": 10})
        self.assertEqual(self.ledger.record_block("b" * 64, "pplns", 10, 11), {"B": 6, "C": 5})
        self.share("proportional", "D", 4)
        self.assertEqual(self.ledger.record_block("c" * 64, "proportional", 11, 10), {"D": 10})

    def test_orphaned_proportional_round_rolls_into_next_block(self):
        self.share("proportional", "A", 1)
        self.ledger.record_block("a" * 64, "proportional", 10, 10)
        self.ledger.reconcile_block("a" * 64, "b" * 64, 0)
        self.share("proportional", "B", 2)
        self.assertEqual(self.ledger.record_block("c" * 64, "proportional", 11, 10), {"A": 5, "B": 5})

    def test_duplicate_share_stays_duplicate_after_reopen(self):
        self.assertIsNotNone(self.share("proportional", "A", 1))
        self.assertIsNone(self.share("proportional", "A", 1))
        reopened = PoolLedger(self.path)
        self.assertIsNone(reopened.add_share("proportional", "A", "mac", "job", (1).to_bytes(32, "little"), b"solution", 10))

    def test_coinbase_reward_reads_first_output(self):
        self.assertEqual(coinbase_reward_atoms(COINBASE), 500000000000)

    def test_operator_fee_is_recorded_and_only_net_reward_is_allocated(self):
        self.share("proportional", "A", 1)
        allocations = self.ledger.record_block("a" * 64, "proportional", 10, 1000,
                                                operator_fee_bps=100)
        self.assertEqual(allocations, {"A": 990})
        self.assertEqual(self.ledger.db.execute("SELECT operator_fee_atoms,operator_fee_bps FROM block_fees").fetchone(),
                         (10, 100))

    def test_payout_reservation_is_durable_and_cannot_double_spend(self):
        self.share("proportional", "A", 1)
        self.ledger.record_block("a" * 64, "proportional", 10, 100)
        self.ledger.reconcile_block("a" * 64, "a" * 64, 240)
        self.assertEqual(self.ledger.available_atoms("A"), 100)
        payout = self.ledger.reserve_payout("A", 20, 60)
        self.assertEqual(payout["amount_atoms"], 60)
        self.assertEqual(self.ledger.available_atoms("A"), 40)
        reopened = PoolLedger(self.path)
        self.assertEqual(reopened.available_atoms("A"), 40)
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            reopened.reserve_payout("A", 20)
        reopened.mark_payout_signed(payout["id"], "b" * 64)
        self.assertEqual(reopened.payouts_to_reconcile()[0][4], "b" * 64)
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            reopened.reserve_payout("A", 20)
        reopened.mark_payout_submitted(payout["id"])
        with self.assertRaisesRegex(RuntimeError, "this address"):
            reopened.reserve_payout("A", 50)
        reopened.mark_payout_confirmed(payout["id"])
        next_payout = reopened.reserve_payout("A", 20)
        self.assertEqual(next_payout["amount_atoms"], 40)
        self.assertEqual(reopened.available_atoms("A"), 0)
        reopened.mark_payout_signed(next_payout["id"], "c" * 64)
        reopened.mark_payout_submitted(next_payout["id"])
        self.assertEqual(reopened.available_atoms("A"), 0)

    def test_reorg_after_reservation_stops_new_payouts(self):
        self.share("proportional", "A", 1)
        self.ledger.record_block("a" * 64, "proportional", 10, 100)
        self.ledger.reconcile_block("a" * 64, "a" * 64, 240)
        payout = self.ledger.reserve_payout("A", 10)
        self.ledger.mark_payout_signed(payout["id"], "b" * 64)
        self.ledger.mark_payout_submitted(payout["id"])
        self.ledger.reconcile_block("a" * 64, "c" * 64, 0)
        self.assertEqual(self.ledger.available_atoms("A"), 0)
        with self.assertRaisesRegex(RuntimeError, "audit required"):
            self.ledger.reserve_payout("A", 10)

    def test_sweep_is_limited_to_recorded_mature_pool_coinbase(self):
        self.share("proportional", "A", 1)
        self.ledger.record_block("a" * 64, "proportional", 10, 100,
                                 coinbase_txid="b" * 64)
        with self.assertRaisesRegex(RuntimeError, "mature"):
            self.ledger.reserve_sweep("b" * 64, 0, 100)
        self.ledger.reconcile_block("a" * 64, "a" * 64, 240)
        with self.assertRaisesRegex(RuntimeError, "mature"):
            self.ledger.reserve_sweep("c" * 64, 0, 100)
        sweep_id = self.ledger.reserve_sweep("b" * 64, 0, 100)
        with self.assertRaisesRegex(RuntimeError, "already has a sweep"):
            self.ledger.reserve_sweep("b" * 64, 0, 100)
        self.ledger.mark_sweep_submitted(sweep_id, "c" * 64)
        self.ledger.mark_sweep_confirmed(sweep_id)
        self.assertEqual(self.ledger.sweeps_to_reconcile(), [])


if __name__ == "__main__":
    unittest.main()
