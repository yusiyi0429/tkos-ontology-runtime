#!/bin/bash
# 外接版的换版（swap）或外接切换当天第一次起新项目（cutover）：由自带库时期的 h6-swap（world-swap-20261109.1）改出。
#   和自带库时期不同：
#   - compose 一律在固定目录 $APP 执行，项目名 $PROJECT，参数写全；不再 cd 进发布目录，也不再复制 MinIO 密钥（在 $APP/secrets/，不随版本走）；
#   - 只动三个应用容器；库和对象存储不在本机，这里不起、不停任何数据服务；
#   - migrate、grants、verify 用迁移身份（db-grants），快照用备份身份（db-backup，只读）；开工前先跑 db-preflight；
#   - 部署文件（compose.yaml、db_admin.py、db_backup.sh）来自套件的 deploy/：和现行的不同就先把现行的留底到
#     换前那一版的发布目录（$PREV_BUILD 的上一级）下的 deployed/，再换上。这就是规范说的「配置做不可变快照」的最小做法。
#   swap 做什么：核上传的构建 → 加载两个镜像、打上 <仓库>:v<版本>-amd64 标签（API 镜像另打 world-mcp 用的
#     tkos/world-ontology-mcp:v<版本>-amd64）、解源码 → .env 只改三个镜像引用（RUNTIME_API_IMAGE、RUNTIME_WORKER_IMAGE、
#     WORLD_MCP_IMAGE，换前没有最后这一行就补上），都写成
#     <仓库>:v<版本>-amd64@sha256:<镜像 id>（按 digest 锁定，docker ps 显示名字和版本；先备份）→ 装部署文件 → 预检 →
#     换前认证并读取 → 停 world-mcp、API、Worker → 换前快照 → migrate → grants、verify → 起 API、Worker、world-mcp → 本机探活 → 换后快照。
#   cutover 做什么：守卫（新项目没有容器、旧项目都停着、两个本机端口没人监听、备份身份取的指纹等于 BASELINE_FINGERPRINT）→
#     装部署文件 → 预检 → 换前快照 → migrate（应用的应为空）→ grants、verify → 起服务 → 本机探活 → 换后快照。不换镜像、不改 .env。
#   成功标记：最后一行 SWAP_DONE。失败：任何一步不对就停在原地，打印「停下：…」与当前阶段的回退提示，不自动重试、不自动回滚。
# 用法（本机）：S "bash $H/h6-swap.sh" 2>&1 | tee "$P/h6-output.txt"
#
# 回退边界：
#   swap：「停 API」之前失败，服务与库都没动（最多改了 .env、换了部署文件），按提示把这一趟改过的一起拷回即可（只回 .env 不行：
#     新部署文件的 db-backup 用 .env 里的 API 镜像，旧 .env 的那版可能不带 PG 客户端）；停 API 之后，拷回 .env 与部署文件、
#     在固定目录里按 .env 重新起三个容器（库不回退；迁移只追加，换前确认过旧代码能容忍新表）。
#   cutover：没有回到旧栈这条路（旧项目不许起）。起服务之前失败，什么都没写（迁移和授权都是幂等的）；起服务之后出问题，
#     先停新项目的三个容器、报本人。新库一旦有写入，回切要先冻结、对账（ADR-0019 第 8 节），本人另批。
set -euo pipefail
# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
# $BAK（.env 备份）、$SNAP（部署文件留底）在 lib.sh 里定，h6-clear-leftovers.sh 按同样的名字找
STAGE=guards
# 第 3 步这一趟留了底、要换部署文件时才置 1。回退提示按它决定拷不拷回部署文件，不看 $SNAP 在不在（可能是上一趟留下的）
SNAPPED=

# 拷回这一趟改过的文件，只打印一行命令（什么都没改就打印空行）：swap 的 .env 从 $BAK；部署文件这一趟留过底才从 $SNAP 拷回。
restore_files() {
  local f cmd=""
  if [ "$MODE" = swap ]; then cmd="cp -p '$BAK' '$APP/.env'"; fi
  if [ -n "$SNAPPED" ]; then
    for f in $DEPLOY_FILES; do cmd="${cmd:+$cmd && }cp -p '$SNAP/$f' '$APP/$f'"; done
  fi
  echo "$cmd"
}
restore() {
  if [ "$MODE" = cutover ]; then
    echo "停新项目的三个应用容器：(cd '$APP' && docker compose --project-directory '$APP' -p '$PROJECT' -f compose.yaml --env-file .env" \
         "--profile remote-mcp stop world-mcp runtime-worker runtime-api)；然后报本人。不要起旧项目。"
    return
  fi
  echo "$(restore_files) &&" \
       "(cd '$APP' && docker compose --project-directory '$APP' -p '$PROJECT' -f compose.yaml --env-file .env up -d --no-deps --no-build --pull never --wait runtime-api runtime-worker" \
       "&& docker compose --project-directory '$APP' -p '$PROJECT' -f compose.yaml --env-file .env --profile remote-mcp up -d --no-deps --no-build --pull never --wait world-mcp)"
}
hint() {
  case "$STAGE" in
    guards) echo "回退：什么都没改。" ;;
    unpacked) echo "回退：服务、库、.env 都没动（只解了源码、加载了镜像、打了 v<版本> 标签）。" ;;
    env)
      if [ -n "$SNAPPED" ] && [ "$MODE" = swap ]; then echo "回退：服务与库没动；.env 和部署文件都换了，一起拷回（只回 .env 会成新部署文件配旧 .env）："
      elif [ -n "$SNAPPED" ]; then echo "回退：服务与库没动；部署文件换了，拷回："
      elif [ "$MODE" = swap ]; then echo "回退：服务与库没动；.env 改了、部署文件没换，拷回 .env："
      else echo "回退：服务与库没动；部署文件没换，不用拷回。"; return; fi
      restore_files ;;
    stopped|migrating|migrated|starting)
      head=$(ro -tA -c "SELECT count(*) || ' ' || max(name) FROM schema_migrations" 2>/dev/null || echo "查不了")
      echo "现在的迁移：$head"
      echo "回退（库不回退；迁移已提交也适用）："
      restore
      echo "回之前先回本机看 $HERE 下的输出；整库恢复要本人另批。" ;;
    *) echo "阶段 $STAGE" ;;
  esac
}
DIED=
die() { DIED=1; echo "停下：${*}（阶段 ${STAGE}）"; hint; exit 2; }
trap 'rc=$?; if [ "$rc" != 0 ] && [ -z "$DIED" ]; then echo "停下：上面这一节的命令失败，退出码 ${rc}（阶段 ${STAGE}）"; hint; fi' EXIT

echo "== 0 守卫（模式 ${MODE}，发布号 ${RELEASE}）"
for f in compose.yaml db_admin.py db_backup.sh .env secrets/object-store-access-key secrets/object-store-secret-key; do
  if [ ! -f "$APP/$f" ]; then die "缺 $APP/$f"; fi
done
for f in $DEPLOY_FILES; do if [ ! -f "$HERE/deploy/$f" ]; then die "套件里缺 deploy/$f"; fi; done
for f in reads.py auth_probe.py ops_reader.py image_refs.py fingerprint-tables.sql snapshot-rows.sql credentials-rows.sql scope-fingerprint.sql; do
  if [ ! -f "$HERE/$f" ]; then die "缺 $HERE/$f"; fi
done
if ! env_problems; then die ".env 的结构不对"; fi
if ! perm_problems; then die "部署文件或密钥文件的权限不对"; fi
if [ "$MODE" = cutover ]; then
  if [ -z "$OLD_ENV" ] || ! old_env_problems; then die "新 .env 没把旧栈 .env（OLD_ENV）的非库变量原样带过来"; fi
  if [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")" ]; then die "新项目 $PROJECT 已有容器：cutover 只能在它还空着时跑"; fi
  if [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$OLD_PROJECT")" ]; then die "旧项目 $OLD_PROJECT 有容器在跑"; fi
  for port in "$API_PORT" "$MCP_PORT"; do
    if curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$port/"; then die "127.0.0.1:$port 有人在监听"; fi
  done
  if [ "$(env_value RUNTIME_API_IMAGE)" != "$RUNTIME_NEW" ] || [ "$(env_value RUNTIME_WORKER_IMAGE)" != "$WORKER_NEW" ]; then
    die ".env 的两个应用镜像不是 ${RELEASE}（cutover 不换代码版本）"
  fi
  for img in "$RUNTIME_NEW" "$WORKER_NEW"; do
    if ! docker image inspect "$img" >/dev/null 2>&1; then die "镜像不在主机上：$img"; fi
  done
  fp=$(dc run --rm --no-deps -T db-fingerprint 2>/dev/null | tail -n 1 | python3 -c 'import json, sys; print(json.loads(sys.stdin.read())["sha256"])') \
    || die "db-fingerprint 失败"
  if [ "$fp" != "$BASELINE_FINGERPRINT" ]; then die "备份身份取的指纹 ${fp:0:16}… 不等于 BASELINE_FINGERPRINT：恢复出来的库和导出的不一样"; fi
  echo "恢复出来的库的指纹＝最后一次导出：${fp:0:16}…"
else
  if [ -z "$RUNTIME_NEW" ] || [ -z "$WORKER_NEW" ] || [ -z "$MCP_NEW" ]; then die "新版 $RELEASE 不是新命名 tkos/world-ontology-*、构建清单没有合法的 version 或 images.mcp，或读不了（见上面 image_refs 那行）"; fi
  if [ -z "$RUNTIME_OLD" ] || [ -z "$WORKER_OLD" ] || [ -z "$MCP_OLD" ]; then die "换前 $PREV_RELEASE 的构建清单（${PREV_BUILD}）读不了或对不上（见上面 image_refs 那行；20261111.2 及以前的在 releases/world-02-<发布号>/build）"; fi
  for svc in runtime-api world-mcp; do
    c=$(cid "$svc") want=$(service_ref "$svc" OLD)
    if [ -z "$c" ] || ! image_is "$c" "$want"; then die "$svc 跑的不是 $want"; fi
    if [ "$(workdir_of "$c")" != "$APP" ]; then die "$svc 的 compose working_dir 不是 $APP"; fi
  done
  c=$(cid runtime-worker)
  if [ -z "$c" ] || ! image_is "$c" "$WORKER_OLD"; then die "runtime-worker 跑的不是 $WORKER_OLD"; fi
  for img in "$RUNTIME_OLD" "$WORKER_OLD" "$MCP_OLD"; do
    if ! docker image inspect "$img" >/dev/null 2>&1; then die "回滚要用的镜像不在主机上：$img"; fi
  done
  for svc in $RESIDENT; do
    if [ "$(env_ref "$svc")" != "$(service_ref "$svc" OLD)" ]; then die ".env 给 $svc 的镜像不是 $PREV_RELEASE 的：先人工看"; fi
  done
  if [ -e "$SRC" ] || [ -e "$BAK" ]; then
    die "目标已存在：$SRC 或 ${BAK}。上一次 h6 停下留下的？先跑 h6-clear-leftovers.sh（核过服务、.env、部署文件和库都在换前才改名挪开，不删），再重跑 h2、h6"
  fi
  if ! (cd "$BUILD" && sha256sum -c --quiet SHA256SUMS); then die "构建的哈希不对：$BUILD"; fi
  if ! python3 - "$BUILD/build-manifest.json" "$COMMIT" "$RELEASE-amd64" <<'PY'
import json, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
sys.exit(0 if (m.get("commit"), m.get("tag"), m.get("architecture")) == (sys.argv[2], sys.argv[3], "amd64") else 1)
PY
  then die "构建清单不是 ${COMMIT} / $RELEASE-amd64 / amd64"; fi
fi
# 最新的那趟 h2 本身要完整：停下或 INCONSISTENT 的那趟没有 manifest.json，不退回去用更早的。每日备份（backups/daily/）不算。
# 挑「最新的那项」按 backups/ 下各项的修改时间；新鲜度（比本脚本新、不超过 BACKUP_MAX_AGE_MIN）看 manifest.json 的修改时间，
# 不看目录的：prune --apply 删掉过期导出会刷新目录的修改时间。导出还在、没改过，按 SHA256SUMS 核。
NEWEST=$(ls -1t "$APP/backups/" 2>/dev/null | grep -vx daily | head -n 1 || true)
NB=$APP/backups/$NEWEST
if [ -z "$NEWEST" ] || [ ! -f "$NB/manifest.json" ] || [ ! -f "$NB/SHA256SUMS" ] || [ ! "$NB/manifest.json" -nt "$HERE/h6-swap.sh" ]; then
  die "没有比本脚本新的完整备份：先跑 h2-backup.sh"
fi
if [ -z "$(find "$NB/manifest.json" -maxdepth 0 -mmin "-${BACKUP_MAX_AGE_MIN:-240}")" ]; then die "最新备份 $NEWEST 已超过 ${BACKUP_MAX_AGE_MIN:-240} 分钟：重跑 h2，再紧接着换版"; fi
if ! (cd "$NB" && sha256sum -c --quiet SHA256SUMS); then die "最新备份 $NEWEST 的文件和它的 SHA256SUMS 对不上（导出被删或改过）：重跑 h2"; fi
if [ "$(grep -c '' "$NB/schema-migrations.tsv")" != "$ROWS_BEFORE" ]; then die "最新备份里的迁移不是 $ROWS_BEFORE 行"; fi
echo "最新备份：$NEWEST"
m=$(ro -tA -F ' ' -c "SELECT count(*), max(name) FROM schema_migrations")
if [ "$m" != "$ROWS_BEFORE $HEAD_BEFORE" ]; then die "换前迁移不是 $ROWS_BEFORE 行、head ${HEAD_BEFORE}：$m"; fi
docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}} {{.Image}} {{.Status}}' > "$HERE/containers-before.txt"

if [ "$MODE" = swap ]; then
  echo "== 1 加载两个镜像、打标签、解源码（不影响正在跑的服务）"
  STAGE=unpacked
  gunzip -c "$BUILD/world-ontology-$RELEASE-amd64-images.tar.gz" | docker load
  python3 - "$BUILD/build-manifest.json" <<'PY' || die "加载后的镜像 id 与构建清单不一致"
import json, subprocess, sys
images = json.load(open(sys.argv[1], encoding="utf-8"))["images"]
for entry in images.values():
    got = subprocess.run(["docker", "image", "inspect", entry["tag"], "--format", "{{.Id}}"], capture_output=True, text=True).stdout.strip()
    print(entry["tag"], got[:19], "OK" if got == entry["id"] else "不一致")
    if got != entry["id"]:
        sys.exit(1)
PY
  # 11/16 本人定：docker ps 要看得出名字和版本。.env 写 <仓库>:v<版本>-amd64@<镜像 id>；docker ps 在主机上同仓库还有
  # 指向这个镜像的标签时显示 <仓库>:v<版本>-amd64，一个都没有了就只显示镜像 id（本机 docker 29 实测）。按镜像 id 打上
  # v<版本> 标签：docker images 看得到版本，以后删了 <发布号> 标签 docker ps 也照样显示名字。
  # 已有同名标签指向别的镜像（比如 GitHub Release 离线包里同版本号、另一次构建的镜像）就改指这一版，那个镜像本身不动。
  # world-mcp 的 tkos/world-ontology-mcp 同理：主机上这个仓库没有指向 API 镜像的标签，world-mcp 在 docker ps 上就只显示镜像 id。
  for img in "$RUNTIME_NEW" "$WORKER_NEW" "$MCP_NEW"; do
    name=${img%@*} iid=${img#*@}
    was=$(docker image inspect "$name" --format '{{.Id}}' 2>/dev/null || true)
    if [ "$was" = "$iid" ]; then echo "标签已在：$name → ${iid:7:12}"; continue; fi
    docker tag "$iid" "$name" || die "打不上标签 $name"
    [ "$(docker image inspect "$name" --format '{{.Id}}' 2>/dev/null)" = "$iid" ] || die "标签 $name 没有指向 ${iid:0:19}"
    echo "打上标签：$name → ${iid:7:12}${was:+（原来指向 ${was:7:12}，已改指这一版）}"
  done
  for img in "$RUNTIME_NEW" "$WORKER_NEW" "$MCP_NEW"; do
    if ! docker image inspect "$img" >/dev/null 2>&1; then die "加载后按 digest 找不到 ${img}：主机镜像库不支持按 digest 引用（.env 还没改），先报本人"; fi
  done
  mkdir -p "$SRC"
  tar -xzf "$BUILD/world-ontology-$RELEASE-src.tar.gz" -C "$SRC"
  got=$(cd "$SRC/src/memory_service_app/migrations" && ls -1 ./*.sql | sed 's#^\./##' | tail -n 1)
  if [ "$(ls "$SRC"/src/memory_service_app/migrations/*.sql | wc -l | tr -d ' ')" != "$ROWS_AFTER" ] || [ "$got" != "$HEAD_AFTER" ]; then
    die "新源码的迁移不是 $ROWS_AFTER 个、或最后一个不是 ${HEAD_AFTER}：${got}"
  fi
  for f in db_admin.py db_backup.sh; do
    if ! cmp -s "$SRC/deploy/offline-release/$f" "$HERE/deploy/$f"; then die "套件的 deploy/$f 和这一版源码里的不同：套件不是从这一版生成的"; fi
  done
  if ! cmp -s "$SRC/deploy/offline-release/compose.external.yaml" "$HERE/deploy/compose.yaml"; then
    die "套件的 deploy/compose.yaml 和这一版源码里的 compose.external.yaml 不同"
  fi

  echo "== 2 .env：先备份，再只改三个镜像引用（<仓库>:v<版本>-amd64@<镜像 id>；换前没有 WORLD_MCP_IMAGE 就补在末尾）"
  cp -p "$APP/.env" "$BAK"
  STAGE=env
  sed -i -E "s#^RUNTIME_API_IMAGE=.*#RUNTIME_API_IMAGE=$RUNTIME_NEW#; s#^RUNTIME_WORKER_IMAGE=.*#RUNTIME_WORKER_IMAGE=$WORKER_NEW#; s#^WORLD_MCP_IMAGE=.*#WORLD_MCP_IMAGE=$MCP_NEW#" "$APP/.env"
  added=0
  if ! grep -q '^WORLD_MCP_IMAGE=' "$APP/.env"; then printf 'WORLD_MCP_IMAGE=%s\n' "$MCP_NEW" >> "$APP/.env"; added=1; fi
  if [ "$(grep -c -F -x -e "RUNTIME_API_IMAGE=$RUNTIME_NEW" -e "RUNTIME_WORKER_IMAGE=$WORKER_NEW" -e "WORLD_MCP_IMAGE=$MCP_NEW" "$APP/.env")" != 3 ]; then die ".env 的三个镜像引用没改对"; fi
  if ! python3 "$HERE/image_refs.py" env "$APP/.env" "$RUNTIME_NEW" "$WORKER_NEW" "$MCP_NEW"; then die ".env 的三个镜像引用不是 <仓库>:v<版本>-amd64@<镜像 id> 的新版"; fi
  if [ "$(grep -c '' "$APP/.env")" != "$(( $(grep -c '' "$BAK") + added ))" ]; then die ".env 行数不对"; fi
  if [ "$(diff "$BAK" "$APP/.env" | grep -c '^>' || true)" != 3 ]; then die ".env 改动的不是恰好 3 行"; fi
  note=
  [ "$added" = 0 ] || note="WORLD_MCP_IMAGE 是新补的；"
  echo ".env 换了三行（${note}sha256 前 ${BAK##*/} $(sha "$BAK" | cut -c1-16) → 后 $(sha "$APP/.env" | cut -c1-16)）"
fi

echo "== 3 部署文件：和套件的不同就先留底，再换上"
STAGE=env
changed=""
for f in $DEPLOY_FILES; do
  if ! cmp -s "$APP/$f" "$HERE/deploy/$f"; then changed="$changed $f"; fi
done
if [ -n "$changed" ]; then
  if [ -e "$SNAP" ] && [ "$MODE" = swap ]; then die "留底目录已存在：${SNAP}（上次 h6 停下留下的？先照下面的回退拷回，再跑 h6-clear-leftovers.sh，再重跑 h2、h6）"; fi
  if [ -e "$SNAP" ]; then die "留底目录已存在：${SNAP}（上次 h6 停下留下的？先人工看）"; fi
  mkdir -p "$SNAP"
  for f in $DEPLOY_FILES; do cp -p "$APP/$f" "$SNAP/$f"; done
  (cd "$SNAP" && sha256sum $DEPLOY_FILES > SHA256SUMS)
  SNAPPED=1
  for f in $changed; do cp "$HERE/deploy/$f" "$APP/$f"; chmod 644 "$APP/$f"; done
  echo "换了：${changed}（原样留底在 ${SNAP}）"
else
  echo "部署文件和套件的相同，不换"
fi
for f in $DEPLOY_FILES; do echo "  $f $(sha "$APP/$f" | cut -c1-16)"; done
dc config --quiet
echo "-- 预检（三个身份、证据桶）"
dc run --rm --no-deps -T db-preflight > "$HERE/h6-preflight.json" 2> "$HERE/h6-preflight.err" \
  || die "db-preflight 不通过：$(tail -n 1 "$HERE/h6-preflight.json")"
tail -n 1 "$HERE/h6-preflight.json"

if [ "$MODE" = swap ]; then
  echo "== 4 换前认证并读取（API 还在跑：先各认证一次并记下谁认证得了，h7 要靠它区分「换版前就过期」；再全读一遍）"
  now > "$HERE/t-reads.txt"
  if [ -n "${READ_DIRS:-}" ]; then
    # shellcheck disable=SC2086
    python3 "$HERE/auth_probe.py" record http://127.0.0.1:$API_PORT "$READ_ROOT" "$HERE" before $READ_DIRS
    # shellcheck disable=SC2086
    python3 "$HERE/reads.py" http://127.0.0.1:$API_PORT "$READ_ROOT" "$HERE" before $READ_DIRS
  fi
  echo "== 5 停 world-mcp、API、Worker（停机从这里开始），换前快照"
  STAGE=stopped
  date '+停机开始 %H:%M:%S'
  docker stop -t 30 "$(cid world-mcp)" "$(cid runtime-api)" "$(cid runtime-worker)"
else
  echo "== 4、5 cutover：没有在跑的服务，不读、不停；换前快照"
  STAGE=stopped
fi
snapshot before
if [ "$MODE" = cutover ]; then cp "$HERE/t-before.txt" "$HERE/t-reads.txt"; fi
if [ "$(grep -c '' "$HERE/schema-before.tsv")" != "$ROWS_BEFORE" ]; then die "换前的迁移不是 $ROWS_BEFORE 行"; fi

echo "== 6 migrate（迁移身份）"
STAGE=migrating
date '+开始 %H:%M:%S'
SECONDS=0
dc run --rm --no-deps -T migrate > "$HERE/migrate.out" 2> "$HERE/migrate.err" || die "migrate 失败（$HERE/migrate.err）"
STAGE=migrated
echo "migrate 用时 ${SECONDS} 秒（含起 migrate 容器）"
cat "$HERE/migrate.out"
if [ "$(grep -E '^[0-9]{4}_[a-z0-9_]+\.sql$' "$HERE/migrate.out" | tr '\n' ' ')" != "${ADDED:+$ADDED }" ]; then
  die "migrate 报告应用的不是恰好「${ADDED:-（无）}」"
fi
m=$(ro -tA -F ' ' -c "SELECT count(*), max(name) FROM schema_migrations")
echo "迁移：$m"
if [ "$m" != "$ROWS_AFTER $HEAD_AFTER" ]; then die "迁移后不是 $ROWS_AFTER 行、head ${HEAD_AFTER}：$m"; fi
ro -tA -F "$TAB" -c "SELECT name, sha256, applied_at FROM schema_migrations ORDER BY name" | head -n "$ROWS_BEFORE" > "$HERE/schema-first-before.tsv"
if ! cmp -s "$HERE/schema-before.tsv" "$HERE/schema-first-before.tsv"; then die "原来的 $ROWS_BEFORE 行迁移记录变了"; fi
echo "原 $ROWS_BEFORE 行迁移记录逐字不变"

echo "== 7 grants 与 verify（迁移身份，db-grants）"
dc run --rm --no-deps -T db-grants grants > "$HERE/db-admin-grants.json" 2> "$HERE/db-admin-grants.err" || die "grants 失败（$HERE/db-admin-grants.err）"
tail -n 1 "$HERE/db-admin-grants.json"
dc run --rm --no-deps -T db-grants verify > "$HERE/db-admin-verify.json" 2> "$HERE/db-admin-verify.err" || die "verify 失败（$HERE/db-admin-verify.err）"
tail -n 1 "$HERE/db-admin-verify.json"
python3 - "$HERE/db-admin-grants.json" "$HERE/db-admin-verify.json" "$TABLES_AFTER" "$FORCED_AFTER" <<'PY' || die "grants/verify 的结果不对"
import json, sys
g, v = (json.loads(open(p, encoding="utf-8").read().strip().splitlines()[-1]) for p in sys.argv[1:3])
tables, forced = int(sys.argv[3]), int(sys.argv[4])
sys.exit(0 if (g.get("ok") is True and g.get("tables") == tables and v.get("ok") is True and v.get("tables") == tables
               and v.get("governed_rls_forced") == forced and v.get("app_role_unprivileged") is True) else 1)
PY

echo "== 8 起 API、Worker，再起 world-mcp（只动这三个；没有数据服务可动）"
STAGE=starting
dc up -d --no-deps --no-build --pull never --wait runtime-api runtime-worker
dc --profile remote-mcp up -d --no-deps --no-build --pull never --wait world-mcp
for svc in $RESIDENT; do want=$(service_ref "$svc" NEW); image_is "$(cid "$svc")" "$want" || die "$svc 起来后不是 $want"; done
for svc in $RESIDENT; do [ "$(workdir_of "$(cid "$svc")")" = "$APP" ] || die "$svc 的 compose working_dir 不是 $APP"; done

echo "== 9 本机探活"
curl -fsS http://127.0.0.1:$API_PORT/v1/health; echo
curl -fsS http://127.0.0.1:$API_PORT/openapi.json | python3 -c '
import json, sys
api = json.load(sys.stdin)
want, version = sys.argv[1].split(), sys.argv[2]
missing = [p for p in want if p not in api.get("paths", {})]
print("openapi info.version:", api["info"]["version"], "关键接口缺：", missing or "无")
sys.exit(0 if api["info"]["version"] == version and not missing else 1)' "${KEEP_PATHS:-}" "$OPENAPI_VERSION" || die "openapi 版本不对或缺关键接口"
for p in /.well-known/oauth-protected-resource/app/mcp; do
  curl -fsS -o /dev/null "http://127.0.0.1:$MCP_PORT$p" || die "world-mcp 的 $p 不通"
done
date '+停机结束 %H:%M:%S'

echo "== 10 换后快照（h7 的读取之前）"
snapshot after
chmod 600 "$HERE"/*.json "$HERE"/*.err "$HERE"/*.out "$HERE"/*.txt "$HERE"/*.tsv 2>/dev/null || true
docker ps --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}} {{.Image}} {{.Status}}'
STAGE=done
echo SWAP_DONE
