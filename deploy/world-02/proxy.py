#!/usr/bin/env python3
"""world-02：给协调员用的代录脚本（#156）。同事名下的内容按本人的书面要求代为录入：建对象、修订、指派用写入人
（--as）的凭证写，写完以代录人（--operator，E&O DRI 的人身份 eo-dri）的凭证自动补一条代录说明（README 第 11 节），
写明替谁录（--for）、依据哪条消息。写入人用专用的代录身份：人身份，只在公司域持 CEO，要代录的单元分区各持 VERIFIER
（README 第 16 节）；在代录人本人是 DRI 的单元，写入人可以就是代录人（--as 与 --operator 相同）。门不在这里：门只能
本人记（gate.py），或天枢按委托代记。

用法（在仓库检出里用项目的 .venv 跑：本地校验要导入 0.2 或 0.3 参数模型）：
  P="python3 proxy.py https://world-02.example.com --ids ids.json --as <代录身份> --token-file proxy.token
     --operator eo-dri --note-token-file eo-dri.token"
  $P version <对象 id>                                                   只读：当前 business.version，填引用用
  $P create <对象类型> --domain <域键> --payload <文件> --source <来源> --for <同事> [--contract-version <版本>]
  $P revise <对象 id> --base <版本号> --payload <补丁文件> --source <来源> --for <同事>
  $P assign <对象 id> --base <版本号> --to <主体键> --source <来源> --for <同事>
共同选项：--state <文件>（默认当前目录的 world-02-proxy-state.json，600）；--no-local-check（跳过本地校验，只靠服务端
prepare）。--source 写谁在几号几点的哪条飞书消息里要求的；--for 写提出要求、要本人复核的同事（ids.json 的主体键）。
两项都进代录说明。

- 凭证只走文件，两份都必须是 600；不进命令行参数，不打印。--as 必须是人；--for 必须是人，且不是写入人或代录人本人。
  域、主体按 ids.json 的键解析，也可以直接给 id。
- 契约版本跟随对象与 scope，只认 tkos.world/0.2 与 tkos.world/0.3：revise、assign 取目标对象绑定的版本；create 列一个
  对象取 scope 的版本（同 tkos-world 的 auto），scope 里还没有对象时用 --contract-version 显式给出，给了而与探到的不一致
  就停下。代录说明取主体对象当前绑定的版本，就是主写入的那一版（两者之间 scope 切了版本的，按切换后的）。
- 每次先本地校验（按请求的契约版本用 0.2 或 0.3 参数模型，建对象另按类型严格校验；本机包的版本须与 world-02 的
  /openapi.json 一致），再 prepare，打印摘要（动作、对象、块与组件、引用及其版本、记在谁名下、代录说明全文），本人
  输入 y 才提交；提交后自动补代录说明。
- revise、assign 的 --base 是载荷针对的 business.version（修订序号）：对象现在不是这一版就本地拒绝。引用一律写
  business.version；object_version 是并发版本，只作提交时的 expected_version（#149）。
- 幂等键由动作、对象与 --base（建对象是类型与域）和参数摘要生成：重跑同一条命令拿回原回执，接着补代录说明。提交前先
  记下请求，中断后原样重发；重发被拒（4xx）就重新校验、重新 prepare，服务端错误（5xx）留着稍后重跑。
- 载荷里不能留 <填：…> 占位；按对象类型的模板在 proxy-templates/。
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import urllib.error
import urllib.request

CONTRACTS = ("tkos.world/0.2", "tkos.world/0.3")
# 本地校验按请求的契约版本用的参数模型（memory_service_runtime.governed 下）
MODELS = {"tkos.world/0.2": "world_v02_models", "tkos.world/0.3": "world_v03_models"}
KEY_PREFIX = "world-02-proxy:"
CHINA = timezone(timedelta(hours=8))
NOTE_HEADER = "以下{writer}名下的记录由{operator}按{person}的书面要求于 {date} 代为录入，待{person}本人复核："
NOTE_HEADER_SELF = "以下记录由{operator}按{person}的书面要求于 {date} 代为录入，待{person}本人复核："
PLACEHOLDER = re.compile(r"<填[：:]")
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
REF = re.compile(rf"^({UUID})@([1-9][0-9]*)(?:#[a-z][a-z0-9_]*(?:/[A-Za-z0-9][A-Za-z0-9_.:-]{{0,127}})?)?$")
TYPE_NAMES = {"Company": "公司", "Strategy": "战略", "ResponsibilityUnit": "责任单元", "LongTermGoal": "长期目标",
              "PeriodGoal": "周期目标", "Mission": "Mission", "Task": "Task", "Activity": "Activity"}


class ProxyError(Exception):
    """要停下告诉本人的情况：载荷不成立、版本过期、凭证文件不对、服务端拒绝。"""


def fail(message: str) -> None:
    raise ProxyError(message)


def digest(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def load_payload(path: Path) -> dict:
    """载荷文件：非空的 JSON 对象，不能留 <填：…> 占位。"""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        fail(f"读不了载荷文件 {path}：{exc}")
    if not isinstance(payload, dict) or not payload:
        fail("载荷必须是非空的 JSON 对象")
    if PLACEHOLDER.search(json.dumps(payload, ensure_ascii=False)):
        fail("载荷里还有 <填：…> 占位没换掉")
    return payload


def refs_in(value) -> list[tuple[str, int, str]]:
    """载荷里出现的对象、块、组件形式引用，按出现顺序去重：(对象 id, 版本号, 原文)。"""
    found: list[tuple[str, int, str]] = []

    def walk(item) -> None:
        if isinstance(item, dict):
            for inner in item.values():
                walk(inner)
        elif isinstance(item, list):
            for inner in item:
                walk(inner)
        elif isinstance(item, str):
            match = REF.match(item)
            if match and item not in [text for _, _, text in found]:
                found.append((match.group(1), int(match.group(2)), item))

    walk(value)
    return found


# ------------------------------------------------------------------ 请求
def create_key(object_type: str, domain_id: str, payload: dict) -> str:
    return f"{KEY_PREFIX}create:{object_type}:{domain_id}:{digest(payload)}"


def revise_key(object_id: str, base: int, payload: dict) -> str:
    return f"{KEY_PREFIX}revise:{object_id}@{base}:{digest(payload)}"


def assign_key(object_id: str, base: int, principal_id: str) -> str:
    return f"{KEY_PREFIX}assign:{object_id}@{base}:{principal_id}"


def note_key(key: str) -> str:
    return f"{KEY_PREFIX}note:{digest(key)}"


def target(business: dict) -> dict:
    return {"object_id": business["object_id"], "revision_id": business["revision_id"],
            "expected_version": business["object_version"]}


def contract_of(view: dict) -> str:
    """对象绑定的契约版本（读回的 protocol.contract_version）：只认 0.2 与 0.3。"""
    version = (view.get("protocol") or {}).get("contract_version")
    if version not in CONTRACTS:
        fail(f"对象绑定的契约版本是 {version}：这个脚本只认 {'、'.join(CONTRACTS)}")
    return version


def action_body(action: str, target_: dict | None, key: str, reason: str, params: dict, contract: str) -> dict:
    return {"action_type": action, "contract_version": contract, "target": target_, "expected_versions": [],
            "idempotency_key": key, "reason": reason, "params": params}


def create_request(object_type: str, domain_id: str, payload: dict, reason: str, contract: str) -> dict:
    return action_body("world_create_object", None, create_key(object_type, domain_id, payload), reason,
                       {"domain_id": domain_id, "object_type": object_type, "payload": payload}, contract)


def revise_request(business: dict, base: int, payload: dict, reason: str, contract: str) -> dict:
    return action_body("world_revise_object", target(business), revise_key(business["object_id"], base, payload),
                       reason, {"payload": payload}, contract)


def assign_request(business: dict, base: int, principal_id: str, reason: str, contract: str) -> dict:
    return action_body("world_assign", target(business), assign_key(business["object_id"], base, principal_id),
                       reason, {"principal_id": principal_id}, contract)


def note_header(writer: str | None, operator: str, person: str, date: str) -> str:
    """代录说明的第一行：写明替谁录、待谁复核。写入人就是代录人本人时（writer 为 None），不重复写「名下」。"""
    if writer is None:
        return NOTE_HEADER_SELF.format(operator=operator, person=person, date=date)
    return NOTE_HEADER.format(writer=writer, operator=operator, person=person, date=date)


def note_request(key: str, writer: str | None, operator: str, person: str, operator_type: str, date: str,
                 entries: list[tuple[str, str, str]], subject_ref: str, occurred_at: str, source: str,
                 contract: str) -> dict:
    """代录说明（README 第 11 节）：一条 other 外部事件，主体是本次的对象，第一行写替谁录（note_header），正文逐条列出
    代录写下的事件与动作，另起一行写来源；refs 是这些事件；发生时刻取回执的记录时刻。operator 是人时不带写入声明
    （写入声明只对 Agent 强制）。contract 是主体对象当前绑定的版本：服务端按声明的版本解析主体引用。"""
    lines = [note_header(writer, operator, person, date)]
    lines += [f"{n}. {action} event:{event_id}（{what}）" for n, (action, event_id, what) in enumerate(entries, 1)]
    lines.append(f"来源：{source}")
    params = {"category": "other", "subject_refs": [subject_ref], "occurred_at": occurred_at,
              "content": {"text": "\n".join(lines), "refs": [f"event:{event_id}" for _, event_id, _ in entries]}}
    if operator_type == "agent":
        params["declaration"] = {"scene": subject_ref, "trigger": "代录说明", "human_acceptance": {"required": False}}
    return action_body("world_record_event", None, key, "代录说明（proxy.py）", params, contract)


def short(text, width: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width] + "…"


def payload_rows(payload: dict) -> list[str]:
    """建对象的载荷逐项列出：标题、关系与属性，然后逐块的文字、组件、引用与附件。"""
    lines = []
    for key, value in payload.items():
        if key != "blocks":
            lines.append(f"  · {key}：{json.dumps(value, ensure_ascii=False)}")
    for block_id, block in (payload.get("blocks") or {}).items():
        if block is None:
            continue
        if block.get("text"):
            lines.append(f"  · {block_id}.text：{short(block['text'])}")
        for item in block.get("components") or []:
            extra = f"  {json.dumps(item['attributes'], ensure_ascii=False)}" if item.get("attributes") else ""
            lines.append(f"  · {block_id}/{item.get('id', '（服务端定 id）')}（{item.get('type')}）：{short(item.get('text'))}"
                         + extra)
        for field in ("refs", "artifacts"):
            if block.get(field):
                lines.append(f"  · {block_id}.{field}：{json.dumps(block[field], ensure_ascii=False)}")
    return lines


def patch_rows(business: dict, patch: dict) -> list[str]:
    """修订补丁提到的每一处：当前与改成。只列补丁里的内容，合并规则以服务端为准（同 gate.py）。"""
    current = {(block["id"], item["id"]): item for block in business["blocks"]
               for item in ((block.get("value") or {}).get("components") or [])}
    blocks = {block["id"]: block for block in business["blocks"]}
    relations = {relation["field"]: relation["value"] for relation in business.get("relations", [])}
    lines = []
    for key, value in patch.items():
        if key == "blocks":
            continue
        if key in relations:
            now = ([item["ref"] for item in relations[key]] if isinstance(relations[key], list)
                   else (relations[key] or {}).get("ref"))
        else:
            now = business["attributes"].get(key, business.get(key))
        lines.append(f"  · {key}\n      当前：{json.dumps(now, ensure_ascii=False)}\n"
                     f"      改成：{json.dumps(value, ensure_ascii=False)}")
    for block_id, given in (patch.get("blocks") or {}).items():
        if given is None:
            lines.append(f"  · {block_id}\n      改成：（整块清空）")
            continue
        for field in ("text", "refs", "artifacts"):
            if field in given:
                now = ((blocks.get(block_id) or {}).get("value") or {}).get(field)
                lines.append(f"  · {block_id}.{field}\n      当前：{json.dumps(now, ensure_ascii=False)}\n"
                             f"      改成：{json.dumps(given[field], ensure_ascii=False)}")
        for item in given.get("components") or []:
            existing = current.get((block_id, item.get("id")))
            now = short(existing["text"], 200) if existing else "（新增）"
            then = "（删除）" if item.get("removed") else short(item.get("text"), 200)
            extra = f"\n      属性：{json.dumps(item['attributes'], ensure_ascii=False)}" if item.get("attributes") else ""
            lines.append(f"  · {block_id}/{item.get('id')}\n      当前：{now}\n      改成：{then}{extra}")
    return lines


# ------------------------------------------------------------------ 凭证、服务与本地校验
def read_token(path: Path | None, what: str) -> str:
    if path is None:
        fail(f"{what}只走文件：给 {'--token-file' if what == '写入凭证' else '--note-token-file'}")
    if not path.is_file():
        fail(f"找不到{what}文件 {path}")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        fail(f"{path} 的权限太宽：凭证文件只能本人可读写（chmod 600）")
    token = path.read_text(encoding="utf-8").strip()
    if not token:
        fail(f"{what}是空的")
    return token


class Client:
    def __init__(self, base: str, token: str):
        self.base, self.token = base.rstrip("/"), token

    def call(self, method: str, path: str, body=None):
        request = urllib.request.Request(self.base + path, method=method,
                                         data=json.dumps(body).encode() if body is not None else None)
        request.add_header("Content-Type", "application/json")
        request.add_header("Authorization", "Bearer " + self.token)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, raw.decode(errors="replace")
        except (urllib.error.URLError, OSError) as exc:
            fail(f"连不上 {self.base}（{exc}）：重跑即可，已记下的请求会原样重发")


class LocalCheck:
    """本地校验：按请求声明的契约版本导入仓库里的 0.2 或 0.3 参数模型（MODELS）；本机包的版本须与 world-02 的
    /openapi.json 里的 info.version 一致。"""

    def __init__(self, server_version: str):
        try:
            from importlib.metadata import version
            local = version("tkos-memory-service")
        except Exception as exc:  # noqa: BLE001 —— 取不到就停，原因写给本人
            fail(f"取不到本机参数模型的版本（{exc.__class__.__name__}）：用仓库检出的 .venv 里的 python 跑，"
                 "或加 --no-local-check 只靠服务端 prepare")
        if local != server_version:
            fail(f"本机的参数模型是 {local}，world-02 跑的是 {server_version}：换到对应版本的检出，"
                 "或加 --no-local-check 只靠服务端 prepare")
        self.version, self.loaded = local, {}

    def models(self, contract: str):
        if contract not in self.loaded:
            try:
                self.loaded[contract] = importlib.import_module(f"memory_service_runtime.governed.{MODELS[contract]}")
            except Exception as exc:  # noqa: BLE001 —— 导入不了就停，原因写给本人
                fail(f"导入不了 {contract} 的参数模型（{exc.__class__.__name__}）：用仓库检出的 .venv 里的 python 跑，"
                     "或加 --no-local-check 只靠服务端 prepare")
        return self.loaded[contract]

    def check(self, body: dict) -> None:
        action, params, contract = body["action_type"], body["params"], body["contract_version"]
        models = self.models(contract)
        try:
            models.ACTION_PARAMS[action].model_validate(params)
            if action == "world_create_object":
                models.validate_input(params["object_type"], params["payload"])
        except ValueError as exc:  # pydantic 的校验错误也是 ValueError
            fail(f"本地校验不过（{contract} 参数模型 {self.version}）：{exc}")


def committed(status: int, receipt) -> bool:
    return status in (200, 201) and isinstance(receipt, dict) and receipt.get("status") == "committed"


class Proxy:
    def __init__(self, writer, operator, ids: dict, writer_key: str, operator_key: str, state_path: Path,
                 local: LocalCheck | None, ask=input, say=print):
        self.writer, self.operator, self.ids, self.local = writer, operator, ids, local
        self.state_path, self.ask, self.say = state_path, ask, say
        people = ids["principals"]
        for key in (writer_key, operator_key):
            if key not in people:
                fail(f"ids.json 里没有主体 {key}")
        if people[writer_key]["type"] != "human":
            fail(f"--as {writer_key} 是 Agent：代录写入用人的身份")
        self.writer_key, self.operator_key = writer_key, operator_key
        self.names = {person["principal_id"]: person["display_name"] for person in people.values()}
        self.state = (json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists()
                      else {"scope_id": ids["scope_id"], "pending": {}, "receipts": {}, "sent": {}, "notes": {},
                            "labels": {}})
        if self.state.get("scope_id") != ids["scope_id"]:
            fail(f"状态文件 {state_path} 属于另一个 scope（{self.state.get('scope_id')}）")
        self.state.setdefault("labels", {})

    # ---------------------------------------------------------- 读
    def save(self) -> None:
        temporary = self.state_path.with_name(self.state_path.name + ".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.state_path)

    def view(self, object_id: str) -> dict:
        status, value = self.writer.call("GET", f"/v1/world/objects/{object_id}")
        if status != 200:
            fail(f"读对象 {object_id}：{status} {json.dumps(value, ensure_ascii=False)[:300]}")
        return value

    def name(self, key: str) -> str:
        return self.ids["principals"][key]["display_name"]

    def principal_id(self, key_or_id: str) -> str:
        if re.fullmatch(UUID, key_or_id):
            return key_or_id
        if key_or_id not in self.ids["principals"]:
            fail(f"ids.json 里没有主体 {key_or_id}")
        return self.ids["principals"][key_or_id]["principal_id"]

    def colleague(self, key_or_id: str) -> str:
        """--for：提出要求、要本人复核的同事。须是 ids.json 里的人，不是写入人或代录人本人；返回显示名。"""
        principal = self.principal_id(key_or_id)
        person = next((entry for entry in self.ids["principals"].values() if entry["principal_id"] == principal), None)
        if person is None:
            fail(f"ids.json 里没有主体 {key_or_id}")
        if person["type"] != "human":
            fail(f"--for {key_or_id} 是 Agent：代录是替同事本人录")
        if principal in (self.ids["principals"][self.writer_key]["principal_id"],
                         self.ids["principals"][self.operator_key]["principal_id"]):
            fail(f"--for {key_or_id} 是写入人或代录人本人：本人的内容不走代录")
        return person["display_name"]

    def writer_is_operator(self) -> bool:
        people = self.ids["principals"]
        return people[self.writer_key]["principal_id"] == people[self.operator_key]["principal_id"]

    def domain_id(self, key_or_id: str) -> str:
        if re.fullmatch(UUID, key_or_id):
            return key_or_id
        if key_or_id not in self.ids["domains"]:
            fail(f"ids.json 里没有域 {key_or_id}")
        return self.ids["domains"][key_or_id]

    def scope_contract(self, given: str | None) -> str:
        """建对象没有目标对象，按 scope 的版本声明：列一个对象（GET /v1/world/objects?limit=1）取它绑定的版本，同
        tkos-world 的 auto（scope_contract）——原地升级在一个事务里切换整个 scope，任一对象的版本就是 scope 的。scope 里
        还没有对象时，要 --contract-version 显式给出；给了而与探到的版本不一致就停下。"""
        status, value = self.writer.call("GET", "/v1/world/objects?limit=1")
        if status != 200:
            fail(f"列对象（认 scope 的契约版本）：{status} {json.dumps(value, ensure_ascii=False)[:300]}")
        items = value.get("items") or []
        if not items:
            if given is None:
                fail("scope 里还没有对象，认不出它的契约版本：用 --contract-version tkos.world/0.2 或 tkos.world/0.3 "
                     "显式给出")
            return given
        found = items[0].get("contract_version")
        if found not in CONTRACTS:
            fail(f"scope 里的对象绑定在 {found}：这个脚本只认 {'、'.join(CONTRACTS)}")
        if given is not None and given != found:
            fail(f"--contract-version 给的是 {given}，scope 里的对象绑定在 {found}：两者不一致，先核对")
        return found

    def describe(self, business: dict, records: dict) -> str:
        responsible = business["attributes"].get("responsible")
        owner = f"；责任人 {self.names.get(responsible, responsible)}" if responsible else ""
        return (f"{business['type_display_name']}「{business['title']}」 第 {business['version']} 版"
                f"（引用写 {business['object_id']}@{business['version']}；revision {business['revision_id']}，"
                f"并发版本 {business['object_version']}，只用作提交时的 expected_version）\n"
                f"  状态：{records['lifecycle']['display_name'] if records.get('lifecycle') else '—'}；"
                f"正式内容：{business['formal']['effective_revision_id'] or '还没有'}{owner}")

    def version(self, object_id: str) -> int:
        view = self.view(object_id)
        self.say(self.describe(view["business"], view["records"]))
        return view["business"]["version"]

    def ref_lines(self, payload: dict) -> list[str]:
        """载荷里每个引用对照对象的当前版本：钉在旧版本的只提示（钉旧版有时是本人的选择），版本还不存在的拒绝。"""
        lines = []
        for object_id, version, text in refs_in(payload):
            business = self.view(object_id)["business"]
            current = business["version"]
            if version > current:
                fail(f"引用 {text} 钉的第 {version} 版还不存在：{business['title']} 现在是第 {current} 版（引用取 "
                     "business.version，不取 object_version）")
            mark = "当前版本" if version == current else f"注意：钉在第 {version} 版，对象现在是第 {current} 版"
            lines.append(f"  · {text} → {business['type_display_name']}「{business['title']}」（{mark}）")
        return lines

    def preview(self, key: str, action: str, header: str, rows: list[str], payload: dict | None, what: str,
                source: str, person: str, warnings: list[str]) -> None:
        """打印摘要与代录说明全文；这一条的说明文字记进状态文件，重跑补代录说明时照用。"""
        self.state["labels"][key] = what
        self.say(header)
        self.say(f"记在 {self.name(self.writer_key)}（{self.writer_key}）名下；代录人 {self.name(self.operator_key)}"
                 f"（{self.operator_key}）；替 {person} 录；来源：{source}")
        if rows:
            self.say("内容：")
            for line in rows:
                self.say(line)
        refs = self.ref_lines(payload) if payload is not None else []
        if refs:
            self.say("引用：")
            for line in refs:
                self.say(line)
        for line in warnings:
            self.say(f"注意：{line}")
        date = datetime.now(CHINA).date().isoformat()
        self.say(f"提交后以 {self.name(self.operator_key)} 的身份补一条代录说明：")
        writer = None if self.writer_is_operator() else self.name(self.writer_key)
        for line in [note_header(writer, self.name(self.operator_key), person, date),
                     f"1. {action} event:<提交后填>（{what}）", f"来源：{source}"]:
            self.say(f"  | {line}")

    # ---------------------------------------------------------- 写
    def submit(self, key: str, build) -> dict:
        """拿回原回执，或原样重发上次中断的请求，或校验、prepare、本人输入 y 后提交。build() 现做请求体并打印摘要。"""
        if key in self.state["receipts"]:
            self.say(f"这一条已经提交过（回执 {self.state['receipts'][key]['receipt_id']}），不再重复写。")
            return self.state["receipts"][key]
        pending = self.state["pending"].get(key)
        if pending is not None:
            status, receipt = self.writer.call("POST", "/v1/actions", pending)
            if committed(status, receipt):
                return self.record(key, receipt, pending)
            if status >= 500:
                fail(f"重发上次中断的请求：服务端 {status}，稍后重跑（记下的请求留着）")
            self.say(f"上次中断的请求没有提交（{status}），重新校验、重新 prepare。")
            del self.state["pending"][key]
            self.save()
        body = build()
        if self.local is not None:
            self.local.check(body)
        status, prepared = self.writer.call("POST", "/v1/actions/prepare", body)
        if status != 200:
            hint = ("\n  指派只由上一级责任人记：Mission 的 Owner 由所属周期目标的 DRI 指派，Task 由 Mission 的 Owner 指派；"
                    "请他们本人做。" if body["action_type"] == "world_assign" and status == 403 else "")
            fail(f"prepare 被拒：{status} {json.dumps(prepared, ensure_ascii=False)[:500]}{hint}")
        body = {**body, "expected_versions": prepared.get("expected_versions", [])}
        self.say(f"prepare 通过：{body['action_type']}（{body['contract_version']}）。")
        if self.ask("提交请输入 y，其他任意键放弃：").strip().lower() != "y":
            fail("没有提交")
        self.state["pending"][key] = body
        self.save()
        status, receipt = self.writer.call("POST", "/v1/actions", body)
        if not committed(status, receipt):
            fail(f"提交被拒：{status} {json.dumps(receipt, ensure_ascii=False)[:500]}")
        return self.record(key, receipt, body)

    def record(self, key: str, receipt: dict, body: dict) -> dict:
        """记下回执与实际提交的请求体（不含凭证）。"""
        self.state["receipts"][key], self.state["sent"][key] = receipt, body
        self.state["pending"].pop(key, None)
        self.save()
        return receipt

    def write_note(self, key: str, receipt: dict, what: str, source: str, person: str) -> dict:
        """以代录人的凭证补代录说明：主体钉到写入后的版本，<本人> 取回执里实际的记录者。契约版本取主体对象当前绑定的
        版本，就是主写入的那一版；主写入之后 scope 才切了版本的（重跑补记时），按切换后的。prepare 通过就提交，不再问。"""
        if key in self.state["notes"]:
            self.say(f"代录说明已记：event:{self.state['notes'][key]['event_id']}")
            return self.state["notes"][key]
        result = receipt["result"]
        actor = receipt.get("actor_id")
        if actor != self.ids["principals"][self.writer_key]["principal_id"]:
            self.say(f"注意：这条记在 {self.names.get(actor, actor)} 名下，不是 --as {self.writer_key}；代录说明照实写。")
        view = self.view(result["object_id"])
        business = view["business"]
        subject = f"{result['object_id']}@{business['version']}"
        operator = self.ids["principals"][self.operator_key]
        recorded = datetime.fromisoformat(receipt["recorded_at"].replace("Z", "+00:00"))
        nkey = note_key(key)
        writer = None if actor == operator["principal_id"] else self.names.get(actor, str(actor))
        body = note_request(nkey, writer, operator["display_name"], person, operator["type"],
                            recorded.astimezone(CHINA).date().isoformat(),
                            [(receipt["action_type"], result["event_id"], what)], subject, receipt["recorded_at"],
                            source, contract_of(view))
        pending = self.state["pending"].get(nkey)
        if pending is not None:
            status, answer = self.operator.call("POST", "/v1/actions", pending)
            if not committed(status, answer):
                if status >= 500:
                    fail(f"代录说明重发：服务端 {status}，稍后重跑同一条命令")
                del self.state["pending"][nkey]
                self.save()
                pending = None
        if pending is None:
            if self.local is not None:
                self.local.check(body)
            status, prepared = self.operator.call("POST", "/v1/actions/prepare", body)
            if status != 200:
                fail(f"主写入已提交，代录说明 prepare 被拒：{status} {json.dumps(prepared, ensure_ascii=False)[:400]}；"
                     "修好后重跑同一条命令补记")
            body = {**body, "expected_versions": prepared.get("expected_versions", [])}
            self.state["pending"][nkey] = body
            self.save()
            status, answer = self.operator.call("POST", "/v1/actions", body)
            if not committed(status, answer):
                fail(f"主写入已提交，代录说明没记上：{status} {json.dumps(answer, ensure_ascii=False)[:400]}；"
                     "重跑同一条命令补记")
        self.state["sent"][nkey] = self.state["pending"].pop(nkey)
        self.state["notes"][key] = {"event_id": answer["result"]["event_id"], "receipt_id": answer["receipt_id"],
                                    "idempotency_key": nkey, "subject": subject}
        self.save()
        self.say(f"已记代录说明：event:{answer['result']['event_id']}（{operator['display_name']} 名下，主体 {subject}）")
        return self.state["notes"][key]

    def finish(self, key: str, receipt: dict, source: str, person: str) -> dict:
        result = receipt["result"]
        self.say(f"已提交：{receipt['action_type']} → {result.get('ref') or result.get('object_id')}，"
                 f"事件 {result['event_id']}，回执 {receipt['receipt_id']}")
        what = self.state["labels"].get(key) or receipt["action_type"]
        self.write_note(key, receipt, what, source, person)
        return receipt

    # ---------------------------------------------------------- 三个动词
    def create(self, object_type: str, domain: str, payload: dict, source: str, for_key: str,
               contract: str | None = None) -> dict:
        person = self.colleague(for_key)
        domain_id = self.domain_id(domain)
        key = create_key(object_type, domain_id, payload)

        def build() -> dict:
            version = self.scope_contract(contract)
            what = f"建{TYPE_NAMES.get(object_type, object_type)}「{payload.get('title', '')}」"
            self.preview(key, "world_create_object",
                         f"建对象：{TYPE_NAMES.get(object_type, object_type)}，放在域 {domain}（{domain_id}）",
                         payload_rows(payload), payload, what, source, person, [])
            return create_request(object_type, domain_id, payload, f"代录：{source}", version)

        return self.finish(key, self.submit(key, build), source, person)

    def revise(self, object_id: str, base: int, payload: dict, source: str, for_key: str) -> dict:
        person = self.colleague(for_key)
        key = revise_key(object_id, base, payload)

        def build() -> dict:
            view = self.view(object_id)
            business, version = view["business"], contract_of(view)
            if business["version"] != base:
                fail(f"补丁针对第 {base} 版，{business['title']} 现在是第 {business['version']} 版：按当前版本重新核对"
                     "补丁再跑（用 version 看当前内容）")
            fields = [name for name in payload if name != "blocks"]
            fields += [f"{block}/{item.get('id')}" for block, given in (payload.get("blocks") or {}).items()
                       for item in ((given or {}).get("components") or [])]
            fields += [block for block, given in (payload.get("blocks") or {}).items()
                       if not (given or {}).get("components")]
            what = f"修订{business['type_display_name']}「{business['title']}」第 {base} 版：{'、'.join(fields)}"
            self.preview(key, "world_revise_object", f"修订：{self.describe(business, view['records'])}",
                         patch_rows(business, payload), payload, what, source, person, [])
            return revise_request(business, base, payload, f"代录：{source}", version)

        return self.finish(key, self.submit(key, build), source, person)

    def assign(self, object_id: str, base: int, to: str, source: str, for_key: str) -> dict:
        person = self.colleague(for_key)
        principal = self.principal_id(to)
        key = assign_key(object_id, base, principal)

        def build() -> dict:
            view = self.view(object_id)
            business, version = view["business"], contract_of(view)
            if business["version"] != base:
                fail(f"指派针对第 {base} 版，{business['title']} 现在是第 {business['version']} 版：先用 version 核对")
            what = (f"指派{business['type_display_name']}「{business['title']}」第 {base} 版给 "
                    f"{self.names.get(principal, principal)}")
            warnings = self.owner_warnings(business) if business["object_type"] == "Mission" else []
            self.preview(key, "world_assign", f"指派：{self.describe(business, view['records'])}",
                         [f"  · 指派给 {self.names.get(principal, principal)}（{principal}）"], None, what, source,
                         person, warnings)
            return assign_request(business, base, principal, f"代录：{source}", version)

        return self.finish(key, self.submit(key, build), source, person)

    def owner_warnings(self, mission: dict) -> list[str]:
        """Mission 的 Owner 只能由所属周期目标的责任人（在该域持 DOMAIN_DRI 的人）指派。读周期目标的 identity.responsible
        看写入人是不是其中之一：是就提示这是本人作为 DRI 的事；不是就提示会被拒（10/12 Method 域实测 403）。"""
        goal = next((relation["value"] for relation in mission.get("relations", []) if relation["field"] == "goal_ref"), None)
        if not goal:
            return ["读不到所属周期目标：Mission 的 Owner 只能由周期目标的 DRI 指派"]
        view = self.view(goal["ref"].split("@", 1)[0])
        people = ((view.get("identity") or {}).get("responsible") or {}).get("principals") or []
        writer = self.ids["principals"][self.writer_key]["principal_id"]
        names = "、".join(self.names.get(person["principal_id"], person["display_name"]) for person in people) or "没有人"
        if writer in [person["principal_id"] for person in people]:
            return [f"{self.name(self.writer_key)} 是所属周期目标「{view['business']['title']}」的 DRI，可以指派；"
                    "这是本人作为 DRI 的事，要有本人的书面要求"]
        return [f"Mission 的 Owner 只能由所属周期目标「{view['business']['title']}」的 DRI（{names}）指派；"
                f"用 {self.name(self.writer_key)} 的凭证会被拒（FORBIDDEN），请 DRI 本人指派"]


def server_version(base: str) -> str:
    try:
        with urllib.request.urlopen(base.rstrip("/") + "/openapi.json", timeout=30) as response:
            return json.loads(response.read())["info"]["version"]
    except (urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        fail(f"取不到 world-02 的版本（/openapi.json）：{exc}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="world-02 代录脚本：建对象、修订、指派，提交后自动补代录说明（#156）")
    parser.add_argument("base_url")
    parser.add_argument("--ids", type=Path, required=True)
    parser.add_argument("--as", dest="writer", required=True)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--operator", required=True)
    parser.add_argument("--note-token-file", type=Path)
    parser.add_argument("--state", type=Path, default=Path("world-02-proxy-state.json"))
    parser.add_argument("--no-local-check", action="store_true")
    sub = parser.add_subparsers(dest="verb", required=True)
    sub.add_parser("version").add_argument("object_id")
    create = sub.add_parser("create")
    create.add_argument("object_type")
    create.add_argument("--domain", required=True)
    create.add_argument("--payload", type=Path, required=True)
    create.add_argument("--source", required=True)
    create.add_argument("--for", dest="for_key", required=True)
    create.add_argument("--contract-version", choices=CONTRACTS)
    revise = sub.add_parser("revise")
    revise.add_argument("object_id")
    revise.add_argument("--base", type=int, required=True)
    revise.add_argument("--payload", type=Path, required=True)
    revise.add_argument("--source", required=True)
    revise.add_argument("--for", dest="for_key", required=True)
    assign = sub.add_parser("assign")
    assign.add_argument("object_id")
    assign.add_argument("--base", type=int, required=True)
    assign.add_argument("--to", required=True)
    assign.add_argument("--source", required=True)
    assign.add_argument("--for", dest="for_key", required=True)
    args = parser.parse_args(argv)
    try:
        ids = json.loads(args.ids.read_text(encoding="utf-8"))
        writer = Client(args.base_url, read_token(args.token_file, "写入凭证"))
        operator, local = None, None
        if args.verb != "version":  # 只读的 version 只用写入凭证读
            operator = Client(args.base_url, read_token(args.note_token_file, "代录说明凭证"))
            if not args.no_local_check:
                local = LocalCheck(server_version(args.base_url))
        proxy = Proxy(writer, operator, ids, args.writer, args.operator, args.state, local)
        if args.verb == "version":
            proxy.version(args.object_id)
        elif args.verb == "create":
            proxy.create(args.object_type, args.domain, load_payload(args.payload), args.source, args.for_key,
                         args.contract_version)
        elif args.verb == "revise":
            proxy.revise(args.object_id, args.base, load_payload(args.payload), args.source, args.for_key)
        else:
            proxy.assign(args.object_id, args.base, args.to, args.source, args.for_key)
    except ProxyError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
