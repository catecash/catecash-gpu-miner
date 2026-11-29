#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT HUP INT TERM
mkdir -p "$STAGE/pool-verifier/src"
cp "$ROOT/participation_service.py" "$STAGE/"
cp "$ROOT/pool-verifier/Cargo.toml" "$ROOT/pool-verifier/Cargo.lock" "$STAGE/pool-verifier/"
cp "$ROOT/pool-verifier/src/main.rs" "$STAGE/pool-verifier/src/"
cp "$ROOT/participation-image/Containerfile" "$STAGE/"
podman build --pull=missing -t "${1:-localhost/catecash-participation:local}" "$STAGE"
