#!/usr/bin/env bash
# world 写入规则分，每天一次（deploy 的 crontab，05:20；crontab 不在这里改）。主机上装在
# /srv/app/apps/tkos-prod-world-ontology/ops/rule-scores/run.sh，照这份改。三段：
#   1. 主机上 psql 用只读备份身份连 app-host-4 取事实（只取 id、类型、时刻、计数，不取正文与人名），只读事务；
#      起算日由 extract.sql 按取数时刻减 30 天算，这里不再给 -v since（给了 extract.sql 报错退出）；
#   2. 用正在跑的 runtime-api 同一镜像起一次性容器，算分（rule_scores.py 要 memory_service_runtime 包）；
#   3. 同一容器里 publish.py --apply 写 Langfuse 生产项目 tkos-prod-world-ontology（幂等：分数 id 固定，重跑覆盖）。
# 代码取自仓库 scripts/rule_scores/，装在 code/，版本看 code/SHA256SUMS。
# 钥匙是给定时任务的那一对，不是服务容器那对（$APP/secrets/langfuse-secret-key 不挂）：公钥 $JOB/langfuse-public-key、
#   私钥 $JOB/langfuse-secret-key（属主 10001、0440）。和 ops/langfuse-daily/ 用同一对还是各一对，在主机上定，这里只认
#   本目录下的文件。私钥只挂进容器，不落到别处、不打印。
# later_read 不算的读取主体（冷问题回归用的运维主体 ops-verify，scripts/cold_questions/）：名单放 $JOB/exclude-readers，
#   一行一个主体 id、# 起是注释，只读挂进容器、交给 rule_scores.py --exclude-readers。容器里是 10001 在读：文件给 0444
#   （或属主 10001、0440），不然当天算分报 PermissionError、不出分。不放这个文件就和以前一样，什么都不排除。
# 参数只认两种：不带（写 Langfuse）和 --dry-run（只出计划、不写 Langfuse）。别的一律打印用法、退出码 2，什么都不做。
set -euo pipefail
APP=/srv/app/apps/tkos-prod-world-ontology
JOB=$APP/ops/rule-scores
usage() { echo "用法：$0 [--dry-run]" >&2; exit 2; }
[ $# -le 1 ] || usage
case "${1:-}" in
  "") APPLY=--apply ;;
  --dry-run) APPLY= ;;
  *) usage ;;
esac
umask 077
mkdir -p "$JOB/runs" "$JOB/logs"
exec 9>"$JOB/.lock"
flock -n 9 || { echo "$(date -Is) another run is in progress"; exit 0; }
STAMP=$(date +%Y%m%d-%H%M%S)
RUN=$JOB/runs/$STAMP
mkdir -p "$RUN"
exec >>"$JOB/logs/$(date +%Y%m).log" 2>&1
echo "== $(date -Is) start ${APPLY:-dry-run} run=$STAMP"
# 私钥文件不在时 docker run -v 会在那个路径建一个 root 的空目录，之后放不进私钥：先停
[ -f "$JOB/langfuse-secret-key" ] || { echo "$(date -Is) 没有 $JOB/langfuse-secret-key（定时任务自己的私钥），没跑"; exit 1; }

PGPASSWORD="$(cat "$APP/secrets/postgres-backup.password")" \
PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=60000" PGCONNECT_TIMEOUT=5 \
  psql -X -q -h 192.0.2.64 -U tkos_prod_world_ontology_backup -d tkos_prod_world_ontology -v ON_ERROR_STOP=1 \
  -v scope=a92430fd-e1fc-4a42-8a04-bc2faa0a34cc -f "$JOB/code/extract.sql" \
  | grep -v '^$' > "$RUN/facts.jsonl"
chmod 644 "$RUN/facts.jsonl"
chmod 755 "$RUN"
echo "facts: $(wc -l < "$RUN/facts.jsonl") lines"

# 名单文件不在时不挂：docker run -v 会在那个路径建一个 root 的空目录
EXCLUDE_MOUNT= EXCLUDE_ARG=
if [ -f "$JOB/exclude-readers" ]; then
  EXCLUDE_MOUNT="-v $JOB/exclude-readers:/job/exclude-readers:ro" EXCLUDE_ARG="--exclude-readers /job/exclude-readers"
  echo "exclude-readers: $(grep -cv '^[[:space:]]*\(#\|$\)' "$JOB/exclude-readers" || true) principals"
fi
IMAGE=$(docker inspect -f '{{.Config.Image}}' tkos-prod-world-ontology-runtime-api-1)
KEYS=/home/memory-service/.tkos/langfuse
echo "image: $IMAGE"
docker run --rm --entrypoint sh --read-only --tmpfs /tmp --network bridge \
  -v "$JOB/code:/job/code:ro" -v "$RUN/facts.jsonl:/job/facts.jsonl:ro" -v "$JOB/traces.json:/job/traces.json:ro" \
  -v "$JOB/langfuse-public-key:$KEYS/tkos-prod-world-ontology.public-key:ro" \
  -v "$JOB/langfuse-secret-key:$KEYS/tkos-prod-world-ontology.secret-key:ro" $EXCLUDE_MOUNT \
  "$IMAGE" -c "set -e
    python /job/code/rule_scores.py --facts /job/facts.jsonl --out /tmp/out $EXCLUDE_ARG
    cat /tmp/out/baseline.md
    python /job/code/publish.py --scores /tmp/out/scores.jsonl --eval-samples /job/traces.json --out /tmp/out $APPLY"

# 事实只留 7 天、日志留 6 个月
find "$JOB/runs" -mindepth 1 -maxdepth 1 -type d -mtime +7 -exec rm -rf {} +
find "$JOB/logs" -name '*.log' -mtime +190 -delete
echo "== $(date -Is) done"
