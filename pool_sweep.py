#!/usr/bin/env python3
"""Sweep one mature pool coinbase reward into its shielded payment wallet."""

import argparse
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import subprocess
from urllib.parse import urlparse

from pool_accounting import PoolLedger


ATOMS_PER_CATE = 100_000_000
INPUT = re.compile(r"^([0-9a-fA-F]{64}):(\d+)$")
TXID = re.compile(r"^[0-9a-fA-F]{64}$")


class SweepUncertain(RuntimeError):
    """One source is quarantined until its broadcast is reconciled."""


def fields(stdout):
    pairs = [line.split(": ", 1) for line in stdout.splitlines() if ": " in line]
    return {key: value for key, value in pairs}


def atoms(value):
    try:
        if not value.endswith(" CATE"):
            raise ValueError("invalid sweep amount unit")
        amount = Decimal(value.removesuffix(" CATE"))
        exact = amount * ATOMS_PER_CATE
    except InvalidOperation as error:
        raise ValueError("invalid sweep amount") from error
    if amount <= 0 or exact != exact.to_integral_value():
        raise ValueError("invalid sweep amount")
    return int(exact)


def sweep_one(ledger, sweep_bin, key_file, recipient, operator_address, indexer,
              send=False, run_command=subprocess.run):
    source = ledger.next_unswept_reward()
    if source is None:
        return None
    _, height, coinbase_txid, reward_atoms = source
    wire_input = bytes.fromhex(coinbase_txid)[::-1].hex() + ":0"
    command = [str(sweep_bin), "--network", "mainnet", "--key-file", str(key_file),
               "--to", recipient, "--indexer", indexer, "--input", wire_input]
    preview = run_command(command, capture_output=True, text=True, timeout=300)
    if preview.returncode:
        if "no mature mining reward is available" in preview.stderr:
            return None
        raise RuntimeError("sweep preview failed")
    values = fields(preview.stdout)
    match = INPUT.fullmatch(values.get("input", ""))
    if (values.get("network") != "catecash-mainnet" or values.get("miner") != operator_address
            or values.get("recipient") != recipient or values.get("mode") != "preview"
            or match is None or values.get("input", "").lower() != wire_input
            or int(values.get("reward height", "-1")) != height):
        raise ValueError("sweep preview does not match the pool")
    if atoms(values.get("amount", "")) + atoms(values.get("fee", "")) != reward_atoms:
        raise ValueError("sweep preview amount does not match the recorded reward")
    output_index = 0
    if not send:
        return {"coinbase_txid": coinbase_txid, "output_index": output_index,
                "reward_atoms": reward_atoms, "mode": "preview"}
    sweep_id = ledger.reserve_sweep(coinbase_txid, output_index, reward_atoms)
    try:
        broadcast = run_command(command + ["--send"], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SweepUncertain(f"sweep {sweep_id} needs reconciliation") from error
    if broadcast.returncode:
        raise SweepUncertain(f"sweep {sweep_id} needs reconciliation: sender exited {broadcast.returncode}")
    sent = fields(broadcast.stdout)
    try:
        valid = (sent.get("input", "").lower() == wire_input
                 and sent.get("recipient") == recipient and sent.get("miner") == operator_address
                 and sent.get("mode") == "broadcast" and TXID.fullmatch(sent.get("txid", ""))
                 and int(sent.get("reward height", "-1")) == height
                 and atoms(sent.get("amount", "")) + atoms(sent.get("fee", "")) == reward_atoms)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise SweepUncertain(f"sweep {sweep_id} needs reconciliation: broadcast receipt mismatch")
    ledger.mark_sweep_submitted(sweep_id, sent["txid"])
    return {"id": sweep_id, "coinbase_txid": coinbase_txid,
            "txid": sent["txid"].lower(), "mode": "submitted"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--sweep-bin", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--recipient", required=True)
    parser.add_argument("--operator-address", required=True)
    parser.add_argument("--indexer", required=True)
    parser.add_argument("--send", action="store_true")
    args = parser.parse_args()
    if urlparse(args.indexer).scheme != "https" or not urlparse(args.indexer).hostname:
        parser.error("indexer must be HTTPS")
    if not args.sweep_bin.is_file() or not args.key_file.is_file():
        parser.error("sweep binary or key file is missing")
    ledger = PoolLedger(args.ledger)
    try:
        outcome = sweep_one(ledger, args.sweep_bin, args.key_file, args.recipient,
                            args.operator_address, args.indexer, args.send)
    finally:
        ledger.db.close()
    print(outcome or "No mature pool coinbase reward")


if __name__ == "__main__":
    main()
