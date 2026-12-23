# Agent image: small, non-root, no secret inside.
FROM python:3.12.16-alpine3.25@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    CONTRACT_DIR=/app/contract \
    LOG_DIR=/var/log/hsagent \
    HEARTBEAT_FILE=/tmp/hsagent.heartbeat

WORKDIR /app
COPY agent/requirements.txt ./requirements.txt
RUN apk upgrade --no-cache \
 && pip install --no-cache-dir -r requirements.txt \
 && adduser -D -H -u 10001 -s /sbin/nologin hsagent \
 && mkdir -p /var/log/hsagent \
 && chown 10001 /var/log/hsagent

COPY contract/ ./contract/
COPY agent/tests/fixtures/ ./tests/fixtures/
COPY agent/hsagent/ ./hsagent/

USER 10001
VOLUME ["/var/log/hsagent"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["python", "-m", "hsagent", "health", "--max-age", "120"]
ENTRYPOINT ["python", "-m", "hsagent"]
CMD ["serve"]
