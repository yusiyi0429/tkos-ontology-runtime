#!/usr/bin/env bash
# world 的 Langfuse 生产数据，每天一次：先汇总最近 7 天，再删满 30 天的 trace。主机上装在
# /srv/app/apps/tkos-prod-world-ontology/ops/langfuse-daily/，由 deploy 的 crontab 跑；crontab 不在这里改。
#   定时：新加坡时间 01:30（昨天要到今天 01:00 才收齐，早了 daily.py 拒绝），要在规则分 05:20 开始之前跑完：删除落在
#   规则分取数和 publish.py 查回执之间时，30 天边上刚删掉 trace 的写入会被当成没有 trace，补建进 rule-scores-backfill。
# 用正在跑的 runtime-api 同一镜像起一次性容器（daily.py 要 memory_service_runtime、tkos_world_mcp 两个包），里面两步：
#   1. daily.py：只读取最近 7 天（新加坡自然日，到昨天）production 的节点，一天一行只含计数，写到 data/summary-YYYY-MM.jsonl。
#      重跑覆盖同一天：主机漏跑一两晚、晚到的数据，第二天都补上（expire.py 核汇总时要条数够）；
#   2. expire.py --apply：整条删满 30 天的 trace（全部节点和分数都在 production、rule-scores-backfill 里），往
#      data/deleted-YYYY-MM.jsonl 记一行。
#   set -e：汇总失败就不删。要删的日子汇总缺行或条数不够时 expire.py 自己停（退出码 3），删除接口出错停在那一批（退出码 4），
#   钥匙所属的不是生产项目时，daily.py 先停（退出码 5），什么都不取、不写、不删。
# 代码取自仓库 scripts/langfuse_daily/，装在 code/，版本看 code/SHA256SUMS。
# 钥匙是给定时任务的那一对，不是服务容器那对（$APP/secrets/langfuse-secret-key 不挂）：公钥 $JOB/langfuse-public-key、
#   私钥 $JOB/langfuse-secret-key（属主 10001、0440）。和 ops/rule-scores/ 用同一对还是各一对，在主机上定，这里只认
#   本目录下的文件。私钥只挂进容器，不落到别处、不打印。
# 写权限：主机用户 deploy（uid 1000，在 docker 组），镜像用户 memory-service（uid 10001），私钥属主 10001、0440。
#   容器用 memory-service 加主机用户的组跑：读得到私钥，也写得进组可写的 data/（install -d -m 0770：开头 umask 077，
#   mkdir 会建成 0700）。code/ 与 langfuse-public-key 要让 10001 读得到，同 ops/rule-scores/。
# 参数只认两种：不带（真删）和 --dry-run（汇总照写，只写本地文件；删除只出计划、不调 DELETE）。别的一律打印用法、
# 退出码 2，什么都不做。
# 首次装：先手动补跑 11/11 起的汇总，再 run.sh --dry-run 看计划，第一次真删之前经本人同意。11/11 那天要在
# 12/11 0 点（新加坡）之前补完，过了它就进了删除范围，daily.py 不再算。补跑（--to 不给就是到昨天；套着 flock，
# 别和定时任务同时写同一个月的文件）：
#   APP=/srv/app/apps/tkos-prod-world-ontology; JOB=$APP/ops/langfuse-daily; KEYS=/home/memory-service/.tkos/langfuse
#   install -d -m 0770 "$JOB/data"
#   flock "$JOB/.lock" docker run --rm --entrypoint python --read-only --tmpfs /tmp --network bridge --user "memory-service:$(id -g)" \
#     -v "$JOB/code:/job/code:ro" -v "$JOB/data:/job/data" \
#     -v "$JOB/langfuse-public-key:$KEYS/tkos-prod-world-ontology.public-key:ro" \
#     -v "$JOB/langfuse-secret-key:$KEYS/tkos-prod-world-ontology.secret-key:ro" \
#     "$(docker inspect -f '{{.Config.Image}}' tkos-prod-world-ontology-runtime-api-1)" \
#     /job/code/daily.py --data /job/data --from 2026-11-11
set -euo pipefail
APP=/srv/app/apps/tkos-prod-world-ontology
JOB=$APP/ops/langfuse-daily
usage() { echo "用法：$0 [--dry-run]" >&2; exit 2; }
[ $# -le 1 ] || usage
case "${1:-}" in
  "") APPLY=--apply ;;
  --dry-run) APPLY= ;;
  *) usage ;;
esac
umask 077
mkdir -p "$JOB/logs"
install -d -m 0770 "$JOB/data"
exec 9>"$JOB/.lock"
flock -n 9 || { echo "$(date -Is) another run is in progress"; exit 0; }
exec >>"$JOB/logs/$(date +%Y%m).log" 2>&1
echo "== $(date -Is) start ${APPLY:-dry-run}"
# 私钥文件不在时 docker run -v 会在那个路径建一个 root 的空目录，之后放不进私钥：先停
[ -f "$JOB/langfuse-secret-key" ] || { echo "$(date -Is) 没有 $JOB/langfuse-secret-key（定时任务自己的私钥），没跑"; exit 1; }

IMAGE=$(docker inspect -f '{{.Config.Image}}' tkos-prod-world-ontology-runtime-api-1)
KEYS=/home/memory-service/.tkos/langfuse
FROM=$(TZ=Asia/Singapore date -d '7 days ago' +%F)  # 最近 7 天：新加坡的今天往前 7 天到昨天
echo "image: $IMAGE summary-from: $FROM"
docker run --rm --entrypoint sh --read-only --tmpfs /tmp --network bridge --user "memory-service:$(id -g)" \
  -v "$JOB/code:/job/code:ro" -v "$JOB/data:/job/data" \
  -v "$JOB/langfuse-public-key:$KEYS/tkos-prod-world-ontology.public-key:ro" \
  -v "$JOB/langfuse-secret-key:$KEYS/tkos-prod-world-ontology.secret-key:ro" \
  "$IMAGE" -c "set -e
    python /job/code/daily.py --data /job/data --from $FROM
    python /job/code/expire.py --data /job/data $APPLY"

# 日志留 6 个月；data/ 里的汇总与删除记录长期留
find "$JOB/logs" -name '*.log' -mtime +190 -delete
echo "== $(date -Is) done"
