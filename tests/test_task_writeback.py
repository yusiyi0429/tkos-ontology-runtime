import pytest

from memory_service_runtime.governed.task_writeback import prepare_change


@pytest.fixture
def task():
    return {
        "business": {
            "object_id": "10000000-0000-4000-8000-000000000001",
            "object_type": "Task",
            "version": 7,
            "object_version": 12,
            "revision_id": "10000000-0000-4000-8000-000000000002",
            "blocks": [{"id": "plan", "value": {
                "text": "Keep the existing execution context.", "refs": [], "artifacts": [],
                "components": [{
                    "id": "a1", "type": "plan_item", "text": "Publish the interface",
                    "scope": None, "artifacts": [],
                    "refs": [{"event_id": "10000000-0000-4000-8000-000000000003",
                              "ref": "event:10000000-0000-4000-8000-000000000003"}],
                    "attributes": {"start_date": "2026-10-26", "finish_date": "2026-10-28",
                                   "executor": "Interface Agent", "depends_on": ["a0"],
                                   "expected_output": "A readable deployment receipt"},
                }],
            }}],
        },
        "protocol": {"contract_version": "tkos.world/0.3"},
    }


def test_changing_an_activity_finish_preserves_its_other_fields_and_sources(task):
    source = {"event_ref": "event:10000000-0000-4000-8000-000000000004",
              "conclusion_id": "decision-1", "classification": "decision",
              "occurred_at": "2026-10-26T08:00:00Z", "quote": "Finish this activity on Friday."}

    card = prepare_change(task, source, {"kind": "component", "block_id": "plan", "component_id": "a1",
                                         "changes": {"attributes": {"finish_date": "2026-10-30"}}})

    assert card["status"] == "requires_confirmation"
    assert card["action"]["target"]["expected_version"] == 12
    assert card["action"]["params"]["payload"]["blocks"] == {
        "plan": {"components": [{
            "id": "a1", "type": "plan_item", "text": "Publish the interface",
            "scope": None, "artifacts": [],
            "refs": ["event:10000000-0000-4000-8000-000000000003",
                     "event:10000000-0000-4000-8000-000000000004"],
            "attributes": {"start_date": "2026-10-26", "finish_date": "2026-10-30",
                           "executor": "Interface Agent", "depends_on": ["a0"],
                           "expected_output": "A readable deployment receipt"},
        }]},
    }
    assert task["business"]["blocks"][0]["value"]["components"][0]["attributes"]["finish_date"] == "2026-10-28"


def test_a_meeting_suggestion_keeps_its_difference_but_is_not_treated_as_a_decision(task):
    source = {"event_ref": "event:10000000-0000-4000-8000-000000000004",
              "conclusion_id": "suggestion-1", "classification": "suggestion",
              "occurred_at": "2026-10-26T08:00:00Z", "quote": "Perhaps we should finish on Friday."}

    card = prepare_change(task, source, {"kind": "component", "block_id": "plan", "component_id": "a1",
                                         "changes": {"attributes": {"finish_date": "2026-10-30"}}})

    assert card["status"] == "pending_decision"
    assert card["action"] is None
    assert card["source"]["classification"] == "suggestion"
    assert card["after"]["attributes"]["finish_date"] == "2026-10-30"


def test_a_missing_component_stays_visible_for_resolution_instead_of_creating_a_target(task):
    source = {"event_ref": "event:10000000-0000-4000-8000-000000000004",
              "conclusion_id": "decision-2", "classification": "decision",
              "occurred_at": "2026-10-26T08:00:00Z", "quote": "Move that activity to Friday."}

    card = prepare_change(task, source, {"kind": "component", "block_id": "plan", "component_id": "missing",
                                         "changes": {"attributes": {"finish_date": "2026-10-30"}}})

    assert card["status"] == "unresolved"
    assert card["reason"] == "component_not_found"
    assert card["action"] is None
    assert card["source"] == source
    assert card["required_handler"]["role"] == "Task DRI or Mission DRI"


def test_an_acceptance_text_change_keeps_the_component_attributes_and_materials(task):
    source = {"event_ref": "event:10000000-0000-4000-8000-000000000004",
              "conclusion_id": "criterion-1", "classification": "decision"}
    component = task["business"]["blocks"][0]["value"]["components"][0]
    component["artifacts"] = ["https://example.invalid/existing-evidence"]
    card = prepare_change(task, source, {"kind": "component", "block_id": "plan", "component_id": "a1",
                                         "changes": {"text": "Publish with a readable acceptance receipt"}})

    assert card["after"]["text"] == "Publish with a readable acceptance receipt"
    assert card["after"]["attributes"]["depends_on"] == ["a0"]
    assert card["after"]["artifacts"] == ["https://example.invalid/existing-evidence"]


def test_adding_a_task_dependency_keeps_the_existing_versioned_dependencies(task):
    first = "20000000-0000-4000-8000-000000000001@3"
    second = "20000000-0000-4000-8000-000000000002@2"
    task["business"]["relations"] = [{"field": "depends_on", "value": [{"ref": first}]}]
    source = {"event_ref": "event:10000000-0000-4000-8000-000000000004",
              "conclusion_id": "dependency-1", "classification": "decision"}
    card = prepare_change(task, source, {"kind": "depends_on", "add": [first, second]})
    assert card["before"] == [first]
    assert card["after"] == [first, second]
    assert card["action"]["action_type"] == "world_relate"
    assert card["action"]["params"] == {"field": "depends_on", "refs": [first, second]}


def test_an_explicit_new_criterion_can_be_prepared_without_treating_an_unresolved_target_as_creation(task):
    source = {"event_ref": "event:10000000-0000-4000-8000-000000000004",
              "conclusion_id": "new-criterion", "classification": "decision"}
    task["business"]["blocks"].append({"id": "definition", "value": None})
    card = prepare_change(task, source, {"kind": "component", "block_id": "definition", "component_id": "criterion-new",
                                         "create_type": "acceptance_criterion", "changes": {"text": "A readable receipt is required."}})
    assert card["status"] == "requires_confirmation"
    assert card["before"] is None
    assert card["after"] == {"id": "criterion-new", "type": "acceptance_criterion", "text": "A readable receipt is required.",
                              "attributes": {}, "scope": None, "artifacts": [], "refs": [source["event_ref"]]}
