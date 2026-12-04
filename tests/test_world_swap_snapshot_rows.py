"""换版套件的逐行快照（snapshot-rows.sql）要把迁移给已有表新加的列去掉。

h6 换前快照时库还没迁移，换后快照时新列已在（多半是 NULL）：不去掉的话这张表每一行的摘要都变，
换版窗口里又没有写入，h7 会把整张表报成 FAIL。0057 给 gov_login_tickets 加 consent 时这样处理过，
0066 给 gov_scopes 加 company_name 时漏了（v0.12.4 发版前独立核验发现）。
"""
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "src/memory_service_app/migrations"
SNAPSHOT = ROOT / "deploy/world-02/external-swap/snapshot-rows.sql"
FIRST = "0057"   # 外接版换版套件起用之后的迁移；更早的在所有线上库里都已应用

# 一条 ALTER TABLE 可以一次加几列（0071 给 gov_oauth_clients 加了三列）：先取整条语句，再取其中每个 ADD COLUMN。
ALTER_TABLE = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+(.*?);", re.IGNORECASE | re.DOTALL)
ADD_COLUMN = re.compile(r"\bADD\s+COLUMN\s+(\w+)", re.IGNORECASE)


def added_columns():
    found = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name[:4] >= FIRST:
            found += [(path.name, table, column) for table, body in ALTER_TABLE.findall(path.read_text(encoding="utf-8"))
                      for column in ADD_COLUMN.findall(body)]
    return found


def snapshot_expression(text: str, table: str) -> str:
    """快照里这张表那一支的表达式；没有这一支就是空串。"""
    match = re.search(rf"^\s*WHEN '{table}' THEN '(.*)'$", text, re.MULTILINE)
    return match.group(1) if match else ""


def test_there_are_added_columns_to_check():
    columns = added_columns()
    assert ("0066_scope_company_name.sql", "gov_scopes", "company_name") in columns
    assert {column for name, _, column in columns if name.startswith("0071_")} == {"source", "fetched_at", "cache_until"}


def test_every_column_a_migration_adds_to_an_existing_table_is_left_out_of_the_row_snapshot():
    text = SNAPSHOT.read_text(encoding="utf-8")
    missing = [(name, table, column) for name, table, column in added_columns()
               if not snapshot_expression(text, table).startswith("to_jsonb(t) - ")
               or f"- ''{column}''" not in snapshot_expression(text, table)]
    assert not missing, missing
