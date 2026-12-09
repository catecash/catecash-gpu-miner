#!/usr/bin/env python3
"""Pool sweep and payout signer on macOS, using the pool's keyless SSH bridge."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import urlparse

from pool_payout import PayoutUncertain, send_one
from pool_sweep import SweepUncertain, sweep_one
from template_work import payout_script


INTERVAL_SECONDS = 300
MINIMUM_ATOMS = 100_000_000
MAXIMUM_ATOMS = 500_000_000_000


class BridgeError(RuntimeError):
    pass


class RemoteLedger:
    """Small PoolLedger adapter; the writable database stays on miner-1."""

    def __init__(self, host, identity):
        self.host = host
        self.identity = identity
        self.snapshot = None

    def call(self, op, **fields):
        command = ["/usr/bin/ssh", "-i", str(self.identity), "-o", "IdentitiesOnly=yes",
                   "-o", "BatchMode=yes",
                   "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
                   self.host, "podman exec -i catecash-pool python3 /app/pool_bridge.py"]
        result = subprocess.run(command, input=json.dumps({"op": op, **fields}),
                                capture_output=True, text=True, timeout=90)
        if result.returncode or not result.stdout:
            raise BridgeError("pool bridge unavailable; no new transaction should be sent")
        try:
            response = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise BridgeError("pool bridge returned invalid JSON") from error
        if response.get("ok") is not True:
            raise BridgeError(response.get("error", "pool bridge failed"))
        return response["result"]

    def refresh(self):
        self.snapshot = self.call("snapshot")

    def _snapshot(self):
        if self.snapshot is None:
            self.refresh()
        return self.snapshot

    def next_unswept_reward(self):
        return self._snapshot()["next_sweep"]

    def reserve_sweep(self, coinbase_txid, output_index, amount_atoms):
        return self.call("reserve_sweep", coinbase_txid=coinbase_txid,
                         output_index=output_index, amount_atoms=amount_atoms)["id"]

    def mark_sweep_submitted(self, sweep_id, txid):
        self.call("submit_sweep", id=sweep_id, txid=txid)

    def eligible_addresses(self, minimum_atoms, funded_only=False):
        if not funded_only or minimum_atoms != MINIMUM_ATOMS:
            raise ValueError("only funded mainnet payouts are supported")
        return sorted(self._snapshot()["eligible"])

    def available_atoms(self, address, funded_only=False):
        if not funded_only:
            raise ValueError("only funded mainnet payouts are supported")
        return self._snapshot()["eligible"].get(address, 0)

    def unsettled_payout_addresses(self):
        return set(self._snapshot()["unsettled_addresses"])

    def unsettled_payout_atoms(self):
        return self._snapshot()["unsettled_atoms"]

    def payouts_to_reconcile(self):
        return self._snapshot()["unsettled_payout_ids"]

    def reserve_payout(self, address, minimum_atoms, maximum_atoms=None, funded_only=False):
        if not funded_only or minimum_atoms != MINIMUM_ATOMS or maximum_atoms is None:
            raise ValueError("only bounded funded mainnet payouts are supported")
        return self.call("reserve_payout", address=address,
                         maximum_atoms=maximum_atoms)["reservation"]

    def mark_payout_signed(self, payout_id, txid):
        self.call("sign_payout", id=payout_id, txid=txid)

    def mark_payout_submitted(self, payout_id):
        self.call("submit_payout", id=payout_id)

    def state_value(self, key):
        if key != "last_payout_day":
            raise ValueError("unsupported service state")
        return self._snapshot()["last_payout_day"]

    def close_payout_day(self, day):
        self.call("close_payout_day", day=day)


def cycle(ledger, args, preview=False, now=None):
    now = time.time() if now is None else now
    if not preview:
        ledger.call("reconcile")
    ledger.refresh()
    quarantined = []
    try:
        sweep = sweep_one(ledger, args.sweep_bin, args.miner_key,
                          args.shielded_address, args.operator_address,
                          args.indexer, send=not preview)
    except SweepUncertain as error:
        quarantined.append(str(error))
        sweep = None
    ledger.refresh()
    day = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    payment = None
    if ledger.state_value("last_payout_day") != day:
        try:
            payment = send_one(ledger, args.wallet_send, args.wallet_file,
                               args.indexer, MINIMUM_ATOMS, MAXIMUM_ATOMS,
                               send=not preview, wallet_state=args.wallet_state,
                               wallet_timeout=1200)
        except PayoutUncertain as error:
            quarantined.append(str(error))
        if (payment is None and not preview and
                not ledger.payouts_to_reconcile() and ledger._snapshot()["has_confirmed_sweep"]):
            ledger.close_payout_day(day)
    if not preview:
        ledger.call("heartbeat", available=True)
    return {"sweep": sweep, "payment": payment, "quarantined": quarantined}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh-host", required=True)
    parser.add_argument("--ssh-identity", type=Path, required=True)
    parser.add_argument("--miner-key", type=Path, required=True)
    parser.add_argument("--wallet-file", type=Path, required=True)
    parser.add_argument("--wallet-state", type=Path, required=True,
                        help="restricted mutable Mac wallet state, separate from recovery file")
    parser.add_argument("--operator-address", required=True)
    parser.add_argument("--shielded-address", required=True)
    parser.add_argument("--indexer", default="https://wallet.catecash.com:443")
    parser.add_argument("--sweep-bin", type=Path, required=True)
    parser.add_argument("--wallet-send", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    parsed = urlparse(args.indexer)
    if (parsed.scheme != "https" or parsed.hostname != "wallet.catecash.com" or
            parsed.port not in {None, 443} or parsed.username or parsed.password or
            not re.fullmatch(r"[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+", args.ssh_host) or
            not args.ssh_identity.is_file()):
        parser.error("mainnet wallet gateway and SSH identity are required")
    if not all(path.is_file() for path in (args.miner_key, args.wallet_file,
                                           args.sweep_bin, args.wallet_send)):
        parser.error("local key or sender file is missing")
    if args.wallet_state == args.wallet_file:
        parser.error("mutable wallet state must be separate from the recovery file")
    args.wallet_state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.stat(args.wallet_state.parent).st_mode & 0o077:
        parser.error("wallet state directory must be accessible only to its owner")
    payout_script(args.operator_address, "catecash-mainnet")
    ledger = RemoteLedger(args.ssh_host, args.ssh_identity)
    lock_path = args.wallet_state.parent / ".signer.lock"
    lock = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error("another local pool signer is already running")
    while True:
        try:
            result = cycle(ledger, args, preview=args.preview)
            print(json.dumps(result, sort_keys=True), flush=True)
        except Exception as error:
            if not args.preview:
                try:
                    ledger.call("heartbeat", available=False)
                except Exception:
                    pass
            print(f"local payout cycle failed: {error}", file=sys.stderr, flush=True)
            if args.once or args.preview:
                return 1
        if args.once or args.preview:
            return 0
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())
