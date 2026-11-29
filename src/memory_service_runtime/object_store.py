"""The one S3/MinIO client configuration, shared by evidence storage and the worker preflight."""
from __future__ import annotations

import os
from typing import Any, Mapping

from memory_service_runtime.config import RuntimeConfigError, env_value


def _boolean(value: str, *, name: str) -> bool:
    normalized = value.strip().lower()
    if normalized in ("1", "true", "yes", "on"):
        return True
    if normalized in ("0", "false", "no", "off"):
        return False
    raise RuntimeConfigError(f"{name} 必须是 true/false")


def _ca_file(source: Mapping[str, str], *, verify_tls: bool) -> str | None:
    """可选的 CA 文件（自建 MinIO 用内部 CA 签的 https 证书时）。

    botocore 拿到 verify=True 时只用自带的根证书，不看 AWS_CA_BUNDLE，所以内部 CA 只能经这个变量传进来。
    不校验 TLS 时给 CA 文件没有意义，按配置错误处理；文件读不了也在这里报，不等到第一次请求。
    """
    path = source.get("WORLD_OBJECT_STORE_CA_FILE", "").strip()
    if not path:
        return None
    if not verify_tls:
        raise RuntimeConfigError("WORLD_OBJECT_STORE_CA_FILE 只能和 WORLD_OBJECT_STORE_VERIFY_TLS=true 一起用")
    if not os.path.isfile(path) or not os.access(path, os.R_OK):
        raise RuntimeConfigError("无法读取 WORLD_OBJECT_STORE_CA_FILE")
    return path


def settings(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Connection settings from the environment; raises RuntimeConfigError, never echoing values."""
    source = os.environ if environ is None else environ
    verify_tls = _boolean(source.get("WORLD_OBJECT_STORE_VERIFY_TLS", "true"), name="WORLD_OBJECT_STORE_VERIFY_TLS")
    return {
        "endpoint": env_value("WORLD_OBJECT_STORE_ENDPOINT", environ=source, required=True),
        "region": env_value("WORLD_OBJECT_STORE_REGION", environ=source, default="us-east-1"),
        "access_key": env_value("WORLD_OBJECT_STORE_ACCESS_KEY", environ=source, required=True),
        "secret_key": env_value("WORLD_OBJECT_STORE_SECRET_KEY", environ=source, required=True),
        "verify_tls": verify_tls,
        "ca_file": _ca_file(source, verify_tls=verify_tls),
    }


def create_client(*, endpoint: str, region: str, access_key: str, secret_key: str, verify_tls: bool,
                  ca_file: str | None = None):
    # Imported here so a missing optional extra surfaces as ModuleNotFoundError at use.
    from botocore.config import Config
    from botocore.session import get_session

    return get_session().create_client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        # botocore 的 verify：False 不校验，True 用自带根证书，字符串是 CA 文件路径。
        verify=ca_file if verify_tls and ca_file else verify_tls,
        # Two attempts in total: the first call and one retry.
        config=Config(signature_version="s3v4", connect_timeout=3, read_timeout=5,
                      retries={"total_max_attempts": 2, "mode": "standard"},
                      s3={"addressing_style": "path"}),
    )
