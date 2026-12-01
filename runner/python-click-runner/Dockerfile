# Isolated, non-root, offline-capable Python runner for pallets/click baselines.
# Contains NO application code, NO secrets, and NO host credentials.
FROM python:3.12-slim

ARG RTF_UID=10001
ARG RTF_GID=10001

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONUSERBASE=/tmp/pybase \
    PATH="/tmp/pybase/bin:${PATH}"

RUN apt-get update \
    && apt-get install -y --no-install-recommends git less \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pip==26.3 setuptools==84.2.1 wheel==0.48.0 \
    && pip install --no-cache-dir pytest==9.2.0 flit-core==4.2.0 packaging==26.4

RUN groupadd -g "${RTF_GID}" rtf \
    && useradd -u "${RTF_UID}" -g "${RTF_GID}" -m -d /home/rtf -s /bin/sh rtf \
    && mkdir -p /workspace /tmp/pybase \
    && chown -R "${RTF_UID}:${RTF_GID}" /workspace /tmp/pybase

WORKDIR /workspace
USER ${RTF_UID}:${RTF_GID}

CMD ["python", "--version"]
