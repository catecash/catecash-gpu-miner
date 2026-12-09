# Mac payout signer migration

The coordinator, Zebra node, public HTTPS edge, and authoritative SQLite ledger
remain on miner-1. Only public receiving and miner payout addresses remain in
pool records. The pool coinbase key and shielded payment wallet move to this
Mac. Native `catecash-miner-sweep` and `catecash-wallet-send` use
`https://wallet.catecash.com:443` for chain reads and transaction broadcast;
no mainnet node or container runs on the Mac.

## Preconditions before announcing the outage

1. Audit every non-confirmed sweep and payout. Do not retry a reserved source
   until its output is canonical and unspent on all managed nodes and there is
   no earlier broadcast in the wallet, mempool, or recovery audit. Preserve all
   reservations with uncertain outcomes. Take an online SQLite backup, verify
   `PRAGMA quick_check`, and restore-test the copy in isolation.
2. Build the native Mac transfer utilities from the pinned zingolib commit
   `37271257e78150501f958c82d2170d7c6f6fad3c`, with the explicit-input
   patch, using `pool-deploy/signer/build-native-mac.sh`. The current zingolib
   HEAD needs uncommitted vendor changes in another repository and is not a
   reproducible release input. Record the two artifact SHA-256 digests. Rehearse
   previews and actual sends on testnet, including an explicit-input sweep and
   a shielded payment. Use
   `pool_mac_signer.py --preview --once` against an isolated bridge and ledger
   before any mainnet signing.
3. Copy the current operator coinbase key and shielded payout wallet to the
   Mac in restricted storage outside Git and every image build context. Verify
   each copy against its host source without displaying key material. Back up
   recovery copies offline and sync a separate mutable wallet state. Keep the
   old host copies only until all outstanding rewards and payments are
   reconciled and the Mac signer has proved it can use the existing public
   addresses. Rotate keys in a separately audited change if required.
4. Deploy `pool_bridge.py` inside a new coordinator image on miner-1. It has
   the existing read-only RPC cookie and writable ledger/heartbeat mounts, but
   no spending keys. Expose it only through a dedicated, forced-command SSH
   identity restricted to `podman exec -i catecash-pool python3 /app/pool_bridge.py`.
   Do not open a public bridge port. Test read-only snapshot and a failure
   heartbeat before allowing a reservation.
5. Stage the website's two-hour maintenance notice through its documented
   dev, isolated test, and main promotion checks. Publish an exact start time
   before closing jobs and shares.

## Two-hour maintenance window

1. Put the public edge into maintenance mode for job and share routes, then
   stop the existing signer. Confirm no sender process remains and no new share
   is accepted. The status route should show mining and payouts unavailable.
2. Reconcile in-flight transactions and take a final online ledger backup.
   Record counts, unresolved reservation IDs, chain tip, file hash, and the
   tested restore result. Do not erase old reservations or wallet history.
3. Recover old reserved source funds only after explicit per-source checks and
   authorization. Verify Zebra's public `miner_address` still matches the
   existing operator address controlled by the Mac key. Preserve the host
   copies until every old coinbase output has a documented disposition.
4. Start the Mac signer in the foreground for the first cycle. It must write a
   fresh heartbeat through the SSH bridge, preview wallet balance using a
   temporary wallet copy, reserve before each broadcast, and record each
   transaction ID. Confirm the wallet gateway and miner-1 agree on the chain.
5. Reopen pool jobs and shares only after the local signer, ledger, and status
   agree. Test a real miner job and share. Update the website to the observed
   state. If a check fails, keep mining closed and publish a revised status;
   never reopen solely because two hours elapsed.

## Failure and rollback

The Mac signer fails closed when SSH or the wallet gateway is unavailable.
An uncertain broadcast keeps its reservation; it is never retried by the
normal loop. A stopped Mac makes the heartbeat stale and pauses payout status,
while the pool can continue recording shares if accounting remains safe.
During rollback, stop the Mac signer first. Restore the prior coordinator and
edge only after checking ledger transactions written since the checkpoint.
Never restore an old ledger over newer accepted shares or reservations. Do not
restart the old signer while the Mac signer can still broadcast.
