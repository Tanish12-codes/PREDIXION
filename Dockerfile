# Pinned slim base. CI should additionally pin the digest
# (python:3.11.18-slim-bookworm@sha256:...) once resolved from the registry.
FROM python:3.11.18-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Kolkata

WORKDIR /app

# The service is stdlib-only. tzdata (pure Python) is the one runtime
# dependency: zoneinfo needs an IANA database for Asia/Kolkata and the slim
# image may not ship one. pytest is a test-only dependency and is not installed.
RUN pip install --no-cache-dir "tzdata==2025.2" \
 && groupadd --system --gid 10001 pacer \
 && useradd --system --uid 10001 --gid pacer --no-create-home --shell /usr/sbin/nologin pacer \
 && mkdir -p /app/logs && chown pacer:pacer /app/logs

# Only the service code; .dockerignore keeps .env, .git, tests and logs out.
COPY --chown=root:root pacer/ ./pacer/

USER 10001:10001

# Same check as the ECS task definition: heartbeat freshness, slot leak,
# backlog-but-not-dialing (pacer/health.py). Was absent.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3   CMD ["python", "-m", "pacer.health"]

# Exec form: python is PID 1's direct child (with ECS initProcessEnabled),
# so SIGTERM reaches the interpreter instead of a /bin/sh wrapper.
CMD ["python", "-m", "pacer.main"]
