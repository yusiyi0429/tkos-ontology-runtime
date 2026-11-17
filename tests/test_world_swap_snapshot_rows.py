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

ADD_COLUMN = re.compile(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s+COLUMN\s+(\w+)", re.IGNORECASE)


def added_columns():
    found = []
    for path in sorted(MIGRATIONS.glob("*.sql")):
        if path.name[:4] >= FIRST:
            found += [(path.name, table, column) for table, column in ADD_COLUMN.findall(path.read_text(encoding="utf-8"))]
    return found


def test_there_are_added_columns_to_check():
    assert ("0066_scope_company_name.sql", "gov_scopes", "company_name") in added_columns()


def test_every_column_a_migration_adds_to_an_existing_table_is_left_out_of_the_row_snapshot():
    text = SNAPSHOT.read_text(encoding="utf-8")
    missing = [(name, table, column) for name, table, column in added_columns()
               if f"WHEN '{table}' THEN 'to_jsonb(t) - ''{column}'''" not in text]
    assert not missing, missing
