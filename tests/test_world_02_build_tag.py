"""world-02 image tags carry a release number (build date + same-day sequence), never a commit id."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("world_02_build_images", ROOT / "deploy/world-02/build_images.py")
build_images = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_images)


def test_release_tag_uses_date_and_sequence():
    assert build_images.release_tag("20261110.1", "amd64") == "world-02-20261110.1-amd64"
    assert build_images.release_tag("20261231.12", "arm64") == "world-02-20261231.12-arm64"


@pytest.mark.parametrize("release", ["2195811", "20261110", "20261110.0", "20261110.01", "20261310.1",
                                     "20261110.1-2195811", "2195811.1", "v0.10.0"])
def test_release_tag_rejects_anything_else(release):
    with pytest.raises(ValueError):
        build_images.release_tag(release, "amd64")


def test_release_tag_rejects_non_ascii_digits():
    with pytest.raises(ValueError):
        build_images.release_tag("20261110.1٣", "amd64")
