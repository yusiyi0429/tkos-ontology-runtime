"""Finite personal proposals retain the old source DTO and human mapping contracts."""
from uuid import uuid4
import json

import pytest
from pydantic import ValidationError

from memory_service_runtime.governed import canon, world_app_sources_mapping as mapping
from memory_service_runtime.governed.world_app_sources_engine import _fingerprint, _source_content
from memory_service_runtime.governed.world_app_sources_models import SourceItem


def test_no_operation_preserves_the_exact_old_source_shape_content_and_fingerprint():
    legacy = {"item_id": "one", "item_version": "v1", "classification": "fact", "target_ref": None,
        "field_key": "record/progress", "value": "A bounded source fact.", "quote": "Original words.",
        "occurred_at": "2026-11-02T00:00:00Z", "locator": None, "links": [], "source_event_ref": None, "constraint": "none"}
    item = SourceItem.model_validate(legacy)
    assert item.model_dump(mode="json") == legacy
    assert item.model_dump_json() == json.dumps(legacy, ensure_ascii=False, separators=(",", ":"))
    assert SourceItem.model_validate({**legacy, "operation": None}).model_dump(mode="json") == legacy
    assert _fingerprint(item) == canon.digest({key: value for key, value in legacy.items() if key != "source_event_ref"})
    source = {"adapter": "work-increment/0.1", "source_id": "source-one", "locator": "meeting:one"}
    assert _source_content(source, item) == {"format": "world-source-evidence/0.1",
        "source": {"adapter": "work-increment/0.1", "source_id": "source-one", "item_id": "one", "item_version": "v1", "locator": "meeting:one"},
        "classification": "fact", "quote": "Original words.", "field_key": "record/progress", "value": "A bounded source fact.", "formal_business_approval": False}


@pytest.mark.parametrize("patch", [
    {"classification": "fact"}, {"value": None}, {"value": {"params": "not a business conclusion"}},
    {"operation": {"action_type": "world_cancel"}},
    {"operation": {"action_type": "world_confirm_completion", "principal_id": str(uuid4())}},
    {"operation": {"action_type": "world_assign", "principal_id": str(uuid4()), "params": {}}},
])
def test_operations_are_only_finite_decision_proposals(patch):
    body = {"item_id": "one", "item_version": "v1", "classification": "decision", "value": "Propose this business decision.",
            "operation": {"action_type": "world_confirm_completion"}}
    with pytest.raises(ValidationError):
        SourceItem.model_validate({**body, **patch})


def test_dependency_additions_are_incremental_only_for_the_service(monkeypatch):
    target, old, new = (f"{uuid4()}@1" for _ in range(3))
    monkeypatch.setattr(mapping, "repair_fields", lambda view: [
        {"key": "relation/depends_on", "target": {"kind": "depends_on"}, "value": [old]}])
    view = {"business": {"object_type": "Task", "version": 1}}
    item = SourceItem(item_id="dependency", item_version="v1", classification="decision", target_ref=target,
                      field_key="relation/depends_on", value=[new])
    assert mapping.map_item(view, item)["status"] == "pending"
    service = mapping.map_item(view, item, incremental=True)
    assert service["status"] == "mapped" and service["ordinary_fact"] is False
    assert service["change"]["add"] == [new]


def test_personal_operation_mapping_does_not_expand_the_original_human_source_path():
    item = SourceItem(item_id="complete", item_version="v1", classification="decision", target_ref=f"{uuid4()}@1",
        value="Propose confirming this Mission complete.", operation={"action_type": "world_confirm_completion"})
    view = {"business": {"object_type": "Mission", "version": 1}}
    assert mapping.map_item(view, item)["status"] == "pending"
    assert mapping.map_item(view, item, incremental=True) == {
        "status": "mapped", "ordinary_fact": False, "operation": {"action_type": "world_confirm_completion"}}
