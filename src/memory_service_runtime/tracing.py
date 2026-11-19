"""runtime-api 的追踪（A23）：有回执或失败的治理事务的请求、按规则抽中的读，各发一棵树（请求 → 事务 → 阶段）到 Langfuse，
默认关。请求节点记 HTTP 上来回的正文（插件那一路成功的只记字节数与指纹，11/19 定），事务节点记它要做什么、结局与
读写了哪些表（11/18 定）。

插件那一路由 world-mcp 记 trace（tkos_world_mcp.tracing）；Nexus、天枢直接调 HTTP 面，只能在这里记。几方靠请求编号对上：
调用方把自己的 trace id 当 X-Request-ID 带来，这里的树就落在同一个 trace id 下，不另起一条。world-mcp 另带 W3C traceparent
（父节点是它那条 tool observation，trace id 与 X-Request-ID 相同），这里的树挂在它下面当子节点，trace 名还是工具名。
traceparent 只该来自把 span 发进同一个 Langfuse 项目的调用方：父节点不在这个项目里的话，这条就成了没有根的子节点，
trace 列表里没有名字。所以代码只认两种都满足的（见 upstream）：trace id 就是这次的请求编号；调用方不是对照表里登记的
服务主体（Nexus、天枢的 trace 记在它们自己的项目里，打点方案第三节 C、第四节；它们的 HTTP 客户端开了 OTel 自动注入也会带
traceparent）。不认的照没有上游 span 的规则记。world-mcp 转发用的是用户自己的凭证，不在对照表里。

开关与凭证（API 容器里设）：
- TKOS_RUNTIME_API_TRACING=langfuse 才开；空着就关；别的值提示一句，照样关。和 world-mcp 的 TKOS_WORLD_MCP_TRACING
  各管各的。没开时不装中间件（不包 receive、不收正文）、不 import SDK，db._governed 调的 tracing.note 什么都不做、
  table_counts 一条都不查，请求的行为和日志与不开时一样。
- 地址、公钥、私钥文件、环境名沿用 world-mcp 那套：TKOS_LANGFUSE_BASE_URL、TKOS_LANGFUSE_PUBLIC_KEY、
  TKOS_LANGFUSE_SECRET_KEY_FILE（私钥只从文件读，不收环境变量）、TKOS_LANGFUSE_ENVIRONMENT（可选）。
- TKOS_RUNTIME_API_TRACING_CALLERS（可选）：服务主体的对照表，`<主体 id>=<名字>`，逗号分隔，例如
  `<Nexus 的主体 id>=nexus,<天枢的主体 id>=tianshu`。主体 id 是 UUID，名字只收小写字母、数字和 -；不合格的项不用，
  启动那一行记下不用了几项。
- TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE（可选）：读的抽样比例，0 到 1 的小数，空着是 0.02（1/50）；0 是只记空的、
  慢的，1 是读全记。不合格的（不是数、不在 0 到 1 之间）用 0.02，启动那一行记下。
- 缺一项、私钥文件读不了或是空的、没装 tracing extra、SDK 起不来：记一行 tracing_off，服务照常，不追踪。

记成什么（11/17 立项，A–E 按建议定）：一个记下的请求是一棵树，request_tree 先算出节点（Node），LangfuseSender 再照着开 span。
- 请求节点「方法 路由模板」，例如 POST /v1/actions：从进 TraceMiddleware 到响应发完。metadata 是请求编号、方法、路由模板、
  状态码、请求耗时（duration_ms）和事务数（transactions）；全是读的请求另带读的那组字段（见下）。答复 ≥400 的是 ERROR，
  另记答复的错误码：JSON 答复的 error.code，取不到记 HTTP_<状态码>，不记 message（进事务前被拒的、提交之后才出错的都落在这里）。
  input 是 {method, path, query, body}（实际路径、query、请求体），output 是 {status, body}（答复体），按路由分三档记
  （见下「正文」）。直调的、失败的都在这一层记全文；插件那一路成功的只记字节数与指纹（11/19 定），正文在 world-mcp 的
  工具节点上已有一份；转发跳（world-mcp）不记正文。
- 事务节点「事务 n · 回执|失败|写|读」，n 是请求里的先后，从 1 起：从开始借连接到事务结束。
  名字按先后判：失败的叫失败，出了回执的叫回执，都不是、表汇总里有 inserted/updated/deleted 的叫写（来源运行上报、来源
  导入里不出回执的那几步、工作台的保存一类，11/18 本人定），其余叫读；表汇总取不到（None）的分不出写没写，叫读。只改名字，
  记不记照旧（C5：写了库、没出回执的仍按读的规则判）。metadata 是那一行 governed_transaction 运行记录（scope、等连接、
  等锁、持锁耗时；出了回执的另有动作类型、回执 id、效果任务 id、是否重放）；
  失败的另记错误码（运行记录的 outcome）：请求失败了（status ≥400）是 ERROR，被路由接住、请求照样成功的是 WARNING（11/16 定）。
  请求成没成仍看请求节点的 status（C10），不看 level。取到了表汇总的另记 tables_read、tables_written（表名，排好序，按表筛用）。
  input 是这个事务要做的动作：有动作的（service.execute_action、prepare_action、证据上传经 db.record_intent 记下）是
  {action_type, object_id, expected_version, expected_versions}（有的才带），没有动作的（读，以及不出回执的写）是
  {entry: 路由模板, object_id: 路径参数里的}。output 是 {outcome: committed 或错误码, receipt_id, object_versions（回执里的 id 与版本）, tables: 表汇总}。
- 阶段节点：等连接（借连接的起止）；等 scope 栅栏锁（栅栏那条 FOR UPDATE 语句的起止，没走到栅栏的不出，语句没返回的
  （等锁超时一类）到事务结束，也就没有执行）；执行（拿到锁起，没走到栅栏的从拿到连接起，到事务结束）。没拿到连接的只有
  等连接。按需画（11/17 定的 F、G）：等连接、等 scope 栅栏锁都不到 STAGE_WAIT_MS（1 ms）的事务不画，Tree 停在事务节点，
  这几个数照旧在事务节点的 metadata 里；任一段到了就三段都画。没拿到连接的、等锁超时的照旧画。
- 一个请求多于 FOLD_OVER（20）个事务（来源导入）时只展开出回执的和失败的，其余的并成一个「另有 k 个读事务」，其中有写的
  叫「另有 k 个事务（写 w 个）」：起止取它们最早、最晚，metadata 是 k 和它们等连接、等锁、持锁耗时之和。阶段节点与这个合并节点没有 input、output。

正文（body_rule，11/18 定）：
- none：NO_BODY 里的（凭证领取、来源提醒的 OAuth 回调、whoami、health）与不在 /v1/ 下的（远程 MCP 的 OAuth 路由，ADR-0017；
  Clark 只读 façade）不记 query、不记正文，input 只有 {method, route}，output 只有 {status}。
- projection：来源与服务候选（PROJECTED 开头的路由）的 query 与请求体只记 source_log_arguments 的投影，答复体只记回执级
  投影（receipt：编号、状态、版本、时刻）；来源原文留在本机（World Capture 的原则）。路径里的编号照记。
- full：其余 /v1/ 下的记全文。正文是 JSON 的解析后记；不是 JSON 的、超过 MAX_COUNTED_BODY 没留的只记 {content_type, bytes}。
- 插件那一路（有上游工具节点，见「挂在哪」）答复状态 <400 的，projection、full 两档都只记字节数与指纹（11/19 定）：input 是
  {method, route, bytes, sha256_16}，output 是 {status, bytes, sha256_16}；bytes 是原始字节数，sha256_16 是原始字节 sha256
  的前 16 位十六进制（TraceMiddleware 逐片算，留没留正文都算），对得上工具节点上的那一份就够。正文在 world-mcp 的工具节点上
  已有一份（参数与交给 Agent 的返回），这里再记就是一条 trace 两三份（11/18 生产：取对象工具输出 50,828 B、下面的请求节点
  50,826 B）。none 照旧；失败的（≥400）、直调的照上面三档记全文。metadata、事务节点、阶段节点不变。
- 都先抹凭证（tkos_world_mcp.tracing.redacted，同 world-mcp 一份规则），再按 LIMIT_BYTES 截断（capped，input、output 各算
  一次，上限按 SDK 发出的 JSON（汉字转义）算；取上下文两条路由的 output 按 CONTEXT_LIMIT_BYTES，11/19 定），
  SDK 的 mask 再抹一遍（表汇总除外，见 _mask）。metadata 不记 message、detail。

表汇总（tables_since）：事务开头（设完超时）与事务体结束后（还在事务里，提交或回滚之前）各查一次 pg_stat_xact_user_tables，
相减，得 {read: {表: 扫描次数}, inserted、updated、deleted: {表: 行数}}，只有表名和数，不记参数。
- 选它而不是在游标上认 SQL：触发器带出的写（例如 gov_world_events 上的触发器写 gov_world_event_subjects，迁移 0061）、
  CTE 与函数里的读写只有它看得到、记得准。应用角色在 RLS 与 0018 的 restrictive policy 下读得到这个视图（11/18 实测）。
- 要取开头那一份：这个视图的数不是本事务独有的，同一连接上前几个事务的数没刷出去之前（PG 15+ 后端空闲约 10 秒才刷）还在
  里面；事务中途不刷，所以差值就是这个事务的。inserted 含 savepoint 回滚掉的插入，是「这个事务试着写的行」。
- 两次查询各包一个 savepoint、用自己的游标：出了错只回滚这一段、汇总记 None，外层事务照常；事务体里有语句失败（连接已是
  INERROR）的末尾不查，汇总记 None。不提交、不换连接，「一个事务、一个连接、中途不 commit」不变。开了追踪时每个事务多
  2 条 SELECT 与 2 对 SAVEPOINT/RELEASE。

时间点：db 那边只记 time.perf_counter（单调钟，跨线程一致，同步路由在线程池里跑也对得上），经 note 交来，不进运行记录那一行；
等连接从事务入口按 pool_wait_ms 推回。TraceMiddleware 进门时取一对锚点（time.time_ns()、perf_counter），所有时间点按它折成
墙钟纳秒，所以节点的宽度与 metadata 里的毫秒数一致。

记哪些请求（C5，11/17 没变）：
- 有出了回执（db.record_action 记下的，含重放）或失败（运行记录的 outcome 不是 committed）的事务的，都记，请求里的读事务
  也挂在下面。没拿到连接的（池满的 SERVICE_BUSY、库连不上的 EVIDENCE_UNAVAILABLE）没有事务、没有运行记录，db.transaction
  另交来一行（只有错误码和等连接耗时），也算失败的事务。
- 进事务之前就被拒的（没有运行记录），只在请求带了 Bearer 凭证（credentialed）、答复在 PRE_TRANSACTION 里时记，只有请求
  节点（11/16 定）：422（请求体不合 schema、strict_query、事务前的命令校验；FastAPI 默认形状没有 error.code 的记 HTTP_422）、
  413、来源权限的 403 SOURCE_PERMISSION_MISSING。不知道是谁：没有 user、tag。缺头的 401 多是扫描，不记。
- 成功的（状态 <400）GET /v1/whoami 一律不记（11/19 定）：远程 /app/mcp 每个 HTTP 请求都先用调用者的凭证问它一次，它不在
  工具 trace 下面，记下来每次都是一条独立的根，比工具调用还多。次数照旧在运行记录的 http_request 行里。失败的（凭证不过的
  401、栅栏等锁超时的 503 一类）照上面的规则记，探坏凭证、排障要看。直调的接入方自己调 whoami 成功的也不记：首跑看的是第一次
  有效写入，不看 whoami（推断，见 D1 需求）。
- 读：请求里的事务都是成功又没出回执的（读、prepare、取上下文落包，以及工作台不出回执的保存一类），算一次读。返回为空的、
  超过耗时阈值的全记，取上下文两条路由（CONTEXT_ROUTES）全记（11/16 定），其余按请求编号抽样。读的那组字段（returned、
  empty、slow、budget_ms、sampled、sample_rate）记在请求节点上；取上下文的另记 context_facts 取的编号和数（上下文包 id、
  六问答没答、用掉的字数和上限），metadata 里不放正文。事务都提交了、答复却是 4xx、5xx 的（提交之后才出错，例如事务外的 404、
  没接住的异常）不管抽没抽中都记。
  - 直调的（没有上游工具节点）、成功的读另记返回了哪些对象与事件（read_content，11/19 定）：read_refs、read_event_ids，
    字段名与判据同 world-mcp 工具节点上的（只以引用形式出现的不算），两路能一起查；各最多 READ_IDS（50）个，超出的另记
    read_refs_truncated、read_event_ids_truncated。答复没留、不是 JSON 对象的不记。插件那一路工具节点上已有，不重复记。
  - 返回条数（returned）：2xx 的 JSON 答复（不超过 1 MiB），顶层的 items（各列表端点）、events（取事件）、children
    （取子对象）是数组就取它的长度；顶层有 snapshot 的（取状态）有快照为 1、null 为 0。别的（取对象、取上下文、名册等）
    为 null，不算空。0 就是返回为空。
  - 慢：请求耗时超过阈值，阈值同 world-mcp 的 latency_ok（tkos_world_mcp.tracing.BUDGET_MS）：取上下文（READ_BUDGET_MS
    里 CONTEXT_ROUTES 那两条路由）8 秒，其余读 3 秒。
  - 抽样：请求编号的 SHA-256 前 8 字节折成 [0, 1) 里的数，小于比例就抽中；同一个编号的读要么都抽中要么都不（调用方一次
    流程的几次读用同一个编号，就整条 trace 一起留）。空的、慢的不管抽没抽中都记，metadata 的 sampled 照实写：按
    sampled 筛出来的是不偏的样本，看空读率、耗时分布用它，条数除以 sample_rate 约等于读的总数。

挂在哪、记成谁：
- 有上游 span（请求带了一个合格的 traceparent，见 parent_of，且 upstream 认它）：请求节点的父节点取它，开在 OTel 的远端父
  上下文里，不标 AS_ROOT（SDK 5.2.0 经 trace_context 开的一律标成 trace 的开头，Langfuse 就拿这条的名字当 trace 名，
  A23 问题 a）。上游的采样位不看，回执和失败照样记；baggage 头一律不收，调用方改不了这里的 tags、user、trace 名。
- 认证之前就失败的（401、没拿到连接的 503）不知道调用方是谁，traceparent 只按 trace id 判认不认。
- 没有上游 span（没带、带了不止一个、不合格的、trace id 不是请求编号的、对照表里的服务主体带来的 traceparent 都算没有）：
  请求编号（observability.REQUEST_ID：收下的
  X-Request-ID，或中间件自己生成的 32 位十六进制）是 32 位小写十六进制就直接当 trace id，否则用
  Langfuse.create_trace_id(seed=请求编号)，请求节点就是 trace 的开头（照 SDK 的做法：本进程的随机父节点，标 AS_ROOT）。
  全零的不算（OTel 认它无效，span 会落进随机的新 trace）。
- user 是 <scope>/<主体>（同 world-mcp），取请求里第一个认证过的事务；tags 只有 caller:<名字>：对照表里的 Agent 主体用表里的
  名字，其余 Agent 是 agent，人一律是 human（不写人名，对照表也不改人的）；认证没过、不知道是谁的不打 tag、不记 user。
  两样经 propagate_attributes 设在树上每个节点。
- 直调的（没有上游 span）请求节点另记 client（11/19 定）：User-Agent（observability.USER_AGENT，只留可打印字符），截到
  CLIENT_CHARS（120）字，没有的不带；只上请求节点，不进 tags。插件那一路的不带：world-mcp 的工具节点上已有 client:<名字>。
- 直调的根请求节点另记 principal_name（11/19 本人定，方案 A）：同 user 取的那个事务的主体显示名（db.authenticate 在读主体
  那一步顺带带出，不另开查询；Agent 主体照记，例如「某人的 Claude Code」）。user 照旧是 <scope>/<主体 id>，名字只在 metadata
  里，不进 tags。插件那一路请求节点不是根，不记（名字在 world-mcp 的工具根节点上）；认证没过、不知道是谁的不记。用途约定：
  看是谁在用、排障时认人，不用来按人考核。
- 不打分数：tool_ok、latency_ok 只由 world-mcp 打，插件那一路一条 trace 只有一份分数。
- 发送：SDK 5.2.0 的 start_observation 不收开始时间，所以每个节点走它底下的 OTel tracer 开、设起止，再包成 SDK 公开的
  LangfuseSpan；先开父、再开子，子先结束、父最后结束（见 LangfuseSender）。

不影响请求：交给 SDK 的都在响应发完之后，这里出什么错都只记一行 tracing_skipped（stderr，整个进程只这一次），不往外抛；
OTel 发送失败的那几行（Langfuse 连不上时每批各一两行，只有地址与端口，见 _SEND_FAILED）也并进这一次，之后不再出 stderr。
只有追踪本身的失败（建 span 出错、发送失败）占这一次；SDK 与 OTel 的其他日志照常交给根 logger，不占。
SDK 在后台线程批量发（OTLP 到 /api/public/otel/v1/traces，默认 5 秒一批），发不出去只丢 span。app 关闭时（lifespan 收尾，
install 装的）调 SDK 的 shutdown 发完缓冲：不能靠 SDK 自己登记的 atexit，uvicorn 收到 SIGTERM、正常关闭之后会把信号再抛一次，
进程按信号退出，atexit 不跑，关进程前几秒的 span 就丢了（A23 验收 11/13 实测）。Langfuse 挂住时发完缓冲可能超过
docker stop 的 10 秒，被强杀的只丢 span。用自己的 TracerProvider，不接管进程全局的那个；它的 resource 里 service.name 是
runtime-api（11/19 定；以前没设，节点上是 unknown_service:python），部署里显式给了 OTEL_SERVICE_NAME 的照它的
（tkos_world_mcp.tracing.tracer_provider，同 world-mcp 一份）。
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
from importlib import metadata as package_metadata
import json
import logging
import os
from pathlib import Path
import random
import re
import threading
import time
from typing import Any, Callable, Mapping
from urllib.parse import parse_qsl
from uuid import UUID

from psycopg.rows import tuple_row
from psycopg.pq import TransactionStatus

from memory_service_runtime import observability
from tkos_world_mcp.read_content import COMPONENT, REF, _content
from tkos_world_mcp.source_logging import SOURCE_TOOL_PREFIX, source_log_arguments
from tkos_world_mcp.tracing import CONTEXT_LIMIT_BYTES, LIMIT_BYTES, capped, query_of, receipt, redacted, tracer_provider

MODE, CALLERS = "TKOS_RUNTIME_API_TRACING", "TKOS_RUNTIME_API_TRACING_CALLERS"
READ_SAMPLE_RATE, DEFAULT_READ_SAMPLE_RATE = "TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE", 0.02
# 慢读的阈值（毫秒），同 world-mcp 的 latency_ok 预算（tkos_world_mcp.tracing.BUDGET_MS 的 context、read）；
# 取上下文是 world-mcp 的 CONTEXT_TOOLS 转发到的两条路由。
READ_BUDGET_MS = {"context": 8000, "read": 3000}
OBJECT_CONTEXT, COMPANY_CONTEXT = "/v1/world/objects/{object_id}/context", "/v1/world/company-context"
CONTEXT_ROUTES = frozenset({OBJECT_CONTEXT, COMPANY_CONTEXT})
# 进事务前就被拒、带了 Authorization 头的请求记一条失败（待定 1）：状态码 → 只记哪些错误码，None 是都记。
# 缺头的 401（多是扫描）、别的状态码不记。
PRE_TRANSACTION: dict[int, frozenset[str] | None] = {413: None, 422: None,
                                                     403: frozenset({"SOURCE_PERMISSION_MISSING"})}
# 「带了凭证」只认治理面收的 Bearer 头（routes.bearer 的形状），只在 /v1/ 下、不在这几条不进治理事务的路由上（C1）；
# Clark 只读 façade 的 Basic 认证、/healthz、/api/v1/*、/oauth/* 都在外面。
UNTRACED = frozenset({"/v1/health", "/v1/credentials/claim", "/v1/world-app/source-notifications/oauth/callback"})
# 留下来数返回条数、记进 input、output 的正文：只留这么大以内的（取上下文两条路由的答复不设上限，要从里面取编号和数）；
# 答复只留 JSON 的。顶层这几个键是数组就是条数（列表端点、取事件、取子对象），snapshot 另算。
MAX_COUNTED_BODY = 1 << 20
COUNTED = ("items", "events", "children")
# 直调读的请求节点上返回了哪些对象、事件（read_content）：各最多这么多个，超出的另记 *_truncated（11/19 定）。
READ_IDS = 50
# 直调的请求节点记的客户端（User-Agent，observability.USER_AGENT）最多这么多字（11/19 定）。
CLIENT_CHARS = 120
BASE_URL, PUBLIC_KEY, SECRET_KEY_FILE = "TKOS_LANGFUSE_BASE_URL", "TKOS_LANGFUSE_PUBLIC_KEY", "TKOS_LANGFUSE_SECRET_KEY_FILE"
ENVIRONMENT = "TKOS_LANGFUSE_ENVIRONMENT"
SDK_LOGGERS = ("langfuse", "opentelemetry")
_TRACE_ID = re.compile(r"(?!0{32}\Z)[0-9a-f]{32}\Z")  # 全零的 OTel 认作无效
# OTel 的 OTLP 导出器与批处理器报发送失败的那几行（重试、放弃、丢批、编码失败、导出抛错、队列满）；别的日志不算。
_SEND_FAILED = re.compile(r"(?i)^(failed to (export|encode)|transient error|dropping span batch|exception while exporting|"
                          r"queue full)")
_NAME = re.compile(r"[a-z0-9-]{1,40}\Z")
_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")  # 治理面答复的错误码（errors.py 登记的那种）
_QUESTION = re.compile(r"[a-z_]{1,32}")  # 取上下文 coverage 的键（why、what、who、now、happened、basis）
# W3C traceparent：版本-trace id-父 span id-标志位，只认小写十六进制。版本 ff、全零的 id 不合格；版本 00 正好四段，
# 更高的版本按规范只取前四段，后面还可以有。
_TRACEPARENT = re.compile(r"(?!ff)([0-9a-f]{2})-(?!0{32})([0-9a-f]{32})-(?!0{16})([0-9a-f]{16})-[0-9a-f]{2}(-.*)?")
# SDK 认的「上游已认领这条 trace」的 baggage 键（langfuse 5.2.0 _client/propagation.py 的 LANGFUSE_TRACE_ID_BAGGAGE_KEY）。
# 不放它，SDK 见本进程里没有父节点，会把挂在远端父节点下的 span 标成本进程的根（is_app_root），Langfuse 照样当 trace 的开头。
_CLAIM = "langfuse_trace_id"
# 一个请求多于这么多个事务（来源导入）时，只展开出回执的和失败的，其余的读并成一个节点（11/17 定的 B）。
FOLD_OVER = 20
WAIT_CONNECTION, WAIT_FENCE, EXECUTE = "等连接", "等 scope 栅栏锁", "执行"
# 阶段节点按需画（11/17 定的 F、G）：等连接、等 scope 栅栏锁都不到这么多毫秒的事务不画三段，任一段到了就三段都画。
STAGE_WAIT_MS = 1
# 认凭证的 whoami：成功的不记（远程 MCP 每个 HTTP 请求都用它认一次凭证，11/19 定），失败的照旧记。
WHOAMI = "/v1/whoami"
# 请求节点按路由记正文（11/18 定，body_rule）：NO_BODY 里的与不在 /v1/ 下的（远程 MCP 的 OAuth 路由、Clark 只读 façade）
# 只记方法、路由模板与状态码；PROJECTED 开头的（来源与服务候选）只记编号投影；其余 /v1/ 下的记全文。
NO_BODY = frozenset({"/v1/credentials/claim", "/v1/world-app/source-notifications/oauth/callback", WHOAMI,
                     "/v1/health"})
PROJECTED = ("/v1/world-app/sources", "/v1/world-app/source-", "/v1/world-app/service-candidates", "/v1/world-service/")
# 事务的表汇总（table_counts）：本后端每张表的扫描次数与插入、更新、删除行数。idx_scan 在没有索引的表上是 NULL。
_TABLE_COUNTS = ("SELECT relid, relname, seq_scan + COALESCE(idx_scan, 0), n_tup_ins, n_tup_upd, n_tup_del"
                 " FROM pg_stat_xact_user_tables")
TABLE_KINDS = ("read", "inserted", "updated", "deleted")
Counts = dict[int, tuple[str, int, int, int, int]]  # {relid: (表名, 扫描, 插入, 更新, 删除)}

# 本请求的运行记录：TraceMiddleware 在请求开始时放一个空列表，db._governed 每个事务结束时、db.transaction 没拿到连接时
# 经 note 放进来；没开追踪（没装中间件）时为 None，note 什么都不做。列表跨线程共享（同步路由在线程池里跑，拿到的是同一个对象）。
NOTED: ContextVar[list[dict[str, Any]] | None] = ContextVar("tkos_traced_transactions", default=None)


@dataclass(frozen=True)
class Marks:
    """一个事务的时间点，都是 time.perf_counter 的秒（单调钟，跨线程一致）：pool 是借连接的起止；fence 是 scope 栅栏那条
    语句的起止，没走到栅栏为 None，语句没返回（等锁超时一类）的止为 None；end 是事务结束，没拿到连接为 None。"""
    pool: tuple[float, float]
    fence: tuple[float, float | None] | None = None
    end: float | None = None


@dataclass(frozen=True)
class Node:
    """树上的一个节点，发成一条 span。start、end 是墙钟纳秒（同一对锚点折算，宽度与 metadata 里的毫秒数一致）；metadata、
    level、status_message、input、output 原样交给 SDK（input、output 只有请求节点与事务节点有）；children 按开始先后。"""
    name: str
    start: int
    end: int
    metadata: Mapping[str, Any] | None = None
    level: str | None = None
    status_message: str | None = None
    children: tuple[Node, ...] = ()
    input: Any = None
    output: Any = None


@dataclass(frozen=True)
class Exchange:
    """一个请求在 HTTP 上的来回（TraceMiddleware 收下的，正文只留引用）：path 是实际路径，query 是原始 query string，
    path_params 是路由解出的路径参数；request、answer 是请求体与答复体，没留的为 None（超过 MAX_COUNTED_BODY 的、答复
    不是 JSON 的），*_bytes 是正文的字节数，*_type 是 content-type，*_sha256_16 是收到、发出的全部字节（留没留都算）
    sha256 的前 16 位十六进制。"""
    path: str
    query: bytes = b""
    path_params: Mapping[str, Any] = field(default_factory=dict)
    request: bytes | None = None
    request_bytes: int = 0
    request_type: str = ""
    answer: bytes | None = None
    answer_bytes: int = 0
    answer_type: str = ""
    request_sha256_16: str | None = None
    answer_sha256_16: str | None = None


@dataclass(frozen=True)
class Trace:
    """一棵要发的树和它挂在哪：trace_id 是所在的 trace；parent 是认了的上游 span id，None 是这棵树当 trace 的开头；
    user_id、tags 交给 propagate_attributes，树上每个节点都带。"""
    root: Node
    trace_id: str
    parent: str | None
    user_id: str | None
    tags: list[str] | None


def note(line: Mapping[str, Any], ctx: Any, *, pool: tuple[float, float],
         fence: tuple[float, float | None] | None = None, end: float | None = None,
         intent: Mapping[str, Any] | None = None, versions: list[dict[str, Any]] | None = None,
         tables: Mapping[str, Mapping[str, int]] | None = None) -> None:
    """db._governed 每个事务结束时调：line 是那一行 governed_transaction 运行记录，ctx 是认证出的 AuthContext（没过为 None，
    主体、显示名都从它取），pool、fence、end 是这个事务的时间点（见 Marks）；intent 是这个事务要做的动作（db.record_intent，读为 None），versions
    是提交了的回执里的对象版本，tables 是表汇总（tables_since，没取到为 None）。这三样只进树，不进运行记录那一行。
    db.transaction 没拿到连接时也调，line 只有错误码和等连接耗时，时间点只有 pool。开了追踪的请求里留到请求结束时，由
    TraceMiddleware 算成树；没开时什么都不做。"""
    noted = NOTED.get()
    if noted is None:
        return
    noted.append({"line": dict(line), "principal_type": getattr(ctx, "principal_type", None),
                  "principal_id": getattr(ctx, "principal_id", None),
                  "principal_name": getattr(ctx, "display_name", None), "marks": Marks(pool, fence, end),
                  "intent": intent, "versions": versions, "tables": tables})


def table_counts(conn: Any) -> Counts | None:
    """开了追踪的请求里，取本后端此刻的表计数（Counts）；没开追踪、连接已出错（INERROR，
    事务体里有语句失败）、查不了的为 None，一条都不多查。查询包在 savepoint 里、用自己的游标：出了错只回滚这一段，外层
    事务照常，连接的 row_factory 不动；追踪的错不变成请求的错。"""
    if NOTED.get() is None:
        return None
    try:
        if conn.info.transaction_status == TransactionStatus.INERROR:
            return None
        with conn.transaction(), conn.cursor(row_factory=tuple_row) as cursor:
            rows = cursor.execute(_TABLE_COUNTS).fetchall()
    except Exception:  # noqa: BLE001 追踪的任何错都不能变成请求的错
        return None
    return {row[0]: (row[1], *row[2:]) for row in rows}


def tables_since(conn: Any, before: Counts | None) -> dict[str, dict[str, int]] | None:
    """事务末再取一次 table_counts，减去事务开头那一份（before）：{read: {表: 扫描次数}, inserted、updated、deleted: {表:
    行数}}，表名排好序，为 0 的表、空的类不出。before 或这一次为 None 的为 None。"""
    after = None if before is None else table_counts(conn)
    if before is None or after is None:
        return None
    summary: dict[str, dict[str, int]] = {}
    for relid, (name, *counts) in sorted(after.items(), key=lambda item: item[1][0]):
        _, *was = before.get(relid, (name, 0, 0, 0, 0))
        for kind, now, then in zip(TABLE_KINDS, counts, was):
            if now != then:
                bucket = summary.setdefault(kind, {})
                bucket[name] = bucket.get(name, 0) + now - then
    return {kind: summary[kind] for kind in TABLE_KINDS if kind in summary}


def recorded(line: Mapping[str, Any]) -> bool:
    """有这样一行的请求必记：出了回执的、失败的。别的（成功又没出回执的）只在整个请求都是这样时算一次读，按 read 判。"""
    return line.get("outcome") != "committed" or bool(line.get("receipt_id"))


def sample_rate(text: str) -> tuple[float, bool]:
    """TKOS_RUNTIME_API_TRACING_READ_SAMPLE_RATE 的值：0 到 1 的小数，空着用默认；交回比例和给的值是否不合格（不合格也用默认）。"""
    if not text.strip():
        return DEFAULT_READ_SAMPLE_RATE, False
    try:
        rate = float(text)
    except ValueError:
        return DEFAULT_READ_SAMPLE_RATE, True
    return (rate, False) if 0 <= rate <= 1 else (DEFAULT_READ_SAMPLE_RATE, True)  # NaN 也不在这里面


def sampled(request_id: str | None, rate: float) -> bool:
    """按请求编号抽样：SHA-256 前 8 字节折成 [0, 1) 里的数，小于比例就抽中；同一个编号结果总一样。没有编号时随机抽。"""
    if not request_id:
        return random.random() < rate
    return int.from_bytes(hashlib.sha256(request_id.encode("utf-8")).digest()[:8], "big") / 2 ** 64 < rate


def returned(status: int, body: bytes | None) -> int | None:
    """读的返回条数：2xx 的 JSON 对象，顶层 COUNTED 里第一个是数组的取长度，顶层有 snapshot 的有快照为 1、null 为 0；
    别的、数不了的（没留正文、不是 JSON）为 None，不算空。"""
    if body is None or not 200 <= status < 300:
        return None
    try:
        answer = json.loads(body)
    except ValueError:
        return None
    if not isinstance(answer, dict):
        return None
    for key in COUNTED:
        if isinstance(answer.get(key), list):
            return len(answer[key])
    if "snapshot" in answer:
        return 0 if answer["snapshot"] is None else 1
    return None


def error_code(status: int, body: bytes | None) -> str:
    """事务都提交了、答复却是 4xx、5xx 的错误码：JSON 答复的 error.code，取不到（不是 JSON、没接住的异常）记 HTTP_<状态码>。"""
    try:
        code = json.loads(body)["error"]["code"] if body is not None else None
    except (ValueError, LookupError, TypeError):
        code = None
    return code if isinstance(code, str) and _CODE.fullmatch(code) else f"HTTP_{status}"


def refused(status: int, body: bytes | None) -> bool:
    """没进事务（noted 为空）、带了 Bearer 凭证的请求记不记：答复在 PRE_TRANSACTION 里的记（只有请求节点，没有身份），
    错误码同 error_code。"""
    if status not in PRE_TRANSACTION:
        return False
    codes = PRE_TRANSACTION[status]
    return codes is None or error_code(status, body) in codes


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def context_facts(route: str, body: bytes | None) -> dict[str, Any]:
    """取上下文两条路由答复里的编号和数（待定 7，对齐插件 TOOL output 的 context_pack_id、coverage、budget）：按对象取的
    有上下文包 id、六问各答没答（coverage，{问: bool}）、用掉的字数和上限；公司全局取材只有字数和上限。问题、依据、
    缺口说明、正文都不取。不是这两条路由、数不了的（没留正文、不是 JSON）为 {}，形状不对的那一项不写。"""
    if route not in CONTEXT_ROUTES or body is None:
        return {}
    try:
        answer = json.loads(body)
    except ValueError:
        return {}
    if not isinstance(answer, dict):
        return {}
    facts: dict[str, Any] = {}
    if route == COMPANY_CONTEXT:
        budget, used = answer.get("context_pack"), "chars"
    else:
        budget, used = answer.get("budget"), "used_chars"
        try:
            facts["context_pack_id"] = str(UUID(answer.get("context_pack_id")))
        except (TypeError, ValueError, AttributeError):
            pass
        coverage = answer.get("coverage")
        if isinstance(coverage, dict):
            answered = {name: item["answered"] for name, item in coverage.items()
                        if _QUESTION.fullmatch(name) and isinstance(item, dict) and isinstance(item.get("answered"), bool)}
            if answered:
                facts["coverage"] = answered
    if isinstance(budget, dict):
        for key, given in (("used_chars", used), ("max_chars", "max_chars")):
            if _count(budget.get(given)) is not None:
                facts[key] = budget[given]
    return facts


def read_content(route: str, body: bytes | None) -> dict[str, Any]:
    """直调读返回了哪些对象与事件（11/19 定）：read_refs、read_event_ids，字段名与判据同 world-mcp 工具节点上的（world-mcp
    运行日志的 _content，0.2、0.3 的引用形式），两路一起查。取上下文两条路由只看上下文包（同 RunLog.write：检索计划记的是
    裁掉与钉定的出处，不是交出去的内容），其余看整个答复。两组排好序各取前 READ_IDS 个，超出的另记 read_refs_truncated、
    read_event_ids_truncated 为 True（没超不带）。没留正文、不是 JSON、不是对象的为 {}。"""
    if body is None:
        return {}
    try:
        answer = json.loads(body)
    except ValueError:
        return {}
    if not isinstance(answer, dict):
        return {}
    pack = answer.get("context_pack") if route in CONTEXT_ROUTES else None
    refs, events = _content(pack if isinstance(pack, dict) and pack else answer, REF, COMPONENT)
    found: dict[str, Any] = {}
    for key, ids in (("read_refs", refs), ("read_event_ids", events)):
        ordered = sorted(ids)
        found[key] = ordered[:READ_IDS]
        if len(ordered) > READ_IDS:
            found[f"{key}_truncated"] = True
    return found


def read(*, route: str, status: int, duration_ms: float, body: bytes | None, request_id: str | None,
         rate: float) -> dict[str, Any] | None:
    """一次读（请求里的事务都是成功又没出回执的）记不记：答复是 4xx、5xx 的（提交之后才出错）记，取上下文两条路由全记
    （另带 context_facts），其余空的、慢的、抽中的记，交回请求节点上读的那组字段；都不是交回 None。
    sampled 总按请求编号照实写，全记的取上下文也不改它，按 sampled 筛出来的还是不偏的样本。"""
    count = returned(status, body)
    context = route in CONTEXT_ROUTES
    budget = READ_BUDGET_MS["context" if context else "read"]
    facts = {"returned": count, "empty": count == 0, "slow": duration_ms > budget, "budget_ms": budget,
             "sampled": sampled(request_id, rate), "sample_rate": rate}
    failed = status >= 400
    if not (failed or context or facts["empty"] or facts["slow"] or facts["sampled"]):
        return None
    if not failed:
        facts.update(context_facts(route, body))
    return facts


def body_rule(route: str) -> str:
    """这条路由的正文怎么记（见 NO_BODY、PROJECTED）：none 不记 query 与正文，projection 只记编号投影，full 记全文。"""
    if route in NO_BODY or not route.startswith("/v1/"):
        return "none"
    return "projection" if route.startswith(PROJECTED) else "full"


def _body(raw: bytes | None, size: int, kind: str, shown: Callable[[Any], Any]) -> Any:
    """一段正文记成什么：留下了、是 JSON 的，解析后交给 shown（原样或投影）；没留的、不是 JSON 的只记 content_type 与
    字节数，不记字节。"""
    if raw is not None:
        try:
            return shown(json.loads(raw))
        except ValueError:
            pass
    return {"content_type": kind, "bytes": size}


def _same(value: Any) -> Any:
    return value


def _projected(value: Any) -> dict[str, Any]:
    return source_log_arguments(SOURCE_TOOL_PREFIX, value)


def exchange_input(method: str, route: str, http: Exchange, fingerprinted: bool) -> dict[str, Any]:
    """请求节点的 input，按 body_rule：none 是 {method, route}；fingerprinted（插件那一路成功的，见 request_tree）的是
    {method, route, bytes, sha256_16}；其余是 {method, path, query, body}（实际路径；没有 query、没有请求体的不带那个键），
    projection 的 query 与请求体只记 source_log_arguments 的投影。抹过凭证，按 LIMIT_BYTES 截断。"""
    rule = body_rule(route)
    if rule == "none":
        return {"method": method, "route": route}
    if fingerprinted:
        return {"method": method, "route": route, "bytes": http.request_bytes, "sha256_16": http.request_sha256_16}
    shown = _projected if rule == "projection" else _same
    given: dict[str, Any] = {"method": method, "path": http.path}
    query = shown(query_of(parse_qsl(http.query.decode("latin-1"), keep_blank_values=True)))
    if query:
        given["query"] = query
    if http.request_bytes:
        given["body"] = _body(http.request, http.request_bytes, http.request_type, shown)
    return capped(redacted(given))


def exchange_output(status: int, route: str, http: Exchange, fingerprinted: bool) -> dict[str, Any]:
    """请求节点的 output，按 body_rule：none 是 {status}；fingerprinted 的是 {status, bytes, sha256_16}；其余是
    {status, body}（没有答复体的不带 body），projection 的答复体只记回执级投影（receipt）。抹过凭证，按 LIMIT_BYTES 截断；
    取上下文两条路由按 CONTEXT_LIMIT_BYTES。"""
    rule = body_rule(route)
    output: dict[str, Any] = {"status": status}
    if rule == "none":
        return output
    if fingerprinted:
        return {**output, "bytes": http.answer_bytes, "sha256_16": http.answer_sha256_16}
    if http.answer_bytes:
        output["body"] = _body(http.answer, http.answer_bytes, http.answer_type,
                               receipt if rule == "projection" else _same)
    return capped(redacted(output), CONTEXT_LIMIT_BYTES if route in CONTEXT_ROUTES else LIMIT_BYTES)


def _total(lines: list[Mapping[str, Any]], key: str) -> float | None:
    values = [line[key] for line in lines if line.get(key) is not None]
    return round(sum(values), 1) if values else None


def request_tree(noted: list[dict[str, Any]], *, request_id: str | None, method: str, route: str, status: int,
                 wall: int, started: float, finished: float, http: Exchange, credentialed: bool,
                 rate: float, direct: Mapping[str, Any] | None) -> Node | None:
    """一个请求记不记（C5，判据同 11/17 之前）与记成的树：有回执或失败的事务的必记；都是读的按 read；没进事务的只在带了
    Bearer 凭证（credentialed）时按 refused 记，只有请求节点；成功的 whoami 一律不记（11/19 定）。不记的交回 None。started、
    finished 是进 TraceMiddleware 与响应发完的 perf_counter，wall 是进门时的 time.time_ns()：所有时间点按这对锚点折成墙钟
    纳秒。http 是这个请求的来回，请求节点的 input、output 由它按 body_rule 算；记不记只看答复体（数条数、取错误码），同
    11/17 之前。direct 是直调（没有上游工具节点）的请求节点另记的字段（LangfuseTracer.send 算），插件那一路为 None：
    那一路成功的（状态 <400）请求节点只记正文的字节数与指纹（11/19 定），正文在 world-mcp 的工具节点上已有一份。"""
    if route == WHOAMI and status < 400:
        return None
    body = http.answer
    duration_ms = round((finished - started) * 1000, 1)
    metadata: dict[str, Any] = {"request_id": request_id, "method": method, "route": route, "status": status,
                                "duration_ms": duration_ms, "transactions": len(noted)}
    if not noted:
        if not (credentialed and refused(status, body)):
            return None
    elif not any(recorded(item["line"]) for item in noted):
        facts = read(route=route, status=status, duration_ms=duration_ms, body=body, request_id=request_id, rate=rate)
        if facts is None:
            return None
        metadata.update(facts)
        if direct is not None and status < 400:
            metadata.update(read_content(route, body))
    if status >= 400:
        metadata["error_code"] = error_code(status, body)
    if direct is not None:
        metadata.update(direct)

    def clock(moment: float) -> int:
        return wall + round((moment - started) * 1_000_000_000)

    # 读事务的 input：读的入口（路由模板）与路径参数里的主体对象。
    object_id = http.path_params.get("object_id")
    entry = {"entry": route, **({"object_id": str(object_id)} if object_id is not None else {})}
    fingerprinted = direct is None and status < 400
    return Node(f"{method} {route}", clock(started), clock(finished), metadata, "ERROR" if status >= 400 else None,
                metadata.get("error_code"), transactions(noted, status, clock, entry),
                exchange_input(method, route, http, fingerprinted), exchange_output(status, route, http, fingerprinted))


def transactions(noted: list[dict[str, Any]], status: int, clock: Callable[[float], int],
                 entry: Mapping[str, Any]) -> tuple[Node, ...]:
    """请求节点下的事务节点，按请求里的先后编号（从 1 起）。多于 FOLD_OVER 个时只展开出回执的和失败的，其余的并成一个
    「另有 k 个读事务」（其中有写的叫「另有 k 个事务（写 w 个）」）：起止取它们最早、最晚，metadata 是 k 和等连接、等锁、
    持锁耗时之和，没有 input、output。"""
    fold = len(noted) > FOLD_OVER
    nodes = [transaction(number, item, status, clock, entry) for number, item in enumerate(noted, 1)
             if not fold or recorded(item["line"])]
    rest = [item for item in noted if not recorded(item["line"])] if fold else []
    if rest:
        lines, spans = [item["line"] for item in rest], [phases(item["marks"], clock) for item in rest]
        written = sum(1 for item in rest if wrote(item["tables"]))
        name = f"另有 {len(rest)} 个事务（写 {written} 个）" if written else f"另有 {len(rest)} 个读事务"
        nodes.append(Node(name, min(stages[0].start for stages in spans),
                          max(stages[-1].end for stages in spans),
                          {"transactions": len(rest), **{key: _total(lines, key)
                                                         for key in ("pool_wait_ms", "lock_wait_ms", "held_ms")}}))
        nodes.sort(key=lambda node: node.start)
    return tuple(nodes)


def transaction(number: int, item: Mapping[str, Any], status: int, clock: Callable[[float], int],
                entry: Mapping[str, Any]) -> Node:
    """「事务 n · 回执|失败|写|读」：从开始借连接到事务结束（没拿到连接的到放弃借）。metadata 是运行记录那一行（不带 outcome），
    失败的另记错误码：请求失败了（status ≥400）是 ERROR，被路由接住、请求照样成功的是 WARNING（11/16 定）；取到了表汇总的
    另记 tables_read、tables_written（表名，排好序，按表筛用）。input 是这个事务要做的动作（db.record_intent），没有动作
    的（读、不出回执的写）是入口 entry；output 是结局（outcome 是 committed 或错误码，提交了的回执 id 与对象版本）和表汇总 tables。"""
    line = item["line"]
    failed = line.get("outcome") != "committed"
    metadata = {key: value for key, value in line.items() if key != "outcome"}
    if failed:
        metadata["error_code"] = line.get("outcome")
    tables = item["tables"]
    if tables is not None:
        metadata["tables_read"] = sorted(tables.get("read", {}))
        metadata["tables_written"] = sorted({name for kind in TABLE_KINDS[1:] for name in tables.get(kind, {})})
    output: dict[str, Any] = {"outcome": line.get("outcome")}
    if line.get("receipt_id"):
        output["receipt_id"] = line["receipt_id"]
    if item["versions"]:
        output["object_versions"] = item["versions"]
    output["tables"] = tables
    stages = phases(item["marks"], clock)
    kind = "失败" if failed else "回执" if line.get("receipt_id") else "写" if wrote(tables) else "读"
    return Node(f"事务 {number} · {kind}",
                stages[0].start, stages[-1].end, metadata, ("ERROR" if status >= 400 else "WARNING") if failed else None,
                metadata.get("error_code"), stages if waited(item["marks"]) else (),
                capped(item["intent"] or dict(entry)), capped(output))


def wrote(tables: Mapping[str, Any] | None) -> bool:
    """表汇总里有写（inserted、updated、deleted 任一有表）；取不到表汇总（None）的算没写。"""
    return tables is not None and any(tables.get(kind) for kind in TABLE_KINDS[1:])


def waited(marks: Marks) -> bool:
    """这个事务画不画阶段节点：等连接或等 scope 栅栏锁有一段到了 STAGE_WAIT_MS 就画。没拿到连接的、栅栏语句没返回的（等锁
    超时一类）照旧画：它们等的就是出事的那一段。"""
    if marks.end is None or (marks.fence is not None and marks.fence[1] is None):
        return True
    waits = [marks.pool[1] - marks.pool[0]] + ([marks.fence[1] - marks.fence[0]] if marks.fence is not None else [])
    return max(waits) * 1000 >= STAGE_WAIT_MS


def phases(marks: Marks, clock: Callable[[float], int]) -> tuple[Node, ...]:
    """事务下的阶段：等连接（借连接的起止）；等 scope 栅栏锁（栅栏语句的起止，没走到栅栏的不出，语句没返回的到事务结束）；
    执行（拿到锁起，没走到栅栏的从拿到连接起，到事务结束；语句没返回的不出）。没拿到连接的只有等连接。"""
    begin, connected = marks.pool
    stages = [Node(WAIT_CONNECTION, clock(begin), clock(connected))]
    if marks.end is None:
        return tuple(stages)
    resumed: float | None = connected
    if marks.fence is not None:
        asked, resumed = marks.fence
        stages.append(Node(WAIT_FENCE, clock(asked), clock(marks.end if resumed is None else resumed)))
    if resumed is not None:
        stages.append(Node(EXECUTE, clock(resumed), clock(marks.end)))
    return tuple(stages)


def trace_id_for(request_id: str | None, create: Callable[..., str]) -> str:
    """请求编号是 32 位小写十六进制（不是全零）就直接当 trace id，否则用它作种子算一个（create 是 Langfuse.create_trace_id）。"""
    if request_id and _TRACE_ID.match(request_id):
        return request_id
    return create(seed=request_id) if request_id else create()


def parent_of(values: list[str]) -> tuple[str, str] | None:
    """请求里 traceparent 头的值（可能没有或不止一个）指的上游 span：(trace id, span id)。没带、不止一个、不合格的为 None，
    照没有上游 span 办，不报错。"""
    if len(values) != 1:
        return None
    match = _TRACEPARENT.fullmatch(values[0].strip())
    if match is None or (match.group(1) == "00" and match.group(4)):
        return None
    return match.group(2), match.group(3)


def upstream(parent: tuple[str, str] | None, request_id: str | None, noted: Mapping[str, Any],
             table: Mapping[str, str]) -> tuple[str, str] | None:
    """parent_of 解出的上游 span 这一条认不认：trace id 不是这次的请求编号（最后用的那个，不一致说明不是 world-mcp 那样两个头
    带同一个值）、调用方是对照表里登记的服务主体（trace 在它们自己的项目里），都不认，交回 None 照没有上游 span 办。"""
    if parent is None or parent[0] != request_id:
        return None
    if noted.get("principal_type") == "agent" and str(noted.get("principal_id")) in table:
        return None
    return parent


@contextmanager
def _placed(trace_id: str, parent: str | None):
    """树的根挂在哪：从空的 OTel 上下文起（不带本进程别的上下文），放一个标成已采样的父节点。认了上游 span（parent）的放它，
    远端的，另放 _CLAIM；没有上游的照 SDK 5.2.0 start_observation(trace_context=) 的做法，放一个本进程的、随机 id 的
    非远端父节点（根另标 AS_ROOT，见 LangfuseSender）。"""
    from opentelemetry import baggage, context, trace
    from opentelemetry.sdk.trace.id_generator import RandomIdGenerator

    span_id = RandomIdGenerator().generate_span_id() if parent is None else int(parent, 16)
    holder = trace.NonRecordingSpan(trace.SpanContext(int(trace_id, 16), span_id, is_remote=parent is not None,
                                                      trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED)))
    placed = trace.set_span_in_context(holder, context.Context())
    token = context.attach(placed if parent is None else baggage.set_baggage(_CLAIM, trace_id, placed))
    try:
        yield
    finally:
        context.detach(token)


def callers(text: str) -> tuple[dict[str, str], int]:
    """解析服务主体对照表 `<主体 id>=<名字>,…`：交回 {主体 id: 名字} 和不合格、没用上的项数。"""
    table: dict[str, str] = {}
    ignored = 0
    for entry in (part.strip() for part in text.split(",")):
        if not entry:
            continue
        principal, _, name = (piece.strip() for piece in entry.partition("="))
        try:
            principal = str(UUID(principal))
        except ValueError:
            principal = ""
        if principal and _NAME.match(name):
            table[principal] = name
        else:
            ignored += 1
    return table, ignored


def caller(principal_type: Any, principal_id: Any, table: Mapping[str, str]) -> str | None:
    """caller tag 的名字：人一律 human；Agent 在对照表里用表里的名字，不在是 agent；不知道是谁为 None。"""
    if principal_type == "human":
        return "human"
    if principal_type == "agent":
        return table.get(str(principal_id), "agent")
    return None


class LangfuseSender:
    """把一棵树经 OTel 发给 Langfuse。SDK 5.2.0 的 start_observation 不收开始时间，所以每个节点用它底下那个 OTel tracer 的
    start_span(start_time=…) 开，包成 SDK 公开的 LangfuseSpan（设 observation 类型、environment、release、input、output、
    metadata、level、status_message，同 start_observation），再 end(end_time=…)。先开父、再开子，子先结束、父最后结束：SDK 判 app root 时看
    父节点是不是本进程里还开着的 span，子节点才不会也被当成 trace 的开头。子节点的上下文从父节点的上下文派生，
    propagate_attributes 设的 user、tags 每个节点都有（SDK 在 on_start 从父上下文读）。"""

    def __init__(self, client: Any, propagate: Callable[..., Any]) -> None:
        self.client, self.propagate = client, propagate

    def send(self, trace: Trace) -> None:
        from langfuse import LangfuseOtelSpanAttributes
        from opentelemetry import context

        # client 的私有属性：start_observation 开 span 用的就是它。项目过滤（instrumentation scope 的 public_key）和 app root
        # 判定认的都是这个 tracer，不另照抄一份 scope 名字与属性；SDK 改了它，真 SDK 的用例会断，线上只提示一次、请求照常。
        tracer = self.client._otel_tracer
        with _placed(trace.trace_id, trace.parent), self.propagate(user_id=trace.user_id, tags=trace.tags):
            # 没有上游的根同 start_observation(trace_context=)，标 AS_ROOT（Langfuse 拿它的名字当 trace 名）；子节点不标。
            self._open(tracer, trace.root, context.get_current(),
                       {LangfuseOtelSpanAttributes.AS_ROOT: True} if trace.parent is None else None)

    def _open(self, tracer: Any, node: Node, parent: Any, attributes: Mapping[str, Any] | None = None) -> None:
        from langfuse import LangfuseSpan
        from opentelemetry import trace

        span = tracer.start_span(node.name, context=parent, attributes=attributes, start_time=node.start)
        observation = LangfuseSpan(otel_span=span, langfuse_client=self.client, input=node.input, output=node.output,
                                   metadata=node.metadata, level=node.level, status_message=node.status_message)
        inner = trace.set_span_in_context(span, parent)
        for child in node.children:
            self._open(tracer, child, inner)
        observation.end(end_time=node.end)

    def shutdown(self) -> None:
        self.client.shutdown()


class _SdkLogs(logging.Handler):
    """SDK 与 OTel 的 logger：发送失败的那几行并进追踪的那一次提示（Langfuse 连不上时每批各一两行，只留第一条，其余丢掉）；
    别的照常交给根 logger，和没装这个处理器时一样，不占那一次。"""

    def __init__(self, tracer: "LangfuseTracer") -> None:
        super().__init__(logging.WARNING)
        self.tracer = tracer

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.name.startswith("opentelemetry") and _SEND_FAILED.search(message):
                self.tracer.warn(f"{record.name}: {message[:200]}")
            else:
                logging.getLogger().handle(record)
        except Exception:  # noqa: BLE001 记日志本身不能出错
            pass


class LangfuseTracer:
    """sender 是发送端（LangfuseSender；有 send(Trace) 和 shutdown()）。"""

    def __init__(self, sender: Any, create_trace_id: Callable[..., str], table: Mapping[str, str] | None = None,
                 read_sample_rate: float = DEFAULT_READ_SAMPLE_RATE) -> None:
        self.sender, self.create_trace_id = sender, create_trace_id
        self.table = dict(table or {})
        self.read_sample_rate = read_sample_rate
        self.warned = False
        self._lock = threading.Lock()

    def warn(self, reason: str) -> None:
        with self._lock:  # 只提示一次：Langfuse 一直不可用时不刷屏
            if self.warned:
                return
            self.warned = True
        observability.log("tracing_skipped", reason=reason, note="requests are unaffected; further tracing errors are not shown")

    def quiet_sdk_logs(self) -> None:
        handler = _SdkLogs(self)
        for name in SDK_LOGGERS:
            logger = logging.getLogger(name)
            logger.addHandler(handler)
            logger.propagate = False

    def send(self, noted: list[dict[str, Any]], *, method: str, route: str, status: int, wall: int, started: float,
             finished: float, http: Exchange, parent: tuple[str, str] | None = None,
             credentialed: bool = False) -> None:
        """响应发完后调：按 request_tree 判记不记、算出树（http 是这个请求的来回），upstream 认 parent 就挂在它下面（插件
        那一路），否则当 trace 的开头（直调）；user、tags 取请求里第一个认证过的事务。出什么错都只提示一次，不往外抛。"""
        request_id = observability.REQUEST_ID.get()
        try:
            who = next((item for item in noted if item["principal_id"] is not None), {})
            above = upstream(parent, request_id, who, self.table)
            given = (("client", (observability.USER_AGENT.get() or "")[:CLIENT_CHARS]),
                     ("principal_name", who.get("principal_name")))
            direct = None if above is not None else {key: value for key, value in given if value}
            root = request_tree(noted, request_id=request_id, method=method, route=route, status=status, wall=wall,
                                started=started, finished=finished, http=http, credentialed=credentialed,
                                rate=self.read_sample_rate, direct=direct)
            if root is None:
                return
            principal_id, scope_id = who.get("principal_id"), who.get("line", {}).get("scope_id")
            name = caller(who.get("principal_type"), principal_id, self.table)
            self.sender.send(Trace(
                root, above[0] if above else trace_id_for(request_id, self.create_trace_id), above[1] if above else None,
                f"{scope_id}/{principal_id}" if principal_id and scope_id else None,
                [f"caller:{name}"] if name else None))
        except Exception as exc:  # noqa: BLE001 追踪的任何错都不能变成请求的错
            self.warn(exc.__class__.__name__)

    def shutdown(self) -> None:
        """发完缓冲里的 span（SDK 先刷 span，上限 30 秒）；出错只提示。"""
        try:
            self.sender.shutdown()
        except Exception as exc:  # noqa: BLE001
            self.warn(exc.__class__.__name__)


class TraceMiddleware:
    """开了追踪才装（install），在 RequestIdMiddleware 里面一层：每个请求给一个收运行记录的列表，进门时取一对锚点
    （time.time_ns()、perf_counter），收下请求体与答复体的分片（只留引用，每片都并进 sha256，留没留都算），响应发完后把
    记下的请求发成一棵树。正文只在响应发完、要发树时才解析。"""

    def __init__(self, app: Any, tracer: LangfuseTracer) -> None:
        self.app, self.tracer = app, tracer

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        noted: list[dict[str, Any]] = []
        parent = parent_of([value.decode("latin-1") for key, value in scope["headers"] if key == b"traceparent"])
        carries = credentialed(scope)
        marker = NOTED.set(noted)
        wall, started, status = time.time_ns(), time.perf_counter(), 500
        # 请求体的分片（只留引用，不复制）：超过 MAX_COUNTED_BODY 的不留（None），只数字节。
        received: list[bytes] | None = []
        received_size = 0
        # 答复体的分片：只留 JSON 的（数返回条数、取上下文的编号和数、记进 output）；不是 JSON、超过 MAX_COUNTED_BODY 的
        # 不留（None），只数字节。
        chunks: list[bytes] | None = None
        size, kind = 0, b""
        # 两边正文的指纹（插件那一路成功的请求节点只记它和字节数）：每片都算，留没留都算。
        request_digest, answer_digest = hashlib.sha256(), hashlib.sha256()

        async def receive_body() -> dict:
            nonlocal received, received_size
            message = await receive()
            if message["type"] == "http.request":
                body = message.get("body", b"")
                received_size += len(body)
                request_digest.update(body)
                if received is not None and received_size > MAX_COUNTED_BODY:
                    received = None
                elif received is not None:
                    received.append(body)
            return message

        async def send_status(message: dict) -> None:
            nonlocal status, chunks, size, kind
            if message["type"] == "http.response.start":
                status = message["status"]
                kind = dict(message.get("headers") or []).get(b"content-type", b"")
                chunks = [] if kind.split(b";")[0].strip().lower() == b"application/json" else None
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                size += len(body)
                answer_digest.update(body)
                if chunks is not None and size > MAX_COUNTED_BODY and getattr(scope.get("route"), "path", None) \
                        not in CONTEXT_ROUTES:
                    chunks = None
                elif chunks is not None:
                    chunks.append(body)
            await send(message)

        try:
            await self.app(scope, receive_body, send_status)
        finally:
            finished = time.perf_counter()
            NOTED.reset(marker)
            if noted or (carries and status in PRE_TRANSACTION):
                route = route_of(scope)
                headers = dict(scope["headers"])
                declared = headers.get(b"content-length", b"")
                # 在应用读请求体之前就被拒的（按 Content-Length 拒的 413）没收到正文：字节数取声明的长度。
                request_size = max(received_size, int(declared) if declared.isdigit() else 0)
                http = Exchange(scope["path"], scope.get("query_string", b""), scope.get("path_params") or {},
                                b"".join(received) if received is not None and received_size == request_size else None,
                                request_size, headers.get(b"content-type", b"").decode("latin-1"),
                                None if chunks is None else b"".join(chunks), size, kind.decode("latin-1"),
                                request_digest.hexdigest()[:16], answer_digest.hexdigest()[:16])
                self.tracer.send(noted, method=scope["method"], route=route, status=status, wall=wall, started=started,
                                 finished=finished, http=http, parent=parent, credentialed=carries)


def route_of(scope: dict) -> str:
    """span 名与 metadata 里的路由模板：路由过的取它的模板；没走到路由就被拒的（413 在 BodyLimitMiddleware 里拒）按 app 的
    路由表找完全匹配的那条，名字里不带实际 id；都匹配不上、匹配时出了错的用原始 path（C8：不往外抛）。
    include_router 装进来的路由在 app.routes 顶层是一组（FastAPI 0.141 起是没有 .path 的 _IncludedRouter），要用
    fastapi.routing.iter_route_contexts 展开成一条条带完整前缀的路由再配。"""
    route = scope.get("route")
    if route is None:
        try:
            from fastapi.routing import iter_route_contexts
            from starlette.routing import Match

            route = next((candidate for candidate in iter_route_contexts(getattr(scope.get("app"), "routes", ()))
                          if candidate.matches(scope)[0] == Match.FULL), None)
        except Exception:  # noqa: BLE001 追踪的任何错都不能变成请求的错
            route = None
    return getattr(route, "path", None) or scope["path"]


def credentialed(scope: dict) -> bool:
    """这个请求算不算带了凭证（只用来判进事务前被拒的记不记）：见 UNTRACED 上面的说明。"""
    path = scope["path"]
    if not path.startswith("/v1/") or path in UNTRACED:
        return False
    for key, value in scope["headers"]:
        if key == b"authorization":
            text = value.decode("latin-1")
            return text.startswith("Bearer ") and bool(text[7:].strip())
    return False


def _mask(*, data: Any, **_: Any) -> Any:
    """SDK 交出前再抹一遍（同 world-mcp 的 mask）。事务节点 output 里的表汇总除外：它只有表名和数，gov_credentials、
    gov_login_secrets 一类的表名会被按键名的规则整项换掉。"""
    if isinstance(data, dict) and isinstance(data.get("tables"), dict):
        return {**redacted({key: value for key, value in data.items() if key != "tables"}), "tables": data["tables"]}
    return redacted(data)


def _off(reason: str) -> None:
    observability.log("tracing_off", reason=reason)
    return None


def _release() -> str | None:
    try:
        return package_metadata.version("tkos-memory-service")
    except package_metadata.PackageNotFoundError:
        return None


def from_env(environ: Mapping[str, str] = os.environ) -> LangfuseTracer | None:
    """按环境变量建追踪；不开或开不了都交回 None（不装中间件），不让服务起不来。"""
    mode = environ.get(MODE, "").strip()
    if not mode:
        return None
    if mode != "langfuse":
        return _off(f"{MODE} must be langfuse or empty, not {mode[:40]!r}")
    base_url = environ.get(BASE_URL, "").strip().rstrip("/")
    public_key = environ.get(PUBLIC_KEY, "").strip()
    secret_file = environ.get(SECRET_KEY_FILE, "").strip()
    missing = [name for name, value in ((BASE_URL, base_url), (PUBLIC_KEY, public_key), (SECRET_KEY_FILE, secret_file))
               if not value]
    if missing:
        return _off(f"{', '.join(missing)} not set")
    try:
        secret_key = Path(secret_file).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        return _off(f"cannot read {SECRET_KEY_FILE} ({exc.__class__.__name__})")
    if not secret_key:
        return _off(f"{SECRET_KEY_FILE} is empty")
    try:
        from langfuse import Langfuse, propagate_attributes
    except ImportError:
        return _off("the tracing extra (langfuse) is not installed")
    table, ignored = callers(environ.get(CALLERS, ""))
    rate, bad_rate = sample_rate(environ.get(READ_SAMPLE_RATE, ""))
    try:
        client = Langfuse(public_key=public_key, secret_key=secret_key, base_url=base_url, timeout=5,
                          environment=environ.get(ENVIRONMENT, "").strip() or None, release=_release(),
                          tracer_provider=tracer_provider(environ, "runtime-api"), mask=_mask)
    except Exception as exc:  # noqa: BLE001
        return _off(f"the Langfuse client did not start ({exc.__class__.__name__})")
    tracer = LangfuseTracer(LangfuseSender(client, propagate_attributes), Langfuse.create_trace_id, table, rate)
    tracer.quiet_sdk_logs()
    observability.log("tracing_on", base_url=base_url, callers=sorted(set(table.values())), ignored_callers=ignored,
                      read_sample_rate=rate, read_sample_rate_ignored=bad_rate)
    return tracer


def install(app: Any, environ: Mapping[str, str] = os.environ) -> LangfuseTracer | None:
    """开了追踪就给 app 装 TraceMiddleware，并在 app 关闭时（lifespan 收尾）发完缓冲。要在 RequestIdMiddleware 之前调
    （后加的在外层），请求编号才已经定了。"""
    tracer = from_env(environ)
    if tracer is None:
        return None
    app.add_middleware(TraceMiddleware, tracer=tracer)
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: Any):
        try:
            async with original(application) as state:
                yield state
        finally:
            tracer.shutdown()

    app.router.lifespan_context = lifespan
    return tracer
