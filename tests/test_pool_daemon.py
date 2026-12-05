#!/usr/bin/env python3
"""Check signer previews, failure gates, and retry behavior."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pool_daemon
from pool_accounting import PoolLedger


class DaemonPreviewTest(unittest.TestCase):
    def test_broadcast_keeps_payout_day_open_while_sweep_is_unconfirmed(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        ledger = PoolLedger(base / "ledger.sqlite3")
        args = SimpleNamespace(rpc_url="http://127.0.0.1:34332",
                               cookie_file=base / "cookie", sweep_bin=base / "sweep",
                               miner_key=base / "key", shielded_address="shielded",
                               operator_address="operator", indexer="https://wallet.catecash.com",
                               wallet_send=base / "wallet-send", wallet_file=base / "wallet.dat",
                               heartbeat=base / "heartbeat.json")
        with patch.object(pool_daemon, "reconcile", return_value=[]), \
             patch.object(pool_daemon, "sweep_one", return_value={"mode": "submitted"}), \
             patch.object(pool_daemon, "send_one", return_value=None):
            pool_daemon.cycle(ledger, args, now=1_700_000_000)
        self.assertIsNone(ledger.state_value("last_payout_day"))
        self.assertTrue(args.heartbeat.exists())


class StopLoop(Exception):
    pass


class DaemonRecoveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.args = SimpleNamespace(ledger=base / "ledger.sqlite3", heartbeat=base / "heartbeat.json",
                                    rpc_url="http://127.0.0.1:34332", cookie_file=base / "cookie",
                                    sweep_bin=base / "sweep", miner_key=base / "key",
                                    shielded_address="shielded", operator_address="operator",
                                    indexer="https://wallet.catecash.com", wallet_send=base / "wallet-send",
                                    wallet_file=base / "wallet.dat", once=False, preview=False)

    def test_reserved_sweep_keeps_gate_closed_without_retrying_payments(self):
        ledger = PoolLedger(self.args.ledger)
        ledger.db.execute("""INSERT INTO sweeps
            (id,coinbase_txid,output_index,amount_atoms,state,created_at)
            VALUES ('reserved','coinbase',0,500000000000,'reserved',1)""")
        ledger.db.close()
        pool_daemon.heartbeat(self.args.heartbeat, int(time.time()))
        def stop_after_cycle(_seconds):
            raise StopLoop()
        with patch.object(pool_daemon, "reconcile", return_value=[]), \
             patch.object(pool_daemon, "sweep_one") as sweep, \
             patch.object(pool_daemon, "send_one") as payout, \
             redirect_stderr(io.StringIO()), self.assertRaises(StopLoop):
            pool_daemon.serve(self.args, pause=stop_after_cycle)
        self.assertFalse(json.loads(self.args.heartbeat.read_text())["payouts_available"])
        ledger = PoolLedger(self.args.ledger)
        self.assertEqual(ledger.sweeps_to_reconcile()[0][4], "reserved")
        ledger.db.close()
        sweep.assert_not_called()
        payout.assert_not_called()

    def test_transient_failure_closes_gate_then_recovers_on_success(self):
        observed = []
        calls = 0
        def flaky_cycle(_ledger, args, broadcast):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("temporary RPC failure")
            pool_daemon.heartbeat(args.heartbeat, int(time.time()))
            return {"ok": True}
        def pause(_seconds):
            observed.append(json.loads(self.args.heartbeat.read_text())["payouts_available"])
            if len(observed) == 2:
                raise StopLoop()
        with patch.object(pool_daemon, "cycle", side_effect=flaky_cycle), \
             redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()), \
             self.assertRaises(StopLoop):
            pool_daemon.serve(self.args, pause=pause)
        self.assertEqual(observed, [False, True])
        self.assertEqual(calls, 2)

    def test_once_failure_still_exits_nonzero(self):
        self.args.once = True
        with patch.object(pool_daemon, "cycle", side_effect=RuntimeError("failure")):
            with self.assertRaisesRegex(RuntimeError, "failure"):
                pool_daemon.serve(self.args)
        self.assertFalse(self.args.heartbeat.exists())

    def test_preview_never_broadcasts_or_writes_heartbeat(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        ledger = PoolLedger(base / "ledger.sqlite3")
        args = SimpleNamespace(rpc_url="http://127.0.0.1:34332",
                               cookie_file=base / "cookie", sweep_bin=base / "sweep",
                               miner_key=base / "key", shielded_address="shielded",
                               operator_address="operator", indexer="https://wallet.catecash.com:443",
                               wallet_send=base / "wallet-send", wallet_file=base / "wallet.dat",
                               heartbeat=base / "heartbeat.json")
        calls = []
        def rpc(url, cookie, method, params):
            return {"chain": "catecash-mainnet"} if method == "getblockchaininfo" else pool_daemon.MAINNET_GENESIS
        def sweep(*args, **kwargs):
            calls.append(("sweep", kwargs["send"]))
            return None
        def payout(*args, **kwargs):
            calls.append(("payout", kwargs["send"]))
            return None
        with patch.object(pool_daemon, "rpc", rpc), patch.object(pool_daemon, "sweep_one", sweep), \
             patch.object(pool_daemon, "send_one", payout):
            pool_daemon.cycle(ledger, args, now=1_700_000_000, broadcast=False)
        self.assertEqual(calls, [("sweep", False), ("payout", False)])
        self.assertFalse(args.heartbeat.exists())
        self.assertIsNone(ledger.state_value("last_payout_day"))


if __name__ == "__main__":
    unittest.main()
