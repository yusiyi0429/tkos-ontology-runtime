#!/bin/bash
# world-02 第 4–5 步：按一份 spec 供给一个 scope（域、主体、角色），装 tkos.world，签发凭证。
# 可重跑：已供给就跳过，已有凭证文件就跳过。实验 scope 与冒烟 scope 各跑一遍，换 SPEC 与 OUT。
# CONTRACT_VERSION 是 scope 的默认契约：默认 tkos.world/0.2（命令与以前相同）；给 tkos.world/0.3 就直接按 0.3 供给，
# 装 0.3 的 profile、支持登记与激活策略，与原地升级（upgrade-world）装的材料一致。
# 用法：SRC=<源码目录> LAB=<实例目录> [SPEC=<spec，默认 $LAB/spec.json>] [OUT=<输出目录，默认 $LAB/out>] \
#       [CONTRACT_VERSION=tkos.world/0.3] bash provision-and-install.sh [--invite]
# --invite：HUMAN 发 24 小时邀请码，领取时才替换旧凭证；服务 Agent 仍直接签凭证。
set -euo pipefail
INVITE=false
if [ "${1:-}" = "--invite" ]; then INVITE=true; shift; fi
[ "$#" -eq 0 ] || { echo "用法：bash provision-and-install.sh [--invite]"; exit 2; }
: "${SRC:?SRC=源码目录}"; : "${LAB:?LAB=实例目录}"
SPEC="${SPEC:-$LAB/spec.json}"; OUT="${OUT:-$LAB/out}"
V="${CONTRACT_VERSION:-tkos.world/0.2}"
case "$V" in tkos.world/0.2|tkos.world/0.3) ;; *) echo "CONTRACT_VERSION 只能是 tkos.world/0.2 或 tkos.world/0.3"; exit 1 ;; esac
N="${V#tkos.world/}"   # 0.2 或 0.3：安装材料文件名里的版本
cd "$SRC/deploy/offline-release"
# -T 与 </dev/null：这些一次性容器都不交互；不接 /dev/null 的话 compose run 会吃掉管道里的 stdin，下面的 while read 只走一轮。
dc() { docker compose --env-file "$LAB/.env" -f compose.yaml "$@"; }
dcrun() { dc run -T "$@" </dev/null; }

echo "== 4. provision ($SPEC -> $OUT)"
mkdir -p "$OUT"
if [ -s "$OUT/ids.json" ]; then
  echo "$OUT/ids.json 已存在，跳过供给（重建要先 compose down -v 并删掉两个输出目录，否则会建出第二个 scope）"
else
  dcrun --rm --no-deps \
    -v "$SRC/deploy/world-02/provision.py:/ops/provision.py:ro" \
    -v "$SPEC:/ops/spec.json:ro" \
    -v "$OUT:/ops/out" \
    --entrypoint python migrate /ops/provision.py /ops/spec.json /ops/out --contract-version "$V"
fi
ls -l "$OUT"

echo "== 5. install world $N"
set -a; source "$LAB/.env"; set +a
OWNER="host=postgres port=5432 dbname=${POSTGRES_DB} user=${POSTGRES_OWNER_USER} password=${POSTGRES_OWNER_PASSWORD}"
ctl() { dcrun --rm --no-deps -e MIGRATION_DATABASE_URL="$OWNER" -v "$OUT:/ops/out" --entrypoint tkos-governed-control migrate "$@"; }
ids() { python3 -c "import json,sys; ids=json.load(open('$OUT/ids.json')); $1"; }
SCOPE=$(ids "print(ids['scope_id'])")
# 版本护栏：输出目录里的策略文件是供给时按 ids.json 记的版本写的；这次要装的版本要与它一致，scope 已有的默认契约也要
# 一致。原地升级过的 scope（库里已是 0.3）不再跑本步：重装会把策略与登记切回供给时的版本。
RECORDED=$(ids "print(ids.get('contract_version', 'tkos.world/0.2'))")
[ "$RECORDED" = "$V" ] || { echo "$OUT/ids.json 记的是按 $RECORDED 供给的 scope，这次要装 ${V}：两者不一致，停下"; exit 1; }
CURRENT=$(ctl status --scope-id "$SCOPE" | python3 -c "import json,sys
p = [x for x in json.load(sys.stdin)['policies'] if x['domain_id'] is None]
print(p[-1]['default_contract_version'] if p else '')")
[ -z "$CURRENT" ] || [ "$CURRENT" = "$V" ] || {
  echo "scope 现在默认 ${CURRENT}（多半已用 upgrade-world 升级）：$OUT 里的策略是按 $RECORDED 写的，重装会把它切回去，停下"; exit 1; }
R="world-02（${V}）：$(ids "print(ids['tenant_id'])")"
D=/opt/tkos/docs
ctl install-profile --scope-id "$SCOPE" --reason "$R" \
  --profile-json $D/contracts/world-profile-$N.json \
  --contract-file $D/contracts/tkos-world-$N.md \
  --world-registry-file $D/contracts/world-registry-$N.json
ctl install-policy --scope-id "$SCOPE" --content-json /ops/out/scope-policy.json --reason "$R"
ctl set-registry --scope-id "$SCOPE" --protocol-id tkos.world --contract-version "$V" \
  --content-json $D/runtime-world-support-$N.json --reason "$R"
for d in $(ids "print(' '.join(ids['domains'].values()))"); do
  ctl install-activation-policy --scope-id "$SCOPE" --domain-id "$d" --content-json "/ops/out/activation-$d.json" --reason "$R"
done
ctl status --scope-id "$SCOPE"

echo "== 5. issue credentials (90 天有效期，到期前用 rotate-credential 轮换)"
# ids.json 里标了 read_only 的主体签只读凭证（#161）；没标的命令与以前完全一样，旧版控制面也认。
ids "[print(k, p['principal_id'], 'read' if p.get('read_only') else 'full', p['type']) for k, p in ids['principals'].items()]" |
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
echo "STEPS_4_5_DONE"
