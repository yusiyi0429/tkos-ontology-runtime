"""来源写入的事件读回时附一句可读正文（需求 A15）：结论在前，原话另起一行；别的事件照读 content.text。不连数据库。"""
from __future__ import annotations

from memory_service_runtime.governed import canon
from memory_service_runtime.governed.world_v03_readers import readable_text


def evidence(**fields):
    body = {"format": "world-source-evidence/0.1", "source": {"adapter": "codex", "source_id": "s", "item_id": "i",
            "item_version": "1", "locator": "local"}, "classification": "fact", "field_key": "mission.progress",
            "quote": "我们今天把换版做完了", "value": "world 服务已换到 v0.11.1", "formal_business_approval": False, **fields}
    return {"text": canon.canonicalize(body).decode("utf-8"), "refs": [], "artifacts": []}


def test_conclusion_leads_and_the_quote_follows() -> None:
    assert readable_text(evidence()) == "事实：world 服务已换到 v0.11.1\n原话：我们今天把换版做完了"


def test_a_list_value_reads_as_one_sentence() -> None:
    assert readable_text(evidence(classification="decision", value=["先换版", "再开开关"])) == (
        "决定：先换版；再开开关\n原话：我们今天把换版做完了")


def test_without_a_value_the_quote_is_the_text() -> None:
    assert readable_text(evidence(classification="question", value=None)) == "问题：我们今天把换版做完了"


def test_ordinary_and_malformed_text_stay_as_they_are() -> None:
    assert readable_text({"text": "【日进展】于斯一 2026-11-13\n换版完成", "refs": []}) is None
    assert readable_text({"text": "{not json", "refs": []}) is None
    assert readable_text({"text": '{"format": "other/1"}', "refs": []}) is None
    assert readable_text(None) is None


def test_hand_written_evidence_with_wrong_types_never_breaks_a_read() -> None:
    assert readable_text(evidence(value=[1, 2])) == "事实：我们今天把换版做完了"
    assert readable_text(evidence(value=["a", None])) == "事实：我们今天把换版做完了"
    assert readable_text(evidence(value={"x": 1}, quote=7)) == "事实："
    assert readable_text(evidence(classification=["fact"])) == "待定：world 服务已换到 v0.11.1\n原话：我们今天把换版做完了"
    deep = '{"format":"world-source-evidence/0.1","value":' + "[" * 20000 + "]" * 20000 + "}"
    assert readable_text({"text": deep, "refs": []}) is None
