#!/usr/bin/env python3
"""换镜像前后对 world-02 的每个 scope 做同样的只读读取，写出摘要（照 10/12 的 h6-reads.py，扩到全部输出目录）：
列对象（全部分页），逐个取对象与取事件，按 JSON 求 sha256。每个 scope 都用该输出目录里的只读 Agent ops-verify
（ops_reader.py；换前换后同一个主体，前后比对的口径不变），只读、不写库。哪个目录用不了它就停下、写明怎么补，
不借用别的主体的凭证。凭证只从文件读，不打印、不写进输出。
用法：python3 reads.py <base url> <实例目录 LAB> <输出目录> <前缀，如 before/after> <输出目录名>...
每个输出目录写 <输出目录>/<前缀>-<输出目录名>.json，标准输出每个 scope 一行摘要。"""
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

import ops_reader

base, lab, dest, prefix, names = sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:]


def get(token, path):
    request = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as exc:
        return exc.code, None


failed = False
for name in names:
    try:
        scope, token, _ = ops_reader.reader(base, os.path.join(lab, name))
    except ops_reader.Unavailable as exc:
        raise SystemExit(str(exc))
    items, cursor = [], None
    while True:
        status, page = get(token, "/v1/world/objects?limit=100" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""))
        if status != 200:
            raise SystemExit(f"{name} list objects: HTTP {status}")
        items += page["items"]
        cursor = page.get("next_cursor")
        if not cursor:
            break
    digests = {}
    for item in sorted(items, key=lambda entry: entry["object_id"]):
        oid = item["object_id"]
        s_obj, obj = get(token, f"/v1/world/objects/{oid}")
        s_ev, events = get(token, f"/v1/world/objects/{oid}/events")
        digests[oid] = {"type": item["object_type"], "object": s_obj, "events": s_ev,
                        "contract_version": item.get("contract_version"),
                        "sha256": hashlib.sha256(json.dumps([obj, events], sort_keys=True, ensure_ascii=False)
                                                 .encode("utf-8")).hexdigest()}
    summary = {"dir": name, "scope_id": scope, "reader": ops_reader.KEY, "objects": len(items),
               "statuses": sorted({f"{d['object']}/{d['events']}" for d in digests.values()}),
               "contract_versions": sorted({str(d["contract_version"]) for d in digests.values()}),
               "all": hashlib.sha256(json.dumps(digests, sort_keys=True).encode("utf-8")).hexdigest()}
    failed |= summary["statuses"] not in ([], ["200/200"])
    with open(os.path.join(dest, f"{prefix}-{name}.json"), "w", encoding="utf-8") as stream:
        json.dump({**summary, "digests": digests}, stream, ensure_ascii=False, indent=1)
    print(json.dumps(summary, ensure_ascii=False))
sys.exit(1 if failed else 0)
