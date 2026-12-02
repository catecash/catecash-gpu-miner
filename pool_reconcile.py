#!/usr/bin/env python3
"""Confirm pool sweeps and miner payments against the local Zebra chain."""

import argparse
from pathlib import Path
from urllib.parse import urlparse

from pool_accounting import PoolLedger
from preflight import RPCError, rpc


MAINNET_GENESIS = "050bf7476db81684aeb38337fc931bd8bc4480fde43fb0a14fef172f85c5c323"
PAYMENT_CONFIRMATIONS = 10


def reconcile(ledger, rpc_call):
    info = rpc_call("getblockchaininfo", [])
    genesis = rpc_call("getblockhash", [0])
    if info.get("chain") != "catecash-mainnet" or genesis != MAINNET_GENESIS:
        raise RuntimeError("local node is not Catecash mainnet")
    tip = int(info["blocks"])
    if int(info.get("headers", tip)) - tip > 2:
        raise RuntimeError("local node is still synchronizing")
    for block_hash, height in ledger.blocks_to_reconcile():
        canonical = rpc_call("getblockhash", [height]) if height <= tip else block_hash
        confirmations = tip - height + 1 if height <= tip else 0
        ledger.reconcile_block(block_hash, canonical, confirmations)
    confirmed = []
    for sweep_id, _, _, _, state, txid in ledger.sweeps_to_reconcile():
        if state != "submitted":
            continue
        try:
            tx = rpc_call("getrawtransaction", [txid, 1])
        except RPCError:
            continue
        if tx.get("txid", "").lower() != txid or tx.get("confirmations", 0) < PAYMENT_CONFIRMATIONS:
            continue
        ledger.mark_sweep_confirmed(sweep_id)
        confirmed.append(("sweep", sweep_id, txid))
    for payout_id, _, _, state, txid in ledger.payouts_to_reconcile():
        if state != "submitted":
            continue
        try:
            tx = rpc_call("getrawtransaction", [txid, 1])
        except RPCError:
            continue
        if tx.get("txid", "").lower() != txid or tx.get("confirmations", 0) < PAYMENT_CONFIRMATIONS:
            continue
        ledger.mark_payout_confirmed(payout_id)
        confirmed.append(("payout", payout_id, txid))
    return confirmed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--rpc-url", required=True)
    parser.add_argument("--cookie-file", type=Path, required=True)
    args = parser.parse_args()
    if urlparse(args.rpc_url).hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("Zebra RPC must be on loopback")
    ledger = PoolLedger(args.ledger)
    try:
        receipts = reconcile(ledger, lambda method, params: rpc(args.rpc_url, args.cookie_file, method, params))
    finally:
        ledger.db.close()
    for kind, identifier, txid in receipts:
        print(f"confirmed {kind} {identifier} {txid}")


if __name__ == "__main__":
    main()
