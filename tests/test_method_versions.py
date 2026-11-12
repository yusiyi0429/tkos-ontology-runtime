import pytest

from memory_service_runtime.governed import method_models, method_versions, protocol
from memory_service_runtime.governed.errors import GovernedError


def test_method_versions_match_the_supported_protocol_contracts():
    supported = sorted(version for protocol_id, version in protocol.SUPPORTED_PROTOCOL_CONTRACTS if protocol_id == "tkos.method")
    assert list(method_versions.METHOD_VERSIONS) == supported


def test_version_families_are_suffixes_of_the_ordered_list():
    assert method_versions.SINCE_V02 == ("tkos.method/0.2", "tkos.method/0.3", "tkos.method/0.4", "tkos.method/0.5")
    assert method_versions.SINCE_V03 == ("tkos.method/0.3", "tkos.method/0.4", "tkos.method/0.5")
    assert method_versions.FORMAL_GOVERNANCE_VERSIONS == frozenset({"tkos.method/0.4", "tkos.method/0.5"})


@pytest.mark.parametrize("version", ["tkos.method/9.9", None])
def test_uncompiled_method_versions_fail_closed(version):
    with pytest.raises(GovernedError) as error:
        method_models.registry(version)
    assert error.value.code == "PROTOCOL_NOT_SUPPORTED"
