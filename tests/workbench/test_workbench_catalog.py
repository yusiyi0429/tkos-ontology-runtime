"""类型目录的纯逻辑测试（无数据库）。"""
from __future__ import annotations

from memory_service_runtime.governed import workbench
from memory_service_runtime.governed.models import PAYLOAD_MODELS, A2_OBJECT_TYPE_NAMES

from fakes import CTX


def test_catalog_preserves_legacy_and_adds_a2_types_with_explicit_creation_modes():
    result = workbench.object_types(None, CTX)
    assert result["schema_version"] == workbench.SCHEMA_VERSION
    items = {item["object_type"]: item for item in result["items"]}
    assert set(items) == {*PAYLOAD_MODELS, "EvidenceAsset", "Deliverable", "ProtocolSentinel", *A2_OBJECT_TYPE_NAMES}
    assert not {"Risk", "Lesson"} & set(items)
    for name in ("FormationRound", "DomainSubmission", "CompanyComposition", "Mission", "DomainCommitment"):
        assert items[name]["creation_mode"] == "a2_action"
        assert name not in PAYLOAD_MODELS
    for name, model in PAYLOAD_MODELS.items():
        assert items[name]["creation_mode"] == "generic_action"
        assert items[name]["payload_schema"] == model.model_json_schema()
    for name in ("EvidenceAsset", "Deliverable"):
        assert items[name]["creation_mode"] == "dedicated_action"
        assert items[name]["payload_schema"] is None
    # A1 registration sentinel: control-plane only, no payload schema, never a
    # generic or dedicated business creation path.
    assert items["ProtocolSentinel"]["creation_mode"] == "control_plane_only"
    assert items["ProtocolSentinel"]["payload_schema"] is None
    assert "ProtocolSentinel" not in PAYLOAD_MODELS
    for item in result["items"]:
        assert item["label"] and item["description"] and item["versioning"]
