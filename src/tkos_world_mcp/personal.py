"""MCP definitions for the finite personal application adapter; wire only into /app/mcp."""
from .server import _OBJECT_ID, _schema


_TARGET = {**_schema({"object_id": _OBJECT_ID, "revision_id": _OBJECT_ID,
                     "expected_version": {"type": "integer", "minimum": 1}},
                    ["object_id", "revision_id", "expected_version"]), "type": ["object", "null"]}

TOOLS = {
    "world_app_list_personal_actions": (
        "world 本人应用入口：列出当前接通的有限动作、适用对象与原登记要求的角色/责任关系。"
        "清单不是本人对任何动作的批准；实际可执行性仍按当前权限、版本和守卫判断。",
        _schema({}, [])),
    "world_app_prepare_personal_action": (
        "world 本人应用入口：准备一项有权本人要办理的门、创建/指派、生命周期动作或登记/撤销委托，不提交。"
        "action_type 从支持清单选择；params 沿原 world 动作模型，target 为准确 object_id/revision_id/expected_version。"
        "创建与委托不带 target；登记委托的 params 为 delegate_principal_id（受托 Agent 主体 id）、families、domain_ids、"
        "valid_until（带时区），撤销为 delegation_event_id（登记事件 id）。"
        "返回本人/公司绑定的 request、目标投影、准确参数、影响和所需角色；当前对话逐项决定后才提交。"
        "退回、重开与取消沿原本人入口要求，在 params.content.text 说明理由。",
        _schema({"action_type": {"type": "string"}, "target": _TARGET, "params": {"type": "object"},
                 "reason": {"type": "string", "minLength": 5, "maxLength": 2000}}, ["action_type"])),
    "world_app_submit_personal_action": (
        "world 本人应用入口：提交准确原 request 与本轮 confirmation（mode=current_dialogue、decision=confirm、"
        "approved_digest、text 本人原话、confirmed_at 带时区）。一句明确决定只对应一项；拒绝、未确认、自动任务、"
        "elicitation accept 或工具许可不能填成业务批准。请求/键/确认保持原样；转述不构成独立自然人签名。",
        _schema({"request": {"type": "object"}, "confirmation": {"type": "object"}}, ["request", "confirmation"])),
    "world_app_verify_personal_action": (
        "world 本人应用入口：按同一本人/公司只读核对原 submission 的真实回执、事件及当前业务状态；"
        "丢失响应时 receipt_id 可省略。保留准确原 request 与 confirmation；历史回执或后续变化不批准另一项新动作。",
        _schema({"submission": {"type": "object"}, "receipt_id": {**_OBJECT_ID, "type": ["string", "null"]}}, ["submission"])),
}
READS = {
    "world_app_list_personal_actions": ("GET", "/v1/world-app/personal-actions", ()),
    "world_app_prepare_personal_action": ("POST", "/v1/world-app/personal-actions/prepare", ()),
    "world_app_verify_personal_action": ("POST", "/v1/world-app/personal-actions/verify", ()),
}
POSTS = {"world_app_submit_personal_action": "/v1/world-app/personal-actions/actions"}
