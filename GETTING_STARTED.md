# Getting started

This guide builds the Apple Silicon GPU miner from source and connects it to a
Catecash Zebra node that provides `getblocktemplate` and `submitblock` RPCs.
Use a synced node on the network you select. Mining uses a transparent P2PKH
address whose private key you control; the miner never needs that key.

## Requirements

- Apple Silicon Mac with an OpenCL-capable GPU and macOS 13 or later.
- Xcode Command Line Tools (`xcode-select --install`) and Python 3.9 or later.
- A reachable, synced Catecash Zebra node and its RPC cookie file. Plain HTTP
  RPC is accepted only on loopback; use HTTPS for a remote endpoint.

## 1. Build and check the GPU

```sh
git clone https://github.com/catecash/catecash-gpu-miner.git
cd catecash-gpu-miner
make
make devices
python3 tests/smoke_solo.py --node-payout
```

`make devices` should list your Apple GPU. The smoke test uses a mock RPC
server and does not submit a block to a live node. To build the native app,
run `mac-app/build.sh`, then open `dist/Catecash Miner.app`.

## 2. Connect to your node

Set **your own transparent P2PKH address** for the selected network in the
node's `mining.miner_address` config. Replace the RPC URL and cookie path below
with your node's values.
For the optional local devnet Compose setup, see the README's
[local node section](README.md#local-devnet-node-on-the-mac).

```sh
python3 preflight.py \
  --rpc-url http://127.0.0.1:34342 \
  --cookie-file local-node/rpc/.cookie \
  --network catecash-devnet
```

Preflight checks the node's network and block template. It prints public chain
data, not the RPC cookie. A unified `cate1…` address cannot be used directly
for coinbase; use a transparent receiver that you control.

## 3. Mine

In the app, enter the same RPC URL, network, and cookie path. Leave the payout
override blank to use the address configured on your node.
Click **Test RPC**, then **Start Mining**. **Stop** or closing the window stops
the solver. The GPU duty cycle slider defaults to 50%; lower it to 10% for
more idle time between mining bursts. This limits average activity, while a
single burst may briefly use the full GPU.

For public mainnet Pool mode, select **Pool** and **Mainnet**, enter
`https://pool.catecash.com`, your own mainnet transparent payout address, a
worker name, and either **Proportional** or **PPLNS**. Leave the RPC URL and
cookie fields empty; they are for Solo mode. Check the live status and payout
terms at [catecash.com/pool](https://catecash.com/pool/), click **Test Pool**,
then **Start Mining** only if the pool reports ready with payouts enabled.
The pool implements the protocol in [POOL_PLAN.md](POOL_PLAN.md).
The local mock in `tests/smoke_pool.py` verifies the Mac client flow but does
not validate Equihash or make payments; it must not be used as a public pool.

For the command line:

```sh
python3 solo.py \
  --rpc-url http://127.0.0.1:34342 \
  --cookie-file local-node/rpc/.cookie \
  --network catecash-devnet \
  --max-blocks 1
```

Remove `--max-blocks 1` to run continuously; press Ctrl-C to stop. Use
`--device N` to choose a GPU listed by `make devices`. An accepted block is
reported with its height and hash. The node makes the final consensus decision.
The CLI defaults to `--intensity 50`; pass `--intensity 20` for a lower average
GPU duty cycle or `--intensity 100` for continuous work.

To override the node's payout in the app or CLI, build the Rust template helper
with Rust 1.89+ and a compatible sibling `../catecash-zebra` source checkout.
See [Build and verify](README.md#build-and-verify). Then enter your own P2PKH
address in the app or pass `--payout-address YOUR_CATECASH_TRANSPARENT_ADDRESS`
to both commands. The override is unavailable without that helper.

## Keep credentials local

Keep RPC cookies, wallet keys, local node state, and built binaries out of the
repository. The included `.gitignore` excludes the standard local paths. Do
not put credentials in an RPC URL or in a Compose file. The local Compose
examples bind RPC to `127.0.0.1` on the host.
