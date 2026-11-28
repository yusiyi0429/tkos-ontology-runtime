#!/usr/bin/env bash
# 外接版首次启动（ADR-0019）：在固定部署目录里按顺序 预检 → 迁移 → 授权 → 核对 → 起服务 → 本机探活。
# 库和对象存储由基础设施提供，这里不起任何数据服务。2026-11-12 起离线包只带外接版；自带库的旧实例仍用 start-offline.sh。
#
# 用法：start-external.sh <固定部署目录>        例如 /srv/app/apps/tkos-prod-world-ontology
# 目录里要有：compose.yaml（即 compose.external.yaml）、db_admin.py、db_backup.sh、.env（0600）、
#   secrets/object-store-access-key、secrets/object-store-secret-key。项目名取目录名，并要求和 .env 的 COMPOSE_PROJECT_NAME 一致。
# 换版（库里已有数据）不要用这个脚本，用 deploy/world-02/external-swap/ 的换版套件：它先整库导出、核前后快照。
# 任何一步不对就停，不打印连接串、密码和库里的行。
set -euo pipefail

dir=$(cd "${1:?用法：start-external.sh <固定部署目录>}" && pwd)
project=$(basename "${dir}")
cd "${dir}"
compose=(docker compose --project-directory "${dir}" -p "${project}" -f compose.yaml --env-file .env)
die() { echo "停下：$*" >&2; exit 2; }

for file in compose.yaml db_admin.py db_backup.sh .env; do
  [[ -f "${file}" ]] || die "缺 ${dir}/${file}"
done
for secret in object-store-access-key object-store-secret-key; do
  [[ -s "secrets/${secret}" ]] || die "缺对象存储凭据文件 ${dir}/secrets/${secret}"
done
mode=$(stat -c %a .env 2>/dev/null || stat -f %Lp .env)
[[ "${mode}" == 600 ]] || die ".env 的权限是 ${mode}，要 600"
if grep -Ev '^[[:space:]]*#' .env | grep -Eq 'CHANGE_ME|__[A-Z_]+__'; then die ".env 里还有占位"; fi
# 兼容层 v1 只在 compose 里：.env 里出现旧名，说明有人绕过了映射。
legacy=$(grep -Eo '^(DATABASE_URL|DATABASE_URL_FILE|MIGRATION_DATABASE_URL|DATABASE_EXPECTED_[A-Z_]+|POSTGRES_ADMIN_[A-Z_]+|POSTGRES_OWNER_[A-Z_]+|POSTGRES_APP_USER|POSTGRES_APP_PASSWORD|POSTGRES_DB|POSTGRES_IMAGE|MINIO_[A-Z_]+|TKOS_OBJECT_STORE_[A-Z_]+)=' .env | tr -d '=' | tr '\n' ' ' || true)
[[ -z "${legacy}" ]] || die ".env 里有旧变量名（只许用规范名）：${legacy}"
[[ "$(grep -c -xF "COMPOSE_PROJECT_NAME=${project}" .env)" == 1 ]] || die ".env 的 COMPOSE_PROJECT_NAME 不是目录名 ${project}"
for file in db_admin.py db_backup.sh; do
  # 容器里以 uid 10001 或部署用户读（db-backup 11/12 起用 API 镜像，默认 uid 10001），要其他人可读
  [[ $(( 8#$(stat -c %a "${file}" 2>/dev/null || stat -f %Lp "${file}") & 4 )) != 0 ]] || die "${file} 容器读不了，要 644"
done
[[ -d backups ]] || mkdir -m 700 backups
[[ -d backup-keys ]] || mkdir -m 700 backup-keys   # 每份导出的钥匙，和导出分开放

"${compose[@]}" config --quiet
echo "== 预检（三个身份、证据桶）"
"${compose[@]}" run --rm --no-deps -T db-preflight </dev/null
echo "== 迁移（迁移身份）"
"${compose[@]}" run --rm --no-deps -T migrate </dev/null
echo "== 授权与核对（迁移身份）"
"${compose[@]}" run --rm --no-deps -T db-grants grants </dev/null
"${compose[@]}" run --rm --no-deps -T db-grants verify </dev/null
echo "== 起 API、Worker"
"${compose[@]}" up -d --no-build --pull never --wait runtime-api runtime-worker </dev/null
# 远程 MCP（ADR-0017）：env 里给了对外地址才起。
public_url=$(awk -F= '$1 == "TKOS_WORLD_PUBLIC_URL" {print $2}' .env | tail -1)
if [[ -n "${public_url}" ]]; then
  "${compose[@]}" --profile remote-mcp up -d --no-build --pull never --wait world-mcp </dev/null
fi
"${compose[@]}" --profile remote-mcp ps

port=$(awk -F= '$1 == "RUNTIME_HTTP_PORT" {print $2}' .env | tail -1)
curl --fail --silent --show-error "http://127.0.0.1:${port:-8030}/v1/health"
if [[ -n "${public_url}" ]]; then
  mcp_port=$(awk -F= '$1 == "WORLD_MCP_HTTP_PORT" {print $2}' .env | tail -1)
  curl --fail --silent --show-error --output /dev/null \
    "http://127.0.0.1:${mcp_port:-8031}/.well-known/oauth-protected-resource/app/mcp"
  printf '\nRemote MCP is up for %s.' "${public_url}"
fi
printf '\nRuntime external stack is healthy.\n'
