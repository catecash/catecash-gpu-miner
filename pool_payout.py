#!/usr/bin/env python3
"""Send one mature pool payout through the local shielded wallet signer."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlparse

from pool_accounting import PoolLedger


TXID = re.compile(r"^txid: ([0-9a-fA-F]{64})$")
ATOMS_PER_CATE = 100_000_000


def cate_amount(atoms):
    if atoms <= 0:
        raise ValueError("payout amount must be positive")
    whole, fraction = divmod(atoms, ATOMS_PER_CATE)
    return f"{whole}.{fraction:08d}"


def send_one(ledger, wallet_send, wallet_file, indexer, minimum_atoms, maximum_atoms,
             send=False, run_command=subprocess.run):
    if ledger.payouts_to_reconcile():
        raise RuntimeError("earlier payout needs chain reconciliation")
    addresses = ledger.eligible_addresses(minimum_atoms, funded_only=True)
    if not addresses:
        return None
    address = addresses[0]
    amount = min(ledger.available_atoms(address, funded_only=True), maximum_atoms)
    if amount < minimum_atoms:
        return None
    if not send:
        return {"address": address, "amount_atoms": amount, "mode": "preview"}
    payout = ledger.reserve_payout(address, minimum_atoms, maximum_atoms, funded_only=True)
    if payout is None:
        return None
    # A failed or uncertain subprocess leaves the reservation in place. Never
    # retry automatically: inspect the wallet and chain before reconciling it.
    # The mounted recovery wallet stays read-only. The sender may flush its
    # synchronized state, so it works on a private copy in the container's
    # tmpfs. The next payment starts from the recovery file and rescans chain
    # history after the previous payment has confirmed.
    with tempfile.TemporaryDirectory(prefix="catecash-payout-", dir="/tmp") as temporary:
        working_wallet = Path(temporary) / "wallet.dat"
        shutil.copyfile(wallet_file, working_wallet)
        os.chmod(working_wallet, 0o600)
        command = [str(wallet_send), "--network", "mainnet", "--key-file", str(working_wallet),
                   "--to", address, "--amount", cate_amount(payout["amount_atoms"]), "--indexer", indexer]
        result = run_command(command + ["--send"], capture_output=True, text=True, timeout=300)
    if result.returncode:
        raise RuntimeError(f"payout {payout['id']} needs reconciliation: wallet sender exited {result.returncode}")
    txids = [match.group(1).lower() for line in result.stdout.splitlines()
             if (match := TXID.fullmatch(line))]
    if len(txids) != 1 or "shield txid:" in result.stdout:
        raise RuntimeError(f"payout {payout['id']} needs reconciliation: sender returned no single payment receipt")
    ledger.mark_payout_signed(payout["id"], txids[0])
    ledger.mark_payout_submitted(payout["id"])
    return {**payout, "txid": txids[0], "mode": "submitted"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--wallet-send", type=Path, required=True)
    parser.add_argument("--wallet-file", type=Path, required=True)
    parser.add_argument("--indexer", required=True)
    parser.add_argument("--minimum-atoms", type=int, required=True)
    parser.add_argument("--maximum-atoms", type=int, required=True)
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    if urlparse(args.indexer).scheme != "https" or not urlparse(args.indexer).hostname:
        parser.error("indexer must be HTTPS")
    if args.minimum_atoms <= 0 or args.maximum_atoms < args.minimum_atoms:
        parser.error("invalid payout limits")
    if args.send and (not args.wallet_send.is_file() or not args.wallet_file.is_file()):
        parser.error("wallet sender or wallet file is missing")
    ledger = PoolLedger(args.ledger)
    try:
        outcome = send_one(ledger, args.wallet_send, args.wallet_file, args.indexer,
                           args.minimum_atoms, args.maximum_atoms, args.send)
    finally:
        ledger.db.close()
    if outcome:
        print(outcome)
    else:
        print("No mature payout meets the minimum")


if __name__ == "__main__":
    main()
