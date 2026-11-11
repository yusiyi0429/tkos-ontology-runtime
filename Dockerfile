FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS builder

WORKDIR /build

# Cross-architecture wheels are prepared from this hashed lock on the build host.
# The named BuildKit context makes the container build network-independent.
COPY requirements.lock ./
COPY --from=wheelhouse / /wheels
RUN python -m pip install --dry-run --require-hashes --no-index \
    --find-links=/wheels -r requirements.lock

FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS runtime-base

# 必须显式传入，且与 wheelhouse 里的 tkos-memory-service wheel 同版本（发布脚本会传）；
# 不给默认值，免得默认值落后于 pyproject 而装错或装不上。
ARG VERSION
ARG VCS_REF=unknown
ARG BUILD_DATE
LABEL org.opencontainers.image.title="TKOS Ontology Runtime" \
    org.opencontainers.image.source="https://github.com/example-org/tkos-ontology-runtime" \
    org.opencontainers.image.version="${VERSION}" \
    org.opencontainers.image.revision="${VCS_REF}" \
    org.opencontainers.image.created="${BUILD_DATE}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_INDEX=1

RUN test -n "$VERSION" || { echo "build arg VERSION is required: the tkos-memory-service wheel version in the wheelhouse" >&2; exit 1; }
RUN useradd --create-home --uid 10001 memory-service
# 远程 MCP 的运行日志目录（ADR-0017 决定六）：属主先建好，挂上的空命名卷沿用这个属主。
RUN mkdir -p /var/lib/tkos-world-mcp && chown memory-service:memory-service /var/lib/tkos-world-mcp
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index --find-links=/wheels "tkos-memory-service[s3,mcp,tracing]==$VERSION"

# Installation is explicit; startup never seeds identities or runs migrations.
# Every protocol this build supports can be installed from inside the image: profiles,
# the exact contract bytes they pin, the ontology/world registries, and support registries.
COPY docs/contracts/method-profile.json docs/contracts/method-profile-0.2.json docs/contracts/method-profile-0.3.json \
     docs/contracts/method-profile-0.4.json docs/contracts/method-profile-0.5.json docs/contracts/world-profile-0.1.json \
     docs/contracts/world-profile-0.2.json docs/contracts/world-profile-0.3.json \
     docs/contracts/tkos-method-0.1.md docs/contracts/tkos-method-0.2.md docs/contracts/tkos-method-0.3.md \
     docs/contracts/tkos-method-0.4.md docs/contracts/tkos-method-0.5.md docs/contracts/tkos-world-0.1.md \
     docs/contracts/tkos-world-0.2.md docs/contracts/tkos-world-0.3.md \
     docs/contracts/ontology-registry-0.7.json docs/contracts/world-registry-0.1.json \
     docs/contracts/world-registry-0.2.json docs/contracts/world-registry-0.3.json \
     /opt/tkos/docs/contracts/
COPY docs/runtime-a2-registry.json docs/runtime-a3-registry.json docs/runtime-method-registry.json \
     docs/runtime-method-registry-0.2.json docs/runtime-method-registry-0.3.json \
     docs/runtime-method-registry-0.4.json docs/runtime-method-registry-0.5.json docs/runtime-world-support-0.1.json \
     docs/runtime-world-support-0.2.json docs/runtime-world-support-0.3.json \
     /opt/tkos/docs/

USER memory-service
WORKDIR /home/memory-service
STOPSIGNAL SIGTERM

FROM runtime-base AS worker
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=4 \
  CMD ["tkos-memory-worker-health"]
CMD ["tkos-memory-worker"]

FROM runtime-base AS runtime
# tkos-world update 从这里取客户端：镜像自己装的那个 wheel（命令行、MCP 与两个 skill），经 /v1/world/client 发出。
# ARG 不随 FROM 带进来，这一段要再声明一次。
ARG VERSION
COPY --from=wheelhouse /tkos_memory_service-${VERSION}-py3-none-any.whl /opt/tkos-world-client/
ENV TKOS_WORLD_CLIENT_DIR=/opt/tkos-world-client
EXPOSE 8010
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=4 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/v1/health', timeout=4)"]

CMD ["uvicorn", "memory_service_app.main:app", "--host", "0.0.0.0", "--port", "8010", "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"]
