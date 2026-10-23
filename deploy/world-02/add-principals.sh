#!/bin/bash
# world-02：往已供给的 scope 里追加主体与角色指派（add_principals.py），再给追加清单里的主体签凭证。
# provision-and-install.sh 只在建 scope 时供给一次；已在运行的 scope 加人走这里，不重装 profile 与策略。
# 可重跑：已加过且内容一致的键跳过，已有凭证文件跳过。
# 用法：SRC=<源码目录> LAB=<实例目录> ADD=<追加清单> [OUT=<输出目录，默认 $LAB/out>] bash add-principals.sh [--invite]
# --invite：HUMAN 发 24 小时邀请码，领取时才替换旧凭证；服务 Agent 仍直接签凭证。
set -euo pipefail
INVITE=false
if [ "${1:-}" = "--invite" ]; then INVITE=true; shift; fi
[ "$#" -eq 0 ] || { echo "用法：bash add-principals.sh [--invite]"; exit 2; }
: "${SRC:?SRC=源码目录}"; : "${LAB:?LAB=实例目录}"; : "${ADD:?ADD=追加清单}"
OUT="${OUT:-$LAB/out}"
[ -s "$OUT/ids.json" ] || { echo "$OUT/ids.json 不存在：这个 scope 还没供给，先跑 provision-and-install.sh"; exit 1; }
[ -s "$ADD" ] || { echo "追加清单 $ADD 不存在或为空"; exit 1; }
ADD="$(cd "$(dirname "$ADD")" && pwd)/$(basename "$ADD")"   # 挂载要绝对路径，下面会 cd 走
cd "$SRC/deploy/offline-release"
# -T 与 </dev/null：同 provision-and-install.sh，不接 /dev/null 的话 compose run 会吃掉管道里的 stdin。
dc() { docker compose --env-file "$LAB/.env" -f compose.yaml "$@"; }
dcrun() { dc run -T "$@" </dev/null; }

echo "== add principals ($ADD -> $OUT)"
dcrun --rm --no-deps \
  -v "$SRC/deploy/world-02/provision.py:/ops/provision.py:ro" \
  -v "$SRC/deploy/world-02/add_principals.py:/ops/add_principals.py:ro" \
  -v "$ADD:/ops/add.json:ro" \
  -v "$OUT:/ops/out" \
  --entrypoint python migrate /ops/add_principals.py /ops/add.json /ops/out

echo "== issue credentials for the listed principals (90 天有效期，到期前用 rotate-credential 轮换)"
set -a; source "$LAB/.env"; set +a
OWNER="host=postgres port=5432 dbname=${POSTGRES_DB} user=${POSTGRES_OWNER_USER} password=${POSTGRES_OWNER_PASSWORD}"
ctl() { dcrun --rm --no-deps -e MIGRATION_DATABASE_URL="$OWNER" -v "$OUT:/ops/out" --entrypoint tkos-governed-control migrate "$@"; }
ids() { python3 -c "import json,sys; ids=json.load(open('$OUT/ids.json')); add=json.load(open('$ADD')); $1"; }
SCOPE=$(ids "print(ids['scope_id'])")
R="world-02（tkos.world/0.2）：$(ids "print(ids['tenant_id'])")：追加主体"
# ids.json 里标了 read_only 的主体签只读凭证（#161）；没标的命令与以前完全一样，旧版控制面也认。
ids "[print(k, ids['principals'][k]['principal_id'], 'read' if ids['principals'][k].get('read_only') else 'full', ids['principals'][k]['type']) for k in add['principals']]" |
while read -r key pid level kind; do
  command=issue-credential; suffix=token; file_flag=--token-file
  if $INVITE && [ "$kind" = human ]; then command=issue-invite; suffix=invite; file_flag=--invite-file; fi
  [ -s "$OUT/$key.$suffix" ] && { echo "$key.$suffix 已存在，跳过"; continue; }
  ro=""; [ "$level" != read ] || ro=--read-only
  issued_to=$(ids "print(ids['principals']['$key'].get('issued_to', ''))")
  purpose=$(ids "print(ids['principals']['$key'].get('purpose', ''))")
  ctl "$command" --scope-id "$SCOPE" --principal-id "$pid" --label "$key" --expires-in-days 90 ${ro:+--read-only} \
    ${issued_to:+--issued-to "$issued_to"} ${purpose:+--purpose "$purpose"} \
    "$file_flag" "/ops/out/$key.$suffix" --reason "$R" | python3 -c "import json,sys; d=json.load(sys.stdin); print({k: d[k] for k in d if k in ('invite_id','credential_id','principal_id','label','access_level','expires_at','issued_to','purpose','token_file','invite_file')})"
done
ls -l "$OUT"
echo "ADD_PRINCIPALS_DONE"
