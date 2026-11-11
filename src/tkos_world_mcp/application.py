"""Tools for the separate personal application; the frozen Agent faces stay unchanged."""
from dataclasses import replace
from typing import Any

import httpx

from .server import Face, RunLog, WorldTools, _OBJECT_ID, _schema
from .source_logging import SOURCE_TOOL_PREFIX, source_log_arguments
from . import personal, work_items, world_app_sources, world_app_source_corrections, world_source_runs, source_notifications, world_source_observability, service_candidates


TOOLS = {
    "world_app_get_task": (
        "world 应用入口：读取 Task 当前字段、来源时间、版本基线和实际治理状态。",
        _schema({"task_id": _OBJECT_ID}, ["task_id"])),
    "world_app_prepare_task_change": (
        "world 应用入口：准备一项 Task 组件、依赖或状态差异，不提交。source 含 event_ref、conclusion_id、"
        "source_version、classification、quote；change 沿 Task 写回的 component/depends_on/state 格式。"
        "返回 before/after、来源、基线、影响和绑定本人的准确 request；仅当前对话逐项明确确认后才能提交。",
        _schema({"task_id": _OBJECT_ID, "source": {"type": "object"}, "change": {"type": "object"}},
                ["task_id", "source", "change"])),
    "world_app_submit_task_change": (
        "world 应用入口：提交本人本轮明确确认的一项原 request 与 confirmation。confirmation 含 mode=current_dialogue、"
        "decision=confirm、approved_digest、text（本人原话）、confirmed_at（带时区）；拒绝、含糊回应或自动任务不能填成确认。"
        "准确请求和确认原样保留；丢响应用同一份 verify 或重放，不重准备、换键或跨本人/公司复用。"
        "转述不是独立人类签名，提交后仍须核对独立读回与实际业务状态。",
        _schema({"request": {"type": "object"}, "confirmation": {"type": "object"}}, ["request", "confirmation"])),
    "world_app_verify_task_change": (
        "world 应用入口：只读核对原 submission 的准确回执与字段/来源状态，receipt_id 可省略以找回丢失响应。"
        "submission 必须是原 request 与原 confirmation，不是新的决定；只认当前本人及同一公司。",
        _schema({"submission": {"type": "object"}, "receipt_id": _OBJECT_ID}, ["submission"])),
}
READS = {"world_app_get_task": ("GET", "/v1/task-writeback/tasks/{task_id}", ()),
         "world_app_prepare_task_change": ("POST", "/v1/world-app/task-changes/prepare", ()),
         "world_app_verify_task_change": ("POST", "/v1/world-app/task-changes/verify", ())}
POSTS = {"world_app_submit_task_change": "/v1/world-app/task-changes/actions"}


# 从 Agent 面原样放行的写工具：和普通事件一样直接转 HTTP 面的 prepare/commit，判权与合并别人的组件仍由原服务决定。
PASSTHROUGH_WRITES = frozenset({"world_record_event", "world_refresh_state"})


def face(base: Face) -> Face:
    # 应用只提供读取、上面放行的两种写入与明确接通的受控本人操作，不暴露任意业务动作。
    available = {name: tool for name, tool in base.tools.items() if name in base.reads or name in PASSTHROUGH_WRITES}
    return replace(base, tools={**available, **TOOLS, **personal.TOOLS, **work_items.TOOLS, **world_app_sources.TOOLS, **world_app_source_corrections.TOOLS, **world_source_runs.TOOLS, **source_notifications.TOOLS, **world_source_observability.TOOLS, **service_candidates.TOOLS},
                   reads={**base.reads, **READS, **personal.READS, **work_items.READS, **world_app_sources.READS, **world_app_source_corrections.READS, **world_source_runs.READS, **source_notifications.READS, **world_source_observability.READS, **service_candidates.READS},
                   posts={**POSTS, **personal.POSTS, **work_items.POSTS, **world_app_sources.POSTS, **world_app_source_corrections.POSTS, **world_source_runs.POSTS, **source_notifications.POSTS, **service_candidates.POSTS},
                   instructions="world 应用入口：复用本人身份，读取工作、记录普通事实与状态快照，逐项准备/确认/提交/读回 Task 修改及有限本人动作"
                   "（含登记、撤销委托）。原 world/0.3 Agent 面在另一条连接保持锁版；不支持代记、凭证或身份管理。登录或工具许可不等于业务确认。")


class ApplicationRunLog(RunLog):
    def write(self, tool: str, arguments: dict[str, Any], status: int | None, error_code: str | None, text: str,
              body: Any, idempotency_key: str | None, *, client: dict[str, str] | None, coerced: list[str],
              chars_override: int | None = None, trace_id: str | None = None) -> dict[str, Any]:
        if tool.startswith(SOURCE_TOOL_PREFIX):
            arguments = source_log_arguments(tool, arguments)
            chars_override = len(text)
            # 来源正文与报错都不能经引用、事件提取旁路进入日志（追踪拿到的也是这一行，同样进不去）。
            text, body = "", None
        return super().write(tool, arguments, status, error_code, text, body, idempotency_key,
                             client=client, coerced=coerced, chars_override=chars_override, trace_id=trace_id)


class ApplicationTools(WorldTools):
    async def read(self, name: str, arguments: dict) -> httpx.Response:
        response = await super().read(name, arguments)
        if name != "world_get_connection" or response.status_code != 200:
            return response
        body = response.json()
        human = body["principal"].get("principal_type") == "human"
        status = "available" if human and body["access_level"] == "full" else "read_only" if human else "human_required"
        body["capabilities"]["task_changes"] = {"status": status, "reason": "Task 修改须逐项由有权本人在当前对话明确确认。"}
        body["capabilities"]["personal_actions"] = {"status": "requires_authorization" if status == "available" else status,
            "reason": "有限本人动作已接通（含登记、撤销委托）；先列支持清单，再按当前角色逐项准备和确认；不提供代记、凭证或身份管理。"}
        body["capabilities"]["saved_work"] = {"status": status,
            "reason": "仅已同步工作项可按同一本人和公司恢复；工作流已保存不表示业务已执行，原始聊天和未同步草稿留源。"}
        body["capabilities"]["source_supply"] = {"status": "requires_authorization" if status == "available" else status,
            "reason": "来源接口已接通；按本人已有选择分别核读取和转存许可，实际覆盖及处理结果仍须查来源回执。"}
        body["capabilities"]["source_corrections"] = {"status": status,
            "reason": "已接通真实来源更正链追溯和持久复核；只核对原依据与请求，替换字段仍需当前本人重新决定。"}
        notification = "human_required"
        if human:
            notification = "unknown"
            try:
                current = await self.http.get("/v1/world-app/source-notifications/connection")
                if current.status_code == 200:
                    notification = current.json()["status"]
            except (httpx.HTTPError, ValueError, KeyError):
                pass
        body["capabilities"]["source_notifications"] = {"status": notification,
            "reason": "官方飞书适配与本人绑定按当前连接核对；identity_verified只证明身份，发送及业务完成分别核验。"}
        body["capabilities"]["source_observability"] = {"status": "available" if human else "human_required",
            "reason": "本人可只读核对真实覆盖、恢复和原请求阶段；未知时点如实未知，试点目标不代表生产SLA。"}
        return httpx.Response(200, json=body)
