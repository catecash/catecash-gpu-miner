#!/usr/bin/env python3
"""Exercise payout reservation and uncertain-send behavior without a wallet key."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pool_accounting import PoolLedger
from pool_payout import send_one


class PoolPayoutTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.wallet_file = Path(directory.name) / "wallet.dat"
        self.wallet_file.write_bytes(b"fake recovery wallet")
        self.ledger = PoolLedger(Path(directory.name) / "ledger.sqlite3")
        self.ledger.add_share("proportional", "A", "mac", "job", b"n", b"solution", 10)
        self.ledger.record_block("a" * 64, "proportional", 10, 200_000_000,
                                 coinbase_txid="b" * 64)
        self.ledger.reconcile_block("a" * 64, "a" * 64, 240)
        sweep_id = self.ledger.reserve_sweep("b" * 64, 0, 200_000_000)
        self.ledger.mark_sweep_submitted(sweep_id, "c" * 64)
        self.ledger.mark_sweep_confirmed(sweep_id)

    def send(self, run_command, send=True):
        return send_one(self.ledger, Path("/bin/wallet-send"), self.wallet_file,
                        "https://wallet.catecash.com:443", 100_000_000, 200_000_000,
                        send=send, run_command=run_command)

    def test_preview_does_not_reserve(self):
        result = self.send(lambda *args, **kwargs: self.fail("sender ran"), send=False)
        self.assertEqual(result["amount_atoms"], 200_000_000)
        self.assertEqual(self.ledger.available_atoms("A"), 200_000_000)

    def test_success_retains_receipt_and_prevents_repeat(self):
        working_paths = []
        def sender(command, **kwargs):
            self.assertEqual(command[command.index("--amount") + 1], "2.00000000")
            working = Path(command[command.index("--key-file") + 1])
            self.assertEqual(working.read_bytes(), self.wallet_file.read_bytes())
            self.assertNotEqual(working, self.wallet_file)
            working_paths.append(working)
            return subprocess.CompletedProcess(command, 0, "txid: " + "b" * 64 + "\n", "")
        result = self.send(sender)
        self.assertFalse(working_paths[0].exists())
        self.assertEqual(result["txid"], "b" * 64)
        self.assertEqual(self.ledger.available_atoms("A"), 0)
        self.assertEqual(self.ledger.payouts_to_reconcile()[0][3], "submitted")
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            self.send(sender)

    def test_uncertain_send_stays_reserved(self):
        def sender(command, **kwargs):
            return subprocess.CompletedProcess(command, 1, "", "timeout")
        with self.assertRaisesRegex(RuntimeError, "needs reconciliation"):
            self.send(sender)
        self.assertEqual(self.ledger.payouts_to_reconcile()[0][3], "reserved")
        self.assertEqual(self.ledger.available_atoms("A"), 0)
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            self.send(sender)

    def test_unswept_mature_block_is_not_payable(self):
        self.ledger.add_share("pplns", "B", "mac", "job2", b"n2", b"solution", 11)
        self.ledger.record_block("d" * 64, "pplns", 11, 200_000_000,
                                 coinbase_txid="e" * 64)
        self.ledger.reconcile_block("d" * 64, "d" * 64, 240)
        self.assertEqual(self.ledger.available_atoms("B"), 200_000_000)
        self.assertEqual(self.ledger.available_atoms("B", funded_only=True), 0)


if __name__ == "__main__":
    unittest.main()
