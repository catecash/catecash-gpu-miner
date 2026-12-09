#!/usr/bin/env python3
"""Exercise the remote reservation boundary without keys or network access."""

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pool_bridge
from pool_accounting import PoolLedger


ADDRESS = "CaYjoFRCLksMSGidE83w37xgmeV6bUbUheC"
BLOCK = "a" * 64
COINBASE = "b" * 64


class BridgeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.ledger = PoolLedger(self.base / "ledger.sqlite3")
        self.addCleanup(self.ledger.db.close)
        self.ledger.db.execute("""INSERT INTO blocks
            (hash,plan,height,reward_atoms,cutoff_share_id,state,found_at)
            VALUES (?,?,100,500000000000,0,'mature',1)""", (BLOCK, "proportional"))
        self.ledger.db.execute("INSERT INTO block_coinbases VALUES (?,?)", (BLOCK, COINBASE))
        self.ledger.db.execute("INSERT INTO allocations VALUES (?,?,?)", (BLOCK, ADDRESS, 495000000000))

    def test_sweep_reservation_requires_canonical_unspent_output(self):
        def chain(method, _params):
            return {"chain": "catecash-mainnet", "blocks": 500, "headers": 500} if method == "getblockchaininfo" else (
                BLOCK if method == "getblockhash" else {"value": 5000})
        request = {"op": "reserve_sweep", "coinbase_txid": COINBASE,
                   "output_index": 0, "amount_atoms": 500000000000}
        with patch.object(pool_bridge, "chain_call", side_effect=chain):
            identifier = pool_bridge.dispatch(self.ledger, request)["id"]
        self.assertEqual(self.ledger.sweeps_to_reconcile()[0][0], identifier)
        with patch.object(pool_bridge, "chain_call", side_effect=lambda method, params:
                          None if method == "gettxout" else chain(method, params)):
            with self.assertRaisesRegex(RuntimeError, "spent"):
                pool_bridge.dispatch(self.ledger, request)
        self.assertEqual(len(self.ledger.sweeps_to_reconcile()), 1)

    def test_payout_reserves_exact_funded_allocation_before_receipt(self):
        self.ledger.db.execute("""INSERT INTO sweeps
            (id,coinbase_txid,output_index,amount_atoms,state,created_at)
            VALUES ('sweep',?,0,500000000000,'confirmed',1)""", (COINBASE,))
        snapshot = pool_bridge.dispatch(self.ledger, {"op": "snapshot"})
        self.assertEqual(snapshot["eligible"][ADDRESS], 495000000000)
        reservation = pool_bridge.dispatch(self.ledger, {"op": "reserve_payout", "address": ADDRESS,
                                                         "maximum_atoms": 100000000})["reservation"]
        self.assertEqual(reservation["amount_atoms"], 100000000)
        self.assertEqual(self.ledger.payouts_to_reconcile()[0][3], "reserved")
        pool_bridge.dispatch(self.ledger, {"op": "sign_payout", "id": reservation["id"], "txid": "c" * 64})
        pool_bridge.dispatch(self.ledger, {"op": "submit_payout", "id": reservation["id"]})
        self.assertEqual(self.ledger.payouts_to_reconcile()[0][3], "submitted")

    def test_unavailable_heartbeat_does_not_open_database(self):
        with patch.object(pool_bridge, "HEARTBEAT", self.base / "heartbeat.json"), \
             patch.object(pool_bridge, "LEDGER", self.base / "missing" / "ledger.sqlite3"), \
             patch.object(sys, "stdin", io.StringIO('{"op":"heartbeat","available":false}')), \
             redirect_stdout(io.StringIO()) as output:
            self.assertEqual(pool_bridge.main(), 0)
        self.assertTrue(json.loads(output.getvalue())["ok"])
        self.assertFalse(json.loads((self.base / "heartbeat.json").read_text())["payouts_available"])


if __name__ == "__main__":
    unittest.main()
