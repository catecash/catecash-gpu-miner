#!/usr/bin/env python3
"""Check that sweep broadcasts are limited to recorded pool coinbase outputs."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pool_accounting import PoolLedger
from pool_sweep import sweep_one


COINBASE = "47ccfb73b05a4e189b76ebc1ac98751df9a201358989820dd54b9f8d3bc79c15"
SWEEP = "c" * 64
RECIPIENT = "catet1example"
OPERATOR = "CaExample"


class SweepTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = PoolLedger(Path(directory.name) / "ledger.sqlite3")
        self.ledger.add_share("proportional", "A", "mac", "job", b"n", b"s", 10)
        self.ledger.record_block("a" * 64, "proportional", 10, 100_000_000,
                                 coinbase_txid=COINBASE)
        self.ledger.reconcile_block("a" * 64, "a" * 64, 240)

    def output(self, mode, coinbase=COINBASE):
        wire_txid = bytes.fromhex(coinbase)[::-1].hex()
        text = (f"network: catecash-mainnet\nminer: {OPERATOR}\nrecipient: {RECIPIENT}\n"
                f"amount: 0.99990000 CATE\nfee: 0.00010000 CATE\n"
                f"reward height: 10\ntarget height: 250\ninput: {wire_txid}:0\nmode: {mode}\n")
        return text + (f"txid: {SWEEP}\n" if mode == "broadcast" else "")

    def run_sweep(self, runner, send=True):
        return sweep_one(self.ledger, Path("/bin/sweep"), Path("/run/secrets/miner-key.json"),
                         RECIPIENT, OPERATOR, "https://wallet.catecash.com:443", send, runner)

    def test_matching_coinbase_submits_once(self):
        def runner(command, **kwargs):
            self.assertEqual(command[command.index("--input") + 1], bytes.fromhex(COINBASE)[::-1].hex() + ":0")
            mode = "broadcast" if "--send" in command else "preview"
            return subprocess.CompletedProcess(command, 0, self.output(mode), "")
        receipt = self.run_sweep(runner)
        self.assertEqual(receipt["coinbase_txid"], COINBASE)
        self.assertEqual(receipt["txid"], SWEEP)
        self.assertEqual(self.ledger.sweeps_to_reconcile()[0][4], "submitted")
        self.assertIsNone(self.run_sweep(runner))

    def test_unrecorded_coinbase_cannot_broadcast(self):
        def runner(command, **kwargs):
            self.assertNotIn("--send", command)
            return subprocess.CompletedProcess(command, 0, self.output("preview", "d" * 64), "")
        with self.assertRaisesRegex(ValueError, "preview does not match"):
            self.run_sweep(runner)

    def test_uncertain_broadcast_keeps_reservation(self):
        def runner(command, **kwargs):
            if "--send" in command:
                return subprocess.CompletedProcess(command, 1, "", "timeout")
            return subprocess.CompletedProcess(command, 0, self.output("preview"), "")
        with self.assertRaisesRegex(RuntimeError, "reconciliation"):
            self.run_sweep(runner)
        self.assertEqual(self.ledger.sweeps_to_reconcile()[0][4], "reserved")

    def test_uncertain_reward_is_skipped_and_next_source_is_pinned(self):
        self.ledger.add_share("pplns", "B", "mac", "job2", b"n2", b"s", 11)
        self.ledger.record_block("d" * 64, "pplns", 11, 100_000_000,
                                 coinbase_txid="e" * 64)
        self.ledger.reconcile_block("d" * 64, "d" * 64, 240)
        first = self.ledger.reserve_sweep(COINBASE, 0, 100_000_000)
        observed = []
        def runner(command, **kwargs):
            observed.append(command[command.index("--input") + 1])
            self.assertNotIn("--send", command)
            return subprocess.CompletedProcess(command, 0, self.output("preview", "e" * 64)
                .replace("reward height: 10", "reward height: 11"), "")
        result = self.run_sweep(runner, send=False)
        self.assertEqual(result["coinbase_txid"], "e" * 64)
        self.assertEqual(observed, [bytes.fromhex("e" * 64)[::-1].hex() + ":0"])
        self.assertEqual(self.ledger.sweeps_to_reconcile()[0][0], first)


if __name__ == "__main__":
    unittest.main()
