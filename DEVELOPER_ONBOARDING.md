# Developer onboarding: catecash-gpu-miner

## Start here

This repository contains the macos gpu miner and pool tooling. Start with [README](README.md) for the current behavior and operating instructions. Read any local `AGENTS.md`, `CONTRIBUTING.md`, `CODEX.md`, and security guidance before changing code. This workspace contains independent Git repositories; run Git commands inside this repository.

Follow [GETTING_STARTED.md](GETTING_STARTED.md) for the app and local node. Use `make devices` to inspect OpenCL devices.

## Shared development workflow

Follow the [Catecash development workflow](https://github.com/catecash/.github/blob/main/docs/DEVELOPMENT_WORKFLOW.md) for project item selection, solution and step planning, parallel work, verification, pushes, and status updates. Apply the repository-specific checks and release instructions below.

## Local verification

`python3 tests/smoke_solo.py --node-payout`, `python3 tests/smoke_pool.py`, and the relevant `tests/` unit tests.

## Naming conventions

Use `snake_case` for Python modules, functions, variables, and test files; `PascalCase` for classes; and `UPPER_SNAKE_CASE` for constants. Follow PEP 8 and any existing formatter. Name tests for the behavior they protect.

## Review and release

Keep node RPC credentials and payout keys in local ignored files. Use local devnet for block and payout changes.
