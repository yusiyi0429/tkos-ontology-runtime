# shellcheck shell=bash
# 外接版换版套件的公共部分：h1、h2、h6、h7 都先 source 它。
# compose 一律在固定部署目录里执行、参数写全；库只经 compose 的一次性服务连（备份身份只读、迁移身份迁移与授权），
# 不再 docker exec 进任何数据库容器。不打印凭据、连接串和 .env 的值（镜像名除外）。
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ ! -f "$HERE/kit.env" ]; then
  echo "停下：缺 $HERE/kit.env（照 kit.env.example 填这一趟的值）"
  exit 2
fi
# shellcheck source=/dev/null
. "$HERE/kit.env"
case "${MODE:-}" in swap|cutover) ;; *) echo "停下：kit.env 的 MODE 只能是 swap 或 cutover"; exit 2 ;; esac
for name in APP PROJECT RELEASE COMMIT ROWS_BEFORE HEAD_BEFORE ROWS_AFTER HEAD_AFTER TABLES_AFTER FORCED_AFTER OPENAPI_VERSION; do
  if [ -z "${!name:-}" ]; then echo "停下：kit.env 缺 $name"; exit 2; fi
done
if [ "$MODE" = swap ]; then
  for name in PREV_RELEASE PREV_BUILD BUILD; do
    if [ -z "${!name:-}" ]; then echo "停下：swap 要填 $name"; exit 2; fi
  done
fi
if [ "$MODE" = cutover ] && [ -z "${BASELINE_FINGERPRINT:-}" ]; then echo "停下：cutover 要填 BASELINE_FINGERPRINT"; exit 2; fi
# 可选的项缺省为空：kit.env 少写一行时 set -u 不会让脚本半路退出
ADDED=${ADDED:-} NEW_TABLES=${NEW_TABLES:-} READ_DIRS=${READ_DIRS:-} PREV_RELEASE=${PREV_RELEASE:-} PREV_BUILD=${PREV_BUILD:-}
NGINX_LIVE=${NGINX_LIVE:-} PUBLIC_URL=${PUBLIC_URL:-} BASELINE_FINGERPRINT=${BASELINE_FINGERPRINT:-} OLD_ENV=${OLD_ENV:-}
OLD_PROJECT=${OLD_PROJECT:-tkos-world-02} READ_ROOT=${READ_ROOT:-} KEEP_PATHS=${KEEP_PATHS:-}
export ROWS_BEFORE ADDED NEW_TABLES   # diffs.py 读
TAB=$(printf '\t')
DAY=$(date +%Y%m%d)
# 三个镜像引用（image_refs.py）：API、Worker，和 world-mcp 用的 API 镜像的另一个名字 world-ontology/mcp（11/16 本人定）。
# swap：新版取 $BUILD 的构建清单，只认新命名，写成
# world-ontology/*:v<版本>-amd64@sha256:<镜像 id>（11/16 本人定：docker ps 看得出名字和版本，内容仍按 digest 锁定）；
# 换前那一版取 $PREV_BUILD 的构建清单，按 .env 上现有的写法认（<仓库>@<镜像 id>、<仓库>:v<版本>-amd64@<镜像 id>，
# 旧名 world-ontology/ontology-*:world-02-* 也认，回滚用）；换前没有 WORLD_MCP_IMAGE（20261116.2 及以前）时 MCP_OLD 就是 RUNTIME_OLD。
# 取不到或不合规就留空、原因打在标准错误上，由 h1、h6 报停。
# cutover（11/11 外接切换，不换代码版本）沿用切换时的旧名标签，world-mcp 跑 API 那一个。
if [ "$MODE" = swap ]; then
  RUNTIME_NEW=$(python3 "$HERE/image_refs.py" new "$BUILD/build-manifest.json" "$RELEASE" runtime) || RUNTIME_NEW=
  WORKER_NEW=$(python3 "$HERE/image_refs.py" new "$BUILD/build-manifest.json" "$RELEASE" worker) || WORKER_NEW=
  MCP_NEW=$(python3 "$HERE/image_refs.py" new "$BUILD/build-manifest.json" "$RELEASE" mcp) || MCP_NEW=
  RUNTIME_OLD=$(python3 "$HERE/image_refs.py" prev "$PREV_BUILD/build-manifest.json" "$PREV_RELEASE" runtime "$APP/.env") || RUNTIME_OLD=
  WORKER_OLD=$(python3 "$HERE/image_refs.py" prev "$PREV_BUILD/build-manifest.json" "$PREV_RELEASE" worker "$APP/.env") || WORKER_OLD=
  MCP_OLD=$(python3 "$HERE/image_refs.py" prev "$PREV_BUILD/build-manifest.json" "$PREV_RELEASE" mcp "$APP/.env") || MCP_OLD=
else
  RUNTIME_NEW=world-ontology/ontology-runtime:world-02-$RELEASE-amd64
  WORKER_NEW=world-ontology/ontology-worker:world-02-$RELEASE-amd64
  MCP_NEW=$RUNTIME_NEW
  RUNTIME_OLD= WORKER_OLD= MCP_OLD=
fi
# 常驻服务 $1 该跑的引用：$2 是 NEW（换后）或 OLD（换前）
service_ref() {
  local name
  case "$1" in runtime-api) name=RUNTIME_$2 ;; runtime-worker) name=WORKER_$2 ;; world-mcp) name=MCP_$2 ;; *) return 1 ;; esac
  echo "${!name}"
}
# 新版 .env 按 digest 引用：主机镜像库要能按 <仓库>@<镜像 id> 找到 docker load 进来的镜像（containerd 镜像库能；
# 旧的 graphdriver 镜像库 load 之后没有仓库 digest）。$1 是一个已在本机的镜像引用，只读。
digest_lookup_ok() {
  local id repo
  id=$(docker image inspect "$1" --format '{{.Id}}' 2>/dev/null) || return 1
  repo=${1%%[:@]*}
  [ "$(docker image inspect "$repo@$id" --format '{{.Id}}' 2>/dev/null)" = "$id" ]
}
RESIDENT="runtime-api runtime-worker world-mcp"
# 本机端口取 .env（world 是 8050、8051）
API_PORT=$(awk -F= '$1 == "RUNTIME_HTTP_PORT" {print $2}' "$APP/.env" 2>/dev/null | tail -n 1)
MCP_PORT=$(awk -F= '$1 == "WORLD_MCP_HTTP_PORT" {print $2}' "$APP/.env" 2>/dev/null | tail -n 1)
API_PORT=${API_PORT:-8050}
MCP_PORT=${MCP_PORT:-8051}
# 套件随带的部署文件（来自这一趟要用的提交）：h6 装进固定目录前先把现行的那份留底
DEPLOY_FILES="compose.yaml db_admin.py db_backup.sh"
# h6 这一趟会新建的：swap 的 .env 备份，部署文件的留底（放在换前那一版的发布目录里，20261111.2 及以前是
# releases/world-02-<发布号>/；cutover 照切换时的位置）。h1、h6 遇到已存在的就报，h6-clear-leftovers.sh 按同样的名字挪开。
BAK=$APP/.env.bak-$DAY-${PREV_RELEASE:-cutover}
if [ "$MODE" = swap ]; then SNAP=$(dirname "$PREV_BUILD")/deployed; else SNAP=$APP/releases/world-02-before-cutover/deployed; fi

# compose：固定目录、固定项目名、写全参数。dc 不接标准输入，dci 接（喂 SQL 用）。
dc() { (cd "$APP" && docker compose --project-directory "$APP" -p "$PROJECT" -f compose.yaml --env-file .env "$@" </dev/null); }
dci() { (cd "$APP" && docker compose --project-directory "$APP" -p "$PROJECT" -f compose.yaml --env-file .env "$@"); }
# 备份身份、强制只读事务的 psql（db_backup.sh 先核身份）；SQL 从参数或标准输入来。compose 的进度信息在标准错误上。
# 2>| 而不是 2>：h2 开了 noclobber，进程替换的 /dev/fd/N 已存在，普通重定向会被拒。
ro() { dci run --rm --no-deps -T db-backup psql -q "$@" 2>| >(grep -v -E '^ ?Container .* (Creating|Created|Starting|Started)' >&2); }
# 某个服务在本项目里的容器 id（停着的也算）；不用 container_name，按 compose 的标签找
cid() { docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" --filter "label=com.docker.compose.service=$1" | head -n 1; }
image_of() { docker inspect "$1" --format '{{.Config.Image}}' 2>/dev/null; }
# 容器 $1 跑的是不是引用 $2：Config.Image 就是 $2（docker 29 + compose 本机实测：<仓库>:<标签>@<镜像 id> 原样保留）；
# 也认 Config.Image 只剩 <仓库>:<标签>、但容器的镜像 id 就是 $2 的 digest 的情况（compose 版本不同时可能这样记）。
image_is() {
  local got
  got=$(image_of "$1") || return 1
  [ "$got" = "$2" ] && return 0
  case "$2" in *:*@sha256:*) ;; *) return 1 ;; esac
  [ "$got" = "${2%@*}" ] && [ "$(docker inspect "$1" --format '{{.Image}}' 2>/dev/null)" = "${2#*@}" ]
}
health_of() { docker inspect "$1" --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' 2>/dev/null; }
workdir_of() { docker inspect "$1" --format '{{ index .Config.Labels "com.docker.compose.project.working_dir" }}' 2>/dev/null; }
env_value() { awk -F= -v k="$1" '$1 == k {sub(/^[^=]*=/, ""); print}' "$APP/.env" | tail -n 1; }
# .env 给常驻服务 $1 的镜像，同 compose：world-mcp 没有（或空着）WORLD_MCP_IMAGE 就用 RUNTIME_API_IMAGE
env_ref() {
  local v
  case "$1" in
    runtime-api) env_value RUNTIME_API_IMAGE ;;
    runtime-worker) env_value RUNTIME_WORKER_IMAGE ;;
    world-mcp) v=$(env_value WORLD_MCP_IMAGE); [ -n "$v" ] || v=$(env_value RUNTIME_API_IMAGE); echo "$v" ;;
    *) return 1 ;;
  esac
}
sha() { sha256sum "$1" | cut -c1-64; }
now() { ro -tA -c "SELECT extract(epoch FROM clock_timestamp())"; }

# .env 的结构核对（不打值）：没有占位、没有旧变量名、项目名就是 PROJECT、权限 600。有问题就打印并返回 1。
env_problems() {
  local mode legacy bad=0
  mode=$(stat -c %a "$APP/.env" 2>/dev/null || stat -f %Lp "$APP/.env")
  [ "$mode" = 600 ] || { echo ".env 权限是 ${mode}，要 600"; bad=1; }
  if grep -Ev '^[[:space:]]*#' "$APP/.env" | grep -Eq 'CHANGE_ME|__[A-Z_]+__'; then echo ".env 里还有占位"; bad=1; fi
  legacy=$(grep -Eo '^(DATABASE_URL|DATABASE_URL_FILE|MIGRATION_DATABASE_URL|DATABASE_EXPECTED_[A-Z_]+|POSTGRES_ADMIN_[A-Z_]+|POSTGRES_OWNER_[A-Z_]+|POSTGRES_APP_USER|POSTGRES_APP_PASSWORD|POSTGRES_DB|POSTGRES_IMAGE|MINIO_[A-Z_]+|WORLD_OBJECT_STORE_[A-Z_]+)=' "$APP/.env" | tr -d '=' | tr '\n' ' ' || true)
  [ -z "$legacy" ] || { echo ".env 里有旧变量名（兼容层只在 compose 里）：$legacy"; bad=1; }
  [ "$(grep -c -xF "COMPOSE_PROJECT_NAME=$PROJECT" "$APP/.env")" = 1 ] || { echo ".env 的 COMPOSE_PROJECT_NAME 不是 $PROJECT"; bad=1; }
  return "$bad"
}

# 快照：迁移行、逐表行数与摘要、逐行摘要、gov_credentials 逐枚、各 scope 指纹（都不含 Worker 心跳表），备份身份只读。
snapshot() {  # $1 = before/after
  now > "$HERE/t-$1.txt"
  ro -tA -F "$TAB" -c "SELECT name, sha256, applied_at FROM schema_migrations ORDER BY name" > "$HERE/schema-$1.tsv"
  ro -tA -F "$TAB" -f - < "$HERE/fingerprint-tables.sql" > "$HERE/tables-$1.tsv"
  ro -tA -F "$TAB" -f - < "$HERE/snapshot-rows.sql" > "$HERE/rows-$1.tsv"
  ro -tA -F "$TAB" -f - < "$HERE/credentials-rows.sql" > "$HERE/creds-$1.tsv"
  ro -tA -F "$TAB" -f - < "$HERE/scope-fingerprint.sql" > "$HERE/scopes-$1.tsv"
  chmod 600 "$HERE"/*-"$1".tsv
  echo "快照 ${1}：迁移 $(grep -c '' "$HERE/schema-$1.tsv") 行，$(grep -c '' "$HERE/tables-$1.tsv") 张表，$(grep -c '' "$HERE/rows-$1.tsv") 行摘要，gov_credentials $(grep -c '' "$HERE/creds-$1.tsv") 枚，scope $(grep -c '' "$HERE/scopes-$1.tsv") 个"
}

# tables.tsv（表名、行数、md5）按 db_admin.py fingerprint 的公式合成总摘要，好和 db-fingerprint 的结果直接比
tables_sha() {
  python3 - "$1" <<'PY'
import hashlib, sys
digest = hashlib.sha256()
for line in open(sys.argv[1], encoding="utf-8"):
    table, count, md5 = line.rstrip("\n").split("\t")
    digest.update(f"{table}\0{count}\0{md5}\n".encode("utf-8"))
print(digest.hexdigest())
PY
}

# 部署文件和密钥文件容器里读得到吗：db_admin.py 由 uid 10001 读，db_backup.sh 由 uid 10001（11/12 起的 API 镜像；之前是去掉全部能力的 root）或部署用户读，
# 都要其他人可读；对象存储密钥要属主 10001 可读或其他人可读。CA 文件公开，644。有问题就打印并返回 1。
perm_problems() {
  local f k mode uid bad=0
  for f in compose.yaml db_admin.py db_backup.sh; do
    [ -f "$APP/$f" ] || continue
    mode=$(stat -c %a "$APP/$f" 2>/dev/null || stat -f %Lp "$APP/$f")
    [ $((8#$mode & 4)) != 0 ] || { echo "$f 的权限是 ${mode}：容器读不了，要 644"; bad=1; }
  done
  for f in object-store-access-key object-store-secret-key object-store-backup-access-key object-store-backup-secret-key; do
    [ -e "$APP/secrets/$f" ] || continue
    mode=$(stat -c %a "$APP/secrets/$f" 2>/dev/null || stat -f %Lp "$APP/secrets/$f")
    uid=$(stat -c %u "$APP/secrets/$f" 2>/dev/null || stat -f %u "$APP/secrets/$f")
    if { [ "$uid" = 10001 ] && [ $((8#$mode & 0400)) != 0 ]; } || [ $((8#$mode & 4)) != 0 ]; then :; else
      echo "secrets/$f 属主 ${uid}、权限 ${mode}：uid 10001 读不了，要 10001:0、440"; bad=1
    fi
  done
  for k in POSTGRES_CA_FILE OBJECT_STORE_CA_FILE; do
    f=$(env_value "$k")
    [ -n "$f" ] || continue
    case "$f" in /*) ;; *) f="$APP/${f#./}" ;; esac
    if [ ! -f "$f" ]; then echo "$k 指的文件不在"; bad=1; continue; fi
    mode=$(stat -c %a "$f" 2>/dev/null || stat -f %Lp "$f")
    [ $((8#$mode & 4)) != 0 ] || { echo "$k 指的文件权限是 ${mode}，要 644"; bad=1; }
  done
  return "$bad"
}

# cutover：新 .env 里除了库、MinIO 和项目名这些本来就要换的，其余键（镜像、端口、对外地址、租户、嵌入模型、Worker 标识……）
# 都要和旧栈的 .env 逐个相同。只比值、只打印键名。
old_env_problems() {
  python3 - "$OLD_ENV" "$APP/.env" <<'EOF'
import re, sys
def load(path):
    out = {}
    for line in open(path, encoding="utf-8"):
        line = line.rstrip("\n")
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            out[key] = value
    return out
old, new = load(sys.argv[1]), load(sys.argv[2])
replaced = re.compile(r"^(COMPOSE_PROJECT_NAME|POSTGRES_ADMIN_[A-Z_]+|POSTGRES_OWNER_[A-Z_]+|POSTGRES_APP_USER|"
                      r"POSTGRES_APP_PASSWORD|POSTGRES_DB|POSTGRES_IMAGE|MINIO_[A-Z_]+)$")
carried = [k for k in old if not replaced.match(k)]
missing = sorted(k for k in carried if k not in new)
differ = sorted(k for k in carried if k in new and new[k] != old[k])
print(f"旧 .env 的 {len(old)} 个键里要带过来的 {len(carried)} 个：新 .env 缺 {missing or '无'}，值不同 {differ or '无'}")
sys.exit(1 if missing or differ else 0)
EOF
}

last_json() { tail -n 1 "$1" | python3 -c 'import json, sys; json.loads(sys.stdin.read()); print("ok")' >/dev/null 2>&1; }
