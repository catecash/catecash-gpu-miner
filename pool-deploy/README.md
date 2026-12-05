# Separate pool service on a miner host

The pool coordinator and signer run as separate containers **outside Zebra**.
They use the existing node's loopback RPC and a read-only RPC cookie mount.
The coordinator binds to `127.0.0.1:3085`; Caddy exposes only the HTTPS status,
job, and share routes at `https://pool.catecash.com`. The node image and code
are unchanged. On miner-1, the node configuration uses a dedicated pool
coinbase address and its prior payout rotation timer is disabled.

The public terms are 1% operator fee, 1 CATE minimum, daily payments after
240-block coinbase maturity and confirmed shielded sweep. The signer reserves
each sweep and payment before broadcasting. An uncertain result stops further
payments pending manual reconciliation. Recovery material is backed up in an
encrypted Mac vault and restricted files on the host. See
`miner-1-2026-12-01.md` for the deployment history.

## Prepare one host

1. Verify the existing node is synchronized and its RPC listens only on
   loopback. Confirm its network and coinbase payout address. The address given
   to the coordinator must equal the node's configured miner address.
2. On a build machine, run `pool-image/build.sh` and transfer the resulting
   image with `docker save` / `docker load`. The build script stages an explicit
   source allowlist. Never include the RPC cookie, wallet files, or ledger in
   the image or transfer archive.
3. Create a dedicated state directory on the host, owned by the numeric UID
   and GID that will run the pool container. That same identity must have read
   access to the existing RPC cookie. Mount the cookie directory from its
   existing host path so cookie rotation is visible; do not copy its contents
   into Compose, an environment variable, or a
   build context. Keep the host copy restricted to the service account.
4. Put nonsecret settings in a local, ignored `.env` beside this Compose file:

   ```text
   POOL_UID=999
   POOL_GID=988
   POOL_RPC_COOKIE_DIR=/absolute/host/path/to/cookie-directory
   POOL_STATE_DIR=/absolute/host/path/to/pool-state
   POOL_RPC_URL=http://127.0.0.1:34342
   POOL_NETWORK=catecash-mainnet
   POOL_OPERATOR_ADDRESS=PUBLIC_TRANSPARENT_ADDRESS
   POOL_PORT=3085
   ```

   Adjust the UID, GID, paths, RPC port, network, and public address to the inspected
   host. The sample values are not a runnable mainnet configuration.
5. From this directory run `docker compose config --quiet`, then
   `docker compose up -d`. Check `docker compose ps` and
   `curl --fail http://127.0.0.1:3085/v1/status` **on the host**. A healthy
   newly installed service reports `ready: false` and `payouts_enabled: false`
   until its separate signer is healthy and paid mode is explicitly enabled.
   Keep the public proxy closed during this preparation.

The coordinator has two separate ledgers within one database: proportional
and PPLNS. A second host can run another independent instance with its own
ledger and operator address. Independent instances are separate pools; their
shares and balances must not be merged by copying SQLite files. Use distinct
ports and state directories if running multiple instances on one host.

Build the separate signer with `signer/build.sh`. Mount its miner key and
shielded recovery wallet read-only from restricted host storage outside all
image build contexts. The wallet sender makes a short-lived working copy in
container tmpfs and rescans chain history between confirmed payments. Do not
mount either key into the coordinator or pass keys through environment
variables. Coinbase maturity and the shielded sweep mean rewards are held
temporarily before distribution.

## Operation

`GET /v1/status` reports mining intake and payout execution separately.
`ready: true` means the node, template, and durable liability ledger can
accept work. `liabilities_recorded: true` means accepted mainnet shares and
pool blocks are committed before they are acknowledged or submitted.
`payouts_enabled: false` means the signer is unavailable or has paused
execution; the client displays that payouts are delayed while mining intake
continues. The coordinator closes new work when the node or template cannot
be validated, the ledger cannot persist liabilities, or a paid source loses
maturity. An uncertain sweep or payout is quarantined by source and
recipient: its reservation remains durable and is never retried automatically.
The signer can select another recorded, mature coinbase by explicit input and
can pay a different recipient from confirmed, unreserved allocations. Before
an independent payment, it subtracts every unresolved payment and a fee margin
from the wallet's confirmed shielded balance. Insufficient liquidity delays
that payment; it never releases or reuses the uncertain allocation. Keep the
ledger and wallet recovery material for audit; never delete them to resolve
an uncertain payment. Use `podman stop catecash-pool` to close new work and
stop the signer separately if payments must pause.

### Manually recover an uncertain sweep

Stop the signer and keep the public pool closed. Back up the ledger, signer
heartbeat, and payment wallet to restricted host storage. Verify the reserved
coinbase output is canonical and unspent on every managed node, including each
node's mempool. Inspect the ledger and wallet history for a previous broadcast.

The signer image includes `pool_manual_recovery.py`. Give it the exact sweep ID,
coinbase transaction ID in RPC display order, output index, and amount in atoms,
plus the same paths and public addresses used by the signer. Its default mode
is a dry run: it checks the ledger, node, and an explicit-input preview from the
transfer binary. `--send --confirm-sweep-id ID` makes one broadcast attempt.
The command writes a fsynced, append-only audit record before broadcasting. A
second invocation cannot rebroadcast after an uncertain attempt; inspect the
recorded transaction or source output and reconcile manually instead. The
transfer binary's `--input` selector pins the exact UTXO at broadcast time.

After a receipt, verify the transaction on chain and in the shielded payment
wallet, then run `pool_reconcile.py` after ten confirmations. Start the signer
only when the ledger is consistent; verify its fresh heartbeat and the public
status and job routes before miners reconnect. Keep the old signer container and
restricted backups until the transfer and ledger checks are complete.

## Miner-1 deployment

Miner-1 uses Podman rather than Docker Compose. Its independent pool container
is named `catecash-pool` and runs as UID 999:GID 988 with host networking,
read-only root filesystem, dropped capabilities, a 512 MiB memory limit, and
loopback port 3085. The existing Zebra RPC is on `127.0.0.1:34332`; its cookie
directory is mounted read-only so a rotated cookie remains visible. The pool
state is `/var/lib/catecash-pool`, owned by the `catecash` account. Podman's
`unless-stopped` policy and the enabled `podman-restart.service` restore the
container after reboot. The node container and its configuration are separate.

The public website lists proportional and PPLNS plans at the same HTTPS
origin. The local status endpoint should report `ready: true` and
`payouts_enabled: true` while the signer is healthy. Port 3085 stays on
loopback and is never forwarded directly.

`Caddyfile` proxies only `GET /v1/status`, `GET /v1/job`, and
`POST /v1/share`; other routes return 404. The share route has a 4 KB body
limit. Keep Caddy certificate storage on a restricted persistent volume
outside its image build context.
