"""Durable share and reward accounting for separate pool reward plans.

This module calculates liabilities; it does not sign or send payouts.
"""

import hashlib
import re
import secrets
import sqlite3
import time

from template_work import read_compact


PPLNS_WINDOW = 1000
MATURITY_CONFIRMATIONS = 240
FEE_DENOMINATOR = 10_000
TXID = re.compile(r"[0-9a-fA-F]{64}")


def coinbase_reward_atoms(coinbase_hex):
    data = bytes.fromhex(coinbase_hex)
    if len(data) < 60:
        raise ValueError("coinbase transaction is too short")
    offset = 20
    inputs, offset = read_compact(data, offset)
    if inputs != 1 or data[offset:offset + 32] != b"\x00" * 32 or data[offset + 32:offset + 36] != b"\xff" * 4:
        raise ValueError("expected one coinbase input")
    offset += 36
    script_len, offset = read_compact(data, offset)
    offset += script_len + 4
    outputs, offset = read_compact(data, offset)
    if outputs < 1 or offset + 8 > len(data):
        raise ValueError("coinbase has no payout output")
    return int.from_bytes(data[offset:offset + 8], "little")


def split_reward(reward, counts):
    if reward <= 0 or not counts or any(count <= 0 for count in counts.values()):
        raise ValueError("invalid reward or share counts")
    total = sum(counts.values())
    base = {address: reward * count // total for address, count in counts.items()}
    left = reward - sum(base.values())
    order = sorted(counts, key=lambda address: (-(reward * counts[address] % total), address))
    for address in order[:left]:
        base[address] += 1
    return base


class PoolLedger:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS shares (
                id INTEGER PRIMARY KEY, plan TEXT NOT NULL, address TEXT NOT NULL,
                worker TEXT NOT NULL, job_id TEXT NOT NULL, identity TEXT NOT NULL UNIQUE,
                height INTEGER NOT NULL, accepted_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS blocks (
                hash TEXT PRIMARY KEY, plan TEXT NOT NULL, height INTEGER NOT NULL,
                reward_atoms INTEGER NOT NULL, cutoff_share_id INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('pending','mature','orphaned')),
                found_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS allocations (
                block_hash TEXT NOT NULL REFERENCES blocks(hash), address TEXT NOT NULL,
                amount_atoms INTEGER NOT NULL, PRIMARY KEY(block_hash,address)
            );
            CREATE TABLE IF NOT EXISTS block_fees (
                block_hash TEXT PRIMARY KEY REFERENCES blocks(hash),
                operator_fee_atoms INTEGER NOT NULL CHECK(operator_fee_atoms >= 0),
                operator_fee_bps INTEGER NOT NULL CHECK(operator_fee_bps BETWEEN 0 AND 10000)
            );
            CREATE TABLE IF NOT EXISTS block_coinbases (
                block_hash TEXT PRIMARY KEY REFERENCES blocks(hash),
                coinbase_txid TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS payouts (
                id TEXT PRIMARY KEY, address TEXT NOT NULL, amount_atoms INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('reserved','signed','submitted','confirmed')),
                txid TEXT UNIQUE, created_at INTEGER NOT NULL, signed_at INTEGER,
                submitted_at INTEGER,
                confirmed_at INTEGER
            );
            CREATE TABLE IF NOT EXISTS payout_sources (
                payout_id TEXT NOT NULL REFERENCES payouts(id),
                block_hash TEXT NOT NULL, address TEXT NOT NULL,
                amount_atoms INTEGER NOT NULL CHECK(amount_atoms > 0),
                PRIMARY KEY(payout_id,block_hash,address),
                FOREIGN KEY(block_hash,address) REFERENCES allocations(block_hash,address)
            );
            CREATE TABLE IF NOT EXISTS sweeps (
                id TEXT PRIMARY KEY, coinbase_txid TEXT NOT NULL,
                output_index INTEGER NOT NULL, amount_atoms INTEGER NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('reserved','submitted','confirmed')),
                sweep_txid TEXT UNIQUE, created_at INTEGER NOT NULL,
                submitted_at INTEGER, confirmed_at INTEGER,
                UNIQUE(coinbase_txid,output_index)
            );
            CREATE TABLE IF NOT EXISTS service_state (
                key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
        """)

    def add_share(self, plan, address, worker, job_id, nonce, solution, height):
        identity = hashlib.sha256(job_id.encode() + nonce + solution).hexdigest()
        try:
            cursor = self.db.execute("INSERT INTO shares(plan,address,worker,job_id,identity,height,accepted_at) VALUES(?,?,?,?,?,?,?)",
                                     (plan, address, worker, job_id, identity, height, int(time.time())))
            return cursor.lastrowid
        except sqlite3.IntegrityError:
            return None

    def record_block(self, block_hash, plan, height, reward_atoms, operator_fee_bps=0,
                     coinbase_txid=None):
        if reward_atoms <= 0 or not 0 <= operator_fee_bps < FEE_DENOMINATOR:
            raise ValueError("block reward must be positive")
        if coinbase_txid is not None and not TXID.fullmatch(coinbase_txid):
            raise ValueError("invalid coinbase transaction ID")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM blocks WHERE hash=?", (block_hash,)).fetchone():
                raise ValueError("block already recorded")
            cutoff = self.db.execute("SELECT COALESCE(MAX(id),0) FROM shares WHERE plan=?", (plan,)).fetchone()[0]
            if plan == "proportional":
                previous = self.db.execute("SELECT COALESCE(MAX(cutoff_share_id),0) FROM blocks WHERE plan=? AND state!='orphaned'", (plan,)).fetchone()[0]
                rows = self.db.execute("SELECT address,COUNT(*) FROM shares WHERE plan=? AND id>? AND id<=? GROUP BY address",
                                       (plan, previous, cutoff)).fetchall()
            elif plan == "pplns":
                rows = self.db.execute("SELECT address,COUNT(*) FROM (SELECT address FROM shares WHERE plan=? AND id<=? ORDER BY id DESC LIMIT ?) GROUP BY address",
                                       (plan, cutoff, PPLNS_WINDOW)).fetchall()
            else:
                raise ValueError("invalid reward plan")
            operator_fee = reward_atoms * operator_fee_bps // FEE_DENOMINATOR
            allocations = split_reward(reward_atoms - operator_fee, dict(rows))
            self.db.execute("INSERT INTO blocks(hash,plan,height,reward_atoms,cutoff_share_id,state,found_at) VALUES(?,?,?,?,?,'pending',?)",
                            (block_hash, plan, height, reward_atoms, cutoff, int(time.time())))
            self.db.execute("INSERT INTO block_fees(block_hash,operator_fee_atoms,operator_fee_bps) VALUES(?,?,?)",
                            (block_hash, operator_fee, operator_fee_bps))
            if coinbase_txid is not None:
                self.db.execute("INSERT INTO block_coinbases(block_hash,coinbase_txid) VALUES(?,?)",
                                (block_hash, coinbase_txid.lower()))
            self.db.executemany("INSERT INTO allocations(block_hash,address,amount_atoms) VALUES(?,?,?)",
                                [(block_hash, address, amount) for address, amount in allocations.items()])
            self.db.execute("COMMIT")
            return allocations
        except Exception:
            self.db.execute("ROLLBACK")
            raise

    def reconcile_block(self, block_hash, canonical_hash, confirmations):
        row = self.db.execute("SELECT state FROM blocks WHERE hash=?", (block_hash,)).fetchone()
        if row is None:
            raise ValueError("unknown block")
        state = "orphaned" if canonical_hash != block_hash else ("mature" if confirmations >= MATURITY_CONFIRMATIONS else "pending")
        self.db.execute("UPDATE blocks SET state=? WHERE hash=?", (state, block_hash))
        return state

    def balance_atoms(self, address):
        row = self.db.execute("SELECT COALESCE(SUM(a.amount_atoms),0) FROM allocations a JOIN blocks b ON b.hash=a.block_hash WHERE a.address=? AND b.state='mature'",
                              (address,)).fetchone()
        return row[0]

    def available_atoms(self, address, funded_only=False):
        """Mature allocation less every reserved or already submitted payout."""
        funded_join = """JOIN block_coinbases c ON c.block_hash=a.block_hash
            JOIN sweeps s ON s.coinbase_txid=c.coinbase_txid AND s.state='confirmed'""" if funded_only else ""
        rows = self.db.execute(f"""
            SELECT a.amount_atoms-COALESCE(SUM(ps.amount_atoms),0)
            FROM allocations a JOIN blocks b ON b.hash=a.block_hash
            {funded_join}
            LEFT JOIN payout_sources ps ON ps.block_hash=a.block_hash AND ps.address=a.address
            WHERE a.address=? AND b.state='mature'
            GROUP BY a.block_hash,a.address
        """, (address,)).fetchall()
        return sum(row[0] for row in rows)

    def eligible_addresses(self, minimum_atoms, funded_only=False):
        if minimum_atoms <= 0:
            raise ValueError("invalid payout minimum")
        addresses = [row[0] for row in self.db.execute("""
            SELECT DISTINCT a.address FROM allocations a
            JOIN blocks b ON b.hash=a.block_hash WHERE b.state='mature'
            ORDER BY a.address
        """)]
        return [address for address in addresses
                if self.available_atoms(address, funded_only=funded_only) >= minimum_atoms]

    def unsettled_payout_addresses(self):
        return {row[0] for row in self.db.execute(
            "SELECT DISTINCT address FROM payouts WHERE state!='confirmed'")}

    def unsettled_payout_atoms(self):
        return self.db.execute(
            "SELECT COALESCE(SUM(amount_atoms),0) FROM payouts WHERE state!='confirmed'").fetchone()[0]

    def next_unswept_reward(self):
        return self.db.execute("""
            SELECT b.hash,b.height,c.coinbase_txid,b.reward_atoms
            FROM blocks b JOIN block_coinbases c ON c.block_hash=b.hash
            LEFT JOIN sweeps s ON s.coinbase_txid=c.coinbase_txid
            WHERE b.state='mature' AND s.id IS NULL
            ORDER BY b.height,b.hash LIMIT 1
        """).fetchone()

    def reserve_payout(self, address, minimum_atoms, maximum_atoms=None, funded_only=False):
        """Durably reserve mature rewards before a separate signer is invoked.

        An uncertain broadcast keeps its reservation. There is intentionally no
        automatic retry or cancellation path: the chain must be checked first.
        """
        if minimum_atoms <= 0 or maximum_atoms is not None and maximum_atoms < minimum_atoms:
            raise ValueError("invalid payout limits")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("""
                SELECT 1 FROM payout_sources ps JOIN blocks b ON b.hash=ps.block_hash
                WHERE b.state!='mature' LIMIT 1
            """).fetchone():
                raise RuntimeError("a paid or reserved block lost maturity; audit required")
            if self.db.execute("SELECT 1 FROM payouts WHERE address=? AND state!='confirmed' LIMIT 1",
                               (address,)).fetchone():
                raise RuntimeError("an earlier payout to this address requires reconciliation")
            funded_join = """JOIN block_coinbases c ON c.block_hash=a.block_hash
                JOIN sweeps s ON s.coinbase_txid=c.coinbase_txid AND s.state='confirmed'""" if funded_only else ""
            rows = self.db.execute(f"""
                SELECT a.block_hash,a.amount_atoms-COALESCE(SUM(ps.amount_atoms),0) AS available
                FROM allocations a JOIN blocks b ON b.hash=a.block_hash
                {funded_join}
                LEFT JOIN payout_sources ps ON ps.block_hash=a.block_hash AND ps.address=a.address
                WHERE a.address=? AND b.state='mature'
                GROUP BY a.block_hash,a.address
                HAVING available > 0
                ORDER BY b.height,a.block_hash
            """, (address,)).fetchall()
            remaining = maximum_atoms if maximum_atoms is not None else sum(row[1] for row in rows)
            sources = []
            for block_hash, available in rows:
                amount = min(available, remaining)
                if amount <= 0:
                    break
                sources.append((block_hash, amount))
                remaining -= amount
            total = sum(amount for _, amount in sources)
            if total < minimum_atoms:
                self.db.execute("ROLLBACK")
                return None
            payout_id = secrets.token_hex(16)
            self.db.execute("INSERT INTO payouts(id,address,amount_atoms,state,created_at) VALUES(?,?,?,'reserved',?)",
                            (payout_id, address, total, int(time.time())))
            self.db.executemany("INSERT INTO payout_sources(payout_id,block_hash,address,amount_atoms) VALUES(?,?,?,?)",
                                [(payout_id, block_hash, address, amount) for block_hash, amount in sources])
            self.db.execute("COMMIT")
            return {"id": payout_id, "address": address, "amount_atoms": total}
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def mark_payout_signed(self, payout_id, txid):
        if len(txid) != 64 or any(char not in "0123456789abcdefABCDEF" for char in txid):
            raise ValueError("invalid transaction ID")
        cursor = self.db.execute("UPDATE payouts SET state='signed',txid=?,signed_at=? WHERE id=? AND state='reserved'",
                                 (txid.lower(), int(time.time()), payout_id))
        if cursor.rowcount != 1:
            raise ValueError("payout is not reserved")

    def mark_payout_submitted(self, payout_id):
        cursor = self.db.execute("UPDATE payouts SET state='submitted',submitted_at=? WHERE id=? AND state='signed'",
                                 (int(time.time()), payout_id))
        if cursor.rowcount != 1:
            raise ValueError("payout is not signed")

    def mark_payout_confirmed(self, payout_id):
        cursor = self.db.execute("UPDATE payouts SET state='confirmed',confirmed_at=? WHERE id=? AND state='submitted'",
                                 (int(time.time()), payout_id))
        if cursor.rowcount != 1:
            raise ValueError("payout is not submitted")

    def payouts_to_reconcile(self):
        return self.db.execute("SELECT id,address,amount_atoms,state,txid FROM payouts WHERE state!='confirmed' ORDER BY created_at,id").fetchall()

    def reserve_sweep(self, coinbase_txid, output_index, amount_atoms):
        if not TXID.fullmatch(coinbase_txid) or output_index != 0 or amount_atoms <= 0:
            raise ValueError("invalid sweep input")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("SELECT 1 FROM sweeps WHERE coinbase_txid=? AND output_index=?",
                               (coinbase_txid.lower(), output_index)).fetchone():
                raise RuntimeError("this reward already has a sweep reservation")
            row = self.db.execute("""
                SELECT b.reward_atoms FROM block_coinbases c JOIN blocks b ON b.hash=c.block_hash
                WHERE c.coinbase_txid=? AND b.state='mature'
            """, (coinbase_txid.lower(),)).fetchone()
            if row is None or row[0] != amount_atoms:
                raise RuntimeError("sweep input is not a mature pool block reward")
            sweep_id = secrets.token_hex(16)
            self.db.execute("""
                INSERT INTO sweeps(id,coinbase_txid,output_index,amount_atoms,state,created_at)
                VALUES(?,?,?,?,'reserved',?)
            """, (sweep_id, coinbase_txid.lower(), output_index, amount_atoms, int(time.time())))
            self.db.execute("COMMIT")
            return sweep_id
        except Exception:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def mark_sweep_submitted(self, sweep_id, txid):
        if not TXID.fullmatch(txid):
            raise ValueError("invalid sweep transaction ID")
        cursor = self.db.execute("""
            UPDATE sweeps SET state='submitted',sweep_txid=?,submitted_at=?
            WHERE id=? AND state='reserved'
        """, (txid.lower(), int(time.time()), sweep_id))
        if cursor.rowcount != 1:
            raise ValueError("sweep is not reserved")

    def mark_sweep_confirmed(self, sweep_id):
        cursor = self.db.execute("""
            UPDATE sweeps SET state='confirmed',confirmed_at=?
            WHERE id=? AND state='submitted'
        """, (int(time.time()), sweep_id))
        if cursor.rowcount != 1:
            raise ValueError("sweep is not submitted")

    def sweeps_to_reconcile(self):
        return self.db.execute("""
            SELECT id,coinbase_txid,output_index,amount_atoms,state,sweep_txid
            FROM sweeps WHERE state!='confirmed' ORDER BY created_at,id
        """).fetchall()

    def state_value(self, key):
        row = self.db.execute("SELECT value FROM service_state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_state_value(self, key, value):
        self.db.execute("""
            INSERT INTO service_state(key,value) VALUES(?,?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
        """, (key, value))

    def block_allocations(self, block_hash):
        return dict(self.db.execute("SELECT address,amount_atoms FROM allocations WHERE block_hash=?", (block_hash,)).fetchall())

    def blocks_to_reconcile(self):
        return self.db.execute("SELECT hash,height FROM blocks ORDER BY height").fetchall()
