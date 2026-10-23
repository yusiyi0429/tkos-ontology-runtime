"""一次性邀请码领取：先检查落盘，再匿名领取；只把凭证写入私有文件，不重试或输出秘密。"""
from __future__ import annotations

import getpass
import ipaddress
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit

import httpx

from . import user_agent


def _address(url: str) -> bool:
    try:
        parts = urlsplit(url)
        if not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
            return False
        if parts.scheme == "https":
            return True
        loopback = parts.hostname == "localhost" or ipaddress.ip_address(parts.hostname).is_loopback
        return parts.scheme == "http" and loopback
    except ValueError:
        return False


def _code(path: Path | None) -> str:
    if path is None:
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise ValueError("请在终端运行以隐藏输入，或用 --invite-file 指定私有文件。")
        code = getpass.getpass("邀请码（输入不显示）：").strip()
    else:
        with os.fdopen(os.open(path.expanduser(), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "r") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise ValueError("邀请码文件须是仅自己可读的普通文件（0600）。")
            code = handle.read(128).strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", code) is None:
        raise ValueError("邀请码格式不正确，请重新复制维护方提供的完整邀请码。")
    return code


def run(url: str, *, invite_file: Path | None = None, token_file: Path | None = None) -> int:
    if not _address(url):
        print("tkos-world claim：请用 --api 或 TKOS_WORLD_API_URL 指定 HTTPS 地址；本机测试可用回环 HTTP。", file=sys.stderr)
        return 2
    target = (token_file or Path.home() / ".tkos-world" / "agent.token").expanduser().absolute()
    staged: Path | None = None
    saved = False
    submitted = False
    try:
        code = _code(invite_file)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ValueError("凭证保存位置须是普通文件，不能是符号链接或目录。")
        descriptor, name = tempfile.mkstemp(prefix=".credential-claim-", dir=target.parent)
        staged = Path(name)
        # Establish a private, writable file before consuming the one-time code.
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            os.chmod(staged, 0o600)
            handle.flush()
            os.fsync(handle.fileno())
            with httpx.Client(base_url=url.rstrip("/"), headers={"User-Agent": user_agent("tkos-world-claim")},
                              timeout=30, follow_redirects=False) as http:
                submitted = True
                response = http.post("/v1/credentials/claim", json={"invite_code": code})
                if response.status_code != 200:
                    message = {410: "邀请码无效、已用或已过期，请向维护方领取新码。",
                               429: "领取请求过多，请至少等一分钟再试。"}.get(response.status_code, "领取未成功，请联系维护方核对。")
                    print(f"tkos-world claim：HTTP {response.status_code}，{message}", file=sys.stderr)
                    return 1
                answer = response.json()
                token = answer.get("token") if isinstance(answer, dict) else None
                if not isinstance(token, str) or re.fullmatch(r"[A-Za-z0-9_-]{64}", token) is None:
                    raise ValueError("领取答复不完整；邀请码可能已使用，请联系维护方核对。")
                handle.write(token + "\n")
                handle.flush()
                os.fsync(handle.fileno())
                saved = True
                # Close before replace, including on Windows. A failed replace
                # leaves the complete private file available for recovery.
                handle.close()
                os.replace(staged, target)
                staged = None
                identity = http.get("/v1/whoami", headers={"Authorization": f"Bearer {token}"})
                person = identity.json() if identity.status_code == 200 else {}
                if (not isinstance(person, dict) or not answer.get("principal_id") or not answer.get("scope_id")
                        or not isinstance(person.get("principal"), dict) or not isinstance(person.get("scope"), dict)
                        or not isinstance(person.get("credential"), dict)
                        or person.get("principal", {}).get("principal_id") != answer.get("principal_id")
                        or person.get("principal", {}).get("principal_type") != "human"
                        or person.get("scope", {}).get("scope_id") != answer.get("scope_id")
                        or person.get("credential", {}).get("access_level") != answer.get("access_level")):
                    print(f"tkos-world claim：凭证已保存到 {target}，whoami 核对未通过，请联系维护方。", file=sys.stderr)
                    return 1
        print(f"本人凭证已保存到 {target}（0600），whoami 自检通过。请让现有终端与客户端重新从此文件读取凭证。")
        return 0
    except (OSError, ValueError, EOFError, httpx.HTTPError, httpx.InvalidURL):
        # Never render HTTP exception text, bodies or input: any may contain secrets.
        if saved:
            location = staged or target
            message = f"凭证已保存到 {location}（0600）；保存替换或自检未完成，请保留文件并联系维护方。"
        elif submitted:
            message = "领取结果未确认；邀请码可能已使用，请联系维护方核对，不要自动重试。"
        else:
            message = "输入或私有文件检查失败；未完成领取，请核对文件权限与完整邀请码。"
        print(f"tkos-world claim：{message}", file=sys.stderr)
        return 1
    finally:
        if staged is not None and not saved:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                pass  # Only an empty preflight file; it contains no credential.
