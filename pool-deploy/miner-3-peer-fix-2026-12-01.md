# Miner-3 pool block propagation check, 2026-12-01 Pacific

The public pool accepted more than 100 Equihash-verified shares. Three
network-target solutions were accepted by miner-1's Zebra node and broadcast
over P2P, but all three later became orphaned. Their heights were 26380,
26390, and 26396. The pool ledger correctly marked them orphaned and made no
miner balances payable.

Independent gateway and miner-2 nodes downloaded and verified the pool blocks
within milliseconds. Miner-3's seed relay also downloaded them, but miner-3's
separate mining container did not log receiving any of the three. Miner-3
continued mining on a competing branch and produced the winning height-26396
block about 19 seconds after receiving the pool block in its seed relay. Its
mining container had no direct peer to miner-1; its configured
`peerset_initial_target_size` was 1.

Miner-3's config was backed up under
`/var/backups/catecash-pool-peer-fix-20261201`, then only
`peerset_initial_target_size` was changed from 1 to 3. The same Zebra image
was restarted. The mining container is now directly connected to
`10.58.1.1:34333` (miner-1), `10.58.1.2:34333` (miner-2), and
`10.58.1.3:34333` (gateway). The pool stayed ready and accepted additional
shares. The next pool-found block, height 26418 and hash
`0010aac0263bcab4367b114c6d50f2d6cab5925f75e9995a4e9ff7586fa21bc1`,
was downloaded and verified by miner-3's mining container. Miner-1 and
miner-3 both reported it as canonical after the chain reached height 26421.
It still needs 240 confirmations before sweep and payment; this one surviving
block is evidence that propagation improved, while long-run orphan rate still
needs observation.
