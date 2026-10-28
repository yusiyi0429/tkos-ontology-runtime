"""Metadata-only source correction tools; HTTP owns current authorization and workflow changes."""
from memory_service_runtime.governed.world_app_source_corrections_models import ReconcileSource
from .server import _OBJECT_ID, _schema


_RECONCILE = ReconcileSource.model_json_schema()
_RECONCILE["properties"]["import_id"] = _OBJECT_ID
_RECONCILE["required"].append("import_id")

TOOLS = {
    "world_app_sources_impact": (
        "world 来源更正：只读追溯本人当前公司一项来源处理的实际world更正链、准确字段key/组件位置、相关请求指纹和原回执。"
        "历史已提交、当前依据、当前质量和复核待办分别返回；不把被更正依据继续当当前有效事实，不以旧回执当新认可。"
        "只有未核实外方版本或口头撤回时显示lineage_unverified，不猜更正/撤回关系。",
        _schema({"import_id": _OBJECT_ID}, ["import_id"])),
    "world_app_sources_reconcile": (
        "world 来源更正：按impact返回的准确expected_version/change_digest核对已登记的更正或未知版本关系。"
        "只追加来源处理/复核元数据；停止同人同scope/源event+version+字段所对应的未执行准确请求，已提交原请求/回执保留。"
        "不写新的world事实、不自动回滚Task、不批准替换内容或撤销正式门。需要新字段决定时经现有Task准备新请求和本轮具体确认。"
        "只传import_id/版本/指纹，不传纪要或聊天正文；重复原请求返回原核对结果，当前状态另读impact。",
        _RECONCILE),
}
READS = {"world_app_sources_impact": ("GET", "/v1/world-app/sources/imports/{import_id}/impact", ())}
POSTS = {"world_app_sources_reconcile": "/v1/world-app/sources/imports/{import_id}/reconcile"}
