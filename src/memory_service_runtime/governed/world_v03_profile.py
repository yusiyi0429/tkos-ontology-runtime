"""tkos.world/0.3 的 profile 身份，与 world 0.1、0.2 和所有 Method profile 无关。

world 0.3 profile 钉定契约正文（docs/contracts/tkos-world-0.3.md）与 world 0.3 登记
（docs/contracts/world-registry-0.3.json）的原始字节。锁版前（ADR-0009）契约或登记每改一次，就重钉这里、
docs/contracts/world-profile-0.3.json 与迁移 0041，修订号保持 0.3.0；锁版时（#177）登记出定稿修订号，
0041 随之冻结，此后再改就新增迁移、各出新修订号。
"""
from typing import Literal
from pydantic import BaseModel, ConfigDict, StrictStr
from . import canon

PROTOCOL_ID = "tkos.world"
CONTRACT_REVISION = "0.3"
CONTRACT_VERSION = "tkos.world/0.3"
SCHEMA_VERSION = "tkos.world-profile/0.3"
PROFILE_ID = "urn:tkos:world"
PROFILE_REVISION = "0.3.0"
DISPLAY_NAME = "World 0.3 business world model 2026-10-15"
CONTRACT_SHA256 = "31aaec838722aa8f3c04bc0a523238bc171d33ccfe26db4d85915569876e8ead"
REGISTRY_ID = "tkos.world-registry"
REGISTRY_REVISION = "0.3.0"
REGISTRY_SHA256 = "259ab7e25892635ffcf96ca2352ae742bb960a3043f8a36604f367683a0fe638"


class ContractRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    contract_id: Literal[PROTOCOL_ID] = PROTOCOL_ID
    revision: Literal[CONTRACT_REVISION] = CONTRACT_REVISION
    content_sha256: Literal[CONTRACT_SHA256] = CONTRACT_SHA256


class RegistryRef(BaseModel):
    """world 0.3 登记 JSON 原始字节的 SHA256。"""
    model_config = ConfigDict(extra="forbid")
    registry_id: Literal[REGISTRY_ID] = REGISTRY_ID
    revision: Literal[REGISTRY_REVISION] = REGISTRY_REVISION
    content_sha256: Literal[REGISTRY_SHA256] = REGISTRY_SHA256


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_core_schema_version: Literal[SCHEMA_VERSION]
    profile_id: Literal[PROFILE_ID]
    revision: Literal[PROFILE_REVISION]
    display_name: Literal[DISPLAY_NAME]
    record_origin: Literal["synthetic"]
    experimental: Literal[True]
    corporate_approved: Literal[False]
    action_contract_ref: ContractRef
    world_registry_ref: RegistryRef
    canonical_hash: StrictStr


def validate(data: object) -> Profile:
    value = Profile.model_validate(data)
    if value.canonical_hash != canon.digest_excluding(value.model_dump(mode="json"), frozenset({"canonical_hash"})):
        raise ValueError("World 0.3 profile canonical_hash mismatch")
    return value


def content() -> dict[str, object]:
    value: dict[str, object] = {"profile_core_schema_version": SCHEMA_VERSION, "profile_id": PROFILE_ID,
             "revision": PROFILE_REVISION, "display_name": DISPLAY_NAME,
             "record_origin": "synthetic", "experimental": True, "corporate_approved": False,
             "action_contract_ref": ContractRef().model_dump(mode="json"),
             "world_registry_ref": RegistryRef().model_dump(mode="json")}
    value["canonical_hash"] = canon.digest_excluding(value, frozenset({"canonical_hash"}))
    return value
