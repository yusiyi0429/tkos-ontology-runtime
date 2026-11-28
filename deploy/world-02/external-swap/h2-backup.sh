#!/bin/bash
# 外接版的整库备份（换版前；cutover 时在恢复之后、起服务之前做第一份）：由自带库时期的 h2-backup（world-swap-20261109.1）改出。
#   和自带库时期不同：导出与旁证全用备份身份（POSTGRES_BACKUP_URL：BYPASSRLS、默认只读），经 compose 的一次性服务
#     db-backup（只跑 pg_dump、psql；11/12 起的部署文件用 API 镜像里的 PG 17 客户端，之前用 POSTGRES_CLIENT_IMAGE）和 db-fingerprint（db_admin.py fingerprint，公式与旧工具相同）；
#     不再 docker exec 进数据库容器，也不持有超级用户。证据桶只列全部版本（object-inventory，桶的只读备份账号），
#     不镜像对象：桶自己的备份由对象存储负责人做。
#   做什么：先导出 API 日志（有容器时；换版会重建容器，旧日志随之删除）；导出前后各取一次指纹，不一致即作废；
#     pg_dump 自定义格式，每份用自己的随机钥匙加密（db_backup.sh dump，2026-11-28 起）；逐表行数与摘要；旁证（RLS、策略、
#     scope 清单、迁移、库信息）；证据桶的版本清单；manifest.json、SHA256SUMS。
#     导出经 compose 跑的是固定目录里现行的 db_backup.sh（新的部署文件到 h6 才装）：从加密之前的部署换版时，这一趟的导出
#     还是明文 .dump，manifest 记 encrypted=false，换版之后的备份才加密；明文到期照样由 prune 按名字里的时间删。
#   会改什么：只在新建的 $APP/backups/world-ontology-<UTC 时间>/ 里写文件（700 目录、0400 文件），这份导出的钥匙放在
#     $APP/backup-keys/ 的同名子目录（0400，不进备份目录、不打印）；不删、不覆盖，不改库。30 天后由 db_backup.sh prune 删导出、销毁钥匙。
#   成功标记：最后一行 BACKUP_DONE <备份目录>。守卫不过打印「停下：…」退出 2；导出期间有写入（指纹前后不同）打印 INCONSISTENT
#     退出 3，这份作废（目录保留不删），换个安静的时段重跑。
# 用法（本机）：S "bash $H/h2-backup.sh" 2>&1 | tee "$P/h2-output.txt"
set -euo pipefail
umask 077
set -o noclobber
# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
die() { echo "停下：$*"; exit 2; }
# 守卫一律写成 if：set -e 不管 && 列表里非最后一个命令的失败
for f in compose.yaml db_admin.py db_backup.sh .env; do
  if [ ! -f "$APP/$f" ]; then die "缺 $APP/$f"; fi
done
if ! env_problems; then die ".env 的结构不对"; fi
for f in fingerprint-tables.sql; do if [ ! -f "$HERE/$f" ]; then die "缺 $HERE/$f"; fi; done
if [ ! -d "$APP/backups" ]; then mkdir -m 700 "$APP/backups"; fi
# 钥匙目录要在 compose 挂载之前由部署用户建好：不然 docker 会以 root 建它，--user 部署用户写不进去
if [ ! -d "$APP/backup-keys" ]; then mkdir -m 700 "$APP/backup-keys"; fi
fp() { dc run --rm --no-deps -T db-fingerprint 2>/dev/null; }

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
NAME=world-ontology-$STAMP
BK=$APP/backups/$NAME
mkdir -m 700 "$BK"          # 已存在就失败：绝不覆盖
mkdir -m 700 "$BK/objects"
cd "$BK"
echo "BK=$BK"

echo "== 0a API 日志（有容器时导出；换版会重建容器，旧日志随之删除）"
API=$(cid runtime-api)
if [ -n "$API" ]; then
  mkdir -m 700 logs
  docker logs --timestamps "$API" 2>&1 | gzip -9 > logs/runtime-api.log.gz
  log_lines=$(gzip -dc logs/runtime-api.log.gz | grep -c governed_transaction || true)
  echo "runtime-api 日志：压缩后 $(wc -c < logs/runtime-api.log.gz | tr -d ' ') 字节，governed_transaction ${log_lines} 行"
  if [ "$MODE" = swap ] && [ "$log_lines" = 0 ]; then die "API 日志里一行 governed_transaction 也没有：先查再继续（目录 $BK 保留）"; fi
else
  echo "本项目还没有 runtime-api 容器（cutover 起服务之前）：不导日志"
fi

echo "== 0 身份闸：备份身份能绕过 RLS、默认只读（db-backup check）；迁移应 $ROWS_BEFORE 行、head $HEAD_BEFORE"
dc run --rm --no-deps -T db-backup check 2>/dev/null > backup-check.json || die "备份身份核不过：$(cat backup-check.json)"
if [ "$(ro -tA -F ' ' -c "SELECT count(*), max(name) FROM schema_migrations")" != "$ROWS_BEFORE $HEAD_BEFORE" ]; then
  die "迁移不是 $ROWS_BEFORE 行、head $HEAD_BEFORE"
fi

echo "== 1 指纹（导出前）"
fp > fingerprint-before.json || die "db-fingerprint 失败（导出前）"
echo "== 2 逐表行数与摘要"
ro -tA -F "$TAB" -f - < "$HERE/fingerprint-tables.sql" > tables.tsv || die "逐表摘要失败"
echo "== 3 pg_dump（备份身份；自定义格式；加密成 .dump.enc，先写 .partial，成功才改名；附密文的 .sha256 与 .toc；钥匙在 backup-keys/$NAME/）"
dc run --rm --no-deps -T --user "$(id -u):$(id -g)" db-backup dump "$NAME" 2>/dev/null > dump.json || die "导出失败：$(cat dump.json)"
cat dump.json
DUMP=$(python3 -c 'import json, sys; print(json.loads(open(sys.argv[1]).read().strip().splitlines()[-1])["dump"])' dump.json)
case $DUMP in *.dump.enc) ;; *) echo "固定目录里的 db_backup.sh 还是加密之前的：这份导出是明文 ${DUMP}，manifest 记 encrypted=false；换版之后的备份才加密" ;; esac
if [ ! -s "$DUMP" ] || [ -e "$DUMP.partial" ] || ! sha256sum -c --quiet "$DUMP.sha256"; then die "导出文件为空、没改名成功或哈希不对：$BK/$DUMP"; fi
echo "== 4 指纹（导出后），比对"
fp > fingerprint-after.json || die "db-fingerprint 失败（导出后）"
if ! python3 - fingerprint-before.json fingerprint-after.json tables.tsv > fingerprint-check.json <<'PY'
import hashlib, json, sys
before, after = (json.loads(open(p, encoding="utf-8").read().strip().splitlines()[-1]) for p in sys.argv[1:3])
digest, rows = hashlib.sha256(), 0
for line in open(sys.argv[3], encoding="utf-8"):
    table, count, md5 = line.rstrip("\n").split("\t")
    digest.update(f"{table}\0{count}\0{md5}\n".encode("utf-8"))
    rows += 1
result = {"before_ok": before.get("ok") is True, "after_ok": after.get("ok") is True,
          "consistent": (before.get("sha256"), before.get("tables")) == (after.get("sha256"), after.get("tables")),
          "tables": after.get("tables"), "sha256": after.get("sha256"), "excluded": after.get("excluded"),
          "tables_tsv_rows": rows, "tables_tsv_matches_db_admin": digest.hexdigest() == after.get("sha256")}
print(json.dumps(result, ensure_ascii=False))
sys.exit(0 if result["consistent"] and result["before_ok"] and result["after_ok"] else 3)
PY
then
  cat fingerprint-check.json
  echo "INCONSISTENT：导出前后指纹不同（期间有写入）或指纹工具失败。这份备份作废（目录保留不删），换个安静的时段重跑本脚本。"
  exit 3
fi

echo "== 5 旁证：RLS、策略、scope 清单、迁移、库信息"
ro -tA -F "$TAB" > rls.tsv <<'SQL'
SELECT 'gov_tables', count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname LIKE 'gov_%';
SELECT 'gov_tables_rls_enabled_and_forced', count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname LIKE 'gov_%' AND c.relrowsecurity AND c.relforcerowsecurity;
SELECT 'policies_public', count(*) FROM pg_policies WHERE schemaname = 'public';
SQL
ro -tA -F "$TAB" -c "SELECT tablename, policyname, permissive, cmd FROM pg_policies WHERE schemaname = 'public' ORDER BY 1, 2" > rls-policies.tsv
ro -tA -F "$TAB" > scopes.tsv <<'SQL'
SELECT s.scope_id, s.tenant_id, s.created_at,
       (SELECT count(*) FROM gov_principals p WHERE p.scope_id = s.scope_id),
       (SELECT count(*) FROM gov_objects o WHERE o.scope_id = s.scope_id),
       (SELECT count(*) FROM gov_world_events e WHERE e.scope_id = s.scope_id),
       (SELECT count(*) FROM gov_action_receipts r WHERE r.scope_id = s.scope_id)
  FROM gov_scopes s ORDER BY s.created_at;
SQL
ro -tA -F "$TAB" -c "SELECT name, sha256 FROM schema_migrations ORDER BY name" > schema-migrations.tsv
ro -tA -F "$TAB" -c "SELECT version(), pg_database_size(current_database()), current_setting('TimeZone'), current_setting('server_encoding'), (SELECT datcollate FROM pg_database WHERE datname = current_database()), (SELECT extversion FROM pg_extension WHERE extname = 'vector')" > db-info.tsv

echo "== 6 证据桶：全部版本的清单（桶的只读备份账号；不镜像对象，桶的备份归对象存储负责人）"
if [ -f "$APP/secrets/object-store-backup-access-key" ] && [ -f "$APP/secrets/object-store-backup-secret-key" ]; then
  dc run --rm --no-deps -T object-inventory 2>/dev/null > objects/versions.jsonl || die "列不了证据桶的版本"
  tail -n 1 objects/versions.jsonl
else
  echo "没有桶的只读备份账号（secrets/object-store-backup-*）：这一项没做，manifest 里记为未列" | tee objects/NOT-LISTED.txt
fi

echo "== 7 清单与校验和"
python3 - "$BK" "$STAMP" "$DUMP" "$PROJECT" "$APP" "$RELEASE" <<'PY' > manifest.json
import json, os, socket, subprocess, sys
bk, stamp, dump, project, app, release = sys.argv[1:7]
def rows(name):
    with open(os.path.join(bk, name), encoding="utf-8") as f:
        return [line.rstrip("\n").split("\t") for line in f if line.strip()]
def count_lines(name):
    path = os.path.join(bk, name)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return sum(1 for line in f if line.strip())
containers = subprocess.run(
    ["docker", "ps", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Names}} {{.Image}}"],
    capture_output=True, text=True, check=True).stdout.splitlines()
info = rows("db-info.tsv")[0]
dump_report = json.loads(open(os.path.join(bk, "dump.json"), encoding="utf-8").read().strip().splitlines()[-1])
# 加密之前的 db_backup.sh（换版前固定目录里现行的那份）只报 dump、bytes、sha256：明文导出的 sha256 就是明文的摘要
encrypted = "key" in dump_report
versions = None
if os.path.exists(os.path.join(bk, "objects/versions.jsonl")):
    versions = json.loads(open(os.path.join(bk, "objects/versions.jsonl"), encoding="utf-8").read().strip().splitlines()[-1])
print(json.dumps({
    "schema": "world-ontology-backup/1", "stamp_utc": stamp, "host": socket.gethostname(),
    "compose_project": project, "deploy_dir": app, "release": release, "containers": containers,
    "database": {"dump": dump, "bytes": os.path.getsize(os.path.join(bk, dump)),
                 "format": "pg_dump --format=custom --compress=9，备份身份经 db-backup 一次性容器写出" + (
                     "，openssl enc -aes-256-cbc -md sha256 -pbkdf2 -iter 10000 加密" if encrypted
                     else "；没加密（固定目录里的 db_backup.sh 还是加密之前的）"),
                 "encrypted": encrypted, "key": "backup-keys/" + dump_report["key"] if encrypted else None,
                 "plain_sha256": dump_report["plain_sha256"] if encrypted else dump_report["sha256"],
                 "dumped_as": "备份身份（BYPASSRLS、pg_read_all_data、默认只读；不是超级用户）",
                 "server_version": info[0], "bytes_live": int(info[1]), "timezone": info[2],
                 "encoding": info[3], "collate": info[4], "pgvector": info[5]},
    "fingerprint": json.load(open(os.path.join(bk, "fingerprint-check.json"), encoding="utf-8")),
    "rls": {key: int(value) for key, value in rows("rls.tsv")},
    "scopes": [{"scope_id": r[0], "tenant_id": r[1], "created_at": r[2], "principals": int(r[3]),
                "objects": int(r[4]), "world_events": int(r[5]), "receipts": int(r[6])} for r in rows("scopes.tsv")],
    "migrations": count_lines("schema-migrations.tsv"),
    "objects": versions or {"listed": False},
    "restore_notes": [
        *(["先解密：sha256sum -c <导出>.sha256 核密文，再 openssl enc -d -aes-256-cbc -md sha256 -pbkdf2 -iter 10000 "
           "-pass file:<部署目录>/<key> -in <导出> -out <名>.dump，解出来的 sha256 应等于 plain_sha256；钥匙到期销毁后解不开"]
          if encrypted else []),
        "导出不含角色：恢复目标由数据库负责人先建库和三个身份（属主是迁移身份），再以超级用户 pg_restore --single-transaction 进空库",
        "表开了 FORCE RLS：用迁移身份恢复，COPY 会被拒",
        "恢复后用备份身份跑 db-fingerprint，应等于 fingerprint.sha256；逐表对不上时用 fingerprint-tables.sql 生成同格式的 tables.tsv 再 diff",
        "证据按 key+VersionId 读取：只拷当前版本会换掉 VersionId；versions.jsonl 不是空的就不能这样迁桶",
    ],
}, ensure_ascii=False, indent=1))
PY
find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
find . -type f -exec chmod 0400 {} +

echo "== 完成"
du -sh "$BK"
cat fingerprint-check.json
cat rls.tsv
echo "files=$(grep -c '' SHA256SUMS) SHA256SUMS_sha256=$(sha SHA256SUMS)"
echo "BACKUP_DONE $BK"
