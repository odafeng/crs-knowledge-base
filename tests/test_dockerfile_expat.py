"""The deploy images refuse to build on a libexpat older than 2.7.0 (#535).

python:3.12-slim is pinned by tag only, so the libexpat it links depends on when the image is built. Both Dockerfiles
carry one identical RUN step that asserts the version; these tests run that step's Python against fake versions,
since the images themselves are not built here.
"""

import pyexpat
import shlex
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILES = ("worker/Dockerfile", "apps/api/Dockerfile")


def _lines(dockerfile: str) -> list[str]:
    return (ROOT / dockerfile).read_text(encoding="utf-8").splitlines()


def _expat_lines(dockerfile: str) -> list[tuple[int, str]]:
    return [(i, line) for i, line in enumerate(_lines(dockerfile)) if "EXPAT_VERSION" in line]


def _snippet(dockerfile: str) -> str:
    """The Python source of the RUN python -c "..." line that checks the expat version."""
    [(_i, line)] = _expat_lines(dockerfile)
    words = shlex.split(line)
    assert words[:3] == ["RUN", "python", "-c"], line
    assert len(words) == 4, line
    return words[3]


def _run(snippet: str, version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = types.ModuleType("pyexpat")
    fake.EXPAT_VERSION = version  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pyexpat", fake)
    exec(snippet, {})


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_each_dockerfile_has_exactly_one_expat_check(dockerfile: str) -> None:
    assert len(_expat_lines(dockerfile)) == 1


def test_both_images_run_the_same_check() -> None:
    assert _snippet(DOCKERFILES[0]) == _snippet(DOCKERFILES[1])


@pytest.mark.parametrize("version", ["expat_2.7.0", "expat_2.9.0", "expat_2.10.1", "expat_3.0.0"])
@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_a_current_expat_passes(dockerfile: str, version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(_snippet(dockerfile), version, monkeypatch)


@pytest.mark.parametrize("version", ["expat_2.6.4", "expat_2.0.1", "expat_1.95.8", "expat_2.6.99", "expat", ""])
@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_an_old_or_unparseable_expat_fails_the_build(
    dockerfile: str, version: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    snippet = _snippet(dockerfile)
    assert snippet.strip()
    assert "EXPAT_VERSION" in snippet
    with pytest.raises(Exception):  # noqa: B017 - any exception makes `RUN python -c` exit non-zero
        _run(snippet, version, monkeypatch)


def test_the_worker_checks_right_after_its_base_image() -> None:
    lines = _lines("worker/Dockerfile")
    [(at, _line)] = _expat_lines("worker/Dockerfile")
    code = [i for i, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")]
    from_at = next(i for i in code if lines[i].startswith("FROM python:3.12-slim"))
    assert code[code.index(from_at) + 1] == at
    assert at < min(i for i in code if lines[i].startswith("USER "))


def test_the_api_checks_in_its_runtime_stage_before_dropping_root() -> None:
    lines = _lines("apps/api/Dockerfile")
    [(at, _line)] = _expat_lines("apps/api/Dockerfile")
    last_from = max(i for i, line in enumerate(lines) if line.startswith("FROM "))
    assert lines[last_from].startswith("FROM python:3.12-slim")
    users = [i for i, line in enumerate(lines) if line.startswith("USER ")]
    assert last_from < at < min(users)


@pytest.mark.skipif(
    tuple(int(p) for p in pyexpat.EXPAT_VERSION.split("_")[1].split(".")) < (2, 7, 0),
    reason=f"this interpreter links {pyexpat.EXPAT_VERSION}, older than the 2.7.0 the images require",
)
@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_the_check_passes_on_this_interpreters_real_expat(dockerfile: str) -> None:
    exec(_snippet(dockerfile), {})
