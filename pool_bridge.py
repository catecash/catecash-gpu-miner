#!/usr/bin/env python3
"""One-shot, keyless ledger bridge for an authenticated SSH payout signer.

Run only inside the coordinator container via a restricted SSH command. The
bridge never receives a spending key and never broadcasts a transaction.
"""

from decimal import Decimal
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import sys
import time

from pool_accounting import PoolLedger
from pool_reconcile import reconcile
from preflight import rpc
from template_work import payout_script


LEDGER = Path("/state/ledger.sqlite3")
COOKIE = Path("/run/secrets/zebra-rpc/.cookie")
HEARTBEAT = Path("/state/signer-heartbeat.json")
RPC_URL = "http://127.0.0.1:34332"
MINIMUM_ATOMS = 100_000_000
HEX64 = re.compile(r"[0-9a-fA-F]{64}\Z")
HEX32 = re.compile(r"[0-9a-fA-F]{32}\Z")


def heartbeat(available):
    temporary = HEARTBEAT.with_name(HEARTBEAT.name + "." + secrets.token_hex(8) + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as output:
            os.chmod(temporary, 0o600)
            json.dump({"checked_at": int(time.time()), "payouts_available": available}, output)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, HEARTBEAT)
    finally:
        temporary.unlink(missing_ok=True)


def chain_call(method, params):
    return rpc(RPC_URL, COOKIE, method, params)


def checked_sweep_source(ledger, coinbase_txid, output_index, amount_atoms):
    if not HEX64.fullmatch(coinbase_txid) or output_index != 0 or amount_atoms <= 0:
        raise ValueError("invalid sweep source")
    row = ledger.db.execute("""
        SELECT b.hash,b.height,b.reward_atoms,b.state FROM block_coinbases c
        JOIN blocks b ON b.hash=c.block_hash WHERE c.coinbase_txid=?
    """, (coinbase_txid.lower(),)).fetchone()
    if row is None or row[2] != amount_atoms or row[3] != "mature":
        raise ValueError("source is not a mature recorded pool block")
    info = chain_call("getblockchaininfo", [])
    if (info.get("chain") != "catecash-mainnet" or
            int(info.get("headers", info["blocks"])) - int(info["blocks"]) > 2 or
            int(info["blocks"]) < row[1] + 240):
        raise RuntimeError("node is not synchronized or source is not mature")
    if chain_call("getblockhash", [row[1]]) != row[0]:
        raise RuntimeError("source block is not canonical")
    output = chain_call("gettxout", [coinbase_txid, output_index, True])
    if not isinstance(output, dict) or int(Decimal(str(output["value"])) * MINIMUM_ATOMS) != amount_atoms:
        raise RuntimeError("source output is spent or amount differs")


def snapshot(ledger):
    eligible = ledger.eligible_addresses(MINIMUM_ATOMS, funded_only=True)
    return {
        "next_sweep": ledger.next_unswept_reward(),
        "eligible": {address: ledger.available_atoms(address, funded_only=True) for address in eligible},
        "unsettled_addresses": sorted(ledger.unsettled_payout_addresses()),
        "unsettled_atoms": ledger.unsettled_payout_atoms(),
        "unsettled_payout_ids": [row[0] for row in ledger.payouts_to_reconcile()],
        "last_payout_day": ledger.state_value("last_payout_day"),
        "has_confirmed_sweep": bool(ledger.db.execute("SELECT 1 FROM sweeps WHERE state='confirmed' LIMIT 1").fetchone()),
    }


def dispatch(ledger, request):
    if not isinstance(request, dict) or not isinstance(request.get("op"), str):
        raise ValueError("invalid request")
    op = request["op"]
    if op == "snapshot":
        return snapshot(ledger)
    if op == "reconcile":
        return {"confirmed": reconcile(ledger, chain_call)}
    if op == "reserve_sweep":
        txid, index, amount = request["coinbase_txid"], request["output_index"], request["amount_atoms"]
        checked_sweep_source(ledger, txid, index, amount)
        return {"id": ledger.reserve_sweep(txid, index, amount)}
    if op == "submit_sweep":
        if not HEX32.fullmatch(request["id"]) or not HEX64.fullmatch(request["txid"]):
            raise ValueError("invalid sweep receipt")
        ledger.mark_sweep_submitted(request["id"], request["txid"])
        return {"submitted": True}
    if op == "reserve_payout":
        address, maximum = request["address"], request["maximum_atoms"]
        if not isinstance(address, str) or not isinstance(maximum, int) or maximum < MINIMUM_ATOMS:
            raise ValueError("invalid payout request")
        payout_script(address, "catecash-mainnet")
        return {"reservation": ledger.reserve_payout(address, MINIMUM_ATOMS, maximum, funded_only=True)}
    if op == "sign_payout":
        if not HEX32.fullmatch(request["id"]) or not HEX64.fullmatch(request["txid"]):
            raise ValueError("invalid payout receipt")
        ledger.mark_payout_signed(request["id"], request["txid"])
        return {"signed": True}
    if op == "submit_payout":
        if not HEX32.fullmatch(request["id"]):
            raise ValueError("invalid payout ID")
        ledger.mark_payout_submitted(request["id"])
        return {"submitted": True}
    if op == "close_payout_day":
        day = request["day"]
        if not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError("invalid day")
        if ledger.payouts_to_reconcile() or not ledger.db.execute("SELECT 1 FROM sweeps WHERE state='confirmed' LIMIT 1").fetchone():
            raise RuntimeError("cannot close payout day with unsettled payments or no confirmed sweep")
        ledger.set_state_value("last_payout_day", day)
        return {"closed": True}
    if op == "heartbeat":
        heartbeat(request.get("available") is True)
        return {"updated": True}
    raise ValueError("unknown operation")


def main():
    try:
        request = json.load(sys.stdin)
        if isinstance(request, dict) and request.get("op") == "heartbeat" and request.get("available") is not True:
            heartbeat(False)
            print(json.dumps({"ok": True, "result": {"updated": True}}), flush=True)
            return 0
        ledger = PoolLedger(LEDGER)
        try:
            result = dispatch(ledger, request)
        finally:
            ledger.db.close()
        print(json.dumps({"ok": True, "result": result}), flush=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error) as error:
        print(json.dumps({"ok": False, "error": str(error)}), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
