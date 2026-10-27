"""Personal application client; separate from the frozen world Agent face.

One saved card holds one exact operation. A transport failure leaves that
request intact for an identical, currently authorized idempotent retry.
Credentials are read at runtime and never included in the saved record.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tkos_world_cli import user_agent
from tkos_world_gate.cli import GateError, stored_token


class HandoffCommand(BaseModel):
    model_config = ConfigDict(extra="allow")
    approval_digest: str = Field(pattern="^[0-9a-f]{64}$")


class HandoffCard(BaseModel):
    model_config = ConfigDict(extra="allow")
    status: str
    command: HandoffCommand


class TaskHandoff(BaseModel):
    model_config = ConfigDict(extra="forbid")
    format: Literal["tkos-task-writeback-handoff/0.1"]
    scope_id: UUID
    input: dict[str, Any]
    card: HandoffCard


def _save(path, value):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with os.fdopen(os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tkos-task-writeback", description="逐项审阅、提交并读回 Task 修改；不记业务门。")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="从已关联 Task 的来源事件与单条字段差异生成变更卡，只读")
    prepare.add_argument("input", help="单项 JSON 文件")
    prepare.add_argument("--save", required=True, help="保存候选与后续执行回执的文件，不覆盖其他输入")
    importing = commands.add_parser("import", help="导入 Chat/天枢交接的一项变更，使用本人配置的入口并核对 world 范围")
    importing.add_argument("input", help="交接 JSON 文件")
    importing.add_argument("--save", required=True, help="保存待审操作与回执的私有文件")
    apply = commands.add_parser("apply", help="本人已逐项确认后提交；失败重跑沿用保存的同一个请求")
    apply.add_argument("file")
    apply.add_argument("--approve", required=True, help="审阅过的完整 approval_digest")
    mode = apply.add_mutually_exclusive_group(required=True)
    mode.add_argument("--confirmed", help="本人本轮对这一项明确确认的原话")
    mode.add_argument("--record-fact", action="store_true", help="仅普通事实的未确认状态，沿用当前已有合法记录权限")
    read = commands.add_parser("read", help="重新取 Task、状态、业务确认状态与字段来源时间")
    read.add_argument("task_id", type=UUID)
    args = parser.parse_args(argv)
    try:
        base = os.environ.get("TKOS_WORLD_API_URL", "").strip().rstrip("/")
        if not base:
            raise ValueError("需要 TKOS_WORLD_API_URL；沿用本人的 world 凭证。")
        with httpx.Client(base_url=base, headers={"Authorization": f"Bearer {stored_token()}",
                                               "User-Agent": user_agent("tkos-task-writeback")}, timeout=30) as http:
            if args.command == "read":
                response = http.get(f"/v1/task-writeback/tasks/{args.task_id}")
                response.raise_for_status()
                print(json.dumps(response.json(), ensure_ascii=False, indent=2))
                return 0
            who = http.get("/v1/whoami")
            who.raise_for_status()
            identity = who.json()
            scope = identity["scope"]["scope_id"]
            actor = identity["principal"]["principal_id"]
            if args.command == "import":
                try:
                    packet = TaskHandoff.model_validate_json(Path(args.input).read_text())
                except ValidationError:
                    raise ValueError("交接包的结构或版本不匹配，尚未导入。") from None
                if str(packet.scope_id) != scope:
                    raise ValueError("交接包与本人当前 world 范围不符，尚未导入。")
                path = Path(args.save)
                card = packet.card.model_dump(mode="json")
                if path.exists():
                    saved = json.loads(path.read_text())
                    if saved["api"] != base or saved["scope_id"] != scope or saved["input"] != packet.input or saved["card"]["command"] != card["command"]:
                        raise ValueError("此文件已有另一份操作；新差异须另存并重新审阅。")
                else:
                    saved = {"api": base, "scope_id": scope, "input": packet.input, "card": card, "status": "prepared"}
                    _save(path, saved)
                print(json.dumps(saved["card"], ensure_ascii=False, indent=2))
                return 0
            if args.command == "prepare":
                source = json.loads(Path(args.input).read_text())
                path = Path(args.save)
                if path.exists():
                    saved = json.loads(path.read_text())
                    if saved["input"] != source or saved["api"] != base or saved["scope_id"] != scope:
                        raise ValueError("保存文件已属于另一份输入或 world 范围；请为新方案另选文件。")
                else:
                    saved = {"api": base, "scope_id": scope, "input": source, "status": "preparing"}
                if not saved.get("card"):
                    _save(path, saved)
                    try:
                        response = http.post("/v1/task-writeback/prepare", json=source)
                        response.raise_for_status()
                        saved.update(card=response.json(), status="prepared")
                    except httpx.HTTPError:
                        saved["status"] = "preparation_unavailable_or_refused"
                        raise
                    finally:
                        _save(path, saved)
                print(json.dumps(saved["card"], ensure_ascii=False, indent=2))
                return 0
            path = Path(args.file)
            saved = json.loads(path.read_text())
            card = saved["card"]
            command = card.get("command")
            if not command or args.approve != command["approval_digest"] or (args.confirmed is not None and not args.confirmed.strip()):
                raise ValueError("需要审阅这项可执行变更并给出匹配的完整指纹及本人确认；待定、冲突项不能提交。")
            if saved["api"] != base or saved["scope_id"] != scope or saved.get("executor", actor) != actor:
                raise ValueError("world 范围或执行人已变化；不能沿用其他人的待提交请求。")
            if args.record_fact and (card["status"] != "ready_under_current_authority"
                                     or command["action"]["action_type"] != "world_refresh_state"
                                     or command["source"]["classification"] != "fact"):
                raise ValueError("自动归位只接受已有合法权限范围内的普通进展事实。")
            if identity["credential"]["access_level"] != "full" or (not args.record_fact and identity["principal"]["principal_type"] != "human"):
                raise ValueError("Task 定义、计划与关系修改须由有权的人使用本人的完整凭证提交。")
            if saved.get("confirmed_text", args.confirmed) != args.confirmed:
                raise ValueError("重试须沿用原确认原话；方案变化请重新准备并确认。")
            saved.update(executor=actor, confirmed_text=args.confirmed, status="submitting")
            saved.setdefault("submission_started_at", datetime.now(timezone.utc).isoformat())
            _save(path, saved)
            try:
                response = http.post("/v1/task-writeback/actions", json=command)
                response.raise_for_status()
                result = response.json()
                saved.update(result=result, status=result.get("status", result["readback"]))
                _save(path, saved)
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if result["readback"] == "verified" and result.get("source_status") != "superseded" else 1
            except httpx.HTTPError:
                saved["status"] = "unverified_or_refused"
                _save(path, saved)
                raise
    except httpx.HTTPStatusError as exc:
        print(json.dumps(exc.response.json(), ensure_ascii=False), file=sys.stderr)
        return 1
    except httpx.RequestError:
        print("world 连接未完成；提交文件已保留，可用同一文件和确认重试。", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, GateError) as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
