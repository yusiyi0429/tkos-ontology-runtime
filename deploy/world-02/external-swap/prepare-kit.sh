#!/usr/bin/env bash
# 生成一趟外接版换版的套件目录（本机执行，不碰主机）：脚本与 SQL 来自这个仓库的某个提交，部署文件（compose、db_admin.py、
# db_backup.sh）也取同一个提交，kit.env 从 kit.env.example 拷出来等人填。输出目录已存在就拒绝。
# 用法：bash deploy/world-02/external-swap/prepare-kit.sh <输出目录> <提交>
#   cutover：<提交> 是带外接部署改动、要装上去的那个提交（代码版本仍是旧栈那一版，见 kit.env 的 RELEASE）；
#   swap：<提交> 是这一趟要换上的发布的提交，h6 会核套件的部署文件和发布源码里的逐字节相同。
set -euo pipefail
OUT=${1:?用法：prepare-kit.sh <输出目录> <提交>}
REF=${2:?用法：prepare-kit.sh <输出目录> <提交>}
ROOT=$(git rev-parse --show-toplevel)
COMMIT=$(git -C "$ROOT" rev-parse --verify "$REF^{commit}")
[ -e "$OUT" ] && { echo "已存在：$OUT" >&2; exit 1; }
KIT=deploy/world-02/external-swap
mkdir -p "$OUT/host/deploy"
for f in lib.sh h1-readonly.sh h2-backup.sh h6-swap.sh h6-clear-leftovers.sh h7-verify.sh auth_probe.py reads.py ops_reader.py diffs.py image_refs.py \
         fingerprint-tables.sql snapshot-rows.sql credentials-rows.sql scope-fingerprint.sql writes-since.sql kit.env.example; do
  git -C "$ROOT" show "$COMMIT:$KIT/$f" > "$OUT/host/$f"
done
git -C "$ROOT" show "$COMMIT:deploy/offline-release/compose.external.yaml" > "$OUT/host/deploy/compose.yaml"
git -C "$ROOT" show "$COMMIT:deploy/offline-release/db_admin.py" > "$OUT/host/deploy/db_admin.py"
git -C "$ROOT" show "$COMMIT:deploy/offline-release/db_backup.sh" > "$OUT/host/deploy/db_backup.sh"
# 第一次摆固定目录时用：把 secrets/postgres-*.password 填进 .env（h6 不管它）
git -C "$ROOT" show "$COMMIT:deploy/offline-release/fill_env_passwords.py" > "$OUT/host/deploy/fill_env_passwords.py"
cp "$OUT/host/kit.env.example" "$OUT/host/kit.env"
chmod 755 "$OUT/host"/*.sh "$OUT/host/deploy/db_backup.sh"
printf 'COMMIT_OF_KIT=%s\n' "$COMMIT" > "$OUT/KIT-SOURCE"
(cd "$OUT/host" && { sha256sum $(find . -type f ! -name kit.env | sort) 2>/dev/null || shasum -a 256 $(find . -type f ! -name kit.env | sort); } > ../SHA256SUMS-host)
echo "已生成 ${OUT}（套件取自 ${COMMIT:0:12}）。下一步：按这一趟改 $OUT/host/kit.env，再上传 host/ 整个目录。"
