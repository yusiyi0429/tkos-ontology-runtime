"""MCP definitions for private application work items; wire only into /app/mcp."""
from .server import _OBJECT_ID, _schema


_VERSION = {"type": "integer", "minimum": 1, "description": "应用工作项的version修订号，不是业务对象版本。"}
_ITEM_ID = {**_OBJECT_ID, "description": "应用工作项item_id，不是业务对象id。"}
_ITEM = {"item_id": _ITEM_ID, "expected_version": _VERSION}

TOOLS = {
    "world_app_list_work_items": (
        "world 应用工作项：列当前本人和公司已同步的待处理项与准确请求。"
        "应用工作流状态不等于业务已执行或已正式确认；按返回的item_id/version继续。",
        _schema({"limit": {"type": "integer", "minimum": 1, "maximum": 100}, "cursor": {"type": "string"}}, [])),
    "world_app_get_work_item": (
        "world 应用工作项：读取当前本人一项已同步事项，version可读历史。"
        "prepared没有批准，confirmed只保存过一次具体决定；保存或读回不授予新执行权。",
        _schema({"item_id": _ITEM_ID, "version": _VERSION}, ["item_id"])),
    "world_app_save_work_item": (
        "world 应用工作项：保存pending摘要、准确request或原record_command（三选一），写应用工作流，不提交业务。"
        "pending含summary/reason和必要source_ref/target_ref；request沿原Task或有限个人动作模型。"
        "record_command直接用world_prepare_record返回的原command，服务端绑定本人/公司，不改核心reason/参数/键。"
        "原始聊天、未同步来源草稿和凭证留源；同一保存请求重试保持idempotency_key不变。",
        _schema({"idempotency_key": {"type": "string", "minLength": 16, "maxLength": 128},
                 "title": {"type": "string", "minLength": 1, "maxLength": 200},
                 "pending": {"type": ["object", "null"]}, "request": {"type": ["object", "null"]},
                 "record_command": {"type": ["object", "null"]}},
                ["idempotency_key", "title"])),
    "world_app_attach_work_request": (
        "world 应用工作项：为pending补齐准确request或原普通record_command（二选一），或替换已拒绝/失效请求。"
        "按当前expected_version办理，不带旧请求的批准或结果；新内容需本人重新审阅决定。",
        _schema({**_ITEM, "request": {"type": ["object", "null"]}, "record_command": {"type": ["object", "null"]}},
                ["item_id", "expected_version"])),
    "world_app_confirm_work_item": (
        "world 应用工作项：仅为重要Task/个人动作保存本轮具体confirmation，只写批准关联，不提交业务。普通事实不在这里过门。"
        "confirmation含mode=current_dialogue、decision=confirm、approved_digest、text本人原话、confirmed_at带时区。"
        "含糊的继续、拒绝、自动任务或工具许可不能填成确认。",
        _schema({**_ITEM, "confirmation": {"type": "object"}}, ["item_id", "expected_version", "confirmation"])),
    "world_app_submit_work_item": (
        "world 应用工作项：提交准确已保存请求，先持久保存意图，再走原动作并读回。"
        "重要Task/个人动作首次提交须给本轮具体confirmation，工作项已保存同一准确请求的确认时可不带，服务复用原确认；普通Record不要求重要审批，须沿原明确记录意图和当前合法来源/目标权限，"
        "不能仅因已保存或一句含糊的继续推造记录授权。"
        "不得从保存过的批准合成新决定；请求、公司、本人或来源/基线变化时重新准备和审阅。",
        _schema({**_ITEM, "confirmation": {"type": ["object", "null"]}}, ["item_id", "expected_version"])),
    "world_app_get_work_result": (
        "world 应用工作项：只读核对原submission或普通原record_command的回执、字段与来源/业务状态，不写工作流。"
        "历史回执及本次读回不批准另一项动作，也不证明后续事实已被原门确认。",
        _schema({"item_id": _ITEM_ID}, ["item_id"])),
    "world_app_recover_work_item": (
        "world 应用工作项：先get工作项取最新version，再按原submission/record命令核对回执并记录结果，不提交业务。"
        "找回已提交结果时保留实际作者和当前业务状态；旧来源或基线失效时停下，不生成新请求。",
        _schema(_ITEM, ["item_id", "expected_version"])),
    "world_app_retry_work_item": (
        "world 应用工作项：先get工作项取最新version，再恢复未知结果；已经提交则只核对原回执。"
        "确属submitting、尚未找到提交且原基线未失效时，才原样重试已保存的原请求/键/确认。"
        "不改时间、内容或身份，不把曾经的批准用作新动作。该操作写工作流，可能重放原业务动作。",
        _schema(_ITEM, ["item_id", "expected_version"])),
    "world_app_reject_work_item": (
        "world 应用工作项：按当前版本拒绝本工作流，保留历史；只写拒绝记录。本人给出理由时可保留，不编填原因。"
        "拒绝不是撤回已经产生的业务记录；提交结果未知时先核对原回执。",
        _schema({**_ITEM, "reason": {"type": ["string", "null"], "minLength": 1, "maxLength": 2000}},
                ["item_id", "expected_version"])),
}
READS = {
    "world_app_list_work_items": ("GET", "/v1/world-app/work-items", ("limit", "cursor")),
    "world_app_get_work_item": ("GET", "/v1/world-app/work-items/{item_id}", ("version",)),
    "world_app_get_work_result": ("GET", "/v1/world-app/work-items/{item_id}/result", ()),
}
POSTS = {
    "world_app_save_work_item": "/v1/world-app/work-items",
    "world_app_attach_work_request": "/v1/world-app/work-items/{item_id}/request",
    "world_app_confirm_work_item": "/v1/world-app/work-items/{item_id}/confirm",
    "world_app_submit_work_item": "/v1/world-app/work-items/{item_id}/submit",
    "world_app_recover_work_item": "/v1/world-app/work-items/{item_id}/recover",
    "world_app_retry_work_item": "/v1/world-app/work-items/{item_id}/retry",
    "world_app_reject_work_item": "/v1/world-app/work-items/{item_id}/reject",
}
