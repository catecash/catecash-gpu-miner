#!/usr/bin/env python3
"""Check that a Catecash node can supply mining work without exposing secrets."""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


NETWORKS = {"catecash-mainnet", "catecash-testnet", "catecash-devnet"}


class RPCError(RuntimeError):
    def __init__(self, method: str, error):
        self.code = error.get("code") if isinstance(error, dict) else None
        super().__init__(f"{method}: {error}")


def refresh_rpc_cookie(cookie_file: Path) -> bool:
    """Refresh an ignored local cookie using its adjacent SSH configuration."""
    config_file = cookie_file.with_suffix(".refresh.json")
    if not config_file.is_file():
        return False
    config = json.loads(config_file.read_text(encoding="utf-8"))
    host = config["ssh_host"]
    identity = Path(config["ssh_identity"])
    remote_cookie = config["remote_cookie"]
    if not (re.fullmatch(r"[a-zA-Z0-9_.-]+@[a-zA-Z0-9_.-]+", host)
            and identity.is_file() and remote_cookie.startswith("/")
            and "\n" not in remote_cookie):
        raise ValueError("invalid RPC cookie refresh configuration")
    command = ["/usr/bin/ssh", "-i", str(identity), "-o", "BatchMode=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
               host, "cat -- " + shlex.quote(remote_cookie)]
    result = subprocess.run(command, capture_output=True, timeout=15)
    cookie = result.stdout.strip()
    if result.returncode or b":" not in cookie or b"\n" in cookie:
        raise ConnectionError("could not refresh RPC authentication over SSH")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=cookie_file.parent, prefix=".rpc-cookie-",
                                         delete=False) as output:
            temporary = Path(output.name)
            os.chmod(temporary, 0o600)
            output.write(cookie + b"\n")
        os.replace(temporary, cookie_file)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print("RPC authentication refreshed", flush=True)
    return True


def rpc(url: str, cookie: Optional[Path], method: str, params: list):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(2):
        headers = {"Content-Type": "application/json"}
        if cookie is not None:
            user_password = cookie.read_text(encoding="utf-8").strip()
            if ":" not in user_password:
                raise ValueError("RPC cookie has no user:password separator")
            authorization = base64.b64encode(user_password.encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {authorization}"
        request = Request(url, payload, headers)
        try:
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
            break
        except HTTPError as error:
            if error.code != 401 or cookie is None or not cookie.with_suffix(".refresh.json").is_file():
                raise
            if attempt:
                raise ConnectionError("RPC authentication still unavailable; retrying") from error
            try:
                refresh_rpc_cookie(cookie)
            except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as refresh_error:
                raise ConnectionError("RPC authentication refresh failed; retrying") from refresh_error
    if result.get("error"):
        raise RPCError(method, result["error"])
    return result["result"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rpc-url", required=True)
    parser.add_argument("--cookie-file", type=Path)
    parser.add_argument("--network", required=True, choices=sorted(NETWORKS))
    parser.add_argument("--payout-address")
    args = parser.parse_args()

    url = urlparse(args.rpc_url)
    if url.scheme == "http" and url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("HTTP RPC must use loopback")
    if url.scheme not in {"http", "https"} or url.hostname is None:
        parser.error("RPC must use loopback HTTP or HTTPS")

    try:
        info = rpc(args.rpc_url, args.cookie_file, "getblockchaininfo", [])
        network = str(info.get("chain", "")).lower()
        if network != args.network:
            raise ValueError(f"unexpected network {network!r}; expected {args.network!r}")
        template = rpc(args.rpc_url, args.cookie_file, "getblocktemplate", [])
        if args.payout_address:
            from template_work import prepare_template
            template = prepare_template(template, args.payout_address, network)
        print(json.dumps({
            "network": network,
            "node_height": info.get("blocks"),
            "template_height": template.get("height"),
            "previous_block_hash": template.get("previousblockhash"),
            "target": template.get("target"),
            "transactions": len(template.get("transactions", [])),
        }, indent=2))
    except (OSError, ValueError, KeyError, RuntimeError, HTTPError, URLError) as error:
        print(f"preflight failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
