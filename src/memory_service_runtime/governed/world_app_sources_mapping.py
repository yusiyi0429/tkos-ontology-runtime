"""Map a bounded source value through the existing public Task repair-field catalog."""
from datetime import date

from . import canon
from .task_quality import repair_fields
from .task_writeback_routes import ComponentChange, DependencyChange, StateBlockDelta, StateChange
from .world_v03_models import ObjectRefText, parse_ref
from pydantic import TypeAdapter, ValidationError


_DEPENDENCIES = TypeAdapter(list[ObjectRefText])


def map_item(task, item, *, incremental=False):
    if item.operation is not None:
        if not incremental or task["business"]["object_type"] not in {"Task", "Mission"}:
            return {"status": "pending", "reason": "field_unknown", "message": "Personal operation proposals belong to the bounded service path only."}
        if parse_ref(item.target_ref)["object_version"] != task["business"]["version"]:
            return {"status": "pending", "reason": "target_version_changed", "message": "Review the current target content version before this personal operation."}
        return {"status": "mapped", "ordinary_fact": False, "operation": item.operation.model_dump(mode="json")}
    if task["business"]["object_type"] == "Mission":
        if item.classification != "fact" or item.field_key != "record/progress":
            return {"status": "pending", "reason": "field_unknown", "message": "Mission sources support ordinary progress facts only; no business fields or gates are changed."}
        if parse_ref(item.target_ref)["object_version"] != task["business"]["version"]:
            return {"status": "pending", "reason": "target_version_changed", "message": "Review the current Mission content version before recording this fact."}
        if not isinstance(item.value, str) or not item.value.strip():
            return {"status": "pending", "reason": "field_value_conflict", "message": "A Mission progress fact needs a concrete, bounded statement."}
        return {"status": "mapped", "ordinary_fact": True, "record_only": True}
    field = next((entry for entry in repair_fields(task) if entry["key"] == item.field_key), None)
    if field is None:
        return {"status": "pending", "reason": "field_unknown", "message": "Choose an actual Task content position; no field was guessed."}
    if parse_ref(item.target_ref)["object_version"] != task["business"]["version"]:
        return {"status": "pending", "reason": "target_version_changed", "message": "The source targeted another Task content version; review current placement."}
    target, value = field["target"], item.value
    try:
        if target["kind"] == "component":
            attribute = target.get("attribute")
            if attribute:
                if value is not None:
                    if not isinstance(value, str):
                        raise ValueError("A source date is a date string or explicit null.")
                    date.fromisoformat(value)
                changes = {"attributes": {attribute: value}}
            else:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("A concrete component change needs its proposed text.")
                changes = {"text": value}
            component_id = target["component_id"] or "source-" + canon.digest({"item": item.item_id, "field": field["key"]})[:32]
            change = ComponentChange(kind="component", block_id=target["block_id"], component_id=component_id,
                                     create_type=target.get("create_type"), changes=changes)
        elif target["kind"] == "state":
            if target["block_id"] == "materials":
                if not isinstance(value, list) or not value:
                    raise ValueError("No verified material increment was provided; an empty list does not erase prior material.")
                if not incremental and not set(field["value"] or []).issubset(set(value)):
                    raise ValueError("Removing existing material needs an explicit reviewed correction.")
                state = StateBlockDelta(artifacts=value)
            else:
                if not isinstance(value, str) or not value.strip():
                    raise ValueError("Unknown or empty source state is not a negative progress fact.")
                state = StateBlockDelta(text=value)
            change = StateChange(kind="state", block_id=target["block_id"], value=state)
        else:
            if not isinstance(value, list) or not value:
                raise ValueError("Unknown dependencies and verified no-dependency are not interchangeable; choose a concrete addition.")
            refs = _DEPENDENCIES.validate_python(value)
            if not incremental and not set(field["value"]).issubset(set(refs)):
                raise ValueError("Removing dependencies needs an explicit reviewed correction.")
            change = DependencyChange(kind="depends_on", add=refs)
    except ValueError as exc:
        # Only locally authored messages are shown; Pydantic input values stay in the source.
        message = "The source value does not satisfy the selected Task field." if isinstance(exc, ValidationError) else str(exc)
        return {"status": "pending", "reason": "field_value_conflict", "message": message}
    return {"status": "mapped", "field": field, "change": change.model_dump(mode="json", exclude_none=True, exclude_unset=True),
            "ordinary_fact": target["kind"] == "state" and item.classification == "fact"}


def source_operation_params(item, event_ref):
    if item.operation.action_type == "world_assign":
        return {"principal_id": str(item.operation.principal_id)}
    return {"content": {"text": item.value, "refs": [event_ref], "artifacts": item.links}}
