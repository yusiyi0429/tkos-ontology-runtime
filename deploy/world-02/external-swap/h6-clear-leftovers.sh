#!/bin/bash
# 上一趟 h6（swap）停下、已按它打印的回退拷回之后，重跑 h2、h6 之前用：把上一趟留下的这一版源码目录 $SRC、
# .env 备份 $BAK、部署文件留底 $SNAP 改名挪开，h6 第 0、3 步和 h1 就不再因为它们已存在而停。只在 h6 停下以后用。
#   先核，任何一条不对就打印「停下：…」、退出码 2，什么都不挪：
#   - .env 和 $BAK 逐字节相同（.env 已拷回）；没有 $BAK 就跳过这条；
#   - 固定目录里的部署文件和 $SNAP 里留底的逐字节相同（部署文件已拷回）；没有 $SNAP 就跳过这条；
#   - .env 给三个应用容器的镜像是换前 $PREV_RELEASE 的；三个容器都 healthy、跑的就是它、compose working_dir 是 $APP
#     （h6 第 0 步与 h1 第 0 节的核法，用 lib.sh 的同一组函数）；
#   - 库没动：schema_migrations 还是 $ROWS_BEFORE 行、head $HEAD_BEFORE（h1 第 6 节、h6 第 0 步的取法，备份身份只读）。
#   都对了，把存在的几个各改名为 <原名>.stopped-<YYYYmmddHHMMSS>（不删，留给人看完再处理），逐个打印。
#   不重试、不回滚、不改服务和库；h6 遇到留下的东西照旧停，不会自己调这个脚本。
#   成功标记：最后一行 LEFTOVERS_CLEARED（什么都没留下也是它）。
# 用法（本机）：S "bash $H/h6-clear-leftovers.sh" 2>&1 | tee "$P/h6-clear-output.txt"
set -euo pipefail
# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
DIED=
stop() { DIED=1; echo "停下：${*}。什么都没挪"; exit 2; }
trap 'rc=$?; if [ "$rc" != 0 ] && [ -z "$DIED" ]; then echo "停下：上面的命令失败，退出码 ${rc}"; fi' EXIT

[ "$MODE" = swap ] || stop "只用于 swap 的 h6 停下以后（kit.env 的 MODE 是 ${MODE}）"
SRC=${SRC:-}
[ -n "$SRC" ] || stop "kit.env 缺 SRC"
echo "模式 swap，发布号 ${RELEASE}，换前 ${PREV_RELEASE}，固定目录 $APP"

left=0
for p in "$SRC" "$BAK" "$SNAP"; do
  if [ -e "$p" ]; then echo "留下的：$p"; left=1; fi
done
if [ "$left" = 0 ]; then
  echo "没有上一趟留下的（${SRC}、${BAK}、${SNAP} 都不在）"
  echo LEFTOVERS_CLEARED
  exit 0
fi

echo "== 核 .env 与部署文件已拷回"
if [ -e "$BAK" ]; then
  cmp -s "$APP/.env" "$BAK" || stop ".env 和 $BAK 不同：.env 还没拷回（照上一趟 h6 打印的回退拷回再来）"
  echo ".env 和 ${BAK##*/} 相同"
else
  echo "没有 ${BAK##*/}：不核 .env"
fi
if [ -e "$SNAP" ]; then
  for f in $DEPLOY_FILES; do
    [ -f "$SNAP/$f" ] || stop "留底 $SNAP 里缺 ${f}：先人工看"
    cmp -s "$APP/$f" "$SNAP/$f" || stop "$APP/$f 和 $SNAP/$f 不同：部署文件还没拷回（照上一趟 h6 打印的回退拷回再来）"
  done
  echo "部署文件（${DEPLOY_FILES}）和 $SNAP 里的相同"
else
  echo "没有 ${SNAP}：不核部署文件"
fi

echo "== 核三个应用容器跑的是换前 $PREV_RELEASE"
if [ -z "$RUNTIME_OLD" ] || [ -z "$WORKER_OLD" ] || [ -z "$MCP_OLD" ]; then
  stop "换前 $PREV_RELEASE 的镜像引用取不到（见上面 image_refs 那行）：.env 或 $PREV_BUILD 的构建清单对不上"
fi
for svc in $RESIDENT; do
  want=$(service_ref "$svc" OLD)
  [ "$(env_ref "$svc")" = "$want" ] || stop ".env 给 $svc 的镜像不是换前 $PREV_RELEASE 的 $want"
  c=$(cid "$svc")
  [ -n "$c" ] || stop "$svc 没有容器"
  image_is "$c" "$want" || stop "$svc 跑的不是 ${want}：$(image_of "$c")"
  [ "$(health_of "$c")" = healthy ] || stop "$svc 不是 healthy：$(health_of "$c")"
  [ "$(workdir_of "$c")" = "$APP" ] || stop "$svc 的 compose working_dir 不是 $APP"
  echo "  ${svc}：$want healthy"
done

echo "== 核库没多出迁移（备份身份、只读）"
m=$(ro -tA -F ' ' -c "SELECT count(*), max(name) FROM schema_migrations") || stop "读不了 schema_migrations（db-backup 失败）"
[ "$m" = "$ROWS_BEFORE $HEAD_BEFORE" ] || stop "迁移是 ${m}，不是换前的 $ROWS_BEFORE 行、head ${HEAD_BEFORE}：库已经动了，先报本人"
echo "迁移：$m"

echo "== 改名挪开（不删）"
TS=$(date +%Y%m%d%H%M%S)
for p in "$SRC" "$BAK" "$SNAP"; do
  [ ! -e "$p" ] || [ ! -e "$p.stopped-$TS" ] || stop "$p.stopped-$TS 已存在"
done
moved=""
for p in "$SRC" "$BAK" "$SNAP"; do
  [ -e "$p" ] || continue
  mv "$p" "$p.stopped-$TS" || { DIED=1; echo "停下：改名失败：${p}（已挪的：${moved:-无}）"; exit 2; }
  moved="$moved $p"
  echo "挪了：$p → $p.stopped-$TS"
done
echo LEFTOVERS_CLEARED
