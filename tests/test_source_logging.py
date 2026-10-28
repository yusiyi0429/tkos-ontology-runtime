"""Source logging is a standalone metadata projection, not a source-material sink."""
import pytest


def test_source_tools_log_only_valid_metadata_even_when_payload_or_unknown_arguments_are_invalid():
    from tkos_world_mcp.source_logging import source_log_arguments

    projected = source_log_arguments("world_app_sources_ingest", {
        "selection_id": "10000000-0000-4000-8000-000000000001", "selection_version": 2,
        "increment": {"source_id": "conversation:one", "snapshot_version": "v1", "batch_id": "batch:one",
                      "items": [{"item_id": "item-1", "item_version": "v1", "quote": "PRIVATE RAW BODY", "value": "PRIVATE DELTA"},
                                {"item_id": {"raw": "PRIVATE BAD SHAPE"}}]},
        "original_transcript": "PRIVATE UNKNOWN FIELD", "reason": "PRIVATE FREE TEXT",
    })
    assert projected == {"selection_id": "10000000-0000-4000-8000-000000000001", "selection_version": 2,
                         "source_id": "conversation:one", "snapshot_version": "v1", "batch_id": "batch:one",
                         "items": [{"item_id": "item-1", "item_version": "v1"}]}
    assert source_log_arguments("world_app_sources_ingest", "PRIVATE WRONG ROOT") == {}


@pytest.mark.parametrize("arguments", [None, True, [], {"increment": "PRIVATE MATERIAL"}, {"choice": {"source": {"source_id": {"raw": "PRIVATE"}}}}])
def test_invalid_structures_have_no_body_or_repr_fallback(arguments):
    from tkos_world_mcp.source_logging import source_log_arguments

    assert source_log_arguments("world_app_sources_unknown", arguments) == {}


def test_source_choice_logs_only_identifier_and_matching_digest_metadata():
    from tkos_world_mcp.source_logging import source_log_arguments

    actual = source_log_arguments("world_app_sources_select", {
        "request": {"digest": "a" * 64, "choice": {"source": {"source_id": "codex:thread/old", "locator": "PRIVATE LOCATOR TEXT"}}},
        "confirmation": {"text": "PRIVATE CHOICE STATEMENT"},
    })
    assert actual == {"request_digest": "a" * 64, "source_id": "codex:thread/old"}
