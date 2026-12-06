# Developer onboarding: catecash-gpu-miner

## Start here

This repository contains the macos gpu miner and pool tooling. Start with [README](README.md) for the current behavior and operating instructions. Read any local `AGENTS.md`, `CONTRIBUTING.md`, `CODEX.md`, and security guidance before changing code. This workspace contains independent Git repositories; run Git commands inside this repository.

Follow [GETTING_STARTED.md](GETTING_STARTED.md) for the app and local node. Use `make devices` to inspect OpenCL devices.

## Working with Codex, step by step

1. Give Codex one observable outcome: the repository, branch, target network or platform, expected behavior, constraints, and what proves completion. Name affected files or flows when known. Replace vague requests such as “improve the wallet” with a reproducible case or acceptance criteria.
2. Have Codex inspect the README, local instructions, current branch and `git status --short`, then trace the affected code and tests. It should report findings and an ordered list of small, reviewable steps before editing. Preserve unrelated local changes.
3. Execute the first step. Make the smallest coherent code and documentation change, then run the narrow check that covers it. Inspect the result and diff before starting the next step. Repeat this implement → check → inspect loop; do not make the whole change in one pass.
4. When a check fails, identify the cause, adjust that step, and rerun the affected check. If a requirement is unclear, state the exact decision needed and continue work that does not depend on it. Keep the plan current as evidence changes.
5. After the last step, run the repository checks below and exercise the affected user or operator flow. Compare the result with the original acceptance criteria. Report commands, observed results, and remaining limits. Avoid claims such as “looks good” without evidence.
6. Review the full diff for scope, generated files, credentials, wallet material, and accidental network or deployment changes. Prepare a focused review with tests and rollback or migration notes when relevant. Follow the repository's approval and release rules before pushing or deploying.

A useful prompt is: “In this repository, change [specific behavior] on [network/platform]. Success means [observable result]. Read the local instructions and working tree, break the work into small steps, execute and verify each step, then report the diff and test evidence. Preserve unrelated changes.”

## Local verification

`python3 tests/smoke_solo.py --node-payout`, `python3 tests/smoke_pool.py`, and the relevant `tests/` unit tests.

For changes that depend on a running node, browser, GPU, or external service, also exercise the affected flow in a local or test environment and note its version and configuration. A documentation-only change needs a link and command review.

## Naming conventions

Use `snake_case` for Python modules, functions, variables, and test files; `PascalCase` for classes; and `UPPER_SNAKE_CASE` for constants. Follow PEP 8 and any existing formatter. Name tests for the behavior they protect.

## Review and release

Open a focused pull request with the reason for the change, the observable result, test evidence, risks, and rollback or migration steps where relevant. Request review from someone familiar with the affected component. Resolve review feedback and rerun affected checks before merging. Use repository CI and release instructions as the release gate; do not treat a local build as deployment approval.

Keep node RPC credentials and payout keys in local ignored files. Use local devnet for block and payout changes.

For a Catecash repository push, follow the workspace [GitHub push and secret rules](../../AGENTS.md). Confirm repository, remote, branch, and staged changes before pushing. After each push, verify the remote commit and post the required update on its PR or commit.
