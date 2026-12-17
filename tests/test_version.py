from importlib.metadata import version

import pytest

from agent_orc import __version__
from agent_orc.cli import main


def test_version_is_the_installed_packages() -> None:
    assert __version__ == version("agent-orc")


def test_cli_prints_the_version(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.argv", ["agent-orc", "--version"])
    with pytest.raises(SystemExit) as stopped:
        main()
    assert stopped.value.code == 0
    assert capsys.readouterr().out.strip() == f"agent-orc {__version__}"
