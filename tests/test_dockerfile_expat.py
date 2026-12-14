"""The deploy images refuse to build on a libexpat older than 2.7.0 (#535).

python:3.12-slim is pinned by tag only, so the libexpat it links depends on when the image is built. Both Dockerfiles
carry one identical RUN step that checks the version and exits through sys.exit, not assert, so python -O cannot
skip it (#537); these tests run that step's Python against fake versions, since the images themselves are not built
here.
"""

import pyexpat
import shlex
import subprocess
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


def _fake_pyexpat(version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = types.ModuleType("pyexpat")
    fake.EXPAT_VERSION = version  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pyexpat", fake)


def _run(snippet: str, version: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_pyexpat(version, monkeypatch)
    exec(snippet, {})


def _assert_passes(snippet: str) -> None:
    """The snippet ends without an exception, or through sys.exit(0) / sys.exit(None): `python -c` exits 0."""
    try:
        exec(snippet, {})
    except SystemExit as exit_:
        assert exit_.code in (0, None), exit_.code


def _run_optimised(snippet: str, version: str) -> subprocess.CompletedProcess[str]:
    """Run the snippet under python -O in a fresh interpreter whose pyexpat is a fake reporting `version`."""
    prelude = (
        "import sys, types; m = types.ModuleType('pyexpat'); "
        f"m.EXPAT_VERSION = {version!r}; sys.modules['pyexpat'] = m; "
    )
    return subprocess.run(
        [sys.executable, "-I", "-B", "-O", "-c", prelude + snippet],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_each_dockerfile_has_exactly_one_expat_check(dockerfile: str) -> None:
    assert len(_expat_lines(dockerfile)) == 1


def test_both_images_run_the_same_check() -> None:
    assert _snippet(DOCKERFILES[0]) == _snippet(DOCKERFILES[1])


@pytest.mark.parametrize("version", ["expat_2.7.0", "expat_2.9.0", "expat_2.10.1", "expat_3.0.0"])
@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_a_current_expat_passes_and_prints_its_version(
    dockerfile: str, version: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The build log shows which libexpat the image got even when the check passes (#537)."""
    _fake_pyexpat(version, monkeypatch)
    _assert_passes(_snippet(dockerfile))
    assert capsys.readouterr().out == version + "\n"


@pytest.mark.parametrize("version", ["expat_2.6.4", "expat_2.0.1", "expat_1.95.8", "expat_2.6.99"])
@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_an_old_expat_fails_the_build_with_systemexit(
    dockerfile: str, version: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """sys.exit with a string prints it to stderr and exits 1, so the RUN step fails and names the version."""
    snippet = _snippet(dockerfile)
    assert snippet.strip()
    assert "EXPAT_VERSION" in snippet
    with pytest.raises(SystemExit) as info:
        _run(snippet, version, monkeypatch)
    assert info.value.code == "expat too old: " + version
    assert capsys.readouterr().out == version + "\n"


@pytest.mark.parametrize(
    ("version", "error"),
    [
        pytest.param("expat", IndexError, id="no-underscore"),
        pytest.param("", IndexError, id="empty"),
        pytest.param("expat_2.x.0", ValueError, id="non-numeric-part"),
    ],
)
@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_an_unparseable_expat_fails_the_build(
    dockerfile: str,
    version: str,
    error: type[Exception],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No '_' makes split('_')[1] raise IndexError and a non-numeric part makes int() raise ValueError; either is an
    uncaught error that exits non-zero, after the raw version string has been printed."""
    snippet = _snippet(dockerfile)
    assert snippet.strip()
    assert "EXPAT_VERSION" in snippet
    with pytest.raises(error) as info:
        _run(snippet, version, monkeypatch)
    assert type(info.value) is error
    assert capsys.readouterr().out == version + "\n"


def test_the_optimised_run_is_isolated() -> None:
    """-I keeps PYTHON* variables and the user site out of the child, so only the snippet decides the outcome; it also
    drops PYTHONDONTWRITEBYTECODE, hence -B, or -O would write opt-1 .pyc files into the interpreter's stdlib."""
    result = _run_optimised(
        "print(sys.flags.isolated, sys.flags.optimize, sys.flags.dont_write_bytecode)", "expat_2.7.0"
    )
    assert result.stdout == "1 1 1\n", result.stderr


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_the_check_still_fails_an_old_expat_under_python_o(dockerfile: str) -> None:
    """python -O strips assert statements; the check must not depend on one (#537)."""
    result = _run_optimised(_snippet(dockerfile), "expat_2.6.4")
    assert result.returncode != 0
    assert "expat too old: expat_2.6.4" in result.stderr
    assert result.stdout == "expat_2.6.4\n"


@pytest.mark.parametrize("dockerfile", DOCKERFILES)
def test_the_check_passes_a_current_expat_under_python_o(dockerfile: str) -> None:
    result = _run_optimised(_snippet(dockerfile), "expat_2.7.0")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "expat_2.7.0\n"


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
def test_the_check_passes_on_this_interpreters_real_expat(dockerfile: str, capsys: pytest.CaptureFixture[str]) -> None:
    _assert_passes(_snippet(dockerfile))
    assert capsys.readouterr().out == pyexpat.EXPAT_VERSION + "\n"
