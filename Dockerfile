FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS builder

WORKDIR /build

# Cross-architecture wheels are prepared from this hashed lock on the build host.
# The named BuildKit context makes the container build network-independent.
COPY requirements.lock ./
COPY --from=wheelhouse / /wheels
RUN python -m pip install --dry-run --require-hashes --no-index \
    --find-links=/wheels -r requirements.lock

# 整库导出用的 PG 17 客户端（compose.external.yaml 的 db-backup 跑 db_backup.sh：pg_dump、pg_restore、psql）。
# 从按 digest 固定的 pgvector 镜像（原来离线包里的 PG 镜像，Debian bookworm，PGDG 17.10）只拷这三个程序和
# python slim 里没有的四个库，不装整个包（apt 装 postgresql-client-17 会连带 perl 等，多 59 MB）。
# 库放在私有目录，只由三个包装脚本经 LD_LIBRARY_PATH 用，不进系统库路径，不影响 Python 进程（psycopg 自带 libpq）。
FROM pgvector/pgvector:pg17@sha256:7ae6051efd0e60444282c27c7e141af07f322ce033300e727a49c3dd11075e38 AS pgclient
RUN set -eu; out=/out/opt/tkos-pgclient; mkdir -p "$out/bin" "$out/lib" /out/usr/local/bin; \
    for b in pg_dump pg_restore psql; do \
      cp /usr/lib/postgresql/17/bin/$b "$out/bin/"; \
      printf '#!/bin/sh\nLD_LIBRARY_PATH=/opt/tkos-pgclient/lib exec /opt/tkos-pgclient/bin/%s "$@"\n' "$b" > /out/usr/local/bin/$b; \
      chmod 755 /out/usr/local/bin/$b; \
    done; \
    for so in libpq.so.5 libldap-2.5.so.0 liblber-2.5.so.0 libsasl2.so.2; do \
      path=$(ldconfig -p | awk -v so="$so" '$1 == so {print $NF; exit}'); \
      test -n "$path"; cp -L "$path" "$out/lib/$so"; \
    done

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
# runtime-api 的结构化日志目录（A7）：同样先建好属主，挂上的空命名卷沿用它。
RUN mkdir -p /var/log/tkos-runtime && chown memory-service:memory-service /var/log/tkos-runtime
RUN --mount=type=bind,from=builder,source=/wheels,target=/wheels \
    python -m pip install --no-cache-dir --no-index --find-links=/wheels "tkos-memory-service[s3,mcp,tracing]==$VERSION"

# Installation is explicit; startup never seeds identities or runs migrations.
# 镜像只带还装得上的协议的安装材料：world 0.2、0.3 的 profile、它们钉定的契约字节、world 登记与支持登记。
# legacy 与 Contract-A 的材料编在包里。已退役的 Method、world 0.1、A2、A3 的材料不再拷（#245）；
# 读 world 0.1 的历史用包里随附的那份登记。
COPY docs/contracts/world-profile-0.2.json docs/contracts/world-profile-0.3.json \
     docs/contracts/tkos-world-0.2.md docs/contracts/tkos-world-0.3.md \
     docs/contracts/world-registry-0.2.json docs/contracts/world-registry-0.3.json \
     /opt/tkos/docs/contracts/
COPY docs/runtime-world-support-0.2.json docs/runtime-world-support-0.3.json \
     /opt/tkos/docs/

# 内部构建号（A18）：deploy/world-02/build_images.py 传 world 的发布号（例如 20261113.1），GET /v1/whoami 原样报出；
# 离线包（prepare_images.py）不传，为空，whoami 报 null。放在这里，变了也不让前面装包的几层失效。
ARG WORLD_BUILD=
ENV TKOS_WORLD_BUILD=${WORLD_BUILD}

USER memory-service
WORKDIR /home/memory-service
STOPSIGNAL SIGTERM

FROM runtime-base AS worker
HEALTHCHECK --interval=10s --timeout=5s --start-period=15s --retries=4 \
  CMD ["tkos-memory-worker-health"]
CMD ["tkos-memory-worker"]

FROM runtime-base AS runtime
# PG 17 客户端只进 API 镜像（db-backup 用它）；三个程序都要能跑、主版本是 17，否则构建失败。
COPY --from=pgclient /out/ /
RUN for b in pg_dump pg_restore psql; do \
      "$b" --version | grep -q '(PostgreSQL) 17\.' || { echo "$b 不是能跑的 PG 17 客户端" >&2; exit 1; }; \
    done
# tkos-world update 从这里取客户端：镜像自己装的那个 wheel（命令行、MCP 与两个 skill），经 /v1/world/client 发出。
# ARG 不随 FROM 带进来，这一段要再声明一次。
ARG VERSION
COPY --from=wheelhouse /tkos_memory_service-${VERSION}-py3-none-any.whl /opt/tkos-world-client/
ENV TKOS_WORLD_CLIENT_DIR=/opt/tkos-world-client
EXPOSE 8010
HEALTHCHECK --interval=15s --timeout=5s --start-period=15s --retries=4 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8010/v1/health', timeout=4)"]

CMD ["uvicorn", "memory_service_app.main:app", "--host", "0.0.0.0", "--port", "8010", "--proxy-headers", "--forwarded-allow-ips=127.0.0.1"]
