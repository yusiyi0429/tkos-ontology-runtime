"""换版套件读取各 scope 用的凭证：每个读取目录固定用只读 Agent ops-verify（显示名「world 运维核对（读取）」）。
reads.py、auth_probe.py、h7 第 5、5b 步都从这里取，不各自挑。这个目录给不出能用的 ops-verify 就报 Unavailable，
写明哪个目录、怎么补；不退回借用别的主体的凭证。凭证只从文件读，不打印、不写进输出。"""
import json
import os
import urllib.error
import urllib.request

# D2（本人 11/19 定）固定用这一个主体：借别的主体的凭证读，读取就都记在那个主体名下（11/12–11/19 生产上 caller:tianshu
# 的根节点大半是换版核对），P7 量的正是这种共用凭证。要换键名就改这里、走 PR，不放进 kit.env。
KEY = "ops-verify"
_ADD = ("照这个目录里 O1 的追加清单（principals-*.json）重跑 deploy/world-02/add-principals.sh"
        "（deploy/world-02/README.md 第 12 节；已加过的主体跳过，没有凭证文件的签一枚）")
_NO_BORROW = "套件不借用别的主体的凭证读取"


class Unavailable(Exception):
    """这个读取目录给不出能用的 ops-verify 凭证；str(exc) 写明目录（完整路径）和怎么补。"""


def _get(base, token, path):
    """带凭证 GET base + path：(状态码, 应答体)；不是 2xx 的不读应答体，连不上是 (0, b"")。"""
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError):
        return 0, b""


def status(base, token, path):
    """带凭证 GET base + path 的状态码；连不上是 0。"""
    return _get(base, token, path)[0]


def token(out):
    """(scope_id, 凭证)：只读 <out>/ids.json 和 <out>/ops-verify.token，不发请求。"""
    ids = json.load(open(os.path.join(out, "ids.json"), encoding="utf-8"))
    if (ids["principals"].get(KEY) or {}).get("type") != "agent":
        raise Unavailable(f"{out}：ids.json 里没有 Agent 主体 {KEY}。{_ADD}。{_NO_BORROW}。")
    path = os.path.join(out, f"{KEY}.token")
    if not os.path.exists(path):
        raise Unavailable(f"{out}：没有 {KEY}.token。{_ADD}。{_NO_BORROW}。")
    if not os.access(path, os.R_OK):
        raise Unavailable(f"{out}：{KEY}.token 读不了，先核属主与权限（跑套件的部署用户、0600）。{_NO_BORROW}。")
    value = open(path, encoding="utf-8").read().strip()
    if not value:
        raise Unavailable(f"{out}：{KEY}.token 是空的。先删掉这个空文件（控制面签发时不覆盖已有文件），再{_ADD}。{_NO_BORROW}。")
    return ids["scope_id"], value


def reader(base, out):
    """(scope_id, 凭证, whoami 的应答)：token(out)，再用它调一次 GET /v1/whoami，核答出来的主体是 ids.json 里的
    ops-verify、凭证是只读的；文件名对、里面却是别的主体的凭证（例如拷了天枢的过来），就和认证不了一样报 Unavailable。"""
    scope_id, value = token(out)
    principal_id = json.load(open(os.path.join(out, "ids.json"), encoding="utf-8"))["principals"][KEY]["principal_id"]
    issue = (f"签一枚新的只读凭证：tkos-governed-control issue-credential --scope-id {scope_id} --principal-id {principal_id}"
             f" --read-only --label {KEY} --expires-in-days 90 --token-file <新文件> --reason <为什么>"
             f"（deploy/world-02/credential-operations.md「签发与轮换」），再放到 {out}/{KEY}.token（部署用户、0600）")
    code, body = _get(base, value, "/v1/whoami")
    if code != 200:
        raise Unavailable(f"{out}：{KEY} 的凭证认证不了（GET /v1/whoami 答 HTTP {code}{'，即连不上 API' if code == 0 else ''}）。"
                          f"过期或吊销了就{issue}；rotate-credential 只认当前有效的凭证，这里用不上。{_NO_BORROW}。")
    who = json.loads(body)
    got = (who.get("principal") or {}).get("principal_id")
    level = (who.get("credential") or {}).get("access_level")
    wrong = ([f"whoami 答的主体是 {got}，不是 ids.json 里 {KEY} 的 {principal_id}"] if got != principal_id else []) + \
            ([f"凭证级别是 {level}，不是只读（read）"] if level != "read" else [])
    if wrong:
        raise Unavailable(f"{out}：{KEY}.token 不是 {KEY} 自己的只读凭证（{'；'.join(wrong)}）。{issue}。{_NO_BORROW}。")
    return scope_id, value, who
