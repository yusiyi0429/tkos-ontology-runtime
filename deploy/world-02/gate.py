#!/usr/bin/env python3
"""world-02：给人用的门脚本（#145，E&O-2 T2）。看 Agent 放在快照材料里的候选，带候选承诺（开一轮），或确认接受、退回。

用法：
  python3 gate.py <base_url> show <对象 id>
  python3 gate.py <base_url> commit <对象 id> (--from-snapshot | --candidate-file <文件>) [--note <文字>]
  python3 gate.py <base_url> confirm <对象 id> (--accept | --return) [--note <文字>]
共同选项：--token-file <文件>（权限必须是 600；不给就在运行时粘贴，不回显）、--state <文件>（默认当前目录的
world-02-gate-state.json）。

只用标准库；凭证不进命令行参数、不打印。只支持 Mission 与周期目标（两者承诺、确认的参数形状相同）；长期目标与 Strategy
的门另有形状，不在这里。门只由人记：用你本人的凭证，谁有权记由服务端判。

契约版本跟随对象：请求声明目标对象绑定的版本（读回的 protocol.contract_version），只认 tkos.world/0.2 与
tkos.world/0.3，别的就停下。这四个门动作的名字与参数在两版里相同；world-02 原地升级到 0.3（ADR-0011）之后，声明 0.2
的写入会被拒。

候选的写法（契约第 7 节：Agent 起草的候选放在快照的材料块里；材料块不收组件，候选写在它的 text 里）：
  - 一行 `候选修订：<对象 id>@<版本号>`，写明候选针对的版本；
  - 紧跟一个 json 代码块，内容是修订的合并补丁（同 world_revise_object 的 payload，第 12 节：只含正式块与正式属性；
    0.3 的 Mission 另可带 DRI 维护块与 Task 全景）；
  - 一条快照只放一份候选。

show 读对象、进行中的一轮与最新快照，解析候选，按字段与组件列出「当前 / 候选」；合并规则以服务端为准，这里只列补丁
提到的内容。commit 带候选承诺：已成立（周期目标已确认）的对象就是开一轮，草稿就是带候选的承诺；--from-snapshot 用
最新快照里的候选（版本号不是当前版本就拒绝），--candidate-file 用文件里的补丁（「修改」的路径）。最新快照里有针对本
对象的候选时，承诺事件的 content.refs 引用它的材料块（<快照 id>@<版本号>#材料块），可追溯到 Agent 的那一稿。confirm
确认接受或退回：一轮里接受即把候选写回为新修订，退回则本轮作废。

每次先 prepare，列出要提交的内容，本人输入 y 才提交。幂等键由动作、对象、修订 id、对象版本（与补丁摘要）生成，不含
契约版本；提交前先把请求记进状态文件：中断后重跑原样重发，已提交的拿回原回执；重发被拒（4xx）就丢掉它重新 prepare
（升级前记下、没提交的请求由此按升级后的版本重做），服务端错误（5xx）留着它稍后重跑。提交成功后，回执和实际提交的
请求体都留在状态文件里（sent），不含凭证。
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import urllib.error
import urllib.request

CONTRACTS = ("tkos.world/0.2", "tkos.world/0.3")
KEY_PREFIX = "world-02-gate:"
ACTIONS = {"Mission": {"commit": "world_commit_mission", "confirm": "world_confirm_mission"},
           "PeriodGoal": {"commit": "world_commit_period_goal", "confirm": "world_confirm_period_goal"}}
MATERIALS = "materials"
MARKER = re.compile(r"^候选修订[：:]\s*([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})@([1-9][0-9]*)\s*$",
                    re.M)
JSON_BLOCK = re.compile(r"```json[ \t]*\n(.*?)\n```", re.S)


class GateError(Exception):
    """要停下告诉本人的情况：候选不成立、版本过期、服务端拒绝。"""


def fail(message: str) -> None:
    raise GateError(message)


# ------------------------------------------------------------------ 候选
def parse_candidate(text: str | None) -> dict | None:
    """从快照材料块的 text 里取出候选：{"object_id", "version", "patch"}；没有标记行返回 None，写法不对抛 GateError。"""
    markers = list(MARKER.finditer(text or ""))
    if not markers:
        return None
    if len(markers) > 1:
        fail("快照材料里有不止一份候选：一条快照只放一份")
    block = JSON_BLOCK.search(text, markers[0].end())
    if block is None:
        fail("候选标记行后面没有 json 代码块")
    try:
        patch = json.loads(block.group(1))
    except ValueError as exc:
        fail(f"候选的 json 解析不了：{exc}")
    if not isinstance(patch, dict) or not patch:
        fail("候选必须是非空的合并补丁（JSON 对象）")
    return {"object_id": markers[0].group(1), "version": int(markers[0].group(2)), "patch": patch}


def digest(patch: dict) -> str:
    text = json.dumps(patch, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def components(business: dict) -> dict[tuple[str, str], dict]:
    return {(block["id"], item["id"]): item for block in business["blocks"]
            for item in ((block.get("value") or {}).get("components") or [])}


def rows(business: dict, patch: dict) -> list[tuple[str, str, str]]:
    """补丁提到的每一处：（位置，当前，候选）。只列补丁里的内容，不推演合并结果。"""
    current, blocks = components(business), {block["id"]: block for block in business["blocks"]}
    relations = {relation["field"]: relation["value"] for relation in business.get("relations", [])}
    found = []
    for key, value in patch.items():
        if key == "blocks":
            continue
        if key in relations:
            now = [item["ref"] for item in relations[key]] if isinstance(relations[key], list) else (
                relations[key] or {}).get("ref")
        else:
            now = business["attributes"].get(key, business.get(key))
        found.append((key, json.dumps(now, ensure_ascii=False), json.dumps(value, ensure_ascii=False)))
    for block_id, given in (patch.get("blocks") or {}).items():
        if given is None:
            found.append((block_id, (blocks.get(block_id) or {}).get("text") or "", "（整块清空）"))
            continue
        for field in ("text", "refs", "artifacts"):
            if field in given:
                now = ((blocks.get(block_id) or {}).get("value") or {}).get(field)
                found.append((f"{block_id}.{field}", json.dumps(now, ensure_ascii=False),
                              json.dumps(given[field], ensure_ascii=False)))
        for item in given.get("components") or []:
            existing = current.get((block_id, item.get("id")))
            now = existing["text"] if existing else "（新增）"
            found.append((f"{block_id}/{item.get('id')}", now, "（删除）" if item.get("removed") else item.get("text", "")))
    return found


# ------------------------------------------------------------------ 请求
def target(business: dict) -> dict:
    return {"object_id": business["object_id"], "revision_id": business["revision_id"],
            "expected_version": business["object_version"]}


def action_for(business: dict, gate: str) -> str:
    actions = ACTIONS.get(business["object_type"])
    if actions is None:
        fail(f"{business['object_type']} 不在这个脚本里：只支持 Mission 与周期目标")
    return actions[gate]


def contract_of(view: dict) -> str:
    """请求声明的契约版本：目标对象绑定的版本（读回的 protocol.contract_version），只认 0.2 与 0.3。"""
    version = (view.get("protocol") or {}).get("contract_version")
    if version not in CONTRACTS:
        fail(f"对象绑定的契约版本是 {version}：这个脚本只认 {'、'.join(CONTRACTS)}")
    return version


def commit_request(business: dict, patch: dict, refs: list[str], note: str, contract: str) -> dict:
    key = (f"{KEY_PREFIX}commit:{business['object_id']}:{business['revision_id']}:{business['object_version']}:"
           f"{digest(patch)}")
    content = {"text": note, **({"refs": refs} if refs else {})}
    return {"action_type": action_for(business, "commit"), "contract_version": contract, "target": target(business),
            "expected_versions": [], "idempotency_key": key, "reason": "门脚本：带候选承诺",
            "params": {"payload": patch, "content": content}}


def confirm_request(business: dict, outcome: str, note: str | None, contract: str) -> dict:
    key = (f"{KEY_PREFIX}confirm:{business['object_id']}:{business['revision_id']}:{business['object_version']}:"
           f"{outcome}")
    params = {"outcome": outcome, **({"content": {"text": note}} if note else {})}
    return {"action_type": action_for(business, "confirm"), "contract_version": contract, "target": target(business),
            "expected_versions": [], "idempotency_key": key, "reason": "门脚本：确认" + ("接受" if outcome == "accepted"
                                                                                        else "退回"),
            "params": params}


# ------------------------------------------------------------------ 服务与状态
def read_token(path: Path | None) -> str:
    if path is None:
        token = getpass.getpass("粘贴你本人的 world-02 凭证（不回显）：").strip()
    else:
        if not path.is_file():
            fail(f"找不到凭证文件 {path}")
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            fail(f"{path} 的权限太宽：凭证文件只能本人可读写（chmod 600）")
        token = path.read_text(encoding="utf-8").strip()
    if not token:
        fail("凭证是空的")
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


class Gate:
    def __init__(self, client, state_path: Path, ask=input, say=print):
        self.client, self.state_path, self.ask, self.say = client, state_path, ask, say
        self.state = (json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists()
                      else {"pending": {}, "receipts": {}, "sent": {}})
        self.state.setdefault("sent", {})

    def save(self) -> None:
        temporary = self.state_path.with_name(self.state_path.name + ".tmp")
        temporary.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.chmod(temporary, 0o600)
        os.replace(temporary, self.state_path)

    def get(self, path: str):
        status, value = self.client.call("GET", path)
        if status != 200:
            fail(f"读 {path}：{status} {json.dumps(value, ensure_ascii=False)[:300]}")
        return value

    def view(self, object_id: str) -> dict:
        return self.get(f"/v1/world/objects/{object_id}")

    def snapshot(self, object_id: str) -> dict | None:
        return self.get(f"/v1/world/objects/{object_id}/state")["snapshot"]

    def snapshot_candidate(self, object_id: str) -> tuple[dict | None, str | None]:
        """最新快照里的候选与它材料块的引用；没有快照或没有候选给 (None, None)。候选针对别的对象时照样返回，由调用者判。"""
        shot = self.snapshot(object_id)
        materials = next((block for block in (shot or {}).get("blocks", []) if block["id"] == MATERIALS), None)
        candidate = parse_candidate(((materials or {}).get("value") or {}).get("text"))
        if candidate is None:
            return None, None
        return candidate, f"{shot['ref']}#{MATERIALS}"

    def describe(self, view: dict) -> None:
        business, records = view["business"], view["records"]
        self.say(f"{business['type_display_name']}「{business['title']}」 第 {business['version']} 版"
                 f"（revision {business['revision_id']}，对象版本 {business['object_version']}）")
        self.say(f"  状态：{records['lifecycle']['display_name'] if records.get('lifecycle') else '—'}；"
                 f"正式内容：{business['formal']['effective_revision_id'] or '还没有'}")
        if business.get("round"):
            self.say(f"  进行中的一轮：{business['round']['display_name']}，开轮事件 {business['round']['opened_by_event_id']}")

    def show_rows(self, business: dict, patch: dict) -> None:
        for where, now, then in rows(business, patch):
            self.say(f"  · {where}\n      当前：{now}\n      候选：{then}")

    def show(self, object_id: str) -> dict | None:
        view = self.view(object_id)
        self.describe(view)
        if view["business"].get("round") and view["business"]["round"].get("candidate"):
            self.say("这一轮留存的候选（确认接受时写回）：")
            self.show_rows(view["business"], view["business"]["round"]["candidate"])
        candidate, ref = self.snapshot_candidate(object_id)
        if candidate is None:
            self.say("最新快照里没有候选。")
            return None
        if candidate["object_id"] != object_id:
            self.say(f"最新快照里的候选（{ref}）针对的是 {candidate['object_id']}，不是这个对象。")
            return candidate
        version = view["business"]["version"]
        stale = "" if candidate["version"] == version else f"，已过期：对象现在是第 {version} 版"
        self.say(f"最新快照的候选（{ref}）针对第 {candidate['version']} 版{stale}：")
        self.show_rows(view["business"], candidate["patch"])
        return candidate

    def submit(self, body: dict) -> dict:
        key = body["idempotency_key"]
        if key in self.state["receipts"]:
            return self.state["receipts"][key]
        pending = self.state["pending"].get(key)
        if pending is not None:
            status, receipt = self.client.call("POST", "/v1/actions", pending)
            if committed(status, receipt):
                return self.record(key, receipt, pending)
            if status >= 500:
                fail(f"重发上次中断的请求：服务端 {status}，稍后重跑（记下的请求留着）")
            self.say(f"上次中断的请求没有提交（{status}），重新 prepare。")
            del self.state["pending"][key]
            self.save()
        status, prepared = self.client.call("POST", "/v1/actions/prepare", body)
        if status != 200:
            fail(f"prepare 被拒：{status} {json.dumps(prepared, ensure_ascii=False)[:500]}")
        body = {**body, "expected_versions": prepared.get("expected_versions", [])}
        self.say(f"prepare 通过：{body['action_type']}（{body['contract_version']}），"
                 f"目标第 {body['target']['expected_version']} 号对象版本。")
        if self.ask("提交请输入 y，其他任意键放弃：").strip().lower() != "y":
            fail("没有提交")
        self.state["pending"][key] = body
        self.save()
        status, receipt = self.client.call("POST", "/v1/actions", body)
        if not committed(status, receipt):
            fail(f"提交被拒：{status} {json.dumps(receipt, ensure_ascii=False)[:500]}")
        return self.record(key, receipt, body)

    def record(self, key: str, receipt: dict, body: dict) -> dict:
        """记下回执与实际提交的请求体（不含凭证），本人可以凭它核对、或原样重发查重复。"""
        self.state["receipts"][key], self.state["sent"][key] = receipt, body
        self.state["pending"].pop(key, None)
        self.save()
        return receipt

    def report(self, receipt: dict, object_id: str) -> None:
        self.say(f"已提交：事件 {receipt['result']['event_id']}，回执 {receipt['receipt_id']}")
        self.describe(self.view(object_id))

    def commit(self, object_id: str, *, from_snapshot: bool, candidate_file: Path | None, note: str | None) -> dict:
        view = self.view(object_id)
        business = view["business"]
        action_for(business, "commit")
        contract = contract_of(view)
        candidate, ref = self.snapshot_candidate(object_id)
        if candidate is not None and candidate["object_id"] != object_id:
            if from_snapshot:
                fail(f"最新快照里的候选针对的是 {candidate['object_id']}，不是这个对象")
            candidate, ref = None, None
        if from_snapshot:
            if candidate is None:
                fail("最新快照里没有候选：用 --candidate-file 给补丁，或先让 Agent 写一条带候选的快照")
            if candidate["version"] != business["version"]:
                fail(f"候选针对第 {candidate['version']} 版，对象现在是第 {business['version']} 版：候选已过期，"
                     "让 Agent 按当前版本重新起草")
            patch, source = candidate["patch"], f"快照 {ref} 的候选"
        else:
            try:
                patch = json.loads(candidate_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                fail(f"读不了候选文件 {candidate_file}：{exc}")
            if not isinstance(patch, dict) or not patch:
                fail("候选文件必须是非空的合并补丁（JSON 对象）")
            source = f"文件 {candidate_file.name}" + (f"（据快照 {ref} 的候选修改）" if candidate else "")
        self.describe(view)
        self.say(f"要带的候选（来自{source}）：")
        self.show_rows(business, patch)
        body = commit_request(business, patch, [ref] if ref else [], note or f"带候选承诺，候选来自{source}", contract)
        receipt = self.submit(body)
        self.report(receipt, object_id)
        return receipt

    def confirm(self, object_id: str, *, outcome: str, note: str | None) -> dict:
        view = self.view(object_id)
        business = view["business"]
        action_for(business, "confirm")
        contract = contract_of(view)
        self.describe(view)
        if business.get("round") and business["round"].get("candidate"):
            self.say("这一轮留存的候选（接受即写回为新修订，退回则本轮作废）：")
            self.show_rows(business, business["round"]["candidate"])
        else:
            self.say("没有进行中的一轮：接受的是承诺时带的候选，承诺没带候选就是当前这一版。")
        receipt = self.submit(confirm_request(business, outcome, note, contract))
        self.report(receipt, object_id)
        return receipt


def committed(status: int, receipt) -> bool:
    return status in (200, 201) and isinstance(receipt, dict) and receipt.get("status") == "committed"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="world-02 门脚本：看候选、带候选承诺、确认接受或退回（#145）")
    parser.add_argument("base_url")
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--state", type=Path, default=Path("world-02-gate-state.json"))
    sub = parser.add_subparsers(dest="verb", required=True)
    sub.add_parser("show").add_argument("object_id")
    commit = sub.add_parser("commit")
    commit.add_argument("object_id")
    source = commit.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-snapshot", action="store_true")
    source.add_argument("--candidate-file", type=Path)
    commit.add_argument("--note")
    confirm = sub.add_parser("confirm")
    confirm.add_argument("object_id")
    outcome = confirm.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--accept", action="store_true")
    outcome.add_argument("--return", dest="returned", action="store_true")
    confirm.add_argument("--note")
    args = parser.parse_args(argv)
    try:
        gate = Gate(Client(args.base_url, read_token(args.token_file)), args.state)
        if args.verb == "show":
            gate.show(args.object_id)
        elif args.verb == "commit":
            gate.commit(args.object_id, from_snapshot=args.from_snapshot, candidate_file=args.candidate_file,
                        note=args.note)
        else:
            gate.confirm(args.object_id, outcome="accepted" if args.accept else "returned", note=args.note)
    except GateError as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
