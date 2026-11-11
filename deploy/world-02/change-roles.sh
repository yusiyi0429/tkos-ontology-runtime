#!/bin/bash
# world-02：调整已在运行的 scope 里已有主体在已有域里的角色（change_roles.py）：加角色、停用角色，不签凭证、不动策略。
# 可重跑：已持有的角色不再加，ids.json 里已没有的角色不再撤。
# 用法：SRC=<源码目录> LAB=<实例目录> CHANGE=<调整清单> [OUT=<输出目录，默认 $LAB/out>] bash change-roles.sh
# 外接库（ADR-0019）：LAB 换成 APP=<固定部署目录>，OUT 要写明（见 compose-target.sh）。
set -euo pipefail
: "${CHANGE:?CHANGE=调整清单}"
. "$(dirname "${BASH_SOURCE[0]}")/compose-target.sh"
[ -s "$OUT/ids.json" ] || { echo "$OUT/ids.json 不存在：这个 scope 还没供给，先跑 provision-and-install.sh"; exit 1; }
[ -s "$CHANGE" ] || { echo "调整清单 $CHANGE 不存在或为空"; exit 1; }
CHANGE="$(cd "$(dirname "$CHANGE")" && pwd)/$(basename "$CHANGE")"   # 挂载要绝对路径：compose 在别的目录里执行

echo "== change roles ($CHANGE -> $OUT)"
dcrun --rm --no-deps \
  -v "$SRC/deploy/world-02/provision.py:/ops/provision.py:ro" \
  -v "$SRC/deploy/world-02/change_roles.py:/ops/change_roles.py:ro" \
  -v "$CHANGE:/ops/change.json:ro" \
  -v "$OUT:/ops/out" \
  --entrypoint python migrate /ops/change_roles.py /ops/change.json /ops/out
echo "CHANGE_ROLES_DONE"
