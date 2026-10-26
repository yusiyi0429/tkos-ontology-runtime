"""Task change preparation; proposals grant no authority and perform no writes."""
from __future__ import annotations

from copy import deepcopy
from typing import Any


def _reference_text(value: str | dict[str, Any]) -> str:
    return value if isinstance(value, str) else value["ref"]


def prepare_change(task: dict[str, Any], source: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    """Prepare a complete component patch from the existing world read projection.

    A component patch replaces a component, not just the attributes named by
    the caller. Preserve the other values and source references explicitly.
    Actual authorization and the write remain with the governed action path.
    """
    business = task["business"]
    if change["kind"] == "depends_on":
        current = next((item["value"] or [] for item in business.get("relations", []) if item["field"] == "depends_on"), [])
        before = list(map(_reference_text, current))
        after = list(before)
        present = {ref.split("@", 1)[0] for ref in after}
        for ref in change["add"]:
            object_id = ref.split("@", 1)[0]
            if object_id not in present:
                present.add(object_id)
                after.append(ref)
        pending = source["classification"] in {"suggestion", "question"}
        return {"status": "pending_decision" if pending else "requires_confirmation", "source": deepcopy(source),
                "before": before, "after": after, "action": None if pending else {
                    "action_type": "world_relate", "contract_version": "tkos.world/0.3",
                    "target": {"object_id": business["object_id"], "revision_id": business["revision_id"],
                               "expected_version": business["object_version"]},
                    "params": {"field": "depends_on", "refs": after}}}
    block = next((item for item in business["blocks"] if item["id"] == change["block_id"]), None)
    current = next((item for item in (block["value"]["components"] if block and block["value"] else [])
                    if item["id"] == change["component_id"]), None)
    before = deepcopy(current)
    if current is None and block is not None and change.get("create_type"):
        current = {"id": change["component_id"], "type": change["create_type"], "text": "",
                   "attributes": {}, "scope": None, "refs": [], "artifacts": []}
    if current is None:
        return {"status": "unresolved", "reason": "component_not_found", "action": None,
                "source": deepcopy(source),
                "required_handler": {"role": "Task DRI or Mission DRI", "principal_id": None}}
    updated = deepcopy(current)
    updated.pop("ref", None)
    if "text" in change["changes"]:
        updated["text"] = change["changes"]["text"]
    updated["attributes"] = {**current.get("attributes", {}), **change["changes"].get("attributes", {})}
    updated["refs"] = list(dict.fromkeys([*map(_reference_text, current.get("refs", [])), source["event_ref"]]))
    if isinstance(updated.get("scope"), dict):
        updated["scope"] = _reference_text(updated["scope"])
    original = deepcopy(current)
    original.pop("ref", None)
    original["refs"] = list(map(_reference_text, original.get("refs", [])))
    if isinstance(original.get("scope"), dict):
        original["scope"] = _reference_text(original["scope"])
    return {
        "unchanged": original == updated,
        "status": "pending_decision" if source["classification"] in {"suggestion", "question"} else "requires_confirmation",
        "source": deepcopy(source),
        "before": before,
        "after": deepcopy(updated),
        "action": None if source["classification"] in {"suggestion", "question"} else {
            "action_type": "world_revise_object",
            "contract_version": "tkos.world/0.3",
            "target": {"object_id": business["object_id"], "revision_id": business["revision_id"],
                       "expected_version": business["object_version"]},
            "params": {"payload": {"blocks": {change["block_id"]: {"components": [updated]}}}},
        },
    }
