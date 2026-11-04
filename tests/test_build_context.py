"""The Docker build context is an explicit allow-list that must equal what the Dockerfile copies from it."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def _copy_sources() -> set[str]:
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8").replace("\\\n", " ")
    sources = set()
    for line in text.splitlines():
        words = line.split()
        if not words or words[0] != "COPY" or any(word.startswith("--from=") for word in words):
            continue
        args = [word for word in words[1:] if not word.startswith("--")]
        sources.update(args[:-1])  # the last argument is the destination
    return sources


def _rules() -> list[str]:
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_dockerignore_starts_by_excluding_everything():
    assert _rules()[0] == "**"


def test_dockerignore_allows_exactly_the_copied_files():
    allowed = {rule[1:] for rule in _rules() if rule.startswith("!")}
    assert allowed == {"Dockerfile", ".dockerignore"} | _copy_sources()


def test_dockerignore_never_re_includes_a_directory_or_pattern():
    # `!docs/` would bring every file under docs/ back into the context.
    for rule in _rules():
        if rule.startswith("!"):
            assert not rule.endswith("/") and not re.search(r"[*?\[]", rule), rule
            assert (ROOT / rule[1:]).is_file(), rule
