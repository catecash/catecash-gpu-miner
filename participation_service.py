#!/usr/bin/env python3
"""Opt-in proof-of-work collector. Publish only share routes through HTTPS."""

import argparse
import base64
from collections import deque
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
VERIFIER = ROOT / "pool-verifier/target/release/catecash-pool-verifier"
SHARE_TARGET = int("0fffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff", 16)
MAINNET_GENESIS = "050bf7476db81684aeb38337fc931bd8bc4480fde43fb0a14fef172f85c5c323"
HEX32 = re.compile(r"[0-9a-f]{32}\Z")


class Collector:
    def __init__(self, rpc_url, cookie_file, verifier):
        self.rpc_url, self.cookie_file, self.verifier = rpc_url, cookie_file, verifier
        self.lock = threading.Lock()
        self.challenges = {}
        self.workers = {}
        self.proofs = deque(maxlen=10000)
        self.proof_set = set()
        self.chain()

    def rpc(self, method, params=None):
        credentials = self.cookie_file.read_bytes().strip()
        request = Request(self.rpc_url, json.dumps({"jsonrpc": "2.0", "id": 1,
            "method": method, "params": params or []}).encode(), {
            "Content-Type": "application/json",
            "Authorization": "Basic " + base64.b64encode(credentials).decode()})
        with urlopen(request, timeout=5) as response:
            result = json.load(response)
        if result.get("error"):
            raise RuntimeError(str(result["error"])[:120])
        return result["result"]

    def chain(self):
        info = self.rpc("getblockchaininfo")
        if info.get("chain") != "catecash-mainnet" or self.rpc("getblockhash", [0]) != MAINNET_GENESIS:
            raise RuntimeError("collector RPC is not Catecash mainnet")
        return info

    def challenge(self):
        template = self.rpc("getblocktemplate")
        if int(template["target"], 16) > SHARE_TARGET:
            raise RuntimeError("network target exceeds share target")
        now = time.time()
        challenge_id = secrets.token_hex(16)
        data = {"challenge_id": challenge_id, "network": "catecash-mainnet",
            "nonce_prefix": secrets.token_hex(4), "share_target": f"{SHARE_TARGET:064x}",
            "previousblockhash": template["previousblockhash"], "bits": template["bits"],
            "issued_at": now, "expires_at": now + 90}
        with self.lock:
            self.challenges = {k: v for k, v in self.challenges.items() if v["expires_at"] > now}
            self.challenges[challenge_id] = data
        return data

    def submit(self, data):
        worker = data.get("worker_id")
        challenge_id = data.get("challenge_id")
        if not isinstance(worker, str) or not HEX32.fullmatch(worker) or not isinstance(challenge_id, str):
            raise ValueError("invalid worker or challenge ID")
        try:
            header = bytes.fromhex(data["header"])
            nonce = bytes.fromhex(data["nonce"])
            solution = bytes.fromhex(data["solution"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("invalid proof encoding") from None
        if len(header) != 108 or len(nonce) != 32 or len(solution) != 1347 or solution[:3] != b"\xfd\x40\x05":
            raise ValueError("invalid proof length")
        now = time.time()
        with self.lock:
            challenge = self.challenges.get(challenge_id)
        if not challenge or challenge["expires_at"] <= now:
            raise ValueError("challenge expired")
        if not nonce.startswith(bytes.fromhex(challenge["nonce_prefix"])):
            raise ValueError("nonce does not match challenge")
        if header[4:36] != bytes.fromhex(challenge["previousblockhash"])[::-1] or \
                header[104:108] != bytes.fromhex(challenge["bits"])[::-1]:
            raise ValueError("proof is for another chain tip or difficulty")
        header_time = int.from_bytes(header[100:104], "little")
        if not challenge["issued_at"] - 120 <= header_time <= now + 120:
            raise ValueError("proof timestamp is outside challenge window")
        tip = self.rpc("getblockchaininfo")["bestblockhash"]
        if tip != challenge["previousblockhash"]:
            raise ValueError("proof is for an old chain tip")
        digest = hashlib.sha256(hashlib.sha256(header + nonce + solution).digest()).digest()
        if int.from_bytes(digest, "little") > SHARE_TARGET:
            raise ValueError("proof is above share target")
        proof = hashlib.sha256(header + nonce + solution).hexdigest()
        with self.lock:
            if proof in self.proof_set:
                raise ValueError("duplicate proof")
        verified = subprocess.run([str(self.verifier), header.hex(), nonce.hex(),
            solution[3:].hex()], capture_output=True, timeout=5, check=False)
        if verified.returncode:
            raise ValueError("invalid Equihash solution")
        with self.lock:
            if proof in self.proof_set:
                raise ValueError("duplicate proof")
            if len(self.proofs) == self.proofs.maxlen:
                self.proof_set.discard(self.proofs[0])
            self.proofs.append(proof)
            self.proof_set.add(proof)
            entry = self.workers.setdefault(worker, {"worker": worker[:12], "last_verified": 0,
                "verified_shares": 0})
            entry["last_verified"] = now
            entry["verified_shares"] += 1
        return {"accepted": True}

    def status(self):
        cutoff = time.time() - 300
        with self.lock:
            self.workers = {k: v for k, v in self.workers.items() if v["last_verified"] >= cutoff}
            workers = sorted((dict(v) for v in self.workers.values()),
                key=lambda v: -v["last_verified"])
        return {"network": "catecash-mainnet", "window_seconds": 300,
            "active_workers": len(workers), "workers": workers,
            "checked_at": time.time()}


class Handler(BaseHTTPRequestHandler):
    def respond(self, code, value):
        body = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            if self.path == "/v1/challenge":
                self.respond(200, self.server.collector.challenge())
            elif self.path == "/v1/status":
                self.respond(200, self.server.collector.status())
            else:
                self.respond(404, {"error": "not found"})
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            self.respond(503, {"error": str(error)[:160]})

    def do_POST(self):
        if self.path != "/v1/share":
            self.respond(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4000:
                raise ValueError("invalid body length")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("body must be an object")
            self.respond(200, self.server.collector.submit(data))
        except (ValueError, TypeError, KeyError) as error:
            self.respond(400, {"error": str(error)[:160]})
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            self.respond(503, {"error": str(error)[:160]})

    def log_message(self, format, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc-url", default="http://127.0.0.1:34332/")
    parser.add_argument("--cookie-file", type=Path, required=True)
    parser.add_argument("--verifier", type=Path, default=VERIFIER)
    parser.add_argument("--port", type=int, default=8768)
    args = parser.parse_args()
    if not args.verifier.is_file():
        parser.error("Equihash verifier is missing; build pool-verifier first")
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.collector = Collector(args.rpc_url, args.cookie_file, args.verifier)
    print(f"Participation collector on 127.0.0.1:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
