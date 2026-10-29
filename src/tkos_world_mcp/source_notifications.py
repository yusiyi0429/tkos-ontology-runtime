"""Finite personal notification entry points; all share Source log minimization."""
from .server import _OBJECT_ID, _schema
from .world_app_sources import _with_path
from memory_service_runtime.governed.world_app_source_notifications_models import Empty, ConfirmBinding, Version, Enable


PREFIX="/v1/world-app/source-notifications"
TOOLS={
    "world_app_sources_notification_connection":("world 来源提醒：查当前公司官方飞书适配配置及本人核验绑定。not_configured/unverified不冒充连接成功；不返回凭据。",Empty.model_json_schema()),
    "world_app_sources_prepare_notification_binding":("world 来源提醒：本人决定接收来源异常提醒后开始官方飞书登录核验。返回一次性授权地址；此步骤不激活绑定、不发送提醒，不接自报open_id。",Empty.model_json_schema()),
    "world_app_sources_notification_binding_proof":("world 来源提醒：本人读官方登录核验结果及准确接收账号/用途request；返回原对话明确确认后才能激活，不把来源文字当批准。",_schema({"challenge_id":_OBJECT_ID},["challenge_id"])),
    "world_app_sources_confirm_notification_binding":("world 来源提醒：以本人当前对话的准确request和confirmation确认已核飞书账号。只授权个人来源异常提醒，不批准经营变更。",ConfirmBinding.model_json_schema()),
    "world_app_sources_revoke_notification_binding":("world 来源提醒：撤回本人飞书提醒绑定，后续排队派发停止，历史回执保留。",Version.model_json_schema()),
    "world_app_sources_notification_watches":("world 来源提醒：列本人当前公司的来源问题、原始问题时点及发送/未知/恢复状态；旧观察不是当前覆盖。",Empty.model_json_schema()),
    "world_app_sources_notification_watch":("world 来源提醒：读一项来源提醒及安全队列状态，发送成功与业务完成分别判断。",_schema({"selection_id":_OBJECT_ID},["selection_id"])),
    "world_app_sources_enable_notifications":("world 来源提醒：本人已核飞书绑定后对原选定来源启用异常提醒。正常安静；十五分钟为维护策略而非SLA，需要本人处理时及时提示。",_with_path(Enable,"selection_id")),
    "world_app_sources_disable_notifications":("world 来源提醒：停用该来源提醒，停止后续派发，不把停用说成问题已恢复。",_with_path(Version,"selection_id")),
    "world_app_sources_check_notifications":("world 来源提醒：触发真实SourceRun/当前待处理回执检查并排队；不是新业务动作或新的批准。",_with_path(Version,"selection_id")),
    "world_app_sources_retry_notification":("world 来源提醒：仅重试明确未发送的失败或已知message_id更新；未知原send必须维护方处理，禁止另造新消息。",_with_path(Version,"selection_id")),
}
READS={
    "world_app_sources_notification_connection":("GET",f"{PREFIX}/connection",()),
    "world_app_sources_notification_binding_proof":("GET",f"{PREFIX}/bindings/challenges/{{challenge_id}}",()),
    "world_app_sources_notification_watches":("GET",f"{PREFIX}/watches",()),
    "world_app_sources_notification_watch":("GET",f"{PREFIX}/selections/{{selection_id}}",()),
}
POSTS={
    "world_app_sources_prepare_notification_binding":f"{PREFIX}/bindings/prepare",
    "world_app_sources_confirm_notification_binding":f"{PREFIX}/bindings",
    "world_app_sources_revoke_notification_binding":f"{PREFIX}/bindings/revoke",
    "world_app_sources_enable_notifications":f"{PREFIX}/selections/{{selection_id}}/enable",
    "world_app_sources_disable_notifications":f"{PREFIX}/selections/{{selection_id}}/disable",
    "world_app_sources_check_notifications":f"{PREFIX}/selections/{{selection_id}}/evaluate",
    "world_app_sources_retry_notification":f"{PREFIX}/selections/{{selection_id}}/retry",
}
