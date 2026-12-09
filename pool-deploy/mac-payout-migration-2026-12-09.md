# Mainnet pool Mac payout migration, 2026-12-09

The user authorized a two-hour pool mining window beginning when preparation
passed, requested wallet-gateway broadcast without a local mainnet container,
selected this Mac for signing and scheduling, and approved recovery of ten
reserved 5,000 CATE sweeps to the existing pool shielded wallet.

## Window and rollback checkpoint

- Public mining was closed at 22:00:20 UTC by serving `ready: false` and
  `payouts_enabled: false` from Caddy and returning HTTP 503 for jobs and
  shares. It reopened at 22:17:05 UTC after the Mac signer and ledger checks,
  about 17 minutes into the announced 22:00–00:00 UTC window.
- The stopped-pool SQLite backup is
  `/var/backups/catecash-pool/local-payout-prep-20261209/ledger-final-2201.sqlite3`
  on miner-1. `PRAGMA quick_check` returned `ok`; SHA-256:
  `23c54e8d5a3127e8284501ab0e07fbc145bcbc977d66220f628abca112e070c7`.
- The previous coordinator remains stopped as `catecash-pool-before-mac`.
  Its old signer container was removed only after the Mac signer worked.
  Never restore this ledger backup over newer accepted shares or reservations.

## Audited reserved sweep recovery

The approved root-only manifest has SHA-256
`da699c26902afed307095f397aaf47a93d13a6f625d899f21055652e068af5cf`.
All ten source outputs passed exact-input preview and canonical, mature,
unspent checks. For each source, the recovery tool wrote `send_started`,
`broadcast_receipt`, and `ledger_submitted` to the fsynced audit at
`/var/lib/catecash-pool/manual-recovery-audit.jsonl`, then the node recognized
the transaction before the next source was attempted. All ten reached
`confirmed` before mining reopened.

| Sweep ID | Transaction ID |
| --- | --- |
| `12b752ee0ab506d52b4d7b0136568ed5` | `f2207b2118c73b7952341dd3442de071500f6146bc96666567af14c33be811cf` |
| `7cc61ad1200cbff6ba23b53e2cd41d0a` | `1ff6d48bc0b2f5b07614abf70a18fedaa9df40c10f50bbf61ee1dcde1d2671ea` |
| `4abccf8749417fde364afde5944fffab` | `01904910bd7a8f49629da3a80e9f855fa686aae2ec9a5c3c29199197c206b458` |
| `024e164dd0f57918666db34c8148b8d7` | `61c5af2004554550f2e1e27c3a4262ece6d77cad03c747fb6fe03863f2296904` |
| `da52cff914519451b3c9231173f4af8d` | `59e7c32a65584a0cab6b1535253c7bfd03325cc6d94559f04af2fdc25ccf9685` |
| `170aee5b4e1552a08adbda818b9c2016` | `3b4684c30892cd9e9a9cac968f3f241756353ed8dce67fc26aaf4cb466ea08bc` |
| `8c42331dce356fec1a02280773ace56d` | `a101c5e8a02bc9792fde7b30bb640498d668b6678055c5bc6f048624fe1ddec5` |
| `058bafc6827015b302f99779459dc982` | `813c1a83dd29e57b95933af02d525092781398905cface343d2fb9c2ffd8cccb` |
| `5650f203f15fa9cb5208e79df9c3c137` | `22cd9c81a5939d6ffdb9876c5f2e418c562dd62a8c65dfc47986f4912b47c384` |
| `6aca7e8c3be7046bd9148656f6786109` | `61bb7a900ee76e37ce8e0c98204a6500e3c66525c67b07d5d9b0aca68dd0b8a1` |

## Mac signer and checks

The keyless coordinator image was built from the explicit source allowlist and
staged with archive SHA-256
`4998bb8cd01830b7baa69feb351a252f1102d59a573b80f00928165821d15649`.
Its settings match the previous coordinator except for the image. The Mac
uses a forced-command SSH key that cannot run a shell. Its native transfer
binaries have SHA-256 `fe904f634978d1c19e6f9cfbcf787b9ed735213f549febe8bf9e3a861e8685af`
for `catecash-miner-sweep` and
`3e69dee8928f20f6121cb0ea4f25bfda0570bea285a9e29e97dd3cf380740b99`
for `catecash-wallet-send`.

The user-level `com.catecash.pool-mac-signer` LaunchAgent runs native signing
and the Python scheduler from restricted
`~/Library/Application Support/CatecashPoolSigner`, with `caffeinate -i` to
prevent idle sleep. No mainnet container runs on the Mac. The first one-shot
cycle submitted sweep
`83ee92d1226622c672323cb5ac25b145e53ed92a2e2d3cffd55660a4e8b4cdc1`
and payout `54d33fcf5a053baa85a9a5ab7033530fd896f9c655f0465fd880f67d1700ff86`.
Three later recurring cycles also submitted a sweep and payout each, without
quarantine; their receipts are in the restricted local signer log and pool
ledger. The coordinator reported `ready: true`, `payouts_enabled: true`, and
a fresh heartbeat before the edge reopened. The live ledger `quick_check`
returned `ok` with no reserved sweep or payout.

After verifying two matching restricted Mac recovery copies, the stopped old
signer container and the four identified server-side files were removed:
`/etc/catecash/pool-signer/miner-key.json`,
`/etc/catecash/pool-signer/wallet-recovery.dat`,
`/var/lib/catecash-pool-signer/wallet.dat`, and
`/var/backups/catecash-pool/manual-recovery-501eb20-20261205/wallet.dat`.
The pool remained ready after removal. The Mac does not yet have an off-device
backup, so one should be made before relying on this host as the sole signer.

## Verification

- 35 focused Python tests passed. Testnet shield, explicit-input sweep, and
  standard-sized payment returned receipts. A repeated mainnet wallet preview
  using saved state finished in about eight seconds without broadcast.
- Public status and job routes worked after reopening. A bounded 10% duty
  cycle Mac GPU worker stopped after one accepted share, and the ledger recorded
  it at height 52584. The user's `mac` worker later had 39 recent accepted
  shares. An intentionally invalid public share returned `accepted: false`.
- The Mac miner client's pool request limit was raised from 10 to 30 seconds.
  Its updated source and bundled app resource matched by hash; a read-only
  public status/job check passed with the new limit.
- The website's pool and mining pages were promoted through local preview,
  isolated Caddy test, and exact public hash checks for both the maintenance
  and resumed notices. The final notice says mining resumed at 2:17 p.m. PST.
