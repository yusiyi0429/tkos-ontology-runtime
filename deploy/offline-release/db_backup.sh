#!/bin/sh
# 外接库（ADR-0019）的整库导出与只读查询，用备份身份（POSTGRES_BACKUP_URL：BYPASSRLS、pg_read_all_data、默认只读）。
# 在 compose.external.yaml 的 db-backup 一次性服务里跑：镜像只当 PG 17 客户端用（pg_dump、psql、pg_restore），不起数据库服务。
#
#   db_backup.sh check          只核身份，打印一行 JSON
#   db_backup.sh dump [子目录]  整库导出到 /backups[/子目录]/<库名>-<UTC 时间>.dump（先写 .partial，成功才改名），附 .sha256 与 .toc；
#                               子目录要已存在（换版套件 h2 先建好这一趟的备份目录）
#   db_backup.sh psql <参数…>   以备份身份跑 psql（强制只读事务），供换版套件取快照和指纹用
#
# 护栏（任何一条不过就退出 2，不连第二次）：
#   - 连接串只接受 postgresql://身份:字母数字密码@主机:端口/库名[?sslmode=…&sslrootcert=…]，主机、端口、库名、身份
#     要和部署写定的 POSTGRES_EXPECTED_HOST/PORT/DB/ROLE_BACKUP 一致（不从连接串里推期望值）；
#   - 连上后 current_database()、current_user、session_user 与期望一致；身份能绕过 RLS（治理表都是 FORCE RLS，
#     不能绕过就会少导数据）、不是超级用户、默认只读；
#   - 永远不加 --enable-row-security（加了会「成功」导出零行治理数据）。
# 连库之前先查这次要用的 PG 客户端在不在（psql；dump 还要 pg_dump、pg_restore），缺了报 backup_client_missing 并列出缺哪些，
# 不报成 backup_connect（例如新部署文件配了不带客户端的旧 API 镜像）。
# 连接串拆成 PGHOST、PGUSER、PGPASSWORD 等环境变量交给 libpq，不出现在任何进程的命令行里（宿主机 ps 看得见容器进程的参数）。
# 输出不带密码、连接串和库里的行。
set -eu
umask 077

fail() { echo "{\"ok\":false,\"operation\":\"${OPERATION:-db-backup}\",\"problem\":\"$1\"${2:+,\"missing\":\"$2\"}}"; exit 2; }
OPERATION=${1:-}
[ -n "$OPERATION" ] || fail usage
shift

url=${POSTGRES_BACKUP_URL:-}
[ -n "$url" ] || fail missing_backup_url
for name in POSTGRES_EXPECTED_HOST POSTGRES_EXPECTED_PORT POSTGRES_EXPECTED_DB POSTGRES_EXPECTED_ROLE_BACKUP; do
  eval "value=\${$name:-}"
  [ -n "$value" ] || fail "missing_$name"
done
if ! printf '%s' "$url" | grep -Eq '^postgresql://[a-z][a-z0-9_]{0,62}:[A-Za-z0-9]+@[A-Za-z0-9.-]+:[0-9]{1,5}/[a-z][a-z0-9_]{0,62}(\?(sslmode|sslrootcert)=[A-Za-z0-9_./-]+(&(sslmode|sslrootcert)=[A-Za-z0-9_./-]+)?)?$'; then
  fail backup_url_shape
fi
rest=${url#postgresql://}
creds=${rest%%@*}
location=${rest#*@}
PGUSER=${creds%%:*}
PGPASSWORD=${creds#*:}
hostport=${location%%/*}
PGHOST=${hostport%:*}
PGPORT=${hostport##*:}
dbquery=${location#*/}
PGDATABASE=${dbquery%%\?*}
query=
case $dbquery in *\?*) query=${dbquery#*\?} ;; esac
unset url creds rest location hostport dbquery POSTGRES_BACKUP_URL
for pair in $(printf '%s' "$query" | tr '&' ' '); do
  case ${pair%%=*} in
    sslmode) PGSSLMODE=${pair#*=}; export PGSSLMODE ;;
    sslrootcert) PGSSLROOTCERT=${pair#*=}; export PGSSLROOTCERT ;;
  esac
done
[ "$PGHOST" = "$POSTGRES_EXPECTED_HOST" ] || fail backup_url_host
[ "$PGPORT" = "$POSTGRES_EXPECTED_PORT" ] || fail backup_url_port
[ "$PGDATABASE" = "$POSTGRES_EXPECTED_DB" ] || fail backup_url_dbname
[ "$PGUSER" = "$POSTGRES_EXPECTED_ROLE_BACKUP" ] || fail backup_url_user
PGCONNECT_TIMEOUT=${DB_CONNECT_TIMEOUT:-5}
PGAPPNAME=tkos-db-backup
export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD PGCONNECT_TIMEOUT PGAPPNAME
# 每个会话都强制只读：备份身份本来就设了默认只读，这里再加一层。
PGOPTIONS='-c default_transaction_read_only=on'
export PGOPTIONS

case $OPERATION in dump) clients="psql pg_dump pg_restore" ;; *) clients=psql ;; esac
missing=
for program in $clients; do
  command -v "$program" >/dev/null 2>&1 || missing="${missing:+$missing }$program"
done
[ -z "$missing" ] || fail backup_client_missing "$missing"

# 身份闸：库名、身份、能绕过 RLS、不是超级用户、默认只读。用标准输入传 SQL，变量才会被 psql 替换。
verdict=$(psql -X -q -tA -v ON_ERROR_STOP=1 -v db="$PGDATABASE" -v role="$PGUSER" -f - <<'SQL' || true
SELECT CASE
  WHEN current_database() <> :'db' THEN 'database'
  WHEN current_user <> :'role' OR session_user <> :'role' THEN 'user'
  WHEN NOT (SELECT rolbypassrls FROM pg_roles WHERE rolname = current_user) THEN 'subject_to_rls'
  WHEN (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN 'superuser'
  WHEN current_setting('default_transaction_read_only') <> 'on' THEN 'not_read_only'
  ELSE 'ok' END;
SQL
)
case $verdict in
  ok) ;;
  '') fail backup_connect ;;
  *) fail "backup_identity_$verdict" ;;
esac

case $OPERATION in
  check)
    echo '{"ok":true,"operation":"check"}'
    ;;
  dump)
    target=/backups
    if [ -n "${1:-}" ]; then
      printf '%s' "$1" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]*$' || fail dump_subdir_shape
      target="/backups/$1"
    fi
    [ -d "$target" ] && [ -w "$target" ] || fail backups_dir_not_writable
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    name="$PGDATABASE-$stamp.dump"
    out="$target/$name"
    [ ! -e "$out" ] && [ ! -e "$out.partial" ] || fail dump_exists
    pg_dump --format=custom --compress=9 --no-password --file="$out.partial"
    mv "$out.partial" "$out"
    [ -s "$out" ] && [ ! -e "$out.partial" ] || fail dump_empty
    pg_restore --list "$out" > "$out.toc"
    (cd "$target" && sha256sum "$name" > "$name.sha256")
    chmod 0400 "$out" "$out.toc" "$out.sha256"
    bytes=$(wc -c < "$out" | tr -d ' ')
    echo "{\"ok\":true,\"operation\":\"dump\",\"dump\":\"$name\",\"bytes\":$bytes,\"sha256\":\"$(cut -c1-64 "$out.sha256")\"}"
    ;;
  psql)
    exec psql -X --no-password -v ON_ERROR_STOP=1 "$@"
    ;;
  *)
    fail usage
    ;;
esac
