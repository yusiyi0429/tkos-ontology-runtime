"""working.confirm_close 行为钉桩：Clark 计划经 sys.path 直接调用它，用测试把现有行为固定下来。

只测现有行为，不改 working.py。逐条对应函数里实际存在的分支：
- 正常确认：Close 版本原位确认；Issue 追加一个直接 confirmed 的 closed 新版本；链置 closed；
  返回值的形状；
- transition_note：None 时照抄 Issue 当前版 content，给了值（空串也算）才覆盖；
- 总以 Issue 当前最新版为底版，没有"期望版本"参数；potential 的 Issue 也能直接关闭；
- 拒绝：重复确认、Issue 已 closed、目标不是 Close 版本、confirmed_by 不是同 scope 的 human、
  目标或 actor 越权/不存在/非法（同文泛化）、Close 或 Issue 当前版的来源摘录漂移；
  各拒绝用例都在同一可提交事务内核对零写入（不靠 savepoint 回滚掩盖部分写入）；
- 事务：三处写入只落在调用方事务里（不自行提交、随调用方回滚）；行锁让并发重复确认串行化；
- 签名：conn、close_record_id 可按位置传，confirmed_by、transition_note 只能按关键字传。

docstring 以"现状"开头的用例钉住的是值得商榷的现有行为（见 PR 正文）：钉住是为了让以后的
改动必须有意识地改测试，不代表认可。

纪律同 tests/conftest.py：随机 tenant/org scope；业务记录只经 memory_service.working 的治理
写路径播种。唯一的裸写是来源漂移用例里模拟篡改的那条 UPDATE——治理路径产生不了漂移。
`issue_current is None`（Issue 没有任何版本行）是数据不一致的防御分支，治理路径到不了，不测。
"""
from __future__ import annotations

import hashlib
import inspect
import uuid

import psycopg
import pytest

from memory_service import working
from tests.conftest import Scope, connect
from tests.fixtures_p0a import GraphRig, RecordingConn

_CLOSE_CONTENT = {
    "reason": "目标已达成",
    "assumptions": "市场环境不变",
    "monitor": "季度复盘",
    "reopen_condition": "核心指标连续两个月回落",
}


@pytest.fixture
def rig():
    scope = Scope()
    graph_rig = GraphRig(scope)
    try:
        yield graph_rig
    finally:
        # wm 表经 created_by FK 引用 users：先清 wm（Scope.cleanup），再清越权 scope 的用户。
        scope.cleanup()
        graph_rig.cleanup()


def _seed_close(
    conn, scope: Scope, title: str, *, advance: bool = True, advance_note: str | None = None,
) -> dict:
    """经治理写路径播种到"Close 已建、待确认"。

    Signal → Issue(potential) →（advance=True 时推进到 strategic）→ confirmed Judgment →
    confirmed Agreement(disposition=close) → unconfirmed Close。
    """
    seeded = scope.seed_chain(conn, title=title, confirmed_judgment=True)
    human = scope.user_id
    chain_id = seeded["chain"]["chain_id"]
    issue_id = seeded["issue"]["object_id"]
    if advance:
        working.advance_issue_to_strategic(
            conn, issue_id, confirmed_by=human, transition_note=advance_note
        )
    agreement = working.create_agreement(
        conn,
        chain_id=chain_id,
        issue_id=issue_id,
        statement=f"{title}：同意关闭",
        disposition="close",
        confirmed_judgment_record_id=seeded["judgment"]["record_id"],
        party_ids=[human],
        created_by=human,
    )
    working.confirm_agreement(conn, agreement["record_id"], confirmer=human)
    close = working.create_close(
        conn,
        chain_id=chain_id,
        issue_id=issue_id,
        agreement_record_id=agreement["record_id"],
        created_by=human,
        **_CLOSE_CONTENT,
    )
    return {
        **seeded,
        "human": human,
        "chain_id": chain_id,
        "issue_id": issue_id,
        "agreement": agreement,
        "close": close,
    }


def _snapshot(conn, chain_id: str, close_record_id: str) -> tuple:
    """confirm_close 三处写入的落点（Close 确认元数据、Issue 当前版、链状态）+ 链内版本总数。"""
    versions = conn.execute(
        """SELECT count(*) FROM wm_object_versions v
             JOIN wm_objects o ON o.object_id = v.object_id WHERE o.chain_id=%s""",
        (chain_id,),
    ).fetchone()[0]
    close = conn.execute(
        """SELECT confirmation_status, confirmed_by, confirmed_at
             FROM wm_object_versions WHERE record_id=%s""",
        (close_record_id,),
    ).fetchone()
    issue = conn.execute(
        """SELECT v.record_id, v.issue_state FROM wm_object_versions v
             JOIN wm_objects o ON o.object_id = v.object_id
            WHERE o.chain_id=%s AND o.object_type='Issue'
            ORDER BY v.version DESC LIMIT 1""",
        (chain_id,),
    ).fetchone()
    chain = conn.execute(
        "SELECT status, closed_at FROM wm_issue_chains WHERE chain_id=%s", (chain_id,)
    ).fetchone()
    return versions, close, issue, chain


def _attach_fresh_ref(conn, record_id: str, actor: str) -> str:
    excerpt = "冻结的来源摘录"
    ref = working.attach_source_ref(
        conn,
        record_id,
        actor=actor,
        fragment_id=str(uuid.uuid4()),
        ordinal=1,
        excerpt_snapshot=excerpt,
        content_hash_snapshot=hashlib.sha256(excerpt.encode("utf-8")).hexdigest(),
    )
    return ref["fragment_id"]


def _tamper_excerpt(conn, record_id: str) -> None:
    """故障注入：attach_source_ref 入库即校验哈希，治理路径产生不了漂移，只能裸改冻结摘录。"""
    conn.execute(
        """UPDATE wm_version_source_refs
              SET excerpt_snapshot = excerpt_snapshot || '（事后被改）'
            WHERE record_id=%s""",
        (record_id,),
    )


def test_confirm_close_signature_is_the_clark_call_shape():
    """Clark 的设计文档只按名字计划调用 confirm_close：当前签名就是契约。"""
    p = inspect.Parameter
    params = inspect.signature(working.confirm_close).parameters.values()
    assert [(param.name, param.kind, param.default) for param in params] == [
        ("conn", p.POSITIONAL_OR_KEYWORD, p.empty),
        ("close_record_id", p.POSITIONAL_OR_KEYWORD, p.empty),
        ("confirmed_by", p.KEYWORD_ONLY, p.empty),
        ("transition_note", p.KEYWORD_ONLY, None),
    ]


@pytest.mark.db
def test_confirm_close_confirms_close_closes_issue_and_chain(rig):
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "正常关闭链")
        chain_id, issue_id = seeded["chain_id"], seeded["issue_id"]
        close = seeded["close"]
        # 确认人用同 scope 的另一位 human：与播种时的创建人区分开，才看得出各列记的是谁。
        confirmer = rig.insert_user(conn, display="confirm-close-ceo")
        assert confirmer != seeded["human"]
        issue_before = working.get_version_chain(conn, issue_id)
        assert [v["issue_state"] for v in issue_before] == ["potential", "strategic"]
        assert working.get_chain(conn, chain_id)["status"] == "open"
        versions_before = _snapshot(conn, chain_id, close["record_id"])[0]

        result = working.confirm_close(
            conn, close["record_id"], confirmed_by=confirmer, transition_note="关闭说明"
        )

        issue_after = working.get_version_chain(conn, issue_id)
        closed = issue_after[-1]
        # 返回值：固定 8 个键，ID 都是 canonical 字符串。
        assert result == {
            "close_record_id": close["record_id"],
            "close_confirmation_status": "confirmed",
            "issue_object_id": issue_id,
            "issue_record_id": closed["record_id"],
            "issue_version": 3,
            "issue_state": "closed",
            "chain_id": chain_id,
            "chain_status": "closed",
        }
        # 1) Close：原位确认，只改确认元数据，不追加新版本。
        [close_row] = working.get_version_chain(conn, close["object_id"])
        assert close_row["record_id"] == close["record_id"]
        assert close_row["version"] == 1
        assert close_row["confirmation_status"] == "confirmed"
        assert close_row["created_by"] == seeded["human"]
        assert close_row["confirmed_by"] == confirmer
        assert close_row["confirmed_at"] is not None
        assert close_row["content"] == close["content"]
        assert close_row["agreement_record_id"] == seeded["agreement"]["record_id"]
        # 2) Issue：旧版本行不动；追加的 closed 版本直接 confirmed，created_by 与 confirmed_by
        #    都记确认人（不是上一版的作者），content 取上一版并写入 transition_note。
        assert issue_after[:2] == issue_before
        assert closed["version"] == 3
        assert closed["supersedes"] == issue_before[-1]["record_id"]
        assert closed["issue_state"] == "closed"
        assert closed["confirmation_status"] == "confirmed"
        assert closed["created_by"] == closed["confirmed_by"] == confirmer
        assert closed["confirmed_at"] is not None
        assert closed["content"] == {**issue_before[-1]["content"], "transition_note": "关闭说明"}
        assert working.get_latest_confirmed_version(conn, issue_id) == closed
        # 3) 链：closed，并记关闭时间。
        chain = working.get_chain(conn, chain_id)
        assert chain["status"] == "closed"
        assert chain["closed_at"] is not None
        # 三处之外没有别的写入：链内只多了 Issue 的那一个版本。
        assert _snapshot(conn, chain_id, close["record_id"])[0] == versions_before + 1


@pytest.mark.db
@pytest.mark.parametrize(
    ("transition_note", "expected_note"),
    [(None, "推进说明"), ("", ""), ("关闭说明", "关闭说明")],
    ids=["omitted", "empty", "given"],
)
def test_confirm_close_transition_note_copies_or_overrides(
    rig, transition_note: str | None, expected_note: str,
):
    """现状：transition_note=None 时照抄 Issue 当前版 content，推进 strategic 时写下的
    transition_note 会原样带进 closed 版本；给了值（空串也算）才覆盖。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "关闭说明链", advance_note="推进说明")
        strategic = working.get_current_version(conn, seeded["issue_id"])
        assert strategic["content"]["transition_note"] == "推进说明"

        working.confirm_close(
            conn,
            seeded["close"]["record_id"],
            confirmed_by=seeded["human"],
            transition_note=transition_note,
        )

        closed = working.get_current_version(conn, seeded["issue_id"])
        assert closed["content"] == {**strategic["content"], "transition_note": expected_note}


@pytest.mark.db
def test_confirm_close_closes_potential_issue_directly(rig):
    """现状：不要求 Issue 先推进到 strategic，potential 的 Issue 也能直接关闭。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "直接关闭链", advance=False)
        [potential] = working.get_version_chain(conn, seeded["issue_id"])
        assert potential["issue_state"] == "potential"
        assert potential["confirmation_status"] == "unconfirmed"

        result = working.confirm_close(
            conn, seeded["close"]["record_id"], confirmed_by=seeded["human"]
        )

        first, closed = working.get_version_chain(conn, seeded["issue_id"])
        assert first == potential  # potential 版本行不会被原位确认
        assert result["issue_version"] == closed["version"] == 2
        assert closed["supersedes"] == potential["record_id"]
        assert closed["issue_state"] == "closed"
        assert closed["confirmation_status"] == "confirmed"
        assert closed["content"] == potential["content"]
        assert working.get_chain(conn, seeded["chain_id"])["status"] == "closed"


@pytest.mark.db
def test_confirm_close_builds_on_latest_issue_version(rig):
    """现状：没有"期望版本"参数，Close 建好之后 Issue 又追加的未确认修订会成为 closed 版本的
    底版，并随之一起变成 confirmed 内容。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "修订后关闭链")
        revised = working.append_version(
            conn,
            seeded["issue_id"],
            content={"key_question": "修订后的关键问题", "rationale": "Close 建好之后的修订"},
            created_by=seeded["human"],
        )
        assert revised["version"] == 3
        assert revised["confirmation_status"] == "unconfirmed"

        result = working.confirm_close(
            conn, seeded["close"]["record_id"], confirmed_by=seeded["human"]
        )

        *_, base, closed = working.get_version_chain(conn, seeded["issue_id"])
        assert base["record_id"] == revised["record_id"]
        assert base["confirmation_status"] == "unconfirmed"  # 底版本身不被确认
        assert result["issue_version"] == closed["version"] == 4
        assert closed["supersedes"] == revised["record_id"]
        assert closed["confirmation_status"] == "confirmed"
        assert closed["content"] == revised["content"]


@pytest.mark.db
def test_confirm_close_rejects_repeat_confirmation(rig):
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "重复确认链")
        working.confirm_close(conn, seeded["close"]["record_id"], confirmed_by=seeded["human"])
    # 提交之后再确认同一 Close 版本（重复提交）。
    with connect() as conn, conn.transaction():
        before = _snapshot(conn, seeded["chain_id"], seeded["close"]["record_id"])
        with pytest.raises(working.AlreadyConfirmedError):
            working.confirm_close(
                conn, seeded["close"]["record_id"], confirmed_by=seeded["human"]
            )
        assert _snapshot(conn, seeded["chain_id"], seeded["close"]["record_id"]) == before


@pytest.mark.db
def test_confirm_close_rejects_when_issue_already_closed(rig):
    """Issue 已 closed 时拒绝。要走到这里，得有一个未确认的 Close 版本挂在已关闭的 Issue 上：
    这里在关闭之后对 Close 再 append_version 得到 v2（append_version 不拦已关闭的链）。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "关闭后再确认链")
        working.confirm_close(conn, seeded["close"]["record_id"], confirmed_by=seeded["human"])
        close_v2 = working.append_version(
            conn,
            seeded["close"]["object_id"],
            content={**_CLOSE_CONTENT, "reopen_condition": "关闭后改写的重开条件"},
            created_by=seeded["human"],
        )
        assert close_v2["confirmation_status"] == "unconfirmed"
        before = _snapshot(conn, seeded["chain_id"], close_v2["record_id"])

        with pytest.raises(working.IssueStateTransitionError):
            working.confirm_close(conn, close_v2["record_id"], confirmed_by=seeded["human"])

        assert _snapshot(conn, seeded["chain_id"], close_v2["record_id"]) == before


@pytest.mark.db
def test_confirm_close_accepts_superseded_close_version(rig):
    """现状：不核对 close_record_id 是不是 Close 的当前版（与 confirm_judgment、
    confirm_agreement 一样按版本行确认）。确认旧版之后链已关闭，当前版停在 unconfirmed，
    再确认只会撞上 Issue 已关闭。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "确认旧版链")
        close_v1 = seeded["close"]
        close_v2 = working.append_version(
            conn,
            close_v1["object_id"],
            content={**_CLOSE_CONTENT, "monitor": "改为月度复盘"},
            created_by=seeded["human"],
        )

        result = working.confirm_close(conn, close_v1["record_id"], confirmed_by=seeded["human"])

        assert result["close_record_id"] == close_v1["record_id"]
        assert result["chain_status"] == "closed"
        v1, v2 = working.get_version_chain(conn, close_v1["object_id"])
        assert v1["confirmation_status"] == "confirmed"
        assert v2["record_id"] == close_v2["record_id"]
        assert v2["confirmation_status"] == "unconfirmed"
        with pytest.raises(working.IssueStateTransitionError):
            working.confirm_close(conn, close_v2["record_id"], confirmed_by=seeded["human"])


@pytest.mark.db
@pytest.mark.parametrize("target", ["signal", "issue", "judgment", "agreement"])
def test_confirm_close_rejects_non_close_record(rig, target: str):
    """目标不是 Close 版本行即拒绝；类型判断先于"已确认"判断（Issue/Judgment/Agreement 已确认）。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, f"错类型链-{target}")
        record_id = {
            "signal": seeded["signal"]["record_id"],
            "issue": working.get_current_version(conn, seeded["issue_id"])["record_id"],
            "judgment": seeded["judgment"]["record_id"],
            "agreement": seeded["agreement"]["record_id"],
        }[target]
        before = _snapshot(conn, seeded["chain_id"], seeded["close"]["record_id"])

        with pytest.raises(working.InvalidObjectTypeError):
            working.confirm_close(conn, record_id, confirmed_by=seeded["human"])

        assert _snapshot(conn, seeded["chain_id"], seeded["close"]["record_id"]) == before


@pytest.mark.db
def test_confirm_close_rejects_in_scope_agent_service(rig):
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "agent 确认链")
        agent = rig.insert_user(conn, kind="agent_service", display="confirm-close-agent")
        before = _snapshot(conn, seeded["chain_id"], seeded["close"]["record_id"])

        with pytest.raises(working.NotHumanApproverError, match="kind='agent_service'"):
            working.confirm_close(conn, seeded["close"]["record_id"], confirmed_by=agent)

        assert _snapshot(conn, seeded["chain_id"], seeded["close"]["record_id"]) == before


@pytest.mark.db
@pytest.mark.parametrize("kind", ["human", "agent_service"])
@pytest.mark.parametrize("mode", ["tenant", "organization"])
def test_confirm_close_rejects_out_of_scope_confirmer(rig, mode: str, kind: str):
    """越权 actor（异 tenant 或异 org）与目标不存在同类同文；scope 判定先于 kind 判定。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, f"越权确认链-{mode}-{kind}")
        close_rid = seeded["close"]["record_id"]
        foreign = (
            rig.foreign_tenant_scope() if mode == "tenant" else rig.foreign_organization_scope()
        )
        outsider = rig.insert_user_in(conn, foreign, kind=kind)
        before = _snapshot(conn, seeded["chain_id"], close_rid)

        with pytest.raises(working.ActorOutOfScopeError) as cross:
            working.confirm_close(conn, close_rid, confirmed_by=outsider)
        with pytest.raises(working.ActorOutOfScopeError) as missing:
            working.confirm_close(conn, str(uuid.uuid4()), confirmed_by=outsider)

        assert str(cross.value) == str(missing.value)
        assert close_rid not in str(cross.value)
        assert _snapshot(conn, seeded["chain_id"], close_rid) == before


@pytest.mark.db
def test_confirm_close_foreign_missing_and_malformed_ids_are_generic(rig):
    """外部 scope 的 Close、随机 ID、非法 ID 同文且不回显输入；不存在的确认人同文；
    非法 confirmed_by 在 Python 侧拦截。之后事务仍可读，外部链零写入。"""
    scope_b = Scope()
    try:
        with connect() as conn, conn.transaction():
            human_a = rig.scope.ensure_human(conn)
            seeded_b = _seed_close(conn, scope_b, "外部关闭链")
            close_b = seeded_b["close"]["record_id"]
            before_b = _snapshot(conn, seeded_b["chain_id"], close_b)

            messages = []
            for target in (close_b, str(uuid.uuid4()), "not-a-uuid"):
                with pytest.raises(working.ActorOutOfScopeError) as excinfo:
                    working.confirm_close(conn, target, confirmed_by=human_a)
                messages.append(str(excinfo.value))
            assert len(set(messages)) == 1
            assert close_b not in messages[0]
            assert "not-a-uuid" not in messages[0]

            with pytest.raises(working.ActorOutOfScopeError) as ghost:
                working.confirm_close(conn, close_b, confirmed_by=str(uuid.uuid4()))
            assert str(ghost.value) == messages[0]

            with pytest.raises(working.ActorOutOfScopeError, match="confirmed_by 不是合法的用户标识"):
                working.confirm_close(conn, close_b, confirmed_by="not-a-uuid")

            assert conn.execute("SELECT 1").fetchone()[0] == 1
            assert _snapshot(conn, seeded_b["chain_id"], close_b) == before_b
    finally:
        scope_b.cleanup()


@pytest.mark.db
def test_confirm_close_binds_canonical_uuids(rig):
    """urn: 前缀、无连字符等合法替代写法：授权后以 canonical uuid.UUID 进入 SQL，返回 canonical 字符串。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "canonical 关闭链")
        close_rid, human = seeded["close"]["record_id"], seeded["human"]
        raw_record, raw_actor = f"urn:uuid:{close_rid}", human.replace("-", "")
        rec = RecordingConn(conn)

        result = working.confirm_close(rec, raw_record, confirmed_by=raw_actor)

        flat = rec.bound_params()
        assert raw_record not in flat
        assert raw_actor not in flat
        assert uuid.UUID(close_rid) in flat
        assert uuid.UUID(human) in flat
        assert result["close_record_id"] == close_rid
        close_row = working.get_current_version(conn, seeded["close"]["object_id"])
        assert close_row["confirmed_by"] == human


@pytest.mark.db
def test_confirm_close_rejects_drifted_close_source_ref(rig):
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "Close 来源漂移链")
        close_rid = seeded["close"]["record_id"]
        fragment_id = _attach_fresh_ref(conn, close_rid, seeded["human"])
        _tamper_excerpt(conn, close_rid)
        before = _snapshot(conn, seeded["chain_id"], close_rid)

        with pytest.raises(working.SourceRefDriftError, match=fragment_id):
            working.confirm_close(conn, close_rid, confirmed_by=seeded["human"])

        assert _snapshot(conn, seeded["chain_id"], close_rid) == before


@pytest.mark.db
def test_confirm_close_rejects_drifted_issue_source_ref(rig):
    """Issue 当前版的来源引用也要在确认前比对。引用不随新版本复制，已确认的版本也挂不上新引用，
    所以用 Issue 当前版仍未确认的 potential 状态来构造。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "Issue 来源漂移链", advance=False)
        close_rid = seeded["close"]["record_id"]
        issue_rid = working.get_current_version(conn, seeded["issue_id"])["record_id"]
        fragment_id = _attach_fresh_ref(conn, issue_rid, seeded["human"])
        _tamper_excerpt(conn, issue_rid)
        before = _snapshot(conn, seeded["chain_id"], close_rid)

        with pytest.raises(working.SourceRefDriftError, match=fragment_id):
            working.confirm_close(conn, close_rid, confirmed_by=seeded["human"])

        assert _snapshot(conn, seeded["chain_id"], close_rid) == before


@pytest.mark.db
def test_confirm_close_passes_fresh_source_refs_and_leaves_them_in_place(rig):
    """摘录与哈希一致时照常确认；引用留在原版本行上，不复制到新的 closed 版本。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "来源完好链", advance=False)
        close_rid = seeded["close"]["record_id"]
        issue_rid = working.get_current_version(conn, seeded["issue_id"])["record_id"]
        close_fragment = _attach_fresh_ref(conn, close_rid, seeded["human"])
        issue_fragment = _attach_fresh_ref(conn, issue_rid, seeded["human"])

        result = working.confirm_close(conn, close_rid, confirmed_by=seeded["human"])

        assert [r["fragment_id"] for r in working.list_source_refs(conn, close_rid)] == [
            close_fragment
        ]
        assert [r["fragment_id"] for r in working.list_source_refs(conn, issue_rid)] == [
            issue_fragment
        ]
        assert working.list_source_refs(conn, result["issue_record_id"]) == []


@pytest.mark.db
def test_confirm_close_writes_stay_in_caller_transaction(rig):
    """三处写入都在调用方事务里：未提交时别的连接一处也看不到（不自行提交），调用方回滚则一起撤销。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "事务归属链")
    chain_id, close_rid, human = seeded["chain_id"], seeded["close"]["record_id"], seeded["human"]
    conn_a, conn_b = connect(), connect()
    try:
        before = _snapshot(conn_b, chain_id, close_rid)

        working.confirm_close(conn_a, close_rid, confirmed_by=human)
        assert _snapshot(conn_a, chain_id, close_rid) != before
        assert _snapshot(conn_b, chain_id, close_rid) == before

        conn_a.rollback()
        assert _snapshot(conn_b, chain_id, close_rid) == before

        # 回滚后同一 Close 仍可确认；提交后三处一起可见。
        working.confirm_close(conn_a, close_rid, confirmed_by=human)
        conn_a.commit()
        versions, close, issue, chain = _snapshot(conn_b, chain_id, close_rid)
        assert versions == before[0] + 1
        assert close[0] == "confirmed"
        assert issue[1] == "closed"
        assert chain[0] == "closed"
    finally:
        conn_a.close()
        conn_b.close()


@pytest.mark.db
def test_concurrent_confirm_close_is_serialized_by_row_locks(rig):
    """并发重复确认：先到者持有行锁直到提交，后到者等锁（用短 lock_timeout 观察），
    先到者提交后再试得到 AlreadyConfirmedError。"""
    with connect() as conn, conn.transaction():
        seeded = _seed_close(conn, rig.scope, "并发确认链")
    close_rid, human = seeded["close"]["record_id"], seeded["human"]
    conn_a, conn_b = connect(), connect()
    try:
        working.confirm_close(conn_a, close_rid, confirmed_by=human)

        conn_b.execute("SET lock_timeout = '500ms'")
        with pytest.raises(psycopg.errors.LockNotAvailable):
            working.confirm_close(conn_b, close_rid, confirmed_by=human)
        conn_b.rollback()

        conn_a.commit()
        with pytest.raises(working.AlreadyConfirmedError):
            working.confirm_close(conn_b, close_rid, confirmed_by=human)
        conn_b.rollback()
    finally:
        conn_a.close()
        conn_b.close()
