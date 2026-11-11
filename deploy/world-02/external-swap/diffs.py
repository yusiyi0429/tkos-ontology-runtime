#!/usr/bin/env python3
"""h7 的差异明细（只读本地文件，不连库、不连网）：比 h6 换前、换后的快照，比 h6 换前与 h7 的四个 scope 读取，逐项列出差异，
并用库里记下的写入（writes-*.tsv，见 writes-since.sql）判断差异能不能由同事、天枢的真实写入解释。
用法：python3 diffs.py <h6/h7 的输出目录> <输出目录名>...
读：schema-、tables-、rows-、creds-、scopes-{before,after}.tsv，t-reads.txt、t-before.txt、t-after.txt，
    writes-snapshot.tsv（换前快照之后的写入）、writes-reads.tsv（换前读取之后的写入），before-/after-<输出目录名>.json。
    外接切换（cutover）没有换前读取：不给输出目录名，t-reads.txt 用换前快照的时刻。
退出码：0 = 结构都对、差异都能解释（或没有差异）；1 = 结构不对或有解释不了的差异。只打 id、类型、行数与时刻，不打业务内容。"""
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone

# 这一趟的预期从 kit.env 来（h7 导出成环境变量）：换前迁移行数、这趟新加的迁移、新加的表（都用空格分隔）。
BEFORE_MIGRATIONS = int(os.environ["ROWS_BEFORE"])
ADDED = os.environ.get("ADDED", "").split()
NEW_TABLES = set(os.environ.get("NEW_TABLES", "").split())
# deploy/offline-release/db_admin.py 的 MUTABLE_GOV_TABLES 与 RUNTIME_TABLES：这些表的行会被正常写入改掉
MUTABLE = {
    "gov_scopes", "gov_principals", "gov_credentials", "gov_role_assignments", "gov_objects", "gov_feedback_state",
    "gov_work_item_state", "gov_formation_round_state", "gov_round_formal_submissions", "gov_execution_state",
    "gov_a3_work_item_state", "gov_method_state", "gov_method_strategy_heads", "gov_method_runs", "runtime_tasks",
}
BJT = timezone(timedelta(hours=8))

here, dirs = sys.argv[1], sys.argv[2:]
problems, explained = [], []


def rows(name):
    with open(os.path.join(here, name), encoding="utf-8") as stream:
        return [line.rstrip("\n").split("\t") for line in stream if line.strip()]


def epoch(name):
    with open(os.path.join(here, name), encoding="utf-8") as stream:
        return float(stream.read().strip())


def when(value):
    return datetime.fromtimestamp(float(value), BJT).strftime("%m-%d %H:%M:%S")


def writes(name):
    out = []
    for r in rows(name):
        r += [""] * (6 - len(r))
        out.append({"kind": r[0], "scope": r[1], "id": r[2], "what": r[3], "at": float(r[4] or 0), "refs": r[5]})
    return out


def flag(bucket, text):
    bucket.append(text)
    print(("  解释得了：" if bucket is explained else "  FAIL 解释不了：") + text)


t_reads, t_before, t_after = epoch("t-reads.txt"), epoch("t-before.txt"), epoch("t-after.txt")
w_snap = [w for w in writes("writes-snapshot.tsv") if w["at"] <= t_after + 1]
w_reads = writes("writes-reads.tsv")
print(f"时刻（北京时间）：换前读取 {when(t_reads)}，换前快照 {when(t_before)}，换后快照 {when(t_after)}")
print(f"换前快照到换后快照之间库里记下的写入 {len(w_snap)} 条；换前读取之后到现在 {len(w_reads)} 条")
for scope, n in sorted(Counter((w["scope"], w["kind"], w["what"]) for w in w_reads).items()):
    print(f"  {scope[0][:8]} {scope[1]} {scope[2]} ×{n}")

print("-- 迁移")
schema_before, schema_after = rows("schema-before.tsv"), rows("schema-after.tsv")
added = [r[0] for r in schema_after[len(schema_before):]]
first_same = schema_after[:len(schema_before)] == schema_before
print(json.dumps({"rows": [len(schema_before), len(schema_after)], "first_unchanged": first_same, "added": len(added),
                  "head": schema_after[-1][0] if schema_after else None}, ensure_ascii=False))
if len(schema_before) != BEFORE_MIGRATIONS or not first_same or added != ADDED:
    problems.append("迁移")
    print(f"  FAIL 迁移：换前应 {BEFORE_MIGRATIONS} 行且换后前 {BEFORE_MIGRATIONS} 行逐字不变，新加的应恰是 {ADDED or '无'}；实际新加 {added}")

print("-- 表集合")
tables_before = {r[0]: r[1:] for r in rows("tables-before.tsv")}
tables_after = {r[0]: r[1:] for r in rows("tables-after.tsv")}
gone, new = sorted(set(tables_before) - set(tables_after)), set(tables_after) - set(tables_before)
print(json.dumps({"before": len(tables_before), "after": len(tables_after), "missing_after": gone,
                  "new": {t: int(tables_after[t][0]) for t in sorted(new)}}, ensure_ascii=False))
if gone or new != NEW_TABLES:
    problems.append("表集合")
    print(f"  FAIL 表集合：换后应恰好多出 {sorted(NEW_TABLES) or '无'}；多出 {sorted(new - NEW_TABLES)}，缺 {sorted(NEW_TABLES - new)}，少了 {gone}")

print("-- 换前快照 → 换后快照，逐表（换前快照时 API、Worker、world-mcp 已停，期间不该有写入；有就逐条看）")
rows_before, rows_after = {}, {}
for table, digest in rows("rows-before.tsv"):
    rows_before.setdefault(table, Counter())[digest] += 1
for table, digest in rows("rows-after.tsv"):
    rows_after.setdefault(table, Counter())[digest] += 1
window_writes = len(w_snap)
for table in sorted(set(tables_before) & set(tables_after)):
    if table in ("schema_migrations", "gov_credentials"):
        continue
    b, a = rows_before.get(table, Counter()), rows_after.get(table, Counter())
    if a == b:
        continue
    plus, minus = sum((a - b).values()), sum((b - a).values())
    text = f"{table}：{tables_before[table][0]} → {tables_after[table][0]} 行（新增 {plus}，变动或删除 {minus}）"
    if table == "runtime_tasks" or (window_writes and (minus == 0 or table in MUTABLE)):
        flag(explained, text + ("；Worker 重启后处理任务" if table == "runtime_tasks" else f"；窗口内有 {window_writes} 条写入"))
    else:
        flag(problems, text)

print("-- gov_credentials（去掉 last_used_* 后逐枚比）")
creds_before = {r[0]: r for r in rows("creds-before.tsv")}
creds_after = {r[0]: r for r in rows("creds-after.tsv")}
for cid in sorted(set(creds_before) | set(creds_after)):
    b, a = creds_before.get(cid), creds_after.get(cid)
    if b == a:
        continue
    scope = (a or b)[1][:8]
    if b is None:
        text = f"凭证 {cid}（scope {scope}）换后新签，签发于 {when(a[5])}"
        flag(explained if float(a[5]) >= t_before - 1 else problems, text)
    elif a is None:
        flag(problems, f"凭证 {cid}（scope {scope}）换后不见了")
    elif b[3] == a[3] and not b[4] and a[4] and float(a[4]) >= t_before - 1:
        flag(explained, f"凭证 {cid}（scope {scope}）于 {when(a[4])} 被吊销（例如同一人经同一客户端重新登录，0056 起替换旧凭证）")
    else:
        flag(problems, f"凭证 {cid}（scope {scope}）除使用采样外有列变了")

print("-- 各 scope 指纹（对象、修订、事件、回执）")
scopes_before = {r[0]: r for r in rows("scopes-before.tsv")}
scopes_after = {r[0]: r for r in rows("scopes-after.tsv")}
for sid in sorted(set(scopes_before) | set(scopes_after)):
    b, a = scopes_before.get(sid), scopes_after.get(sid)
    if b == a:
        continue
    counts = lambda r: "/".join(r[2:6]) if r else "无"
    text = f"scope {sid[:8]}（{(a or b)[1]}）对象/修订/事件/回执 {counts(b)} → {counts(a)}"
    n = sum(1 for w in w_snap if w["scope"] == sid)
    flag(explained if (b and a and n) else problems, text + (f"；窗口内该 scope 有 {n} 条写入" if n else ""))

print("-- 四个 scope：h6 换前读取 → h7 读取，逐对象（期间同事与天枢照常在写）")
for d in dirs:
    with open(os.path.join(here, f"before-{d}.json"), encoding="utf-8") as stream:
        before = json.load(stream)
    with open(os.path.join(here, f"after-{d}.json"), encoding="utf-8") as stream:
        after = json.load(stream)
    scope = before["scope_id"]
    in_scope = [w for w in w_reads if w["scope"] == scope]
    differing = sorted(oid for oid in set(before["digests"]) | set(after["digests"])
                       if before["digests"].get(oid, {}).get("sha256") != after["digests"].get(oid, {}).get("sha256"))
    print(json.dumps({"dir": d, "scope": scope[:8], "objects": [before["objects"], after["objects"]],
                      "differing": len(differing), "writes_since_reads": len(in_scope)}, ensure_ascii=False))
    for oid in differing:
        b, a = before["digests"].get(oid), after["digests"].get(oid)
        kind = (a or b)["type"]
        state = "换后新出现" if b is None else "换后不见了" if a is None else "读取内容变了"
        direct = [w for w in in_scope if w["id"] == oid or oid in w["refs"]]
        detail = "、".join(sorted({f"{w['kind']} {w['what']}@{when(w['at'])}" for w in direct})[:6])
        text = f"{d} {kind} {oid}：{state}"
        if a is None:
            flag(problems, text)
        elif direct:
            flag(explained, f"{text}；直接写入：{detail}")
        elif in_scope and b is not None:
            flag(explained, f"{text}；它自己没有写入，同 scope 换前读取之后有 {len(in_scope)} 条写入"
                            "（读取会带上关联对象，比如项目单元带它的 Mission）——请人工确认")
        else:
            flag(problems, text + "；期间该 scope 没有写入")

print(json.dumps({"ok": not problems, "explained": len(explained), "unexplained": len(problems)}, ensure_ascii=False))
sys.exit(0 if not problems else 1)
