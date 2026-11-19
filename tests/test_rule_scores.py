"""world 写入规则分（scripts/rule_scores/rule_scores.py）：从事实行算出的分数与基线。纯计算，不连库。"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("rule_scores", ROOT / "scripts" / "rule_scores" / "rule_scores.py")
rs = importlib.util.module_from_spec(spec)
sys.modules["rule_scores"] = rs  # dataclass 要在 sys.modules 里找到模块
spec.loader.exec_module(rs)

UNIT, OTHER_UNIT = "d0000000-0000-4000-8000-000000000001", "d0000000-0000-4000-8000-000000000002"
DRI, MEMBER, OUTSIDER, AGENT, TESTER = "p-dri", "p-member", "p-outsider", "p-agent", "p-tester"
MISSION, TASK, COMPANY, SNAP = "o-mission", "o-task", "o-company", "o-snap"
AS_OF = "2026-11-20T00:00:00+00:00"


def t(day: int, hour: int = 0) -> str:
    return f"2026-11-{day:02d}T{hour:02d}:00:00+00:00"


def lifecycle(object_id: str, event_id: str, action: str, at: str) -> dict:
    return {"t": "lifecycle", "object_id": object_id, "event_id": event_id, "contract_version": "tkos.world/0.3",
            "action": action, "outcome": None, "disposition": None, "supersedes_event_id": None, "candidate": False,
            "guards": None, "recorded_at": at}


def event(event_id: str, by: str, at: str, subject: str = MISSION, *, refs: int = 1, artifacts: int = 0,
          category: str = "other", snapshot_subject: str | None = None) -> dict:
    return {"t": "event", "event_id": event_id, "receipt_id": f"r-{event_id}", "category": category,
            "contract_version": "tkos.world/0.3", "principal_id": by, "recorded_at": at, "supersedes_event_id": None,
            "subject_id": subject, "snapshot_subject_id": snapshot_subject, "refs": refs, "artifacts": artifacts}


def base() -> list[dict]:
    return [
        *({"t": "principal", "principal_id": pid, "principal_type": kind, "test": pid == TESTER}
          for pid, kind in ((DRI, "human"), (MEMBER, "human"), (OUTSIDER, "human"), (AGENT, "agent"), (TESTER, "human"))),
        {"t": "domain", "domain_id": UNIT, "name": "交付单元"},
        {"t": "domain", "domain_id": OTHER_UNIT, "name": "别的单元"},
        {"t": "assignment", "assignment_id": "a1", "principal_id": DRI, "domain_id": UNIT, "role": "OWNER",
         "active": True, "valid_from": t(1), "valid_to": None, "revoked_at": None},
        {"t": "assignment", "assignment_id": "a2", "principal_id": MEMBER, "domain_id": UNIT, "role": "IC",
         "active": True, "valid_from": t(1), "valid_to": None, "revoked_at": None},
        {"t": "assignment", "assignment_id": "a3", "principal_id": OUTSIDER, "domain_id": OTHER_UNIT, "role": "IC",
         "active": True, "valid_from": t(1), "valid_to": None, "revoked_at": None},
        # Agent 在单元里的 AGENT 角色 11/05 被撤
        {"t": "assignment", "assignment_id": "a4", "principal_id": AGENT, "domain_id": UNIT, "role": "AGENT",
         "active": False, "valid_from": t(1), "valid_to": None, "revoked_at": t(5)},
        {"t": "object", "object_id": MISSION, "object_type": "Mission", "domain_id": UNIT},
        {"t": "object", "object_id": TASK, "object_type": "Task", "domain_id": UNIT},
        {"t": "object", "object_id": COMPANY, "object_type": "Company", "domain_id": UNIT},
        {"t": "object", "object_id": SNAP, "object_type": "StateSnapshot", "domain_id": UNIT},
        {"t": "revision", "object_id": MISSION, "object_version": 1, "valid_from": t(1), "responsible": None},
        {"t": "revision", "object_id": MISSION, "object_version": 2, "valid_from": t(2), "responsible": DRI},
        {"t": "revision", "object_id": TASK, "object_version": 1, "valid_from": t(1), "responsible": None},
        lifecycle(MISSION, "lc-m1", "world_create_object", t(1)),
        lifecycle(TASK, "lc-t1", "world_create_object", t(1)),
        lifecycle(TASK, "lc-t2", "world_cancel", t(6)),
    ]


def scores(rows: list[dict], as_of: str = AS_OF) -> dict[tuple[str, str], dict]:
    facts = rs.load(rows)
    return {(row["write_id"], row["name"]): row for row in rs.score_all(facts, rs._time(as_of))}


def test_has_basis_follows_refs_and_artifacts_for_events_and_snapshot_blocks_only():
    rows = base() + [
        event("e-ref", DRI, t(3), refs=2), event("e-art", DRI, t(3), refs=0, artifacts=1),
        event("e-none", DRI, t(3), refs=0, artifacts=0),
        {"t": "snapshot", "revision_id": "s-src", "object_id": SNAP, "object_version": 1, "receipt_id": "r-s",
         "principal_id": DRI, "recorded_at": t(3), "payload_type": "execution_state", "subject_id": MISSION,
         "refs": 0, "artifacts": 0, "source_event_refs": 3},
    ]
    got = scores(rows)
    assert got[("e-ref", "has_basis")]["value"] and got[("e-art", "has_basis")]["value"]
    assert not got[("e-none", "has_basis")]["value"]
    # 默认口径不看 source_event_refs；按它算的数只在基线并列
    assert not got[("s-src", "has_basis")]["value"]
    report = rs.baseline(rs.load(rows), list(got.values()), rs._time(AS_OF))
    assert report["parallel"]["has_basis_snapshot_by_source_event_refs"] == {"pass": 1, "total": 1, "rate": 1.0}


def test_attached_right_checks_type_writer_and_lifecycle_each_with_its_own_reason():
    rows = base() + [
        event("e-dri", DRI, t(3)),                                   # 责任人属性在 11/02 那一版上
        event("e-member", MEMBER, t(3)),                              # 同单元的人
        event("e-outsider", OUTSIDER, t(3)),                          # 别的单元
        event("e-company", DRI, t(3), subject=COMPANY),              # 顶层对象
        event("e-task-open", MEMBER, t(5), subject=TASK),
        event("e-task-ended", MEMBER, t(7), subject=TASK),            # 11/06 已取消
        event("e-agent-before", AGENT, t(4)), event("e-agent-after", AGENT, t(6)),  # 11/05 撤了 AGENT
        event("e-issue", MEMBER, t(3), subject=SNAP, snapshot_subject=MISSION),     # 主体是快照里的问题组件
    ]
    got = {key[0]: row for key, row in scores(rows).items() if key[1] == "attached_right"}
    for passed in ("e-dri", "e-member", "e-task-open", "e-agent-before", "e-issue"):
        assert got[passed]["value"], got[passed]
    assert got["e-outsider"]["reasons"] == ["writer_outside"] and "交付单元" in got["e-outsider"]["comment"]
    assert got["e-company"]["reasons"] == ["not_responsible_type:Company"]
    assert got["e-task-ended"]["reasons"] == ["subject_ended:cancelled"] and "已取消" in got["e-task-ended"]["comment"]
    assert got["e-agent-after"]["reasons"] == ["writer_outside"]


def test_later_scores_wait_seven_days_and_count_only_uses_inside_the_window():
    rows = base() + [
        event("e-old", DRI, t(1, 12)), event("e-young", DRI, t(15)),
        {"t": "read", "context_pack_id": "c1", "principal_id": MEMBER, "at": t(3), "key": "event:e-old"},
        {"t": "read", "context_pack_id": "c-test", "principal_id": TESTER, "at": t(3), "key": "event:e-young"},
        {"t": "cite", "by_id": "s9", "principal_id": DRI, "at": t(9), "via": "event_refs", "target": "event:e-old"},
    ]
    got = scores(rows)
    assert got[("e-old", "later_read")]["value"]
    assert not got[("e-old", "later_cited")]["value"]  # 11/09 的引用在 7 天窗口外
    assert not any(key == ("e-young", name) for key in got for name in ("later_read", "later_cited"))
    assert ("e-young", "has_basis") in got and ("e-young", "attached_right") in got


def test_snapshots_are_read_and_cited_by_their_own_keys():
    rows = base() + [
        {"t": "snapshot", "revision_id": "s1", "object_id": SNAP, "object_version": 4, "receipt_id": "r-s1",
         "principal_id": DRI, "recorded_at": t(2), "payload_type": "execution_state", "subject_id": MISSION,
         "refs": 1, "artifacts": 0, "source_event_refs": 1},
        {"t": "read", "context_pack_id": "c1", "principal_id": MEMBER, "at": t(4), "key": f"snapshot:{SNAP}@4"},
        {"t": "cite", "by_id": "e5", "principal_id": MEMBER, "at": t(4), "via": "event_subject",
         "target": f"object:{SNAP}@3"},
    ]
    got = scores(rows)
    assert got[("s1", "later_read")]["value"]
    assert not got[("s1", "later_cited")]["value"]  # 引用的是第 3 版，不是这一版


def test_test_principals_are_left_out_and_scoring_is_deterministic(tmp_path):
    rows = base() + [event("e1", DRI, t(2)), event("e-test", TESTER, t(2))]
    facts_file = tmp_path / "facts.jsonl"
    facts_file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    outputs = []
    for run in ("a", "b"):
        assert rs.main(["--facts", str(facts_file), "--as-of", AS_OF, "--out", str(tmp_path / run)]) == 0
        outputs.append((tmp_path / run / "scores.jsonl").read_text(encoding="utf-8"))
    assert outputs[0] == outputs[1]
    written = [json.loads(line) for line in outputs[0].splitlines()]
    assert {row["write_id"] for row in written} == {"e1"}
    assert [row["name"] for row in written] == list(rs.SCORE_NAMES)


pspec = importlib.util.spec_from_file_location("rule_scores_publish", ROOT / "scripts" / "rule_scores" / "publish.py")
publish = importlib.util.module_from_spec(pspec)
sys.modules["rule_scores_publish"] = publish
pspec.loader.exec_module(publish)


def test_publish_plan_targets_production_trace_or_backfill_and_eval_samples_with_stable_ids():
    rows = [{"write_kind": "event", "write_id": "e-traced", "receipt_id": "r1", "name": "has_basis", "value": True},
            {"write_kind": "event", "write_id": "e-old", "receipt_id": "r2", "name": "has_basis", "value": False}]
    first = publish.plan(rows, {"r1": "t-prod"}, samples={"e-old"})
    again = publish.plan(rows, {"r1": "t-prod"}, samples={"e-old"})
    assert first == again  # 重跑同一个分数 id：Langfuse 按 id 覆盖，不出重复
    by = {(item["write_id"], item["environment"]): item for item in first}
    assert set(by) == {("e-traced", "production"), ("e-old", publish.BACKFILL_ENV), ("e-old", publish.EVAL_ENV)}
    assert by[("e-traced", "production")]["trace_id"] == "t-prod" and not by[("e-traced", "production")]["backfill"]
    assert by[("e-old", publish.BACKFILL_ENV)]["backfill"]
    # 第一轮样本的 trace id 与 11/13 导入时同一个种子
    assert by[("e-old", publish.EVAL_ENV)]["trace_id"] == publish.trace_id("w1:e-old")
    assert len({item["score_id"] for item in first}) == 3
    # 补建 trace 上的分数后来找到生产 trace 时，分数 id 不变：Langfuse 按 id 覆盖，挪过去而不是多一份
    moved = publish.plan(rows, {"r1": "t-prod", "r2": "t-prod-late"}, samples={"e-old"})
    assert {item["score_id"] for item in moved} == {item["score_id"] for item in first}


def test_a_write_is_not_cited_by_its_own_transaction():
    """快照与记下它的 state.refreshed 事件同一个回执：事件的 subject_refs 钉着这版快照，不算「之后被引用」。"""
    rows = base() + [
        {"t": "snapshot", "revision_id": "s1", "object_id": SNAP, "object_version": 1, "receipt_id": "r-s1",
         "principal_id": DRI, "recorded_at": t(2), "payload_type": "execution_state", "subject_id": MISSION,
         "refs": 1, "artifacts": 0, "source_event_refs": 1},
        {"t": "cite", "by_id": "e-refresh", "receipt_id": "r-s1", "principal_id": DRI, "at": "2026-11-02T00:00:00.004+00:00",
         "via": "event_subject", "target": f"object:{SNAP}@1"},
    ]
    assert not scores(rows)[("s1", "later_cited")]["value"]


def test_an_attribute_dri_without_the_role_in_the_subject_domain_is_not_responsible():
    """责任人属性指向的人还须在主体所在域持登记要求的角色（Mission 的人是 OWNER），同 world_v03_readers.responsible_principals。"""
    rows = base() + [
        {"t": "revision", "object_id": MISSION, "object_version": 3, "valid_from": t(3), "responsible": OUTSIDER},
        event("e-attr", OUTSIDER, t(4)),
    ]
    got = scores(rows)[("e-attr", "attached_right")]
    assert not got["value"] and got["reasons"] == ["writer_outside"]


def test_as_of_defaults_to_the_extraction_time_and_cannot_run_ahead_of_it(tmp_path):
    rows = base() + [{"t": "extracted", "at": t(12)}, event("e1", DRI, t(4)), event("e2", DRI, t(6))]
    facts_file = tmp_path / "facts.jsonl"
    facts_file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    assert rs.main(["--facts", str(facts_file), "--out", str(tmp_path / "a")]) == 0
    written = [json.loads(line) for line in (tmp_path / "a" / "scores.jsonl").read_text(encoding="utf-8").splitlines()]
    assert {row["write_id"] for row in written if row["name"] == "later_read"} == {"e1"}  # 11/06 的到 11/12 还不满 7 天
    try:
        rs.main(["--facts", str(facts_file), "--as-of", t(13), "--out", str(tmp_path / "b")])
    except SystemExit as exc:
        assert exc.code != 0
    else:
        raise AssertionError("as_of 晚于取数时刻应拒绝")


def test_only_writes_inside_the_last_thirty_days_are_scored():
    """Langfuse 生产 trace 满 30 天删：更老的写入打了分，publish.py 会在 rule-scores-backfill 把删掉的 trace 补建回来。"""
    as_of = "2026-12-20T00:00:00+00:00"
    rows = base() + [event("e-31d", DRI, t(19)), event("e-29d", DRI, t(21))]
    got = scores(rows, as_of)
    assert {write_id for write_id, _ in got} == {"e-29d"}
    report = rs.baseline(rs.load(rows), list(got.values()), rs._time(as_of))
    assert report["writes"]["total"] == 1


def test_facts_must_reach_back_thirty_days_from_the_judging_time(tmp_path):
    def run(since: str, name: str) -> int:
        rows = base() + [{"t": "extracted", "at": "2026-12-20T00:00:00+00:00", "since": since}, event("e1", DRI, t(25))]
        facts_file = tmp_path / f"{name}.jsonl"
        facts_file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        try:
            return rs.main(["--facts", str(facts_file), "--out", str(tmp_path / name)])
        except SystemExit as exc:
            return exc.code

    assert run("2026-11-20T00:00:00+00:00", "exact") == 0  # extract.sql 给的就是取数时刻减 30 天
    assert run("2026-11-21T00:00:00+00:00", "short") != 0


def test_the_retention_window_matches_langfuse_expiry_and_extract_sql():
    lspec = importlib.util.spec_from_file_location("lf_common", ROOT / "scripts" / "langfuse_daily" / "lf_common.py")
    lf_common = importlib.util.module_from_spec(lspec)
    lspec.loader.exec_module(lf_common)
    assert rs.RETENTION == lf_common.RETENTION
    sql = (ROOT / "scripts" / "rule_scores" / "extract.sql").read_text(encoding="utf-8")
    assert re.findall(r"interval '(\d+) days'", sql) == [str(rs.RETENTION.days)]


FLOOR = "2026-10-31T16:00:00+00:00"  # 新加坡 11/01 0 点


def test_the_window_starts_at_the_later_of_thirty_days_back_and_the_november_floor():
    assert rs.SINCE_FLOOR == rs._time(FLOOR)
    assert rs.window_start(rs._time("2026-11-20T00:00:00+00:00")) == rs._time(FLOOR)  # 减 30 天是 10/21，早于下限
    assert rs.window_start(rs._time("2026-12-05T00:00:00+00:00")) == rs._time("2026-11-05T00:00:00+00:00")
    edge = rs._time("2026-11-30T16:00:00+00:00")  # 新加坡 12/01 0 点：两边正好相等
    assert rs.window_start(edge) == rs._time(FLOOR) == edge - rs.RETENTION
    assert rs.window_start(rs._time("2026-11-30T16:00:01+00:00")) > rs._time(FLOOR)


def test_population_starts_at_the_floor_before_december_and_thirty_days_back_after():
    rows = base() + [event("e-oct25", DRI, "2026-10-25T00:00:00+00:00"),
                     event("e-before-floor", DRI, "2026-10-31T15:59:59+00:00"),
                     event("e-at-floor", DRI, FLOOR),
                     event("e-nov04", DRI, "2026-11-04T00:00:00+00:00"),
                     event("e-nov06", DRI, "2026-11-06T00:00:00+00:00")]
    facts = rs.load(rows)

    def ids(as_of: str) -> list[str]:
        return [write.write_id for write in rs.population(facts, rs._time(as_of))]

    assert ids("2026-11-20T00:00:00+00:00") == ["e-at-floor", "e-nov04", "e-nov06"]
    assert ids("2026-12-05T00:00:00+00:00") == ["e-nov06"]


def test_facts_must_reach_back_to_the_window_start_floor_or_thirty_days(tmp_path):
    def run(at: str, since: str, name: str) -> int:
        rows = base() + [{"t": "extracted", "at": at, "since": since}, event("e1", DRI, t(10))]
        facts_file = tmp_path / f"{name}.jsonl"
        facts_file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        try:
            return rs.main(["--facts", str(facts_file), "--out", str(tmp_path / name)])
        except SystemExit as exc:
            return exc.code

    nov20, dec05 = "2026-11-20T00:00:00+00:00", "2026-12-05T00:00:00+00:00"
    assert run(nov20, FLOOR, "nov-floor") == 0  # extract.sql 在 12/01 前给的就是下限
    assert run(nov20, "2026-10-21T00:00:00+00:00", "nov-earlier") == 0  # 比窗口开头早的事实只是多，不拒
    assert run(nov20, "2026-10-31T17:00:00+00:00", "nov-short") != 0
    assert run(dec05, "2026-11-05T00:00:00+00:00", "dec-exact") == 0
    assert run(dec05, "2026-11-05T01:00:00+00:00", "dec-short") != 0


def test_the_since_floor_matches_extract_sql():
    sql = (ROOT / "scripts" / "rule_scores" / "extract.sql").read_text(encoding="utf-8")
    assert re.findall(r"GREATEST\(.*?timestamptz '([^']+)'\)", sql) == ["2026-10-31 16:00:00+00"]
    assert rs._time("2026-10-31 16:00:00+00:00") == rs.SINCE_FLOOR


OPS = "p-ops-verify"


def _read_by_ops_and_member(tmp_path):
    rows = base() + [
        event("e-ops", DRI, t(2)), event("e-both", DRI, t(2)),
        {"t": "principal", "principal_id": OPS, "principal_type": "agent", "test": False},
        {"t": "read", "context_pack_id": "c-ops", "principal_id": OPS, "at": t(3), "key": "event:e-ops"},
        {"t": "read", "context_pack_id": "c-ops2", "principal_id": OPS, "at": t(3), "key": "event:e-both"},
        {"t": "read", "context_pack_id": "c-member", "principal_id": MEMBER, "at": t(4), "key": "event:e-both"},
    ]
    facts_file = tmp_path / "facts.jsonl"
    facts_file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return facts_file


def _run(tmp_path, facts_file, name, *extra):
    assert rs.main(["--facts", str(facts_file), "--as-of", AS_OF, "--out", str(tmp_path / name), *extra]) == 0
    rows = [json.loads(line) for line in (tmp_path / name / "scores.jsonl").read_text(encoding="utf-8").splitlines()]
    baseline = json.loads((tmp_path / name / "baseline.json").read_text(encoding="utf-8"))
    return {row["write_id"]: row for row in rows if row["name"] == "later_read"}, baseline


def test_without_an_exclusion_list_later_read_counts_every_reader(tmp_path, monkeypatch):
    monkeypatch.delenv(rs.EXCLUDE_READERS_ENV, raising=False)
    got, baseline = _run(tmp_path, _read_by_ops_and_member(tmp_path), "plain")
    assert got["e-ops"]["value"] and got["e-both"]["value"]
    assert baseline["excluded_readers"] == {"principals": 0, "reads": 0}
    assert baseline["parallel"]["later_read_by_others"]["pass"] == 2


def test_readers_on_the_exclusion_file_do_not_count_as_later_read(tmp_path, monkeypatch):
    monkeypatch.delenv(rs.EXCLUDE_READERS_ENV, raising=False)
    names = tmp_path / "exclude-readers"
    names.write_text(f"# ops-verify\n{OPS}  # 运维核对\n\n", encoding="utf-8")
    got, baseline = _run(tmp_path, _read_by_ops_and_member(tmp_path), "file", "--exclude-readers", str(names))
    assert not got["e-ops"]["value"] and got["e-ops"]["comment"] == "7 天内没有出现在取上下文里"
    assert got["e-both"]["value"] and "1 次" in got["e-both"]["comment"]  # 只剩成员那一次
    assert baseline["excluded_readers"] == {"principals": 1, "reads": 2}
    assert baseline["parallel"]["later_read_by_others"]["pass"] == 1


def test_the_exclusion_list_can_come_from_the_environment_and_unions_with_the_file(tmp_path, monkeypatch):
    monkeypatch.setenv(rs.EXCLUDE_READERS_ENV, f" {OPS}, ")
    got, baseline = _run(tmp_path, _read_by_ops_and_member(tmp_path), "env")
    assert not got["e-ops"]["value"] and got["e-both"]["value"]
    names = tmp_path / "more"
    names.write_text(f"{MEMBER}\n", encoding="utf-8")
    assert rs.readers_to_exclude(names, {rs.EXCLUDE_READERS_ENV: f"{OPS} {DRI}"}) == {OPS, DRI, MEMBER}
    assert rs.readers_to_exclude(None, {}) == frozenset()
    names.write_text(f"{MEMBER}, {DRI}  # 一行两个\n", encoding="utf-8")
    assert rs.readers_to_exclude(names, {}) == {MEMBER, DRI}
    names.write_text(f"{MEMBER}\n", encoding="utf-8")
    got, baseline = _run(tmp_path, _read_by_ops_and_member(tmp_path), "both", "--exclude-readers", str(names))
    assert not got["e-ops"]["value"] and not got["e-both"]["value"]
    assert baseline["excluded_readers"] == {"principals": 2, "reads": 3}
