FROM rust:1-slim-bookworm AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    pkg-config \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

RUN cargo install --locked imessage-exporter --version 5.0.1

FROM python:3.12-slim-bookworm

LABEL org.opencontainers.image.source="https://github.com/willyzha/iphone-backup-worker"
LABEL org.opencontainers.image.description="Automated encrypted iPhone/iPad backup, iMessage HTML archive, and restic worker"
LABEL org.opencontainers.image.licenses="MIT"

RUN apt-get update && apt-get install -y --no-install-recommends \
    usbmuxd \
    libusbmuxd-tools \
    libplist-utils \
    avahi-utils \
    restic \
    tini \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/local/cargo/bin/imessage-exporter /usr/local/bin/imessage-exporter

WORKDIR /app

COPY pyproject.toml README.md ./
COPY iphone_backup_worker/ ./iphone_backup_worker/

RUN pip install --no-cache-dir .

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV PYTHONUNBUFFERED=1
ENV BYPASS_LOCAL_AUTH=true

EXPOSE 9872

VOLUME ["/config", "/mnt/user/backups/iphone"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${WORKER_PORT:-9872}/health" >/dev/null || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]
CMD ["serve"]
