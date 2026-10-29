"""本机待处理原因：等待提炼的条目带版本，其他原因的回执序列化保持原样以便原报告重放。"""
import pytest
from pydantic import ValidationError

from memory_service_runtime.governed.world_app_source_runs_models import LocalPending

VERSION = "a" * 64


def test_extraction_pending_carries_its_item_version_and_other_reasons_serialize_unchanged():
    waiting = LocalPending.model_validate({"item_id": "entry-1", "reason": "extraction_pending", "item_version": VERSION})
    assert waiting.model_dump(mode="json") == {"item_id": "entry-1", "reason": "extraction_pending", "item_version": VERSION}
    assert LocalPending.model_validate({"item_id": "entry-1", "reason": "time_unknown"}).model_dump(mode="json") == {
        "item_id": "entry-1", "reason": "time_unknown"}


@pytest.mark.parametrize("value", [
    {"item_id": "entry-1", "reason": "extraction_pending"},
    {"item_id": "entry-1", "reason": "time_unknown", "item_version": VERSION},
])
def test_item_version_is_required_exactly_for_extraction_pending(value):
    with pytest.raises(ValidationError):
        LocalPending.model_validate(value)
