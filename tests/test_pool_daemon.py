#!/usr/bin/env python3
"""Ensure a signer preview does not broadcast or claim health."""

from pathlib import Path
import sys
import tempfile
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
