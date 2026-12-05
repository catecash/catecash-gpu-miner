#!/usr/bin/env python3
"""Exercise explicit-source manual sweep recovery without a live transfer."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pool_manual_recovery as manual
from pool_accounting import PoolLedger


COINBASE = "47ccfb73b05a4e189b76ebc1ac98751df9a201358989820dd54b9f8d3bc79c15"
BLOCK = "a" * 64
SWEEP = "b" * 64


class ManualRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.args = SimpleNamespace(ledger=base / "ledger.sqlite3", sweep_id="reserved",
                                    coinbase_txid=COINBASE, output_index=0, amount_atoms=100_000_000,
                                    sweep_bin=base / "sweep", key_file=base / "key",
                                    recipient="cate1recipient", operator_address="CaOperator",
                                    indexer="https://wallet.catecash.com", rpc_url="http://127.0.0.1:34332",
                                    cookie_file=base / "cookie", audit_log=base / "audit.jsonl",
                                    send=False, confirm_sweep_id=None)
        ledger = PoolLedger(self.args.ledger)
        ledger.add_share("proportional", "A", "mac", "job", b"n", b"s", 10)
        ledger.record_block(BLOCK, "proportional", 10, 100_000_000, coinbase_txid=COINBASE)
        ledger.reconcile_block(BLOCK, BLOCK, 300)
        ledger.db.execute("""INSERT INTO sweeps
            (id,coinbase_txid,output_index,amount_atoms,state,created_at)
            VALUES (?,?,0,100000000,'reserved',1)""", (self.args.sweep_id, COINBASE))
        ledger.db.close()

    def rpc(self, _url, _cookie, method, _params):
        if method == "getblockchaininfo":
            return {"chain": "catecash-mainnet", "blocks": 300, "headers": 300}
        if method == "getblockhash":
            return BLOCK
        if method == "gettxout":
            return {"value": 1.0}
        raise AssertionError(method)

    def output(self, mode, coinbase=COINBASE):
        wire = bytes.fromhex(coinbase)[::-1].hex()
        return (f"network: catecash-mainnet\nminer: {self.args.operator_address}\n"
                f"recipient: {self.args.recipient}\namount: 0.99990000 CATE\n"
                f"fee: 0.00010000 CATE\nreward height: 10\ntarget height: 301\n"
                f"input: {wire}:0\nmode: {mode}\n"
                + (f"txid: {SWEEP}\n" if mode == "broadcast" else ""))

    def runner(self, command, **_kwargs):
        self.assertIn("--input", command)
        self.assertEqual(command[command.index("--input") + 1], bytes.fromhex(COINBASE)[::-1].hex() + ":0")
        mode = "broadcast" if "--send" in command else "preview"
        return subprocess.CompletedProcess(command, 0, self.output(mode), "")

    def test_dry_run_checks_source_without_touching_ledger(self):
        with patch.object(manual, "rpc", side_effect=self.rpc):
            result = manual.recover(self.args, self.runner)
        self.assertEqual(result["mode"], "preflight")
        self.assertFalse(self.args.audit_log.exists())
        self.assertEqual(manual.reservation(self.args.ledger, "reserved", COINBASE, 0, 100_000_000)["height"], 10)

    def test_success_records_receipt_and_never_broadcasts_twice(self):
        self.args.send = True
        self.args.confirm_sweep_id = self.args.sweep_id
        with patch.object(manual, "rpc", side_effect=self.rpc):
            result = manual.recover(self.args, self.runner)
        self.assertEqual(result["txid"], SWEEP)
        events = [json.loads(line)["event"] for line in self.args.audit_log.read_text().splitlines()]
        self.assertEqual(events, ["send_started", "broadcast_receipt", "ledger_submitted"])
        self.assertEqual(manual.recover(self.args, lambda *_args, **_kwargs: self.fail("rebroadcast"))["mode"],
                         "already_submitted")

    def test_uncertain_send_stays_reserved_and_blocks_retry(self):
        self.args.send = True
        self.args.confirm_sweep_id = self.args.sweep_id
        def uncertain(command, **kwargs):
            if "--send" in command:
                return subprocess.CompletedProcess(command, 1, "", "timeout")
            return self.runner(command, **kwargs)
        with patch.object(manual, "rpc", side_effect=self.rpc):
            with self.assertRaisesRegex(RuntimeError, "sender exited"):
                manual.recover(self.args, uncertain)
            with self.assertRaisesRegex(RuntimeError, "already has a broadcast attempt"):
                manual.recover(self.args, self.runner)
        self.assertEqual(manual.reservation(self.args.ledger, "reserved", COINBASE, 0, 100_000_000)["height"], 10)

    def test_mismatched_preview_never_sends(self):
        self.args.send = True
        self.args.confirm_sweep_id = self.args.sweep_id
        def wrong(command, **_kwargs):
            self.assertNotIn("--send", command)
            return subprocess.CompletedProcess(command, 0, self.output("preview", "c" * 64), "")
        with patch.object(manual, "rpc", side_effect=self.rpc):
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                manual.recover(self.args, wrong)
        self.assertEqual(self.args.audit_log.read_text(), "")


if __name__ == "__main__":
    unittest.main()
