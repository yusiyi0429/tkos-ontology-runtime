"""Read-only source coverage and phase timing, with the shared source log privacy boundary."""
from .server import _OBJECT_ID, _schema


_PAGE = {"selection_id": _OBJECT_ID, "limit": {"type": "integer", "minimum": 1, "maximum": 50}, "cursor": {"type": "string"}}
TOOLS = {
    "world_app_sources_observability": (
        "world 来源观察：只读本人当前公司各来源真实覆盖、最后完整观察、具体待处理/待确认和恢复职责。"
        "旧运行回执不证明当前在线，未接来源不等于没有工作；不要求成员看日志或操作终端。",
        _schema(_PAGE, [])),
    "world_app_sources_timing": (
        "world 来源耗时：只读原import/请求的来源就绪、候选就绪、本人对话确认、真实提交与首次独立读回证据。"
        "排队/重试不重置原时点；当前字段/来源状态另列。五分钟及一分钟仅为三人试点目标，成功/受阻/超时/未测分开；"
        "只有收到、处理中或空原因待办不算达标。统计仅覆盖本页，事实时点与同步截止分开，查询不补写历史。",
        _schema({**_PAGE, "import_id": _OBJECT_ID}, [])),
}
READS = {
    "world_app_sources_observability": ("GET", "/v1/world-app/source-observations", ("selection_id", "limit", "cursor")),
    "world_app_sources_timing": ("GET", "/v1/world-app/source-observations/imports", ("selection_id", "import_id", "limit", "cursor")),
}
