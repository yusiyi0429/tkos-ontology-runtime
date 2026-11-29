"""Source operation observations on the personal application face."""
from .server import _OBJECT_ID, _schema
from .world_app_sources import _with_path
from memory_service_runtime.governed.world_app_source_runs_models import SourceRun


TOOLS = {
    "world_app_sources_report_run": (
        "world 来源运行：记录有限覆盖/失败/空运行元数据与原处理回执引用，不记经营事件或快照。"
        "只能报实际观察；失败/未知不能说无工作。保留原request_key与全部时点重放，不重写历史。",
        _with_path(SourceRun, "selection_id")),
    "world_app_sources_runs": (
        "world 来源运行：读本人当前公司来源的覆盖观察、最后完整检查及业务待处理原因。"
        "运行收到不等于业务成功；旧覆盖时刻不能冒充离线期间或当前覆盖。",
        _schema({"selection_id": _OBJECT_ID, "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                 "cursor": {"type": "string"}}, ["selection_id"])),
}
READS = {"world_app_sources_runs": ("GET", "/v1/world-app/sources/{selection_id}/runs", ("limit", "cursor"))}
POSTS = {"world_app_sources_report_run": "/v1/world-app/sources/{selection_id}/runs"}
