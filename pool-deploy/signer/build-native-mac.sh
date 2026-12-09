#!/bin/sh
set -eu

if [ "$#" -ne 5 ]; then
    echo "usage: $0 ZINGOLIB_REPO ZINGOLIB_REV ZEBRA_REPO CHROME_WALLET_REPO OUTPUT_DIR" >&2
    exit 2
fi

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
zingolib=$1
revision=$2
zebra=$3
browser=$4
output=$5
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT HUP INT TERM
mkdir -p "$stage/zingolib" "$stage/catecash-zebra" "$stage/catecash-chrome-wallet"
git -C "$zingolib" archive "$revision" | tar -x -C "$stage/zingolib"
git -C "$zebra" archive HEAD vendor | tar -x -C "$stage/catecash-zebra"
git -C "$browser" archive HEAD engine | tar -x -C "$stage/catecash-chrome-wallet"
patch -d "$stage/zingolib" -p1 < "$root/pool-deploy/signer/explicit-input.patch"

cd "$stage/zingolib"
CARGO_NET_OFFLINE=true cargo build --release --locked -p catecash-miner-transfer --bins
mkdir -p "$output"
install -m 0755 target/release/catecash-miner-sweep "$output/catecash-miner-sweep"
install -m 0755 target/release/catecash-wallet-send "$output/catecash-wallet-send"
shasum -a 256 "$output/catecash-miner-sweep" "$output/catecash-wallet-send"
