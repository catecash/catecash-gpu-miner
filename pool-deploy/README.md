# Separate pool service on a miner host

This Compose project runs the pool coordinator **outside Zebra**. It uses the
existing node's loopback RPC and a read-only mount of its RPC cookie directory. It does
not change the node image, configuration, or process. The service binds only to
`127.0.0.1` and remains closed to jobs and shares. It is a deployment rehearsal,
not a public or paying pool.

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
   closed service reports `ready: false` and `payouts_enabled: false`.
   `GET /v1/job` must refuse work. No public port or reverse proxy should
   point to this container.

The coordinator has two separate ledgers within one database: proportional
and PPLNS. A second host can run another independent instance with its own
ledger and operator address. Independent instances are separate pools; their
shares and balances must not be merged by copying SQLite files. Use distinct
ports and state directories if running multiple instances on one host.

The future signer will run as a separate container on the same host. Mount
its miner key and shielded wallet from restricted host secret storage, read
only and outside all image build contexts. Give the signer its own writable
wallet state volume. Do not mount either key into this coordinator container
or pass keys through environment variables. Coinbase maturity and the
shielded sweep mean rewards are held temporarily before distribution.

## Public launch gates

Do not publish a URL or accept outside shares until payout signing and
broadcasting, chain reconciliation, receipts, and an independent balance audit
are implemented. Publish each pool's fee, minimum payout, interval, maturity,
reorg policy, and operator address. Rehearse real multiworker mining and
payouts on devnet and testnet, including stale and duplicate shares, outages,
restarts, rate limits, and reorganizations. Add HTTPS, request limits, and
monitoring before exposing a public endpoint. See `../POOL_PLAN.md`.

Stop this rehearsal with `docker compose down`; keep the state directory for
audit rather than deleting it automatically.

## Miner-1 deployment

Miner-1 uses Podman rather than Docker Compose. Its independent pool container
is named `catecash-pool` and runs as UID 999:GID 988 with host networking,
read-only root filesystem, dropped capabilities, a 512 MiB memory limit, and
loopback port 3085. The existing Zebra RPC is on `127.0.0.1:34332`; its cookie
directory is mounted read-only so a rotated cookie remains visible. The pool
state is `/var/lib/catecash-pool`, owned by the `catecash` account. Podman's
`unless-stopped` policy and the enabled `podman-restart.service` restore the
container after reboot. The node container and its configuration are separate.

The public website lists both reward plans as closed. A local status check
must report `ready: false` and `payouts_enabled: false`; the job route must
refuse work. The pool container may be stopped with
`podman stop catecash-pool`. Do not publish or forward port 3085.

`Caddyfile` is the first public HTTPS gate. It proxies only `GET /v1/status`
and returns HTTP 503 for every other request, including jobs and shares.
Do not route those endpoints to the coordinator until the payout signer,
ledger, and public launch tests have passed. Keep Caddy certificate storage
on a restricted persistent volume outside its image build context.
