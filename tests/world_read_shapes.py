"""world 读面各接口最小的合法响应（#20）：路由带了响应模型，换掉读侧、只看分派的测试，假读侧要返回合乎模型的响应，
不能再是随手写的标记。形状见 world_read_models。"""
from __future__ import annotations

from typing import Any

PROTOCOL = {"registration_status": "registered", "interpretation_status": "world_v0_1", "protocol_id": "world",
            "contract_version": "world/0.1", "method_profile_ref": {"profile_id": "p", "revision": "1", "canonical_hash": "h"},
            "binding_version": 1, "record_origin": "native", "note": "World 0.1"}


def object_view(object_id: str) -> dict[str, Any]:
    """取对象：键最少的一种（0.1 的状态快照）。"""
    return {"object_id": object_id, "object_type": "StateSnapshot", "type_display_name": "状态快照", "version": 1,
            "revision_id": object_id, "title": "t", "attributes": {}, "blocks": [], "relations": [],
            "referenced_by": [], "supersedes": None, "object_version": 1,
            "formal": {"lifecycle_status": "draft", "effective_revision_id": None}, "protocol": PROTOCOL,
            "lifecycle": None, "unconfirmed": True}


def state(object_id: str, as_of: str | None = None) -> dict[str, Any]:
    return {"object_id": object_id, "as_of": as_of, "snapshot": None}


def events(object_id: str) -> dict[str, Any]:
    return {"object_id": object_id, "since": None, "events": []}


def children(object_id: str) -> dict[str, Any]:
    return {"object_id": object_id, "children": []}


def context(object_id: str, question: str, contract_version: str | None = "world/0.3") -> dict[str, Any]:
    """取上下文；contract_version 为 None 是 0.1 的形状（外壳与包里不写契约版本，包里没有形成时带入）。"""
    versioned = {} if contract_version is None else {"contract_version": contract_version}
    pack = {**versioned, "question": question, "start": f"{object_id}@1", "layers": [],
            **({} if contract_version is None else {"carried": None}), "markdown": ""}
    answer = {"question": "为什么", "answered": False, "evidence": [], "gap": "没有取到"}
    return {**versioned, "context_pack_id": object_id, "created_at": "2026-12-04T00:00:00Z", "object_id": object_id,
            "question": question, "context_pack": pack,
            "plan": {"walked": [], "hops": [], "shown_not_followed": [], "taken": [], "trimmed": [],
                     "state_and_events_from_levels": [0], "over_budget": False},
            "coverage": {name: answer for name in ("why", "what", "who", "now", "happened", "basis")},
            "budget": {"max_chars": 100000, "max_events_per_object": 10, "recent_days": 30,
                       "window_start": "2026-11-04T00:00:00Z", "used_chars": 0, "estimated_tokens": 0,
                       "over_budget": False}}
