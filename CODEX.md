# Codex quick start: macOS GPU miner

## Start with Codex

Open this repository as the Codex workspace and ask Codex to read `AGENTS.md` (if present), `README.md`, and this guide. Tell it your operating system, target network, and whether you want a local preview or a hosted instance. Let it inspect the current branch, available tools, and configuration before it changes anything. Ask it to report the commands it ran and the observed result.

## Credentials

Give Codex **paths and variable names**, never secret values in a prompt. Put API keys, RPC cookies, OAuth credentials, wallet material, and SSH keys in ignored local files or restricted host secret storage. If a service needs a secret, mount a read-only file from outside the Docker build context. Keep server-side secrets out of Git, image layers, build arguments, and container environment variables. Client API keys embedded in browser or mobile builds can be extracted by users; use only keys intended for public clients. Public payout and receiving addresses are configuration, not private keys. Have Codex check tracked and staged files for secrets before any commit or push.

## Install and verify

On Apple Silicon install Xcode Command Line Tools and Python 3.9+, then run `make`, `make devices`, `python3 tests/smoke_solo.py --node-payout`, and `mac-app/build.sh`. Follow `GETTING_STARTED.md`.

## Configuration for this repository

Provide the path to a local RPC cookie, not its contents. Configure `mining.miner_address` on the synced node to a transparent address you control; keep its private key outside the miner.

## Launch and monitor

For a local devnet node, follow `README.md` section “Local devnet node on the Mac”: supply a compatible ignored `local-node/image/zebrad` binary, copy `local-node/zebrad.toml.example` to ignored `local-node/zebrad.toml`, set your payout address, then run `docker compose -f local-node/compose.yaml up --build -d`. Check `docker compose -f local-node/compose.yaml logs -f node`, then run `python3 preflight.py --rpc-url http://127.0.0.1:34342 --cookie-file local-node/rpc/.cookie --network catecash-devnet`. Start mining only after sync and a passing preflight.

## Prompt to give Codex

> Build the miner and local devnet node, confirm the GPU and chain sync, use my public payout address and local cookie path, run preflight, then start a one-block mining attempt and report the result.

Ask Codex to state the target repository, branch, network, and proposed changes before any push or hosted deployment. For production, have it follow the repository’s release runbook and verify the running instance after the change.
