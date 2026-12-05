#!/usr/bin/env python3
"""Check that the development coordinator cannot silently open paid mining."""

import copy
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pool_server import Pool
from smoke_solo import ADDRESS, template

NODE_PAYOUT = "yPoqh62pqtcTrm3jLimZn46zTRJGyqmBsg1"


class PoolGateTest(unittest.TestCase):
    def make_pool(self, development=False, paid_public=False):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        heartbeat = Path(directory.name) / "signer.json"
        heartbeat.write_text(json.dumps({"checked_at": int(time.time()), "payouts_available": True}))
        pool = Pool("http://127.0.0.1:34342", None, "catecash-devnet", NODE_PAYOUT,
                    Path(directory.name) / "ledger.sqlite3", Path("/bin/true"), development,
                    paid_public=paid_public, signer_heartbeat=heartbeat)
        node_template = template()
        node_template["target"] = "0e" + "ff" * 31
        node_template["coinbasetxn"]["hash"] = "f" * 64
        def fake_rpc(method, params):
            if method == "getblockchaininfo":
                return {"chain": "catecash-devnet", "blocks": 7726, "headers": 7726}
            if method == "getblocktemplate":
                return copy.deepcopy(node_template)
            raise AssertionError(method)
        pool._rpc = fake_rpc
        return pool

    def test_closed_pool_rejects_jobs_and_shares(self):
        pool = self.make_pool()
        self.assertFalse(pool.status()["ready"])
        self.assertFalse(pool.status()["payouts_enabled"])
        with self.assertRaisesRegex(RuntimeError, "cannot safely record"):
            pool.job(ADDRESS, "mac", "proportional")
        with self.assertRaisesRegex(RuntimeError, "cannot safely record"):
            pool.share({})

    def test_development_job_is_bound_to_worker_and_prefix(self):
        pool = self.make_pool(development=True)
        job = pool.job(ADDRESS, "mac", "proportional")
        self.assertEqual(job["network"], "catecash-devnet")
        self.assertEqual(job["plan"], "proportional")
        self.assertEqual(len(bytes.fromhex(job["header"])), 108)
        self.assertEqual(len(bytes.fromhex(job["nonce_prefix"])), 4)
        self.assertEqual(job["job_id"], pool.job(ADDRESS, "mac", "proportional")["job_id"])
        pool.template_at = 0
        self.assertEqual(job["job_id"], pool.job(ADDRESS, "mac", "proportional")["job_id"])
        self.assertNotEqual(job["job_id"], pool.job(ADDRESS, "mac", "pplns")["job_id"])
        self.assertNotEqual(job["job_id"], pool.job(ADDRESS, "other", "proportional")["job_id"])
        self.assertEqual(pool.share({"job_id": job["job_id"], "address": ADDRESS,
                                      "worker": "other", "plan": "proportional"})["reason"], "job identity mismatch")

    def test_signer_outage_pauses_payouts_but_keeps_durable_intake_open(self):
        pool = self.make_pool(paid_public=True)
        self.assertTrue(pool.status()["payouts_enabled"])
        pool.signer_heartbeat.write_text(json.dumps({"checked_at": int(time.time()),
                                                     "payouts_available": False}))
        status = pool.status()
        self.assertTrue(status["ready"])
        self.assertTrue(status["liabilities_recorded"])
        self.assertFalse(status["payouts_enabled"])
        job = pool.job(ADDRESS, "mac", "proportional")
        self.assertFalse(job["payouts_enabled"])
        self.assertEqual(pool.share({"job_id": job["job_id"], "address": ADDRESS,
                                     "worker": "wrong", "plan": "proportional"})["reason"],
                         "job identity mismatch")
        pool.signer_heartbeat.write_text(json.dumps({"checked_at": 1, "payouts_available": True}))
        self.assertTrue(pool.status()["ready"])
        self.assertFalse(pool.status()["payouts_enabled"])
        pool.signer_heartbeat.unlink()
        self.assertTrue(pool.status()["ready"])
        self.assertFalse(pool.job(ADDRESS, "mac", "proportional")["payouts_enabled"])

    def test_paid_jobs_continue_with_quarantined_sweep_and_payout(self):
        pool = self.make_pool(paid_public=True)
        pool.ledger.db.execute("""INSERT INTO sweeps
            (id,coinbase_txid,output_index,amount_atoms,state,created_at)
            VALUES ('quarantined','coinbase',0,500000000000,'reserved',1)""")
        pool.ledger.db.execute("""INSERT INTO payouts
            (id,address,amount_atoms,state,created_at)
            VALUES ('quarantined','another-miner',100000000,'reserved',1)""")
        self.assertTrue(pool.status()["payouts_enabled"])
        job = pool.job(ADDRESS, "mac", "proportional")
        self.assertEqual(job["network"], "catecash-devnet")
        self.assertEqual(pool.share({"job_id": job["job_id"], "address": ADDRESS,
                                     "worker": "wrong", "plan": "proportional"})["reason"],
                         "job identity mismatch")

    def test_solved_block_liability_is_durable_before_node_submission(self):
        pool = self.make_pool(development=True)
        job = pool.job(ADDRESS, "mac", "proportional")
        original_rpc = pool._rpc
        observed = []
        def rpc(method, params):
            if method == "getblocktemplate" and params and params[0].get("mode") == "proposal":
                return None
            if method == "submitblock":
                observed.append(pool.ledger.db.execute(
                    "SELECT state FROM blocks WHERE hash=?", ("0" * 64,)).fetchone())
                return None
            return original_rpc(method, params)
        pool._rpc = rpc
        nonce = bytes.fromhex(job["nonce_prefix"]) + b"\x00" * 28
        solution = b"\xfd\x40\x05" + b"\x00" * 1344
        with patch("pool_server.double_sha256", return_value=b"\x00" * 32), \
             patch("pool_server.solved_block", return_value=b"block"), \
             patch("pool_server.subprocess.run", return_value=SimpleNamespace(returncode=0)):
            result = pool.share({"job_id": job["job_id"], "address": ADDRESS,
                                 "worker": "mac", "plan": "proportional",
                                 "nonce": nonce.hex(), "solution": solution.hex()})
        self.assertTrue(result["accepted"])
        self.assertEqual(observed, [("pending",)])
        self.assertEqual(pool.ledger.block_allocations("0" * 64)[ADDRESS], 500000000000)

    def test_accounting_failure_closes_intake_and_prevents_block_submission(self):
        pool = self.make_pool(paid_public=True)
        with patch.object(pool, "accounting_is_safe", side_effect=sqlite3.OperationalError("disk failure")):
            self.assertFalse(pool.status()["ready"])
            with self.assertRaises(sqlite3.OperationalError):
                pool.job(ADDRESS, "mac", "proportional")
            with self.assertRaises(sqlite3.OperationalError):
                pool.share({})
        job = pool.job(ADDRESS, "mac", "proportional")
        submitted = []
        original_rpc = pool._rpc
        def rpc(method, params):
            if method == "submitblock":
                submitted.append(True)
            return original_rpc(method, params)
        pool._rpc = rpc
        nonce = bytes.fromhex(job["nonce_prefix"]) + b"\x00" * 28
        solution = b"\xfd\x40\x05" + b"\x00" * 1344
        with patch.object(pool.ledger, "add_share", side_effect=sqlite3.OperationalError("disk failure")), \
             patch("pool_server.double_sha256", return_value=b"\x00" * 32), \
             patch("pool_server.subprocess.run", return_value=SimpleNamespace(returncode=0)):
            with self.assertRaises(sqlite3.OperationalError):
                pool.share({"job_id": job["job_id"], "address": ADDRESS,
                            "worker": "mac", "plan": "proportional",
                            "nonce": nonce.hex(), "solution": solution.hex()})
        self.assertEqual(submitted, [])


if __name__ == "__main__":
    unittest.main()
