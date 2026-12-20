FROM docker.io/library/node:22.14.0-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends git python3 \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system appuser \
    && useradd --system --gid appuser --create-home appuser \
    && mkdir -p /workspace \
    && chown appuser:appuser /workspace

USER appuser
WORKDIR /workspace

RUN node --version \
    && npm --version \
    && python3 --version \
    && git --version
