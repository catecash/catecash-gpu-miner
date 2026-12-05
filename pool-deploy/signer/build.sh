#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
zingolib=$(CDPATH= cd -- "$root/../zingolib" && pwd)
zebra=$(CDPATH= cd -- "$root/../catecash-zebra" && pwd)
browser=$(CDPATH= cd -- "$root/../catecash-chrome-wallet" && pwd)
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT HUP INT TERM
mkdir -p "$stage/zingolib"
git -C "$zingolib" archive HEAD | tar -x -C "$stage/zingolib"
patch -d "$stage/zingolib" -p1 < "$root/pool-deploy/signer/explicit-input.patch"
mkdir -p "$stage/catecash-zebra" "$stage/catecash-chrome-wallet"
git -C "$zebra" archive HEAD vendor | tar -x -C "$stage/catecash-zebra"
git -C "$browser" archive HEAD engine | tar -x -C "$stage/catecash-chrome-wallet"
cp "$root/pool-deploy/signer/Dockerfile" "$stage/Dockerfile"
cp "$root/pool_accounting.py" "$root/pool_sweep.py" "$root/pool_payout.py" \
   "$root/pool_reconcile.py" "$root/pool_daemon.py" "$root/pool_manual_recovery.py" "$root/preflight.py" \
   "$root/template_work.py" "$stage/"
docker build -t catecash-pool-signer:local "$stage"
