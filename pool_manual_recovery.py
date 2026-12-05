#!/usr/bin/env python3
"""Retry one audited, reserved pool sweep with an explicitly selected input."""

import argparse
from decimal import Decimal
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
from urllib.parse import urlparse

from pool_accounting import PoolLedger
from pool_sweep import ATOMS_PER_CATE, INPUT, TXID, atoms, fields
from preflight import rpc


def reservation(ledger_path, sweep_id, coinbase_txid, output_index, amount_atoms):
    db = sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)
    try:
        row = db.execute("""SELECT s.coinbase_txid,s.output_index,s.amount_atoms,s.state,
            s.sweep_txid,b.hash,b.height,b.state,b.reward_atoms
            FROM sweeps s JOIN block_coinbases c ON c.coinbase_txid=s.coinbase_txid
            JOIN blocks b ON b.hash=c.block_hash WHERE s.id=?""", (sweep_id,)).fetchone()
        if row is None or row[:3] != (coinbase_txid, output_index, amount_atoms):
            raise RuntimeError("reservation does not match the requested source")
        if row[3] in {"submitted", "confirmed"}:
            return {"already_submitted": row[4]}
        if row[3] != "reserved" or row[4] is not None or row[7] != "mature" or row[8] != amount_atoms:
            raise RuntimeError("reservation is not an unsent mature reward")
        if db.execute("SELECT 1 FROM sweeps WHERE state='reserved' AND id!=?", (sweep_id,)).fetchone():
            raise RuntimeError("another sweep is reserved")
        if db.execute("SELECT 1 FROM payouts WHERE state IN ('reserved','signed')").fetchone():
            raise RuntimeError("an uncertain payout needs reconciliation")
        if db.execute("SELECT 1 FROM payout_sources WHERE block_hash=?", (row[5],)).fetchone():
            raise RuntimeError("source reward has an existing payout reservation")
        return {"block_hash": row[5], "height": row[6]}
    finally:
        db.close()


def chain_preflight(args, source):
    call = lambda method, params: rpc(args.rpc_url, args.cookie_file, method, params)
    info = call("getblockchaininfo", [])
    if info.get("chain") != "catecash-mainnet" or info["blocks"] < source["height"] + 240:
        raise RuntimeError("source reward is not mature on Catecash mainnet")
    if int(info.get("headers", info["blocks"])) - info["blocks"] > 2:
        raise RuntimeError("node is still synchronizing")
    if call("getblockhash", [source["height"]]) != source["block_hash"]:
        raise RuntimeError("source block is not canonical")
    output = call("gettxout", [args.coinbase_txid, args.output_index, True])
    if not isinstance(output, dict) or int(Decimal(str(output["value"])) * ATOMS_PER_CATE) != args.amount_atoms:
        raise RuntimeError("reserved output is spent or has the wrong amount")
    return info["blocks"]


def validate_receipt(text, mode, args, wire_input, source):
    values = fields(text)
    match = INPUT.fullmatch(values.get("input", ""))
    if (values.get("network") != "catecash-mainnet"
            or values.get("miner") != args.operator_address
            or values.get("recipient") != args.recipient
            or values.get("mode") != mode
            or match is None or match.group(1).lower() != wire_input[:64]
            or int(match.group(2)) != args.output_index
            or int(values.get("reward height", "-1")) != source["height"]
            or atoms(values.get("amount", "")) + atoms(values.get("fee", "")) != args.amount_atoms):
        raise RuntimeError("transfer receipt does not match the reserved source")
    if mode == "broadcast" and not TXID.fullmatch(values.get("txid", "")):
        raise RuntimeError("broadcast receipt has no valid transaction ID")
    return values


def audit_write(file, event, args, **details):
    row = {"at": int(time.time()), "event": event, "sweep_id": args.sweep_id,
           "coinbase_txid": args.coinbase_txid, "output_index": args.output_index, **details}
    file.write(json.dumps(row, sort_keys=True) + "\n")
    file.flush()
    os.fsync(file.fileno())


def recover(args, run_command=subprocess.run):
    source = reservation(args.ledger, args.sweep_id, args.coinbase_txid,
                         args.output_index, args.amount_atoms)
    if "already_submitted" in source:
        return {"mode": "already_submitted", "txid": source["already_submitted"]}
    if args.send and args.confirm_sweep_id != args.sweep_id:
        raise RuntimeError("send requires the exact sweep ID as confirmation")
    wire_input = bytes.fromhex(args.coinbase_txid)[::-1].hex() + f":{args.output_index}"
    command = [str(args.sweep_bin), "--network", "mainnet", "--key-file", str(args.key_file),
               "--to", args.recipient, "--indexer", args.indexer, "--input", wire_input]
    if not args.send:
        tip = chain_preflight(args, source)
        preview = run_command(command, capture_output=True, text=True, timeout=300)
        if preview.returncode:
            raise RuntimeError("explicit-input sweep preview failed")
        validate_receipt(preview.stdout, "preview", args, wire_input, source)
        return {"mode": "preflight", "sweep_id": args.sweep_id, "tip": tip,
                "source_height": source["height"], "amount_atoms": args.amount_atoms}

    descriptor = os.open(args.audit_log, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "r+", encoding="utf-8") as audit:
        fcntl.flock(audit, fcntl.LOCK_EX)
        audit.seek(0)
        for line in audit:
            event = json.loads(line)
            if event.get("sweep_id") == args.sweep_id and event.get("event") == "send_started":
                raise RuntimeError("this sweep already has a broadcast attempt; reconcile it manually")
        # Recheck after acquiring the audit lock. A crash after send_started
        # requires investigation before any further broadcast attempt.
        source = reservation(args.ledger, args.sweep_id, args.coinbase_txid,
                             args.output_index, args.amount_atoms)
        if "already_submitted" in source:
            return {"mode": "already_submitted", "txid": source["already_submitted"]}
        tip = chain_preflight(args, source)
        preview = run_command(command, capture_output=True, text=True, timeout=300)
        if preview.returncode:
            raise RuntimeError("explicit-input sweep preview failed")
        validate_receipt(preview.stdout, "preview", args, wire_input, source)
        audit.seek(0, os.SEEK_END)
        audit_write(audit, "send_started", args, tip=tip, source_height=source["height"])
        try:
            sent = run_command(command + ["--send"], capture_output=True, text=True, timeout=300)
            if sent.returncode:
                raise RuntimeError(f"sweep sender exited {sent.returncode}")
            receipt = validate_receipt(sent.stdout, "broadcast", args, wire_input, source)
        except Exception:
            audit_write(audit, "send_uncertain", args)
            raise
        txid = receipt["txid"].lower()
        audit_write(audit, "broadcast_receipt", args, txid=txid)
        ledger = PoolLedger(args.ledger)
        try:
            ledger.mark_sweep_submitted(args.sweep_id, txid)
        finally:
            ledger.db.close()
        audit_write(audit, "ledger_submitted", args, txid=txid)
        return {"mode": "submitted", "sweep_id": args.sweep_id, "txid": txid}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("ledger", "sweep-id", "coinbase-txid", "output-index", "amount-atoms",
                 "sweep-bin", "key-file", "recipient", "operator-address", "indexer",
                 "rpc-url", "cookie-file", "audit-log"):
        parser.add_argument("--" + flag, required=True,
                            type=Path if flag in {"ledger", "sweep-bin", "key-file", "cookie-file", "audit-log"}
                            else int if flag in {"output-index", "amount-atoms"} else str)
    parser.add_argument("--send", action="store_true")
    parser.add_argument("--confirm-sweep-id")
    args = parser.parse_args()
    if (not TXID.fullmatch(args.coinbase_txid) or args.output_index != 0
            or args.amount_atoms <= 0 or urlparse(args.indexer).scheme != "https"
            or urlparse(args.rpc_url).hostname not in {"127.0.0.1", "localhost", "::1"}):
        parser.error("invalid source or endpoint")
    print(json.dumps(recover(args), sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
