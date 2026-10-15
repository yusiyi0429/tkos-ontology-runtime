#!/bin/bash
# world-02：往已供给的 scope 里追加域并给已有主体加新域里的角色（add_domains.py），再给库里还没有激活策略的域装策略。
# 策略按 scope 现在的默认契约生成（升级过的 scope 是 0.3，策略文件里写明 contract_version）；装时的原因照文件里的版本写。
# 新域里的新主体之后用 add-principals.sh 加。可重跑：已加过且名称一致的域跳过，已有激活策略的域不再装。
# 用法：SRC=<源码目录> LAB=<实例目录> ADD=<追加清单> [OUT=<输出目录，默认 $LAB/out>] bash add-domains.sh
set -euo pipefail
: "${SRC:?SRC=源码目录}"; : "${LAB:?LAB=实例目录}"; : "${ADD:?ADD=追加清单}"
OUT="${OUT:-$LAB/out}"
[ -s "$OUT/ids.json" ] || { echo "$OUT/ids.json 不存在：这个 scope 还没供给，先跑 provision-and-install.sh"; exit 1; }
[ -s "$ADD" ] || { echo "追加清单 $ADD 不存在或为空"; exit 1; }
ADD="$(cd "$(dirname "$ADD")" && pwd)/$(basename "$ADD")"   # 挂载要绝对路径，下面会 cd 走
cd "$SRC/deploy/offline-release"
# -T 与 </dev/null：同 provision-and-install.sh，不接 /dev/null 的话 compose run 会吃掉管道里的 stdin。
dc() { docker compose --env-file "$LAB/.env" -f compose.yaml "$@"; }
dcrun() { dc run -T "$@" </dev/null; }

echo "== add domains ($ADD -> $OUT)"
dcrun --rm --no-deps \
  -v "$SRC/deploy/world-02/provision.py:/ops/provision.py:ro" \
  -v "$SRC/deploy/world-02/add_domains.py:/ops/add_domains.py:ro" \
  -v "$ADD:/ops/add.json:ro" \
  -v "$OUT:/ops/out" \
  --entrypoint python migrate /ops/add_domains.py /ops/add.json /ops/out

echo "== install activation policies for domains that have none"
set -a; source "$LAB/.env"; set +a
OWNER="host=postgres port=5432 dbname=${POSTGRES_DB} user=${POSTGRES_OWNER_USER} password=${POSTGRES_OWNER_PASSWORD}"
ctl() { dcrun --rm --no-deps -e MIGRATION_DATABASE_URL="$OWNER" -v "$OUT:/ops/out" --entrypoint tkos-governed-control migrate "$@"; }
ids() { python3 -c "import json; ids=json.load(open('$OUT/ids.json')); $1"; }
SCOPE=$(ids "print(ids['scope_id'])")
T=$(ids "print(ids['tenant_id'])")
while read -r d; do
  [ -n "$d" ] || continue
  V=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1])).get('contract_version', 'tkos.world/0.2'))" \
      "$OUT/activation-$d.json")
  ctl install-activation-policy --scope-id "$SCOPE" --domain-id "$d" --content-json "/ops/out/activation-$d.json" \
    --reason "world-02（${V}）：${T}：追加域"
done < "$OUT/activation-pending.txt"
echo "ADD_DOMAINS_DONE"
