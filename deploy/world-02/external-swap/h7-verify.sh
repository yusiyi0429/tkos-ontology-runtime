#!/bin/bash
# 外接版换版（或外接切换）之后的核对（只读，h6 之后）：由自带库时期的 h7-verify（world-swap-20261109.1）改出。
#   和自带库时期不同：只核三个应用容器（按 compose 标签，不认容器名）；库经备份身份只读读；入口函数清单取固定目录里现行的 db_admin.py。
#   做什么：
#   1 三个应用容器 healthy、跑的是 .env 给它的那一串且就是这一版（world-mcp 是 WORLD_MCP_IMAGE，API 镜像的另一个名字
#     tkos/world-ontology-mcp）、compose working_dir 是固定目录；docker ps 显示的名字对不上只提示；
#   2 迁移行数与 head、gov 表全部 ENABLE+FORCE RLS、h6 存下的 verify、入口函数（db_admin.py 的 APP_FUNCTIONS）应用身份能执行而 PUBLIC 不能；
#   3 h6 换前→换后快照的逐项差异（diffs.py）；swap 另比 h6 换前与本脚本的各 scope 读取；cutover 没有换前读取，
#     改核备份身份取的指纹在换前快照时等于 BASELINE_FINGERPRINT（h6 已核）、读取全部 200；
#   4 各 scope 探活（smoke.py --probe-only）；换版前就认证不了的凭证单列，不算失败；
#   5 whoami（第一个读取目录的 ops-verify）、openapi 版本与关键接口；5b 公司全局取材一次（冒烟 scope 的 ops-verify），
#     打印耗时（外接后每条语句多一次跨机往返，看它）。第 3 步的读取和这两步只用 ops-verify（ops_reader.py），不借别的主体的凭证；
#   6 使用采样；7 对外（经 Nginx）：授权服务元数据、/app/mcp 的受保护资源元数据与无令牌 401、登录页 200；
#     老入口 /mcp 2026-11-18 下线（A13）：它答 410，它的受保护资源元数据不再给（404 或 410）；
#     老命令行的自更新 11/20 停发：/v1/world/client 与 /v1/world/client/wheel 不带令牌也答 410（进程会答 401）。
#   会改什么：不写库（读取会更新所用凭证的使用采样 last_used_*，这是正常认证的副作用）；只在本目录写 after-*.json、writes-*.tsv。
#   成功标记：最后一行 VERIFY_OK（有已解释的差异时，上面会逐条列出「解释得了：…」，请人工过一眼）。失败：逐项打印 FAIL，
#     最后 VERIFY_FAILED（退出码 1），不中途停。凭证只从文件读、不打印；业务内容不打印。
# 用法（本机）：S "bash $H/h7-verify.sh" 2>&1 | tee "$P/h7-output.txt"
set -uo pipefail
# shellcheck source=lib.sh
. "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/lib.sh"
BASE=http://127.0.0.1:$API_PORT
fail=0
bad() { echo "FAIL $*"; fail=1; }

echo "== 1 容器"
docker ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.Names}} {{.Image}} {{.Status}}'
for svc in $RESIDENT; do
  c=$(cid "$svc"); want=$(service_ref "$svc" NEW)
  got="$(image_of "$c") $(health_of "$c")"
  [ -n "$c" ] && image_is "$c" "$want" && [ "$(health_of "$c")" = healthy ] || bad "容器 ${svc}：${got:-不存在}（应 $want healthy）"
  [ "$(env_ref "$svc")" = "$want" ] || bad ".env 给 $svc 的是 $(env_ref "$svc")，应是 $want"
  [ -z "$c" ] || [ "$(workdir_of "$c")" = "$APP" ] || bad "$svc 的 compose working_dir 不是 $APP"
  # 11/16 本人要 docker ps 看得出名字和版本：显示的应是 <仓库>:v<版本>-amd64。对不上只提示（服务不受影响）
  shown=$([ -z "$c" ] || docker ps -a --filter "id=$c" --format '{{.Image}}')
  [ -z "$c" ] || [ "$shown" = "${want%@*}" ] || echo "注意：$svc 在 docker ps 上显示 ${shown}，不是 ${want%@*}（服务不受影响；主机上同仓库已没有指向这个镜像的标签？）"
done
[ -z "$(docker ps -q --filter "label=com.docker.compose.project=$OLD_PROJECT")" ] || bad "旧项目 $OLD_PROJECT 有容器在跑"

echo "== 2 迁移、RLS、verify、入口函数权限"
m=$(ro -tA -F ' ' -c "SELECT count(*), max(name) FROM schema_migrations")
echo "migrations: $m"
[ "$m" = "$ROWS_AFTER $HEAD_AFTER" ] || bad "迁移"
r=$(ro -tA -F ' ' -c "SELECT count(*), count(*) FILTER (WHERE c.relrowsecurity AND c.relforcerowsecurity) FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relname LIKE 'gov_%'")
echo "gov 表 / ENABLE+FORCE RLS: ${r}（应 $FORCED_AFTER ${FORCED_AFTER}）"
[ "$r" = "$FORCED_AFTER $FORCED_AFTER" ] || bad "RLS"
verify=$(tail -n 1 "$HERE/db-admin-verify.json" 2>/dev/null)
echo "h6 存下的 verify: $verify"
python3 -c 'import json, sys; v = json.loads(sys.argv[1] or "{}"); sys.exit(0 if v.get("ok") is True and v.get("tables") == int(sys.argv[2])
    and v.get("governed_rls_forced") == int(sys.argv[3]) and v.get("app_role_unprivileged") is True else 1)' "$verify" "$TABLES_AFTER" "$FORCED_AFTER" \
  || bad "verify"
FUNCTIONS=$(python3 - "$APP/db_admin.py" <<'PY'
import ast, sys
tree = ast.parse(open(sys.argv[1], encoding="utf-8").read())
for node in tree.body:
    if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "APP_FUNCTIONS" for t in node.targets):
        print("\n".join(ast.literal_eval(node.value)))
PY
)
APPU=$(env_value POSTGRES_EXPECTED_ROLE_APP)
nf=0
while IFS= read -r fn; do
  [ -n "$fn" ] || continue
  present=$(ro -tA -v fn="public.$fn" <<'SQL'
SELECT to_regprocedure(:'fn') IS NOT NULL;
SQL
)
  [ "$present" = t ] || continue   # 旧迁移下还没有的函数，db_admin.py 也跳过
  g=$(ro -tA -F ' ' -v app="$APPU" -v fn="public.$fn" <<'SQL'
SELECT has_function_privilege(:'app', :'fn', 'EXECUTE'),
       NOT EXISTS (SELECT 1 FROM pg_proc p, aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a
                    WHERE p.oid = (:'fn')::regprocedure AND a.grantee = 0 AND a.privilege_type = 'EXECUTE');
SQL
)
  nf=$((nf + 1))
  [ "$g" = "t t" ] || bad "函数权限 $fn: $g"
done <<< "$FUNCTIONS"
echo "$nf 个入口函数：应用身份能执行、PUBLIC 不能（不对的已列出）"

echo "== 3 换前→换后快照、各 scope 的读取：逐项差异与解释"
DIFF_DIRS=""
if [ -n "${READ_DIRS:-}" ]; then
  # shellcheck disable=SC2086
  python3 "$HERE/reads.py" "$BASE" "$READ_ROOT" "$HERE" after $READ_DIRS || bad "读取（有对象或事件不是 200）"
  chmod 600 "$HERE"/after-*.json
  [ "$MODE" = swap ] && DIFF_DIRS=$READ_DIRS
fi
ro -tA -F "$TAB" -v t="$(cat "$HERE/t-before.txt")" -f - < "$HERE/writes-since.sql" > "$HERE/writes-snapshot.tsv" || fail=1
ro -tA -F "$TAB" -v t="$(cat "$HERE/t-reads.txt")" -f - < "$HERE/writes-since.sql" > "$HERE/writes-reads.tsv" || fail=1
chmod 600 "$HERE"/writes-*.tsv
# shellcheck disable=SC2086
python3 "$HERE/diffs.py" "$HERE" $DIFF_DIRS || bad "有解释不了的差异（见上面的 FAIL 解释不了）"
if [ "$MODE" = cutover ]; then
  echo "cutover：换前快照的逐表摘要按 fingerprint 公式合成 $(tables_sha "$HERE/tables-before.tsv" | cut -c1-16)…，BASELINE ${BASELINE_FINGERPRINT:0:16}…"
  [ "$(tables_sha "$HERE/tables-before.tsv")" = "$BASELINE_FINGERPRINT" ] || bad "换前快照与最后一次导出的指纹不同"
fi

echo "== 4 探活（凭证都能认证、scope 外 404；没有凭证文件的主体不探；换版前就认证不了的凭证单列，不算失败）"
for d in ${READ_DIRS:-}; do
  echo "-- $d"
  T=$(mktemp -d)
  chmod 700 "$T"
  python3 - "$READ_ROOT/$d" "$T" "$HERE/before-auth-$d.json" <<'EOF' || fail=1
import json, os, shutil, sys
out, tmp, before_path = sys.argv[1:4]
ids = json.load(open(os.path.join(out, "ids.json"), encoding="utf-8"))
before = json.load(open(before_path, encoding="utf-8"))["status"] if os.path.isfile(before_path) else None
missing = [k for k in ids["principals"] if not os.path.isfile(os.path.join(out, f"{k}.token"))]
expired = [k for k in ids["principals"] if k not in missing and before is not None and k in before and before[k] != 200]
keep = {k: v for k, v in ids["principals"].items() if k not in missing and k not in expired}
ids["principals"] = keep
with open(os.path.join(tmp, "ids.json"), "w", encoding="utf-8") as stream:
    json.dump(ids, stream, ensure_ascii=False)
for key in keep:
    shutil.copy2(os.path.join(out, f"{key}.token"), os.path.join(tmp, f"{key}.token"))
print(f"探 {len(keep)} 个主体；没有凭证文件、不探：{', '.join(missing) or '无'}")
print(f"换版前就认证不了、不探也不算失败：{', '.join(expired) or '无'}"
      + ("" if before is not None else "（没有 h6 记下的 before-auth 文件，全部按能认证来探）"))
EOF
  probe=$(python3 "$SRC/deploy/world-02/smoke.py" "$BASE" "$T" --probe-only 2>&1); rc=$?
  { grep '^FAIL' <<<"$probe"; tail -n 3 <<<"$probe"; } | awk '!seen[$0]++'
  [ "$rc" = 0 ] || fail=1
  rm -rf "$T"
done

echo "== 5 whoami、openapi"
first=${READ_DIRS%% *}
python3 - "$BASE" "$OPENAPI_VERSION" "${KEEP_PATHS:-}" "${first:+$READ_ROOT/$first}" "$HERE" <<'EOF' || fail=1
import json, sys, urllib.error, urllib.request
base, version, keep, out = sys.argv[1], sys.argv[2], sys.argv[3].split(), sys.argv[4]
sys.path.insert(0, sys.argv[5])
import ops_reader
def get(path):
    try:
        with urllib.request.urlopen(base + path, timeout=60) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""
a_status, a_body = get("/openapi.json")
api = json.loads(a_body) if a_status == 200 else {}
missing = [p for p in keep if p not in api.get("paths", {})]
result = {"openapi_version": (api.get("info") or {}).get("version"), "key_paths_missing": missing}
ok = result["openapi_version"] == version and not missing
if out:
    try:
        _, _, who = ops_reader.reader(base, out)       # 调 whoami，并核答出来的是 ops-verify 自己的只读凭证
    except ops_reader.Unavailable as exc:
        print(json.dumps({"ok": False, **result, "reader": ops_reader.KEY, "reason": str(exc)}, ensure_ascii=False))
        sys.exit(1)
    result.update(reader=ops_reader.KEY, whoami=200, whoami_has_usage="last_used_at" in (who.get("credential") or {}))
print(json.dumps({"ok": ok, **result}, ensure_ascii=False))
sys.exit(0 if ok else 1)
EOF

echo "== 5b 公司全局取材（冒烟 scope 的 ops-verify，只读；打印耗时）"
if [ -f "$READ_ROOT/out-smoke/ids.json" ]; then
  python3 - "$BASE" "$READ_ROOT/out-smoke" "$HERE" <<'EOF' || fail=1
import json, sys, time, urllib.error, urllib.request
base, out = sys.argv[1:3]
sys.path.insert(0, sys.argv[3])
import ops_reader
try:
    smoke_scope, token, _ = ops_reader.reader(base, out)   # 先核文件里是 ops-verify 自己的只读凭证，再取材
except ops_reader.Unavailable as exc:
    print(json.dumps({"ok": False, "reader": ops_reader.KEY, "reason": str(exc)}, ensure_ascii=False))
    sys.exit(1)
body = json.dumps({"question": "换版核对：列出本公司的对象与负责人", "object_limit": 5, "max_chars": 4000}).encode()
timings, status, result = [], 0, {}
for _ in range(3):
    request = urllib.request.Request(base + "/v1/world/company-context", data=body, method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            status, result = response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        status, result = exc.code, {}
    timings.append(round((time.monotonic() - started) * 1000))
scope = (result.get("scope") or {}).get("scope_id")
ok = status == 200 and result.get("interface_version") == "tkos.world-company-context/0.1" and scope == smoke_scope
print(json.dumps({"ok": ok, "reader": ops_reader.KEY, "status": status, "elapsed_ms": timings, "budget_ms": 1500,
                  "within_budget": max(timings) <= 1500, "scope_matches_smoke": scope == smoke_scope}, ensure_ascii=False))
sys.exit(0 if ok else 1)
EOF
else
  echo "没有 out-smoke：不做"
fi

echo "== 6 读过之后的使用采样"
s=$(ro -tA -F ' ' -c "SELECT count(*) FILTER (WHERE last_used_at IS NOT NULL), count(*) FILTER (WHERE last_used_client IS NOT NULL) FROM gov_credentials")
echo "记了使用时刻 / 记了客户端的凭证: $s"
if [ -n "${READ_DIRS:-}" ]; then set -- $s; [ "${1:-0}" -ge 1 ] || bad "读过之后没有任何使用采样"; fi

echo "== 7 对外：远程 MCP（/app/mcp；/mcp 已下线）与授权服务（经 Nginx）"
if [ -z "${PUBLIC_URL:-}" ]; then
  echo "PUBLIC_URL 留空：不做"
else
  python3 - "$PUBLIC_URL" <<'EOF' || fail=1
import json, sys, urllib.error, urllib.request
PUBLIC = sys.argv[1]
def call(method, path, body=None, headers=None):
    request = urllib.request.Request(PUBLIC + path, method=method, headers=headers or {},
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
s1, _, b1 = call("GET", "/.well-known/oauth-authorization-server")
meta = json.loads(b1 or b"{}") if s1 == 200 else {}
issuer = meta.get("issuer", "")
result = {"as_metadata": s1, "issuer_exact": issuer == PUBLIC}
ok = s1 == 200 and issuer == PUBLIC
s2, _, b2 = call("GET", "/.well-known/oauth-protected-resource/app/mcp")
resource = json.loads(b2 or b"{}") if s2 == 200 else {}
s3, h3, _ = call("POST", "/app/mcp", INIT, MCP_HEADERS)
pointer = (f'resource_metadata="{PUBLIC}/.well-known/oauth-protected-resource/app/mcp"'
           in ((h3.get("WWW-Authenticate") if h3 else None) or ""))
result["/app/mcp"] = {"resource_metadata": s2, "authorization_servers": resource.get("authorization_servers"),
                      "without_token": s3, "points_to_metadata": pointer}
ok = ok and s2 == 200 and resource.get("authorization_servers") == [PUBLIC] and s3 == 401 and pointer
s5, _, _ = call("POST", "/mcp", INIT, MCP_HEADERS)
s6, _, _ = call("GET", "/.well-known/oauth-protected-resource/mcp")
result["/mcp"] = {"retired": s5, "resource_metadata": s6}
ok = ok and s5 == 410 and s6 in (404, 410)
retired = {path: call("GET", path)[0] for path in ("/v1/world/client", "/v1/world/client/wheel")}
result["client_update"] = retired
ok = ok and set(retired.values()) == {410}
s4, _, _ = call("GET", "/oauth/login")
result["login_page"] = s4
ok = ok and s4 == 200
print(json.dumps({"ok": ok, **result}, ensure_ascii=False))
sys.exit(0 if ok else 1)
EOF
fi

[ "$fail" = 0 ] && echo VERIFY_OK || { echo VERIFY_FAILED; exit 1; }
