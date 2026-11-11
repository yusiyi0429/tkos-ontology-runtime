# shellcheck shell=bash
# provision-and-install.sh、add-principals.sh、add-domains.sh、change-roles.sh 共用：认库在哪，定义 dc、dcrun、ctl。
# 两种写法，APP 与 LAB 只给一个：
#   APP=<固定部署目录>  外接库（ADR-0019，项目 tkos-prod-world-ontology，PROJECT 可改）。compose 在 APP 里执行、参数写全
#                      （--project-directory、-p、-f compose.yaml、--env-file .env），OUT 要写明。控制面走一次性服务
#                      control（MIGRATION_DATABASE_URL ← POSTGRES_MIGRATION_URL），Python 脚本走 migrate
#                      （DATABASE_URL ← POSTGRES_MIGRATION_URL）：都是迁移身份。连接串只在 compose 的 environment 里，
#                      不经 -e、不进命令行，这里也不读 .env。
#   LAB=<实例目录>      自带库（compose.yaml 自带 postgres，tkos-world-02 时期），写法照旧：OUT 默认 $LAB/out，控制面的
#                      owner 连接串由 $LAB/.env 拼出、经 -e 传进 migrate 容器。这套自带库的 postgres 没在跑（例如外接
#                      切换以后的旧项目）就停下，不去连一个已经不在的库。
# 两种写法下 Python 脚本都是 dcrun --rm --no-deps -v … --entrypoint python migrate /ops/<脚本>.py …，脚本、清单与输出目录
# 由调用方 -v 挂进去。
: "${SRC:?SRC=源码目录}"
abs() { case "$1" in /*) printf '%s\n' "$1" ;; *) printf '%s/%s\n' "$PWD" "$1" ;; esac; }
SRC=$(abs "$SRC")
if [ -n "${APP:-}" ] && [ -n "${LAB:-}" ]; then
  echo "APP（外接库）和 LAB（自带库）只给一个"; exit 2
elif [ -n "${APP:-}" ]; then
  TARGET=external
  : "${OUT:?外接库要写明 OUT=<输出目录>（ids.json 与凭证所在的目录）}"
  APP=$(abs "$APP"); OUT=$(abs "$OUT")
  PROJECT="${PROJECT:-tkos-prod-world-ontology}"
  [ -f "$APP/compose.yaml" ] && [ -f "$APP/.env" ] || {
    echo "$APP 下没有 compose.yaml 和 .env：APP 要写外接版的固定部署目录"; exit 1; }
  dc() { (cd "$APP" && docker compose --project-directory "$APP" -p "$PROJECT" -f compose.yaml --env-file .env "$@"); }
  ctl() { dcrun --rm --no-deps -v "$OUT:/ops/out" control "$@"; }
elif [ -n "${LAB:-}" ]; then
  TARGET=bundled
  LAB=$(abs "$LAB"); OUT=$(abs "${OUT:-$LAB/out}")
  dc() { (cd "$SRC/deploy/offline-release" && docker compose --env-file "$LAB/.env" -f compose.yaml "$@"); }
  set -a; source "$LAB/.env"; set +a
  OWNER="host=postgres port=5432 dbname=${POSTGRES_DB} user=${POSTGRES_OWNER_USER} password=${POSTGRES_OWNER_PASSWORD}"
  ctl() { dcrun --rm --no-deps -e MIGRATION_DATABASE_URL="$OWNER" -v "$OUT:/ops/out" --entrypoint tkos-governed-control migrate "$@"; }
  # --no-deps 不会替我们起 postgres：没在跑就在这里停下，而不是让一次性容器去连主机名 postgres 失败。
  [ -n "$(dc ps -q postgres 2>/dev/null)" ] || {
    echo "停下：$LAB 这套自带库的 postgres 没在跑。外接库（ADR-0019）以后改写 APP=<固定部署目录> OUT=<输出目录>，见 README 第 4–5 节"
    exit 1; }
else
  echo "要写 APP=<固定部署目录>（外接库）或 LAB=<实例目录>（自带库）"; exit 2
fi
# -T 与 </dev/null：这些一次性容器都不交互；不接 /dev/null 的话 compose run 会吃掉管道里的 stdin，签发的 while read 只走一轮。
dcrun() { dc run -T "$@" </dev/null; }
