"""daily.py 与 expire.py 共用的：生产项目、钥匙、时区、保留期、文件名，和一个只用到几个端点的公开 API 客户端。

叫 lf_common 不叫 langfuse：脚本所在目录排在 sys.path 最前，叫 langfuse 会遮住 Langfuse SDK。
"""
from __future__ import annotations

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

HOST = "https://langfuse.example.com"
PRODUCTION = "tkos-prod-world-ontology"
KEYS = Path.home() / ".tkos" / "langfuse"
# 一天是新加坡的自然日。新加坡没有夏令时，固定偏移就够，不依赖镜像里有没有 tzdata。
TZ = timezone(timedelta(hours=8), "UTC+08:00")
# 生产 trace 留 30 天（11/19 本人定）：取上下文的整包在 world 库 gov_world_context_packs 里留保留期（默认 90 天，
# ADR-0030，到期整包删除），长于这里的 30 天，效用从库里算，Langfuse 不必长期留全文。expire.py 删满 30 天的，
# daily.py 不重算进了删除范围的日子；规则分（scripts/rule_scores/）只给 30 天内的写入打分，测试守着几处一致。
RETENTION = timedelta(days=30)
WRONG_PROJECT = 5  # 退出码：钥匙所属的不是生产项目，什么都没取、没写、没删


def parse_time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def iso(moment: datetime) -> str:
    """交给 API、写进文件的时刻：UTC，到秒，Z 结尾（同 rule_scores/publish.py 的 SINCE）。"""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_of(moment: datetime) -> date:
    return moment.astimezone(TZ).date()


def day_start(day: date) -> datetime:
    return datetime.combine(day, time(), TZ)


def summary_path(data: Path, day: date) -> Path:
    """daily.py 的汇总：按那一天所在的月一个文件，一天一行。"""
    return data / f"summary-{day:%Y-%m}.jsonl"


def summarized_traces(data: Path) -> dict[str, int]:
    """汇总过的日子 → 那一行的 traces（当天根落在这一天的 production trace 数）。"""
    rows = [json.loads(line) for path in sorted(data.glob("summary-*.jsonl"))
            for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return {row["day"]: row["traces"] for row in rows}


def deleted_path(data: Path, at: datetime) -> Path:
    """expire.py --apply 的记录：按运行时刻所在的月一个文件，一次一行。"""
    return data / f"deleted-{day_of(at):%Y-%m}.jsonl"


def other_project(client: Any) -> list[Any] | None:
    """钥匙所属的项目不是只有 PRODUCTION 时交回那些项目名（daily.py、expire.py 取数之前先核），是就交回 None。"""
    names = [project.get("name") for project in client.projects()]
    return None if names == [PRODUCTION] else names


def _decoded(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


class Client:
    """生产项目公开 API 的最小客户端（urllib，同 publish.py）。钥匙只从 KEYS 下的文件读，建对象时读一次，不打印。"""

    def __init__(self, project: str = PRODUCTION) -> None:
        public = (KEYS / f"{project}.public-key").read_text(encoding="utf-8").strip()
        secret = (KEYS / f"{project}.secret-key").read_text(encoding="utf-8").strip()
        self._auth = "Basic " + base64.b64encode(f"{public}:{secret}".encode()).decode()

    def _send(self, method: str, path: str, query: dict[str, Any] | None = None,
              body: Any = None) -> tuple[int, Any]:
        url = HOST + path + (f"?{urllib.parse.urlencode(query, doseq=True)}" if query else "")
        headers = {"Authorization": self._auth}
        data = None
        if body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, _decoded(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, _decoded(exc.read())

    def projects(self) -> list[dict[str, Any]]:
        """GET /api/public/projects：钥匙所属的项目（一把钥匙一个项目）；不是 200 就抛。"""
        status, page = self._send("GET", "/api/public/projects")
        if status != 200:
            raise RuntimeError(f"/api/public/projects: HTTP {status}: {str(page)[:500]}")
        return page["data"]

    def _pages(self, path: str, limit: str, params: dict[str, str]) -> Iterator[dict[str, Any]]:
        """按 meta.cursor 翻完；不是 200 就抛。"""
        cursor = None
        while True:
            status, page = self._send("GET", path, {"limit": limit, **params, **({"cursor": cursor} if cursor else {})})
            if status != 200:
                raise RuntimeError(f"{path}: HTTP {status}: {str(page)[:500]}")
            yield from page["data"]
            cursor = (page.get("meta") or {}).get("cursor")
            if not cursor:
                return

    def observations(self, **params: str) -> Iterator[dict[str, Any]]:
        """GET /api/public/v2/observations，每页 1000 条。"""
        return self._pages("/api/public/v2/observations", "1000", params)

    def scores(self, **params: str) -> Iterator[dict[str, Any]]:
        """GET /api/public/v3/scores，每页 100 条（这个端点的上限，超了 400）。"""
        return self._pages("/api/public/v3/scores", "100", params)

    def delete_traces(self, ids: list[str]) -> tuple[int, Any]:
        """DELETE /api/public/traces，body {"traceIds": [...]}：交回状态码与答复体，非 2xx 也照样交回、不抛。"""
        return self._send("DELETE", "/api/public/traces", body={"traceIds": list(ids)})
