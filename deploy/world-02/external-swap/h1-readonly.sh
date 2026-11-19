#!/bin/bash
# 外接版换版的只读核对（上传之后、备份之前）：由自带库时期的 h1-readonly（world-swap-20261109.1）改出。
#   和自带库时期不同：
#   - 只核三个应用容器（runtime-api、runtime-worker、world-mcp），按 compose 标签找，不认容器名；库和 MinIO 不在本机；
#   - compose 在固定目录 $APP 执行、项目名 $PROJECT，核容器的 working_dir 就是这个目录；
#   - 库经 db-preflight（三个身份、证据桶）和 db-backup（备份身份、只读）读，不 docker exec 进数据库容器；
#   - 对象存储凭据在固定目录的 secrets/ 里，不随发布号复制，也就不再要 sudo。
#   cutover：新项目不该有任何容器，旧项目 $OLD_PROJECT 的容器都不该在跑，两个本机端口没人监听；
#     库是刚恢复的，备份身份取的指纹必须等于 kit.env 的 BASELINE_FINGERPRINT。
#   swap：三个应用容器 healthy、跑的是 $PREV_RELEASE；上传的构建哈希与清单对得上；各读取目录的凭证实际认证一次。
#     新版必须是新命名 tkos/world-ontology-*，.env 将写成 <仓库>:v<版本>-amd64@sha256:<镜像 id>（11/16 本人定：按 digest 锁定，
#     docker ps 显示名字和版本），主机镜像库要能按 digest 找镜像；换前那一版（回滚用）按 .env 上现有的写法认，旧命名也认。
#     world-mcp 跑的是 .env 给它的那一串：WORLD_MCP_IMAGE，没有这一行（20261116.2 及以前）就是 RUNTIME_API_IMAGE。
#     开头先核服务版本（A18）：新包构建清单的 version 不能等于线上 API 自己报的 openapi 版本；读不到或相同就停。
#   会改什么：不写库；只在套件目录写 h1-preflight.*、h1-fingerprint.json（db-preflight、db-backup 是 --rm 的一次性容器）。
#   成功标记：最后一行 READONLY_OK；有不符合预期的项就逐条打印「不对：…」，以 READONLY_CHECK_FAILED 结束（退出码 1），不中途停。
#     唯一的例外是 swap 开头的服务版本预检：读不到或新旧相同，打印「停下：…」、退出码 2，后面几节都不核。
# 用法（本机）：S "bash $H/h1-readonly.sh" 2>&1 | tee "$P/h1-output.txt"
set -uo pipefail
# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
bad=0
no() { echo "不对：$*"; bad=1; }
echo "模式 ${MODE}，发布号 ${RELEASE}，固定目录 ${APP}，项目 $PROJECT"
if [ "$MODE" = swap ]; then
  if [ -n "$RUNTIME_NEW" ] && [ -n "$WORKER_NEW" ] && [ -n "$MCP_NEW" ]; then echo "新版镜像（.env 将这样写）：${RUNTIME_NEW}、${WORKER_NEW}、$MCP_NEW"
  else no "新版 $RELEASE 不是新命名 tkos/world-ontology-*、构建清单没有合法的 version 或 images.mcp，或 $BUILD 的构建清单读不了（原因见上面 image_refs 那行）"; fi
  if [ -n "$RUNTIME_OLD" ] && [ -n "$WORKER_OLD" ] && [ -n "$MCP_OLD" ]; then echo "换前那一版（回滚用）：${RUNTIME_OLD}、${WORKER_OLD}、world-mcp $MCP_OLD"
  else no "换前 $PREV_RELEASE 的构建清单（${PREV_BUILD}）读不了或对不上（原因见上面 image_refs 那行；20261111.2 及以前的在 releases/world-02-<发布号>/build）"; fi
  # A18（11/12 本人定）：服务每次换版都要换版本号。新包的版本取上传构建的清单（build_images.py 从 pyproject 写进 version），
  # 线上的取正在跑的 API 自己报的 openapi info.version（和本节探活同一个本机端口；h6、h7 换后也这样核）。
  # 读不到、或两者相同，就停在这里，后面几节都不核。
  stop() { echo "停下：$*"; exit 2; }
  new_version=$(python3 -c 'import json, sys; v = json.load(open(sys.argv[1], encoding="utf-8")).get("version"); print(v if isinstance(v, str) else "")' \
    "$BUILD/build-manifest.json" 2>/dev/null) || new_version=
  live_version=$(curl -fsS --max-time 10 "http://127.0.0.1:$API_PORT/openapi.json" 2>/dev/null | python3 -c \
    'import json, sys; v = (json.load(sys.stdin).get("info") or {}).get("version"); print(v if isinstance(v, str) else "")' 2>/dev/null) || live_version=
  [ -n "$new_version" ] || stop "读不到新包的服务版本（$BUILD/build-manifest.json 的 version）：构建没上传、或不是 build_images.py 出的清单"
  [ -n "$live_version" ] || stop "读不到线上正在跑的服务版本（http://127.0.0.1:$API_PORT/openapi.json 的 info.version）：API 没起或答复不对，先人工看"
  echo "服务版本：线上 ${live_version}，新包 $new_version"
  [ "$new_version" != "$live_version" ] || stop "新包的服务版本 $new_version 和线上正在跑的相同：每次换版都要换版本号（A18），先改版本号、重新构建再来"
  [ "$new_version" = "$OPENAPI_VERSION" ] || no "kit.env 的 OPENAPI_VERSION 是 ${OPENAPI_VERSION}，新包是 ${new_version}：h6、h7 按 OPENAPI_VERSION 核换后的版本，改成 $new_version"
fi

echo "## 0 容器"
docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}}  {{.Image}}  {{.Status}}'
if [ "$MODE" = cutover ]; then
  n=$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" | grep -c . || true)
  [ "$n" = 0 ] && echo "新项目 $PROJECT 还没有容器" || no "新项目 $PROJECT 已有 $n 个容器（cutover 应为 0）"
  echo "-- 旧项目 ${OLD_PROJECT}："
  docker ps -a --filter "label=com.docker.compose.project=$OLD_PROJECT" --format '{{.Names}}  {{.Image}}  {{.Status}}'
  running=$(docker ps -q --filter "label=com.docker.compose.project=$OLD_PROJECT" | grep -c . || true)
  [ "$running" = 0 ] && echo "旧项目没有在跑的容器" || no "旧项目 $OLD_PROJECT 有 $running 个容器在跑：两个项目不能同时起"
  for port in "$API_PORT" "$MCP_PORT"; do
    if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$port/"; then no "127.0.0.1:$port 有人在监听"; else echo "127.0.0.1:$port 没人监听"; fi
  done
else
  for svc in $RESIDENT; do
    c=$(cid "$svc"); want=$(service_ref "$svc" OLD)
    if [ -n "$c" ] && image_is "$c" "$want" && [ "$(health_of "$c")" = healthy ]; then
      echo "  ${svc}：$want healthy"
    else
      no "$svc 应是 $want 且 healthy，实际 ${c:+$(image_of "$c") $(health_of "$c")}${c:-不存在}"
    fi
    [ -z "$c" ] || [ "$(workdir_of "$c")" = "$APP" ] || no "$svc 的 compose working_dir 不是 ${APP}：$(workdir_of "$c")"
  done
  curl -fsS http://127.0.0.1:$API_PORT/v1/health >/dev/null && echo "API /v1/health 200" || no "API /v1/health 不通"
fi

echo "## 1 磁盘与内存"
df -h "$APP" /
free -h 2>/dev/null || true
avail=$(df -Pk "$APP" | awk 'NR==2 {print int($4 / 1048576)}')
[ "$avail" -ge 5 ] || no "$APP 所在分区可用不足 5 GiB：${avail} GiB"

echo "## 2 固定目录与 .env（只列键名、不打值）"
for f in compose.yaml db_admin.py db_backup.sh .env secrets/object-store-access-key secrets/object-store-secret-key; do
  [ -f "$APP/$f" ] && echo "在：$f" || no "缺 $APP/$f"
done
for f in secrets/object-store-backup-access-key secrets/object-store-backup-secret-key; do
  [ -f "$APP/$f" ] && echo "在：$f" || echo "没有：${f}（桶的只读备份账号；没有它 h2 列不了证据桶的版本）"
done
for d in secrets backups; do
  m=$(stat -c %a "$APP/$d" 2>/dev/null || stat -f %Lp "$APP/$d" 2>/dev/null)
  [ "$m" = 700 ] && echo "$d/ 权限 700" || no "$APP/$d 的权限是 ${m:-不存在}，要 700"
done
if [ -f "$APP/.env" ]; then
  keys=$(grep -E -o '^[A-Za-z_][A-Za-z0-9_]*=' "$APP/.env" | tr -d '=' | sort)
  echo "$keys" | tr '\n' ' '; echo
  echo "键 $(echo "$keys" | grep -c .) 个，键集合 sha256 $(echo "$keys" | sha256sum | cut -c1-16)"
  [ -z "$(echo "$keys" | uniq -d)" ] || no ".env 有重复键：$(echo "$keys" | uniq -d | tr '\n' ' ')"
  env_problems || no ".env 的结构（见上一行）"
  # 11/12 以前的部署文件里 db-backup 用 POSTGRES_CLIENT_IMAGE（tkos/offline-postgres-pgvector）；现行 compose 还这样写时
  # h1、h2 都要它在（主机上没有就从 v0.10.0 离线包的 images.tar.gz 重新 docker load）。新部署文件的 db-backup 用 API 镜像。
  image_keys="RUNTIME_API_IMAGE RUNTIME_WORKER_IMAGE"
  [ -z "$(env_value WORLD_MCP_IMAGE)" ] || image_keys="$image_keys WORLD_MCP_IMAGE"
  if grep -q 'POSTGRES_CLIENT_IMAGE' "$APP/compose.yaml" 2>/dev/null; then image_keys="$image_keys POSTGRES_CLIENT_IMAGE"; fi
  for k in $image_keys; do
    v=$(env_value "$k"); echo "  $k=$v"
    if docker image inspect "$v" >/dev/null 2>&1; then echo "  镜像在：$v"
    elif [ "$k" = POSTGRES_CLIENT_IMAGE ]; then no "镜像不在：${v}（现行 compose 的 db-backup 要它，h1 第 6 节、h2 都靠它：先从 v0.10.0 离线包重新 docker load）"
    else no "镜像不在：$v"; fi
  done
  if [ "$MODE" = cutover ]; then
    [ "$(env_value RUNTIME_API_IMAGE)" = "$RUNTIME_NEW" ] && [ "$(env_value RUNTIME_WORKER_IMAGE)" = "$WORKER_NEW" ] \
      || no "cutover 时 .env 的两个应用镜像应已是 $RELEASE"
  else
    for svc in $RESIDENT; do
      [ "$(env_ref "$svc")" = "$(service_ref "$svc" OLD)" ] || no ".env 给 $svc 的镜像不是换前的 ${PREV_RELEASE}：$(env_ref "$svc")"
    done
    for img in "$RUNTIME_OLD" "$WORKER_OLD" "$MCP_OLD"; do docker image inspect "$img" >/dev/null 2>&1 || no "回滚要用的镜像不在：$img"; done
    # 新版还没加载，用换前那版试主机镜像库能不能按 <仓库>@<镜像 id> 找镜像（只读）
    if [ -z "$RUNTIME_OLD" ]; then echo "  换前那版的引用取不到（见开头），不试按 digest 找镜像"
    elif digest_lookup_ok "$RUNTIME_OLD"; then echo "  镜像库能按 digest 找镜像（用换前的 API 镜像试的）"
    else no "主机镜像库按 <仓库>@<镜像 id> 找不到换前的 API 镜像：新版 .env 按 digest 引用会起不来，先报本人"; fi
    # h6 加载新版后按镜像 id 打上 <仓库>:v<版本>-amd64（含 world-mcp 那个）；同名标签已指向别的镜像，h6 会改指这一版。只提示
    for img in "$RUNTIME_NEW" "$WORKER_NEW" "$MCP_NEW"; do
      [ -n "$img" ] || continue
      name=${img%@*} iid=${img#*@}
      was=$(docker image inspect "$name" --format '{{.Id}}' 2>/dev/null || true)
      if [ -z "$was" ]; then echo "  标签 $name 主机上还没有：h6 加载后打上"
      elif [ "$was" = "$iid" ]; then echo "  标签 $name 已指向这一版"
      else echo "  注意：标签 $name 现在指向 ${was:7:12}（另一次构建），h6 会改指这一版 ${iid:7:12}"; fi
    done
  fi
fi
perm_problems || no "部署文件或密钥文件的权限（见上一行）"
if [ "$MODE" = cutover ]; then
  if [ -z "$OLD_ENV" ]; then no "cutover 要在 kit.env 里给 OLD_ENV（旧栈的 .env）"
  elif [ ! -r "$OLD_ENV" ]; then no "读不了 $OLD_ENV"
  else old_env_problems || no "新 .env 没把旧栈的非库变量原样带过来（见上一行）"; fi
fi
echo "-- 固定目录里的部署文件和套件随带的那份（h6 会把套件的装上；不同就会换）"
for f in $DEPLOY_FILES; do
  if [ ! -f "$HERE/deploy/$f" ]; then no "套件里缺 deploy/$f"; continue; fi
  have=$( [ -f "$APP/$f" ] && sha "$APP/$f" || echo 无)
  echo "  ${f}：现行 ${have:0:16}，套件 $(sha "$HERE/deploy/$f" | cut -c1-16)$( [ "$have" = "$(sha "$HERE/deploy/$f")" ] && echo "（相同）" || echo "（h6 会换）")"
done
if [ -f "$APP/compose.yaml" ]; then dc config --quiet && echo "compose config 通过" || no "compose config 不通过"; fi

echo "## 3 nginx（这套件不改，只核现行仍是预期那份）"
if [ -z "${NGINX_LIVE:-}" ]; then
  echo "NGINX_LIVE 留空：不核"
elif [ -r "$NGINX_LIVE" ]; then
  s=$(sha "$NGINX_LIVE"); echo "现行 $NGINX_LIVE sha256 $s"
  [ "$s" = "$NGINX_SHA" ] || no "与预期不同，先人工看"
else
  no "读不了 $NGINX_LIVE"
fi

echo "## 4 上传的构建"
if [ "$MODE" = cutover ]; then
  echo "cutover 不换代码版本：只核 $RELEASE 的镜像在（第 2 节）和源码目录在"
  [ -f "$SRC/deploy/world-02/smoke.py" ] && echo "在：$SRC/deploy/world-02/smoke.py" || no "缺 $SRC/deploy/world-02/smoke.py（h7 要用）"
elif [ -f "$BUILD/SHA256SUMS" ]; then
  (cd "$BUILD" && sha256sum -c --quiet SHA256SUMS) && echo "构建的哈希对" || no "构建的哈希不对"
  python3 - "$BUILD/build-manifest.json" "$COMMIT" "$RELEASE-amd64" "$RELEASE" <<'PY' || no "构建清单不是这一版 / amd64 / 这个提交"
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
got = tuple(m.get(k) for k in ("commit", "tag", "architecture", "release"))
print("build-manifest:", json.dumps(dict(zip(("commit", "tag", "architecture", "release"), got))))
sys.exit(0 if got == (sys.argv[2], sys.argv[3], "amd64", sys.argv[4]) else 1)
PY
  [ ! -e "$SRC" ] && echo "空：$SRC" || no "已存在：${SRC}（上次 h6 停下留下的？先跑 h6-clear-leftovers.sh，再重跑 h2、h6）"
else
  no "构建还没上传到 $BUILD"
fi
[ ! -e "$BAK" ] || no "已存在：${BAK}（上次 h6 停下留下的？先跑 h6-clear-leftovers.sh，再重跑 h2、h6）"

echo "## 5 预检：三个身份与证据桶（db-preflight，只读）"
if dc run --rm --no-deps -T db-preflight > "$HERE/h1-preflight.json" 2> "$HERE/h1-preflight.err"; then :; else no "db-preflight 不通过（见下一行的 problems）"; fi
tail -n 1 "$HERE/h1-preflight.json"
python3 - "$HERE/h1-preflight.json" "${EXPECT_RETENTION:-GOVERNANCE 30}" <<'PY' || no "证据桶的默认保留不是预期的模式与天数"
import json, sys
report = json.loads(open(sys.argv[1], encoding="utf-8").read().strip().splitlines()[-1] or "{}")
store = report.get("object_store") or {}
mode, days = sys.argv[2].split()
print(f"证据桶：版本化 {store.get('versioning')}，对象锁 {store.get('object_lock')}，默认保留 {store.get('retention_mode')} {store.get('retention_days')} 天；"
      f"镜像认 CA 文件 {store.get('image_supports_ca_file')}，连接池逐条核身份 {report.get('image_pool_identity_check')}")
sys.exit(0 if (store.get("retention_mode"), str(store.get("retention_days"))) == (mode, days) else 1)
PY
chmod 600 "$HERE"/h1-preflight.*

echo "## 6 库：迁移、表、RLS（备份身份、只读）"
m=$(ro -tA -F ' ' -c "SELECT count(*), max(name) FROM schema_migrations")
echo "migrations: $m"
[ "$m" = "$ROWS_BEFORE $HEAD_BEFORE" ] || no "迁移不是 $ROWS_BEFORE 行、head $HEAD_BEFORE"
r=$(ro -tA -F ' ' -c "SELECT count(*), count(*) FILTER (WHERE c.relrowsecurity AND c.relforcerowsecurity) FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname LIKE 'gov_%'")
echo "gov 表 / ENABLE+FORCE RLS: $r"
# 这趟有新迁移时换前的张数会少于 FORCED_AFTER，只核全部 FORCE；没有新迁移时张数也要对上。
set -- $r
[ "${1:-0}" = "${2:-x}" ] || no "有 gov 表没有 ENABLE+FORCE RLS"
[ -n "$ADDED" ] || [ "${1:-0}" = "$FORCED_AFTER" ] || no "gov 表不是 $FORCED_AFTER 张"
ro <<'SQL'
\pset footer off
SELECT pg_size_pretty(pg_database_size(current_database())) AS database_size,
       (SELECT count(*) FROM pg_tables WHERE schemaname = 'public') AS public_tables,
       (SELECT count(*) FROM gov_credentials) AS credentials,
       (SELECT count(*) FROM gov_scopes) AS scopes;
SQL
echo "scope  tenant  objects  revisions  events  receipts  fingerprint"
ro -tA -F '  ' -f - < "$HERE/scope-fingerprint.sql"
if dc run --rm --no-deps -T db-fingerprint > "$HERE/h1-fingerprint.json" 2>/dev/null; then
  fp=$(python3 -c 'import json, sys; print(json.loads(open(sys.argv[1]).read().strip().splitlines()[-1])["sha256"])' "$HERE/h1-fingerprint.json")
  echo "备份身份取的指纹：$fp"
  if [ "$MODE" = cutover ]; then
    [ "$fp" = "$BASELINE_FINGERPRINT" ] && echo "＝ 最后一次导出时的指纹" || no "指纹不等于 BASELINE_FINGERPRINT：恢复出来的库和导出的不一样"
  fi
else
  no "db-fingerprint 失败"
fi

echo "## 7 读取目录的凭证各认证一次"
if [ "$MODE" = cutover ]; then
  echo "cutover：API 还没起，h7 再认证"
elif [ -z "${READ_DIRS:-}" ]; then
  echo "READ_DIRS 为空：不做"
else
  # shellcheck disable=SC2086
  python3 "$HERE/auth_probe.py" record http://127.0.0.1:$API_PORT "$READ_ROOT" - h1 $READ_DIRS || no "有读取目录没有能认证的 ops-verify（哪个目录、怎么补见上面）"
fi

if [ "$bad" = 0 ]; then echo READONLY_OK; else echo READONLY_CHECK_FAILED; exit 1; fi
