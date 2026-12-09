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
IRONWOOD_BALANCE = re.compile(r"^confirmed Ironwood balance: Some\(Zatoshis\((\d+)\)\)$")
ATOMS_PER_CATE = 100_000_000
PAYOUT_FEE_RESERVE = ATOMS_PER_CATE


class PayoutUncertain(RuntimeError):
    """One recipient's allocated funds must remain reserved until reconciliation."""


def cate_amount(atoms):
    if atoms <= 0:
        raise ValueError("payout amount must be positive")
    whole, fraction = divmod(atoms, ATOMS_PER_CATE)
    return f"{whole}.{fraction:08d}"


def promote_wallet_state(source, destination):
    """Keep the synced wallet on the signer host without mutating its recovery file."""
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".pool-wallet-",
                                         delete=False) as output:
            temporary = Path(output.name)
            os.chmod(temporary, 0o600)
            with source.open("rb") as wallet:
                shutil.copyfileobj(wallet, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def confirmed_ironwood_atoms(wallet_send, wallet_file, indexer, address,
                             run_command=subprocess.run, wallet_state=None, timeout=300):
    # Preview a payment against a disposable wallet copy. The live recovery
    # wallet remains read-only, and no transaction is constructed or broadcast.
    with tempfile.TemporaryDirectory(prefix="catecash-balance-", dir="/tmp") as temporary:
        working_wallet = Path(temporary) / "wallet.dat"
        source = wallet_state if wallet_state is not None and wallet_state.is_file() else wallet_file
        shutil.copyfile(source, working_wallet)
        os.chmod(working_wallet, 0o600)
        result = run_command([str(wallet_send), "--network", "mainnet", "--key-file",
                              str(working_wallet), "--to", address, "--amount", "1.00000000",
                              "--indexer", indexer], capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError("payment wallet balance preflight failed")
        values = dict(line.split(": ", 1) for line in result.stdout.splitlines() if ": " in line)
        if (values.get("network") != "catecash-mainnet" or values.get("recipient") != address
                or values.get("mode") != "preview"):
            raise RuntimeError("payment wallet balance preflight identity mismatch")
        matches = [match.group(1) for line in result.stdout.splitlines()
                   if (match := IRONWOOD_BALANCE.fullmatch(line))]
        if len(matches) != 1:
            raise RuntimeError("payment wallet did not return one confirmed Ironwood balance")
        if wallet_state is not None:
            promote_wallet_state(working_wallet, wallet_state)
        return int(matches[0])


def send_one(ledger, wallet_send, wallet_file, indexer, minimum_atoms, maximum_atoms,
             send=False, run_command=subprocess.run, wallet_state=None, wallet_timeout=300):
    blocked = ledger.unsettled_payout_addresses()
    addresses = [address for address in ledger.eligible_addresses(minimum_atoms, funded_only=True)
                 if address not in blocked]
    if not addresses:
        return None
    address = addresses[0]
    amount = min(ledger.available_atoms(address, funded_only=True), maximum_atoms)
    if amount < minimum_atoms:
        return None
    if not send:
        return {"address": address, "amount_atoms": amount, "mode": "preview"}
    confirmed_balance = confirmed_ironwood_atoms(wallet_send, wallet_file, indexer, address,
                                                 run_command, wallet_state=wallet_state,
                                                 timeout=wallet_timeout)
    pending = ledger.unsettled_payout_atoms()
    pending_count = len(ledger.payouts_to_reconcile())
    # A pending payment may already have spent wallet notes even if its ledger
    # state is uncertain. Subtract every unresolved amount again; this can
    # temporarily understate liquidity, never overstate it.
    safe_budget = confirmed_balance - pending - (pending_count + 1) * PAYOUT_FEE_RESERVE
    amount = min(amount, safe_budget)
    if amount < minimum_atoms:
        return None
    payout = ledger.reserve_payout(address, minimum_atoms, amount, funded_only=True)
    if payout is None:
        return None
    # A failed or uncertain subprocess leaves the reservation in place. Never
    # retry automatically: inspect the wallet and chain before reconciling it.
    # The recovery wallet stays read-only. The server signer discards its
    # temporary copy. The Mac signer promotes a successfully synced copy to
    # restricted local state so the next payment need not rescan from birth.
    with tempfile.TemporaryDirectory(prefix="catecash-payout-", dir="/tmp") as temporary:
        working_wallet = Path(temporary) / "wallet.dat"
        shutil.copyfile(wallet_state if wallet_state is not None else wallet_file, working_wallet)
        os.chmod(working_wallet, 0o600)
        command = [str(wallet_send), "--network", "mainnet", "--key-file", str(working_wallet),
                   "--to", address, "--amount", cate_amount(payout["amount_atoms"]), "--indexer", indexer]
        try:
            result = run_command(command + ["--send"], capture_output=True, text=True, timeout=wallet_timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise PayoutUncertain(f"payout {payout['id']} needs reconciliation") from error
        if result.returncode:
            raise PayoutUncertain(f"payout {payout['id']} needs reconciliation: wallet sender exited {result.returncode}")
        txids = [match.group(1).lower() for line in result.stdout.splitlines()
                 if (match := TXID.fullmatch(line))]
        if len(txids) != 1 or "shield txid:" in result.stdout:
            raise PayoutUncertain(f"payout {payout['id']} needs reconciliation: sender returned no single payment receipt")
        if wallet_state is not None:
            promote_wallet_state(working_wallet, wallet_state)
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
