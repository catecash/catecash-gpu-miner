#!/usr/bin/env python3
"""Reconcile, sweep, and pay miners from the pool host."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import time
import traceback
from urllib.parse import urlparse

from pool_accounting import PoolLedger
from pool_payout import send_one
from pool_reconcile import MAINNET_GENESIS, reconcile
from pool_sweep import sweep_one
from preflight import rpc


INTERVAL_SECONDS = 300
MINIMUM_ATOMS = 100_000_000
MAXIMUM_ATOMS = 500_000_000_000


def heartbeat(path, now, payouts_available=True):
    temporary = path.with_name(path.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as output:
            os.chmod(temporary, 0o600)
            json.dump({"checked_at": now, "payouts_available": payouts_available}, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def cycle(ledger, args, now=None, broadcast=True):
    now = time.time() if now is None else now
    rpc_call = lambda method, params: rpc(args.rpc_url, args.cookie_file, method, params)
    if broadcast:
        receipts = reconcile(ledger, rpc_call)
    else:
        info = rpc_call("getblockchaininfo", [])
        genesis = rpc_call("getblockhash", [0])
        if info.get("chain") != "catecash-mainnet" or genesis != MAINNET_GENESIS:
            raise RuntimeError("local node is not Catecash mainnet")
        receipts = []
    sweeps = ledger.sweeps_to_reconcile()
    payouts = ledger.payouts_to_reconcile()
    if any(row[4] == "reserved" for row in sweeps):
        raise RuntimeError("uncertain sweep needs manual reconciliation")
    if any(row[3] in {"reserved", "signed"} for row in payouts):
        raise RuntimeError("uncertain payout needs manual reconciliation")
    if not sweeps:
        sweep = sweep_one(ledger, args.sweep_bin, args.miner_key, args.shielded_address,
                          args.operator_address, args.indexer, send=broadcast)
    else:
        sweep = None
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    payments = []
    if ledger.state_value("last_payout_day") != day and not payouts:
        payment = send_one(ledger, args.wallet_send, args.wallet_file, args.indexer,
                           MINIMUM_ATOMS, MAXIMUM_ATOMS, send=broadcast)
        if payment is None and broadcast and ledger.db.execute(
                "SELECT 1 FROM sweeps WHERE state='confirmed' LIMIT 1").fetchone():
            # A newly submitted sweep has no funded balance yet. Keep today's
            # payout window open until that reward confirms.
            ledger.set_state_value("last_payout_day", day)
        elif payment is not None:
            payments.append(payment)
    if broadcast:
        heartbeat(args.heartbeat, int(now))
    return {"receipts": receipts, "sweep": sweep, "payments": payments}


def serve(args, pause=time.sleep):
    while True:
        try:
            ledger = PoolLedger(args.ledger)
            try:
                result = cycle(ledger, args, broadcast=not args.preview)
            finally:
                ledger.db.close()
        except Exception:
            if args.once or args.preview:
                raise
            # A failed cycle must close new pool work immediately. Keep any
            # reservation intact: only manual reconciliation can release it.
            try:
                heartbeat(args.heartbeat, int(time.time()), payouts_available=False)
            except OSError:
                traceback.print_exc()
            traceback.print_exc()
        else:
            print(result, flush=True)
        if args.once or args.preview:
            return
        pause(INTERVAL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--heartbeat", type=Path, required=True)
    parser.add_argument("--rpc-url", required=True)
    parser.add_argument("--cookie-file", type=Path, required=True)
    parser.add_argument("--indexer", required=True)
    parser.add_argument("--operator-address", required=True)
    parser.add_argument("--shielded-address", required=True)
    parser.add_argument("--miner-key", type=Path, required=True)
    parser.add_argument("--wallet-file", type=Path, required=True)
    parser.add_argument("--sweep-bin", type=Path, default=Path("/usr/local/bin/catecash-miner-sweep"))
    parser.add_argument("--wallet-send", type=Path, default=Path("/usr/local/bin/catecash-wallet-send"))
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--preview", action="store_true", help="check RPC and wallet inputs without broadcasting or writing a health heartbeat")
    args = parser.parse_args()
    if urlparse(args.rpc_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("RPC must be on loopback")
    if urlparse(args.indexer).scheme != "https":
        parser.error("indexer must be HTTPS")
    if not args.miner_key.is_file() or not args.wallet_file.is_file():
        parser.error("signer key or wallet file is missing")
    serve(args)


if __name__ == "__main__":
    main()
