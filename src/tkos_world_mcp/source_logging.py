"""Source tool logs retain only well-shaped metadata, including rejected calls."""
import re
from typing import Any
from uuid import UUID

IDENTIFIER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._:/@+~-]{0,199}$"

SOURCE_TOOL_PREFIX = "world_app_sources_"
_IDENTIFIER = re.compile(IDENTIFIER_PATTERN)


def _identifier(value):
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def source_log_arguments(name: str, arguments: Any) -> dict:
    """Use for successful and invalid source calls; unknown structures never fall back to repr/body text."""
    if not name.startswith(SOURCE_TOOL_PREFIX) or not isinstance(arguments, dict):
        return {}
    projected = {}
    for key in ("selection_id", "import_id"):
        value = arguments.get(key)
        if isinstance(value, str):
            try:
                projected[key] = str(UUID(value))
            except ValueError:
                pass
    for key in ("selection_version", "expected_version", "version"):
        value = arguments.get(key)
        if type(value) is int and 1 <= value <= 2147483647:
            projected[key] = value
    increment = arguments.get("increment")
    if isinstance(increment, dict):
        for key in ("source_id", "snapshot_version", "batch_id"):
            value = _identifier(increment.get(key))
            if value is not None:
                projected[key] = value
        items = increment.get("items")
        if isinstance(items, list):
            projected["items"] = [{key: value for key in ("item_id", "item_version")
                                   if (value := _identifier(item.get(key))) is not None}
                                  for item in items[:50] if isinstance(item, dict) and _identifier(item.get("item_id")) is not None]
    choice = arguments.get("choice")
    request = arguments.get("request")
    if isinstance(request, dict):
        digest = request.get("digest")
        if isinstance(digest, str) and re.fullmatch("[0-9a-f]{64}", digest):
            projected["request_digest"] = digest
        choice = request.get("choice")
    if isinstance(choice, dict) and isinstance(choice.get("source"), dict):
        value = _identifier(choice["source"].get("source_id"))
        if value is not None:
            projected["source_id"] = value
    return projected
