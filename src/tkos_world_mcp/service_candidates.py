"""Shared service evidence becomes a person's own saved decision, never a shared approval."""
from .server import _OBJECT_ID, _schema


TOOLS = {
    "world_app_sources_service_candidates": (
        "world 会议候选：列当前本人职责范围内的服务来源重要变更、原话、版本和已有本人工作项。"
        "跟随next_cursor；普通进展不重复要求确认，历史或未决来源不代表现在可以提交。",
        _schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}, "cursor": {"type": "string"}}, [])),
    "world_app_sources_prepare_service_candidate": (
        "world 会议候选：从列表取得准确event_id，以本人身份准备差异并保存原工作项；不提交、不批准。"
        "同人同源同基线复用原事项，来源或基线改变需重新审阅。明确确认后沿已有工作项确认、提交和独立读回。",
        _schema({"event_id": _OBJECT_ID}, ["event_id"])),
}
READS = {"world_app_sources_service_candidates": ("GET", "/v1/world-app/service-candidates", ("limit", "cursor"))}
POSTS = {"world_app_sources_prepare_service_candidate": "/v1/world-app/service-candidates/{event_id}/prepare"}
