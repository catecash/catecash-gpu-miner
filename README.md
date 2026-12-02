# Catecash GPU Miner for macOS

[Get started with Codex](CODEX.md): installation, credentials, launch, and monitoring.

Native macOS app for Catecash mining on Apple Silicon. Solo mode uses the Mac's
GPU through OpenCL to solve Equihash (200,9), obtains work from Catecash Zebra's
`getblocktemplate`, checks candidate blocks with proposal mode, and sends them
with `submitblock`. Pool mode connects to the public Catecash mainnet pool at
`https://pool.catecash.com`. The miner lives outside the Zebra repository.

Solo mining can optionally report verified work to the network monitor. In the
Mac app, enable **Share verified work with network monitor** and enter the
collector's HTTPS origin; the CLI equivalent is `--participation-url URL`.
The miner keeps a random pseudonymous worker ID in a private local file and
submits low-difficulty Equihash samples. It still checks the original network
target and submits real blocks to its own node with the same payout template.
The opt-in protocol sends no RPC cookie, wallet key, or payout address. If the
collector is unreachable, solo block mining continues. The reported worker
count is a count of active participating installations, never all miners or
people. The collector implementation is `participation_service.py`; the local
monitor UI is in `../../network-stats/`.

Apple still supports GPU OpenCL on Apple Silicon, although [the API is
deprecated](https://developer.apple.com/documentation/Apple-Silicon/porting-your-macos-apps-to-apple-silicon).
This backend uses Marc Bevand's [SILENTARMY](https://github.com/mbevand/silentarmy)
Equihash solver at commit `c6a9ca85a81708589c904d2cbf3c665cd7ce5fa0`,
adapted to build on macOS ARM64. The upstream solver's MIT license is in
`LICENSE.upstream`.

**[Getting started](GETTING_STARTED.md)** covers the build, node connection,
first RPC check, and mining commands. This repository contains source code;
generated app bundles, solver binaries, local node state, and RPC credentials
are excluded.

**[Pool plan](POOL_PLAN.md)** describes the Pool mode and reward rules.
The public endpoint, connection settings, and live availability are at
[catecash.com/pool](https://catecash.com/pool/). The included mock pool is
only for local testing and never pays miners. `pool_server.py` binds to
loopback, stays closed by default, and refuses unpaid mainnet development mining.
The Rust verifier in `pool-verifier/` checks submitted Equihash solutions.
`pool_accounting.py` records separate proportional and PPLNS share rounds in
SQLite and calculates exact reward allocations after a candidate block. These
are liabilities until a mature recorded coinbase is swept and its miner payment
is confirmed. `pool_daemon.py` reconciles the chain, invokes a separate signer
container on the pool host, and pauses on uncertain transactions.
`pool-image/build.sh` builds a container from an explicit source allowlist,
keeping local RPC cookies, wallet files, and ledger data out of the image
build context. The public service runs separately from Zebra on miner-1.
For a local development coordinator on devnet or testnet, the CLI accepts
`--allow-unpaid-development` only with a loopback pool URL. The Mac app never
sets this flag.
The Mac app has a separate pool operator wallet setup. It verifies that an
imported compressed WIF derives the entered pool receiving address, then stores
the WIF in this Mac's Keychain with device-only, unlocked access. The wallet
helper receives WIF over stdin, and neither the pool server nor app settings
receive it. Public pool signing happens on the pool host, not on miners' Macs.

## Build and verify

Requires Xcode Command Line Tools (or Xcode), Python 3.9+, and macOS with an
OpenCL-capable Apple GPU. Building the native app's operator wallet helper also
requires Rust and Cargo. No Python packages or wallet keys are required.

```sh
make
make devices
python3 tests/smoke_solo.py --node-payout
python3 tests/smoke_pool.py
python3 -m unittest discover -s tests -p 'test_pool_*.py'
mac-app/build.sh
```

`make devices` should show the Apple GPU as device 0. The smoke test runs the
GPU solver against a local mock RPC server, assembles a block, and exercises
proposal and submit calls. It does not change a real chain.

The default path uses the payout address configured on your Zebra node. To
override that payout in the miner, place a compatible Catecash Zebra checkout
at `../catecash-zebra`. This optional path also requires Rust 1.89+:

```sh
cargo build --locked --manifest-path template-helper/Cargo.toml
cp template-helper/target/debug/catecash-template-helper .
python3 tests/smoke_solo.py
mac-app/build.sh
```

The Rust helper needs the local `zebra-chain` and `vendor/zcash_*` crates from
that checkout.

Open the locally built `dist/Catecash Miner.app` to enter the RPC URL, network,
and optional RPC cookie file. Leave the payout override blank to use the node's
configured mining address. **Test RPC** checks the connection and block
template. **Start Mining** and **Stop** control the GPU
process. The GPU duty cycle slider defaults to 50% and can be set from 10% to
100%. The solver rests between completed GPU work units to reduce average GPU
activity. A mining burst can still reach full GPU usage; Apple GPUs do not
expose a way to reserve a fixed fraction of GPU cores for this app.
Closing the window stops mining. Settings contain only the public wallet
address, endpoint, and cookie file path, never the cookie contents.

For an RPC reached through an SSH tunnel, keep the cookie in a private local
directory outside macOS-protected Desktop folders, such as
`~/Library/Application Support/Catecash Miner/rpc/` (directory mode `700`,
cookie mode `600`). An adjacent file named like `miner3-rpc.refresh.json` can
provide `ssh_host`, `ssh_identity`, and `remote_cookie` for the corresponding
`miner3-rpc.cookie`. When Zebra rotates its cookie and returns HTTP 401, both
**Test RPC** and solo mining fetch the current cookie over SSH without printing
it. The SSH tunnel itself must stay running. A transient RPC reset or Zebra
sync error pauses stale GPU work and retries instead of stopping the app.

To rebuild after changing code, run `mac-app/build.sh`. For distribution,
sign the bundle with your own Developer ID Application identity and notarize it.
`mac-app/sign.sh 'Developer ID Application: YOUR IDENTITY'` signs a built bundle.

## Mine a Catecash node

The node must be synchronized and expose Zebra's standard `getblocktemplate`,
proposal, and `submitblock` RPCs. Configure a Catecash transparent P2PKH mining
address you control on the node. With the optional helper, entering an override
in the app makes the miner rewrite the first coinbase output locally and
recalculate transaction and block commitments before mining. Keep your wallet's
private key in separate local storage.

## Local devnet node on the Mac

The `local-node/` Compose file runs Catecash Zebra in Docker. Its RPC is
published only on `127.0.0.1:34342`, requires the local cookie, and does not
use the hosted node's RPC. It connects to a devnet peer over the normal P2P
protocol and verifies its own chain state. No new Zebra RPC methods are enabled.

Place a compatible Linux ARM64 `zebrad` binary at `local-node/image/zebrad`
before the first build. This Mac's local image was built from the existing
non-mining node binary on the user's hosted machine; its SHA-256 is
`9ebd25613f3f96553ebcd1fc053463200c04eefc48d8dd43e9ad276460143a67`.
The binary is ignored by Git and never receives RPC credentials in the image.
The container runs as this Mac's user (UID 501, GID 20). The node state and
cookie remain in ignored local directories.

Copy `local-node/zebrad.toml.example` to `local-node/zebrad.toml`, then set
`mining.miner_address` to your own devnet transparent P2PKH address before
starting the node. The local config is ignored by Git.

```sh
docker compose -f local-node/compose.yaml up --build -d
docker compose -f local-node/compose.yaml logs -f node
```

Wait for the node to reach the chain tip. The app uses
`local-node/rpc/.cookie` and `http://127.0.0.1:34342`.

```sh
python3 preflight.py --rpc-url http://127.0.0.1:34342 \
  --cookie-file local-node/rpc/.cookie --network catecash-devnet
python3 solo.py --rpc-url http://127.0.0.1:34342 \
  --cookie-file local-node/rpc/.cookie --network catecash-devnet \
  --max-blocks 1
```

The cookie and state directories are ignored by Git. RPC uses loopback HTTP.
Use `--device N` to select a GPU. Omit `--max-blocks 1` to mine continuously;
Ctrl-C stops the solver.

The miner refreshes work every two seconds, validates the node's network name,
uses the template's transactions and a locally updated coinbase, verifies the block
hash against the target, and checks the block proposal before submission.
The node performs final consensus validation. On November 25, 2026, an
isolated two-node devnet run accepted a height-one block mined by the M2 Ultra;
the second node synchronized to the same height. The test used temporary chain
state and a test payout address with no known private key.

## Local Catecash mainnet candidate

`local-mainnet/` runs a separate local node on `127.0.0.1:34332`, with its own
chain state and RPC cookie. Its binary must match the active mainnet consensus
rules. The height-25,250 NU7 difficulty rollout uses the ARM64 binary with
SHA-256 `977d461705173ef93b26a2aa69993dc41d71f4bbbfc092e8a7985bcb1e01f806`.
The earlier binary, SHA-256
`742d7f0a484dd0514bec52fd7970da82592d6e1642395fcbc88a32d971e80f6e`,
must not mine at or above height 25,250.
The binary is ignored by Git and the cookie is never included in the image.
The node's genesis must be
`050bf7476db81684aeb38337fc931bd8bc4480fde43fb0a14fef172f85c5c323`.
This is the project's private mainnet **candidate** chain, not a public release.
Copy `local-mainnet/zebrad.toml.example` to `local-mainnet/zebrad.toml` and
set `mining.miner_address` to your own mainnet transparent P2PKH address before
starting the node.

```sh
docker compose -f local-mainnet/compose.yaml up --build -d
python3 preflight.py --rpc-url http://127.0.0.1:34332 \
  --cookie-file local-mainnet/rpc/.cookie --network catecash-mainnet
```

The miner requires a transparent P2PKH address for coinbase payouts. A unified
`cate1…` address cannot be entered directly; if it contains a transparent
receiver, enter that receiver instead. The unified address provided for this
test had none. The operator supplied a `Ca…` receiver
with the same 20-byte key hash as the Devnet address. On November 25, 2026,
the local node accepted one GPU-mined candidate block at height 6,036 paying
that receiver; the block later had three local confirmations.
