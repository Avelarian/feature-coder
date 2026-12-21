FROM docker.io/library/rust:1.85-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 \
    && rm -rf /var/lib/apt/lists/* \
    && rustup component add rustfmt clippy \
    && groupadd --system appuser \
    && useradd --system --gid appuser --create-home appuser \
    && mkdir -p /workspace \
    && chown appuser:appuser /workspace

USER appuser
WORKDIR /workspace

RUN rustfmt --version \
    && cargo clippy --version \
    && python3 --version \
    && git --version
