# Pinned base image digest (Python 3.10.21 on Debian Bookworm) for strict reproducibility.
FROM python:3.10-slim-bookworm@sha256:68d914ec641a0b69267ce65184d000a2bc3a9ee2590ab702b82250ab2385735a

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Lock exact dependency versions matching VeriAgent; no unpinned installs.
RUN python -m pip install --no-cache-dir \
    duckdb==1.5.6 \
    sqlglot==30.27.0

WORKDIR /workspace

# Populate only agent-visible workspace artifacts (tests/ is NEVER copied into the image).
COPY metric_contract.md /workspace/metric_contract.md
COPY buggy_query.sql /workspace/query.sql
COPY build_dev_db.py /tmp/build_dev_db.py

RUN python /tmp/build_dev_db.py /workspace/dev.duckdb \
    && rm -f /tmp/build_dev_db.py \
    && chmod 0444 /workspace/dev.duckdb /workspace/metric_contract.md \
    && chmod 0644 /workspace/query.sql \
    && mkdir -p /logs/verifier
