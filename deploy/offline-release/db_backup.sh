#!/bin/sh
# 外接库（ADR-0019）的整库导出与只读查询，用备份身份（POSTGRES_BACKUP_URL：BYPASSRLS、pg_read_all_data、默认只读）。
# 在 compose.external.yaml 的 db-backup 一次性服务里跑：镜像只当 PG 17 客户端用（pg_dump、psql、pg_restore），不起数据库服务。
#
#   db_backup.sh check          只核身份，打印一行 JSON
#   db_backup.sh dump [子目录]  整库导出并加密到 /backups[/子目录]/<库名>-<UTC 时间>.dump.enc（先写 .partial，成功才改名），
#                               附 .dump.enc.sha256（密文的摘要）与 .dump.toc（pg_restore --list 的目录，只有对象名）；子目录要已存在
#                               （换版套件 h2 先建好这一趟的备份目录）。每份一把随机钥匙：/backup-keys[/子目录]/<库名>-<UTC 时间>.key，
#                               0400，不打印
#   db_backup.sh prune [--apply]  保留期：列出文件名里的 UTC 时间早于「现在减 BACKUP_RETENTION_DAYS 天」（默认 30）的导出与钥匙；
#                               不带 --apply 只出计划，带了才删导出（连同 .sha256、.toc）并销毁钥匙；导出被打断留下的 .partial
#                               （明文、半截密文、钥匙）同样按名字里的时间删。不要连接串，不连库
#   db_backup.sh psql <参数…>   以备份身份跑 psql（强制只读事务），供换版套件取快照和指纹用
#
# 加密（遗忘第一期，2026-11-28 定：每日一份、滚动保留 30 天、加密、到期销毁钥匙）：pg_dump 照旧先写成普通文件（管道写出的
# 自定义格式没有数据偏移），取完目录用 openssl enc 加密（API 镜像的 python slim 底包自带 OpenSSL 3，是 ca-certificates 的依赖），
# 明文随即删掉，再把密文解开核一遍与明文同摘要。明文只在导出到加密这一段留在备份卷上，删的是目录项，不覆写磁盘块。
# openssl enc 没有带认证的模式，完整性靠密文的 .sha256，解密前先核。恢复前解密：
#   sha256sum -c <名>.dump.enc.sha256
#   openssl enc -d -aes-256-cbc -md sha256 -pbkdf2 -iter 10000 -pass file:<钥匙目录>/<名>.key -in <名>.dump.enc -out <名>.dump
# 钥匙删了，这份导出连同拷到别处的副本都解不开；钥匙目录不要和导出一起拷走。
#
# 护栏（任何一条不过就退出 2，不连第二次）：
#   - 连接串只接受 postgresql://身份:字母数字密码@主机:端口/库名[?sslmode=…&sslrootcert=…]，主机、端口、库名、身份
#     要和部署写定的 POSTGRES_EXPECTED_HOST/PORT/DB/ROLE_BACKUP 一致（不从连接串里推期望值）；
#   - 连上后 current_database()、current_user、session_user 与期望一致；身份能绕过 RLS（治理表都是 FORCE RLS，
#     不能绕过就会少导数据）、不是超级用户、默认只读；
#   - 永远不加 --enable-row-security（加了会「成功」导出零行治理数据）。
# 连库之前先查这次要用的 PG 客户端在不在（psql；dump 还要 pg_dump、pg_restore、openssl），缺了报 backup_client_missing 并列出缺哪些，
# 不报成 backup_connect（例如新部署文件配了不带客户端的旧 API 镜像）。
# 连接串拆成 PGHOST、PGUSER、PGPASSWORD 等环境变量交给 libpq，不出现在任何进程的命令行里（宿主机 ps 看得见容器进程的参数）。
# 输出不带密码、连接串和库里的行。
set -eu
umask 077

fail() { echo "{\"ok\":false,\"operation\":\"${OPERATION:-db-backup}\",\"problem\":\"$1\"${2:+,\"missing\":\"$2\"}}"; exit 2; }
OPERATION=${1:-}
[ -n "$OPERATION" ] || fail usage
shift
BACKUP_DIR=${BACKUP_DIR:-/backups}
BACKUP_KEY_DIR=${BACKUP_KEY_DIR:-/backup-keys}
CIPHER='-aes-256-cbc -md sha256 -pbkdf2 -iter 10000'

# 文件名里的 UTC 时间（YYYYMMDDTHHMMSSZ，去掉 T、Z 是 14 位数）早于 cutoff 就过期；名字不合规的文件不碰。
expired() {
  stamp=$(printf '%s' "${1##*/}" | sed -nE 's/^[a-z][a-z0-9_]*-([0-9]{8})T([0-9]{6})Z\.(dump|dump\.enc|key)(\.partial)?$/\1\2/p')
  [ -n "$stamp" ] && [ "$stamp" -lt "$cutoff" ]
}

# 列出（--apply 时删掉）$1 目录里名字以 $2 结尾的过期文件，$3 是类别（dump、key，或只删它自己的 partial）；过期的个数记在 count。
# 只看目录本身和下面一层子目录（h2 每趟一个子目录），路径形状不对的不碰。
sweep() {
  count=0
  list=$(cd "$1" && find . -maxdepth 2 -type f -name "*$2" \
    | grep -E "^\./([A-Za-z0-9][A-Za-z0-9._-]*/)?[a-z][a-z0-9_]*-[0-9]{8}T[0-9]{6}Z\.(dump|dump\.enc|key)(\.partial)?\$" | sort) || true
  while IFS= read -r rel; do
    [ -n "$rel" ] && expired "$rel" || continue
    count=$((count + 1))
    rel=${rel#./}
    if [ "$apply" = yes ]; then
      case $3:$rel in
        dump:*) rm -f "$1/$rel" "$1/$rel.sha256" "$1/${rel%.enc}.toc" ;;
        # 中途被杀的导出：明文半成品旁边可能已写了 .dump.toc（只有对象名），一起删
        partial:*.dump.partial) rm -f "$1/$rel" "$1/${rel%.partial}.toc" ;;
        *) rm -f "$1/$rel" ;;
      esac
      echo "{\"deleted\":\"$3\",\"path\":\"$rel\"}"
    else
      echo "{\"plan\":\"delete\",\"kind\":\"$3\",\"path\":\"$rel\"}"
    fi
  done <<EOF
$list
EOF
}

prune() {
  apply=no
  case ${1:-} in '') ;; --apply) apply=yes ;; *) fail usage ;; esac
  [ $# -le 1 ] || fail usage
  days=${BACKUP_RETENTION_DAYS:-30}
  printf '%s' "$days" | grep -Eq '^[1-9][0-9]{0,3}$' || fail retention_days_shape
  [ -d "$BACKUP_DIR" ] && [ -d "$BACKUP_KEY_DIR" ] || fail backup_dirs_missing
  at=$(( $(date -u +%s) - days * 86400 ))
  # GNU date（镜像里）认 -d @秒，BSD date（macOS）认 -r 秒
  limit=$(date -u -d "@$at" +%Y%m%dT%H%M%SZ 2>/dev/null || date -u -r "$at" +%Y%m%dT%H%M%SZ) || fail clock
  cutoff=$(printf '%s' "$limit" | tr -d 'TZ')
  sweep "$BACKUP_DIR" .dump dump
  dumps=$count
  sweep "$BACKUP_DIR" .dump.enc dump
  dumps=$((dumps + count))
  sweep "$BACKUP_KEY_DIR" .key key
  keys=$count
  sweep "$BACKUP_DIR" .partial partial
  partials=$count
  sweep "$BACKUP_KEY_DIR" .partial partial
  partials=$((partials + count))
  applied=false
  [ "$apply" = no ] || applied=true
  echo "{\"ok\":true,\"operation\":\"prune\",\"applied\":$applied,\"retention_days\":$days,\"cutoff\":\"$limit\",\"dumps\":$dumps,\"keys\":$keys,\"partials\":$partials}"
}

# 保留期只动文件：不要连接串，也不连库
if [ "$OPERATION" = prune ]; then
  prune "$@"
  exit 0
fi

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
PGAPPNAME=world-db-backup
export PGHOST PGPORT PGDATABASE PGUSER PGPASSWORD PGCONNECT_TIMEOUT PGAPPNAME
# 每个会话都强制只读：备份身份本来就设了默认只读，这里再加一层。
PGOPTIONS='-c default_transaction_read_only=on'
export PGOPTIONS

case $OPERATION in dump) clients="psql pg_dump pg_restore openssl" ;; *) clients=psql ;; esac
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
    target=$BACKUP_DIR
    keys=$BACKUP_KEY_DIR
    if [ -n "${1:-}" ]; then
      printf '%s' "$1" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._-]*$' || fail dump_subdir_shape
      target="$BACKUP_DIR/$1"
      keys="$BACKUP_KEY_DIR/$1"
    fi
    [ -d "$target" ] && [ -w "$target" ] || fail backups_dir_not_writable
    [ -d "$BACKUP_KEY_DIR" ] && [ -w "$BACKUP_KEY_DIR" ] || fail backup_keys_dir_not_writable
    [ -d "$keys" ] || mkdir -m 700 "$keys" || fail backup_keys_dir_not_writable
    stamp=$(date -u +%Y%m%dT%H%M%SZ)
    base="$PGDATABASE-$stamp"
    name="$base.dump.enc"
    out="$target/$name"
    plain="$target/$base.dump.partial"
    toc="$target/$base.dump.toc"
    key="$keys/$base.key"
    for path in "$out" "$out.partial" "$plain" "$toc" "$key" "$key.partial"; do
      [ ! -e "$path" ] || fail dump_exists
    done
    # 中途失败不留明文、半成品和目录。钥匙先于密文改名：最坏留下一把没有导出的钥匙，到期照样删。被 kill -9 时 trap 不跑，
    # 留下的 .partial 由 prune 按名字里的时间删
    trap 'rm -f "$plain" "$out.partial" "$key.partial" "$toc"' EXIT
    openssl rand -hex 32 > "$key.partial"
    pg_dump --format=custom --compress=9 --no-password --file="$plain"
    [ -s "$plain" ] || fail dump_empty
    pg_restore --list "$plain" > "$toc"
    plain_sha=$(sha256sum < "$plain" | cut -c1-64)
    # shellcheck disable=SC2086
    openssl enc -e $CIPHER -salt -pass "file:$key.partial" -in "$plain" -out "$out.partial"
    rm -f "$plain"
    # shellcheck disable=SC2086
    [ "$(openssl enc -d $CIPHER -pass "file:$key.partial" -in "$out.partial" | sha256sum | cut -c1-64)" = "$plain_sha" ] \
      || fail encrypt_roundtrip
    chmod 0400 "$key.partial"
    mv "$key.partial" "$key"
    mv "$out.partial" "$out"
    trap - EXIT
    (cd "$target" && sha256sum "$name" > "$name.sha256")
    chmod 0400 "$out" "$toc" "$out.sha256"
    bytes=$(wc -c < "$out" | tr -d ' ')
    echo "{\"ok\":true,\"operation\":\"dump\",\"dump\":\"$name\",\"bytes\":$bytes,\"sha256\":\"$(cut -c1-64 "$out.sha256")\",\"plain_sha256\":\"$plain_sha\",\"key\":\"${key#"$BACKUP_KEY_DIR"/}\"}"
    ;;
  psql)
    exec psql -X --no-password -v ON_ERROR_STOP=1 "$@"
    ;;
  *)
    fail usage
    ;;
esac
