#!/usr/bin/env python3
"""各读取目录的凭证实际认证一次（只读）。11/04 的教训：h1 只核了凭证文件读得了，没核凭证有没有过期，
结果 h6 在换前读取停下、h7 把换版前就过期的凭证算成失败。
用法：python3 auth_probe.py record <base url> <实例目录 LAB> <输出目录|-> <前缀> <输出目录名>...
对每个目录里有凭证文件的主体各用自己的凭证调一次 GET /v1/whoami，记状态码；再核读取用的 ops-verify 认证得了
（ops_reader.reader，和 reads.py 同一个主体）。输出目录给了就写 <输出目录>/<前缀>-auth-<目录名>.json
（{"scope_id", "reader", "status": {主体键: 状态码}}，h7 用它区分「换版前就认证不了」与「换版后才认证不了」），给 - 就只打印。
标准输出每个目录一行；ops-verify 用不了的目录，下一行写明哪个目录、怎么补，最后退出 1（不改用别的主体的凭证）。
凭证只从文件读，不打印、不写进输出。"""
import json
import os
import sys

import ops_reader

mode, base, lab, dest, prefix, names = sys.argv[1], sys.argv[2].rstrip("/"), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6:]
if mode != "record":
    raise SystemExit("只有 record 一种模式")


failed = False
for name in names:
    out = os.path.join(lab, name)
    ids = json.load(open(os.path.join(out, "ids.json"), encoding="utf-8"))
    status = {}
    for key in sorted(ids["principals"]):
        path = os.path.join(out, f"{key}.token")
        if not os.access(path, os.R_OK):
            continue
        token = open(path, encoding="utf-8").read().strip()
        status[key] = ops_reader.status(base, token, "/v1/whoami") if token else 0
    try:
        ops_reader.reader(base, out)
        reader, problem = ops_reader.KEY, None
    except ops_reader.Unavailable as exc:
        reader, problem = None, str(exc)
    bad = sorted(k for k, code in status.items() if code != 200)
    print(f"{name}  scope={ids['scope_id']}  有凭证文件的主体 {len(status)}  认证通过 {len(status) - len(bad)}  "
          f"认证不了 {len(bad)}{'：' + '、'.join(bad) if bad else ''}  读取用的 Agent 凭证：{reader or '没有'}")
    if problem:
        print(problem)
    if dest != "-":
        with open(os.path.join(dest, f"{prefix}-auth-{name}.json"), "w", encoding="utf-8") as stream:
            json.dump({"dir": name, "scope_id": ids["scope_id"], "reader": reader, "status": status}, stream, ensure_ascii=False, indent=1)
        os.chmod(os.path.join(dest, f"{prefix}-auth-{name}.json"), 0o600)
    failed |= reader is None
sys.exit(1 if failed else 0)
