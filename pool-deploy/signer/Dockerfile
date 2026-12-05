FROM rust:1.99-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential ca-certificates clang cmake libclang-dev libssl-dev \
    pkg-config protobuf-compiler && rm -rf /var/lib/apt/lists/*
WORKDIR /build/zingolib
COPY zingolib/ ./
COPY catecash-zebra/vendor/ /build/catecash-zebra/vendor/
COPY catecash-chrome-wallet/engine/ /build/catecash-chrome-wallet/engine/
RUN cargo build --release --locked -p catecash-miner-transfer --bins

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build /build/zingolib/target/release/catecash-miner-sweep /usr/local/bin/
COPY --from=build /build/zingolib/target/release/catecash-wallet-send /usr/local/bin/
COPY pool_accounting.py pool_sweep.py pool_payout.py pool_reconcile.py pool_daemon.py pool_manual_recovery.py preflight.py template_work.py ./
ENV PYTHONDONTWRITEBYTECODE=1
USER 999:988
CMD ["python3", "pool_payout.py", "--help"]
