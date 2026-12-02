#!/usr/bin/env python3
"""Mine Catecash blocks on the local Apple GPU using a Zebra block template."""

import argparse
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from preflight import NETWORKS, RPCError, rpc
from template_work import prepare_template


SOLUTION_LINE = re.compile(r"^sol: (\S+) ([0-9a-fA-F]{8}) ([0-9a-fA-F]{64}) (fd4005[0-9a-fA-F]{2688})$")
STATUS_LINE = re.compile(r"^status: (\d+) (\d+)$")
SHARE_LINE = re.compile(r"^sol: (\S+) ([0-9a-fA-F]{8}) ([0-9a-fA-F]{56}) (fd4005[0-9a-fA-F]{2688})$")
TELEMETRY = Path.home() / "Library/Application Support/Catecash Miner/mining-telemetry.json"
WORKER_FILE = Path.home() / "Library/Application Support/Catecash Miner/participation-worker.json"


def write_telemetry(payload: dict) -> None:
    """Publish public mining counters to a private, local file."""
    TELEMETRY.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = TELEMETRY.with_suffix(".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump(payload, output)
    os.replace(temporary, TELEMETRY)


def compact_size(value: int) -> bytes:
    if value < 0:
        raise ValueError("negative transaction count")
    if value < 253:
        return bytes([value])
    if value <= 0xFFFF:
        return b"\xfd" + value.to_bytes(2, "little")
    if value <= 0xFFFFFFFF:
        return b"\xfe" + value.to_bytes(4, "little")
    return b"\xff" + value.to_bytes(8, "little")


def header_prefix(template: dict) -> bytes:
    roots = template["defaultroots"]
    version = int(template["version"]).to_bytes(4, "little")
    prev = bytes.fromhex(template["previousblockhash"])[::-1]
    merkle = bytes.fromhex(roots["merkleroot"])[::-1]
    commitment = bytes.fromhex(template["blockcommitmentshash"])[::-1]
    timestamp = int(template["curtime"]).to_bytes(4, "little")
    bits = bytes.fromhex(template["bits"])[::-1]
    header = version + prev + merkle + commitment + timestamp + bits
    if len(header) != 108:
        raise ValueError("invalid block template header fields")
    if not int(template["mintime"]) <= int(template["curtime"]) <= int(template["maxtime"]):
        raise ValueError("template time outside allowed range")
    return header


def mining_job(template: dict, job_id: str, share_target=None, nonce_prefix="") -> bytes:
    target = bytes.fromhex(share_target or template["target"])[::-1]
    if len(target) != 32:
        raise ValueError("invalid target length")
    return f"{target.hex()} {job_id} {header_prefix(template).hex()} {nonce_prefix}\n".encode("ascii")


def participation_request(base, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    request = Request(base + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=3) as response:
        return json.load(response)


def worker_id():
    try:
        value = json.loads(WORKER_FILE.read_text())["worker_id"]
        if re.fullmatch(r"[0-9a-f]{32}", value):
            return value
        raise ValueError("invalid private participation worker file")
    except FileNotFoundError:
        pass
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ValueError("cannot read private participation worker file") from error
    import secrets
    value = secrets.token_hex(16)
    WORKER_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(WORKER_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump({"worker_id": value}, output)
    return value


def solved_block(template: dict, nonce: bytes, encoded_solution: bytes) -> bytes:
    if len(nonce) != 32 or len(encoded_solution) != 1347 or encoded_solution[:3] != b"\xfd\x40\x05":
        raise ValueError("invalid solver output")
    transactions = [bytes.fromhex(template["coinbasetxn"]["data"])]
    transactions.extend(bytes.fromhex(tx["data"]) for tx in template["transactions"])
    return (header_prefix(template) + nonce + encoded_solution +
            compact_size(len(transactions)) + b"".join(transactions))


def double_sha256(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()


def retryable_rpc_error(error: Exception) -> bool:
    """Retry transport loss and Zebra's temporary sync gate, not bad credentials."""
    if isinstance(error, RPCError):
        return error.code == -10
    return isinstance(error, OSError) and not isinstance(
        error, (HTTPError, FileNotFoundError, PermissionError))


def run(args: argparse.Namespace) -> int:
    while True:
        try:
            info = rpc(args.rpc_url, args.cookie_file, "getblockchaininfo", [])
            break
        except (OSError, RPCError) as error:
            if not retryable_rpc_error(error):
                raise
            print("RPC unavailable at startup; retrying", flush=True)
            time.sleep(max(2.0, args.poll_seconds))
    network = str(info.get("chain", "")).lower()
    if network != args.network:
        raise ValueError(f"node is on {network!r}, expected {args.network!r}")
    participating = bool(args.participation_url)
    identity = worker_id() if participating else None
    challenge = None
    last_share_sent = 0.0
    next_challenge = 0.0
    challenge_future = None
    share_future = None
    participation_pool = ThreadPoolExecutor(max_workers=2) if participating else None

    binary = Path(__file__).resolve().parent / "sa-solver"
    if not binary.is_file():
        raise FileNotFoundError("sa-solver is missing; run make first")
    proc = subprocess.Popen([str(binary), "--mining", "--use", str(args.device),
                             "--duty-cycle", str(args.intensity)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, bufsize=0)
    try:
        banner = proc.stdout.readline().decode("ascii", errors="replace").strip()
        if banner != "SILENTARMY mining mode ready":
            raise RuntimeError(f"GPU solver did not start: {banner}")
        selector = selectors.DefaultSelector()
        selector.register(proc.stdout, selectors.EVENT_READ)
        current = None
        job_id = 0
        next_poll = 0.0
        accepted = 0
        samples = deque()
        waiting_reason = None
        pending = None

        def pause_work(reason: str) -> None:
            nonlocal current, waiting_reason
            if current is not None:
                proc.stdin.write(b"pause\n")
                proc.stdin.flush()
                current = None
            if waiting_reason != reason:
                print(reason, flush=True)
            waiting_reason = reason

        print(f"Mining {network} on GPU device {args.device} at {args.intensity}% average GPU duty cycle", flush=True)
        while True:
            if proc.poll() is not None:
                raise RuntimeError(f"GPU solver exited with status {proc.returncode}")
            if time.monotonic() >= next_poll:
                if pending is not None:
                    try:
                        if pending["stage"] == "proposal":
                            proposal = rpc(args.rpc_url, args.cookie_file, "getblocktemplate",
                                           [{"mode": "proposal", "data": pending["block"].hex()}])
                            if proposal is not None:
                                print(f"Node rejected block proposal: {proposal}", file=sys.stderr, flush=True)
                                pending = None
                            else:
                                pending["stage"] = "submit"
                        if pending is not None:
                            result = rpc(args.rpc_url, args.cookie_file, "submitblock",
                                         [pending["block"].hex()])
                            accepted_block = result is None
                            if not accepted_block:
                                # A reset after submission can hide the success reply. A
                                # duplicate response is success only if this is the active block.
                                try:
                                    accepted_block = (rpc(args.rpc_url, args.cookie_file,
                                                          "getblockhash", [pending["height"]])
                                                      == pending["hash"])
                                except RPCError:
                                    pass
                            if accepted_block:
                                accepted += 1
                                print(f"Accepted block at height {pending['height']}: {pending['hash']}", flush=True)
                                if args.max_blocks and accepted >= args.max_blocks:
                                    return 0
                            else:
                                print(f"Node rejected block: {result}", file=sys.stderr, flush=True)
                            pending = None
                        next_poll = 0.0
                    except (OSError, RPCError) as error:
                        if not retryable_rpc_error(error):
                            raise
                        pause_work("RPC interrupted; retrying block submission")
                        next_poll = time.monotonic() + max(2.0, args.poll_seconds)
                    continue
                try:
                    template = rpc(args.rpc_url, args.cookie_file, "getblocktemplate", [])
                except (OSError, RPCError) as error:
                    if not retryable_rpc_error(error):
                        raise
                    pause_work("Waiting for Zebra to finish syncing before mining"
                               if isinstance(error, RPCError) else
                               "RPC connection interrupted; retrying")
                    next_poll = time.monotonic() + max(2.0, args.poll_seconds)
                    continue
                if waiting_reason:
                    print("Zebra is ready; starting GPU work" if "syncing" in waiting_reason
                          else "RPC reconnected; starting GPU work", flush=True)
                    waiting_reason = None
                if args.payout_address:
                    template = prepare_template(template, args.payout_address, network)
                if challenge and challenge["previousblockhash"] != template["previousblockhash"]:
                    challenge = None
                    next_challenge = 0.0
                if challenge_future is not None and challenge_future.done():
                    try:
                        candidate = challenge_future.result()
                        if candidate.get("network") != network or candidate.get("previousblockhash") != template["previousblockhash"]:
                            raise ValueError("participation collector is on a different tip")
                        if not re.fullmatch(r"[0-9a-f]{8}", candidate["nonce_prefix"]):
                            raise ValueError("invalid participation nonce prefix")
                        if not re.fullmatch(r"[0-9a-f]{64}", candidate["share_target"]):
                            raise ValueError("invalid participation share target")
                        challenge = candidate
                        next_challenge = time.monotonic() + 45
                    except (OSError, ValueError, KeyError, TimeoutError) as error:
                        challenge = None
                        next_challenge = time.monotonic() + 10
                        print(f"Participation unavailable: {error}", file=sys.stderr, flush=True)
                    challenge_future = None
                if participating and challenge_future is None and time.monotonic() >= next_challenge:
                    challenge_future = participation_pool.submit(
                        participation_request, args.participation_url, "/v1/challenge")
                    next_challenge = time.monotonic() + 10
                fingerprint = (template["height"], template["previousblockhash"],
                               template["curtime"], template["bits"],
                               template["defaultroots"]["merkleroot"],
                               template["blockcommitmentshash"],
                               challenge["challenge_id"] if challenge else None)
                if current is None or fingerprint != current[0]:
                    job_id += 1
                    proc.stdin.write(mining_job(template, str(job_id),
                        challenge["share_target"] if challenge else None,
                        challenge["nonce_prefix"] if challenge else ""))
                    proc.stdin.flush()
                    current = (fingerprint, template, str(job_id), challenge)
                    print(f"Working on height {template['height']} (job {job_id})", flush=True)
                next_poll = time.monotonic() + args.poll_seconds
            ready = selector.select(timeout=min(0.1, max(0.0, next_poll - time.monotonic())))
            if not ready:
                continue
            line = proc.stdout.readline().decode("ascii", errors="replace").strip()
            if not line:
                continue
            match = (SHARE_LINE if current and current[3] else SOLUTION_LINE).fullmatch(line)
            if not match:
                status = STATUS_LINE.fullmatch(line)
                if status and network == "catecash-mainnet":
                    now = time.monotonic()
                    samples.append((now, int(status.group(1))))
                    while len(samples) > 2 and now - samples[0][0] > 10:
                        samples.popleft()
                    if len(samples) >= 2 and now > samples[0][0]:
                        rate = max(0.0, (samples[-1][1] - samples[0][1]) /
                                   (samples[-1][0] - samples[0][0]))
                        try:
                            write_telemetry({"network": network, "pid": os.getpid(),
                                             "updated_at": time.time(), "solps": rate,
                                             "payout_address": args.payout_address})
                        except OSError:
                            pass  # Mining must continue if local telemetry is unavailable.
                if args.verbose and not line.startswith("status:"):
                    print(f"solver: {line}")
                continue
            found_id, found_time, nonce_hex, solution_hex = match.groups()
            if current is None or found_id != current[2]:
                continue
            template = current[1]
            if found_time.lower() != int(template["curtime"]).to_bytes(4, "little").hex():
                continue
            active_challenge = current[3]
            nonce = bytes.fromhex((active_challenge["nonce_prefix"] if active_challenge else "") + nonce_hex)
            encoded_solution = bytes.fromhex(solution_hex)
            block_hash = double_sha256(header_prefix(template) + nonce + encoded_solution)
            target = bytes.fromhex(template["target"])[::-1]
            if int.from_bytes(block_hash, "little") > int.from_bytes(target, "little"):
                if not active_challenge:
                    raise RuntimeError("GPU solver emitted a hash above target")
                if time.monotonic() - last_share_sent >= 15 and (share_future is None or share_future.done()):
                    if share_future is not None:
                        try:
                            if share_future.result().get("accepted") is not True:
                                raise ValueError("collector did not accept the share")
                        except (OSError, ValueError, TimeoutError) as error:
                            print(f"Participation share not recorded: {error}", file=sys.stderr, flush=True)
                    last_share_sent = time.monotonic()
                    share_future = participation_pool.submit(participation_request,
                        args.participation_url, "/v1/share", {
                        "worker_id": identity, "challenge_id": active_challenge["challenge_id"],
                        "header": header_prefix(template).hex(), "nonce": nonce.hex(),
                        "solution": solution_hex})
                continue
            pending = {"stage": "proposal", "block": solved_block(template, nonce, encoded_solution),
                       "height": template["height"], "hash": block_hash[::-1].hex()}
            next_poll = 0.0
    finally:
        if participation_pool is not None:
            participation_pool.shutdown(wait=False, cancel_futures=True)
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc-url", required=True)
    parser.add_argument("--cookie-file", type=Path)
    parser.add_argument("--network", required=True, choices=sorted(NETWORKS))
    parser.add_argument("--payout-address", help="transparent Catecash P2PKH mining address")
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--intensity", type=int, default=50, help="average GPU duty cycle, 10 to 100 percent (default: 50)")
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--max-blocks", type=int, default=0, help="stop after N accepted blocks (0 means continuous)")
    parser.add_argument("--participation-url", help="opt in to verified work reporting over HTTPS")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    url = urlparse(args.rpc_url)
    if (url.scheme == "http" and url.hostname not in {"127.0.0.1", "localhost", "::1"}) or url.scheme not in {"http", "https"} or url.hostname is None:
        parser.error("RPC must use loopback HTTP or HTTPS")
    if args.poll_seconds <= 0 or args.max_blocks < 0 or args.device < 0 or not 10 <= args.intensity <= 100:
        parser.error("device and max-blocks must be nonnegative; poll-seconds positive; intensity 10 to 100")
    if args.participation_url:
        participating = urlparse(args.participation_url)
        if participating.scheme != "https" and not (participating.scheme == "http" and participating.hostname in {"127.0.0.1", "localhost", "::1"}):
            parser.error("participation collector must use HTTPS or loopback HTTP")
        args.participation_url = args.participation_url.rstrip("/")
    try:
        return run(args)
    except KeyboardInterrupt:
        print("Stopped", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError, RuntimeError, json.JSONDecodeError) as error:
        print(f"miner failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
