#!/usr/bin/env python3
"""把三个数据库身份的密码从文件填进外接版 .env 的连接串（ADR-0019），密码不经过命令行、不打印。

用法：python3 fill_env_passwords.py <固定部署目录>
读 <目录>/secrets/postgres-{app,migration,backup}.password，把 <目录>/.env 里的占位
CHANGE_ME_APP_PASSWORD、CHANGE_ME_MIGRATION_PASSWORD、CHANGE_ME_BACKUP_PASSWORD 换成对应的密码。
- 只换占位：某个占位已经不在了（填过了），就跳过那一个；
- 密码必须只含字母和数字（连接串不做百分号编码，db-preflight 和 db_backup.sh 也只认这种写法），否则一个都不写；
- 先写临时文件（0600）再改名，.env 保持 0600。输出只说填了哪几个。
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import sys
import tempfile

KINDS = ("app", "migration", "backup")
PASSWORD = re.compile(r"[A-Za-z0-9]+")


def fill(directory: Path) -> list[str]:
    env = directory / ".env"
    text = env.read_text(encoding="utf-8")
    filled = []
    for kind in KINDS:
        placeholder = f"CHANGE_ME_{kind.upper()}_PASSWORD"
        if placeholder not in text:
            continue
        secret = (directory / "secrets" / f"postgres-{kind}.password").read_text(encoding="utf-8").strip()
        if not PASSWORD.fullmatch(secret):
            raise SystemExit(f"停下：postgres-{kind}.password 不是只含字母和数字的一行，.env 没改")
        text = text.replace(placeholder, secret)
        filled.append(kind)
    if filled:
        handle, temporary = tempfile.mkstemp(dir=directory, prefix=".env.", text=True)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.chmod(temporary, 0o600)
            os.replace(temporary, env)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    return filled


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("用法：fill_env_passwords.py <固定部署目录>")
    filled = fill(Path(sys.argv[1]))
    print("填了：" + ("、".join(filled) if filled else "没有（占位都不在了）"))


if __name__ == "__main__":
    main()
