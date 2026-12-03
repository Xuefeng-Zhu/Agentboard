import time
from unittest.mock import MagicMock, Mock

import pytest

from scripts import demo


@pytest.fixture
def fake_server(tmp_path, monkeypatch):
    # The launcher runs python -m agentboard.cli from the current directory.
    package = tmp_path / "agentboard"
    package.mkdir()
    (package / "__init__.py").touch()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(demo.socket, "create_connection", Mock(side_effect=ConnectionRefusedError))
    return package / "cli.py"


def test_timeout_shows_last_40_lines(fake_server, tmp_path):
    fake_server.write_text(
        "import time\n"
        "for n in range(50): print(f'startup line {n}')\n"
        "time.sleep(30)\n"
    )
    with pytest.raises(RuntimeError, match="Timed out after 1s") as exc:
        demo.start_demo_server(tmp_path, port=1234, timeout=1)
    assert str(exc.value).splitlines()[-40:] == [f"startup line {n}" for n in range(10, 50)]
    assert "startup line 9\n" not in str(exc.value)


def test_early_exit_reports_stderr_immediately(fake_server, tmp_path):
    fake_server.write_text("import sys\nprint('cannot load board', file=sys.stderr)\nsys.exit(1)\n")
    started = time.monotonic()
    with pytest.raises(RuntimeError, match="exited with code 1") as exc:
        demo.start_demo_server(tmp_path, port=1234, timeout=10)
    assert time.monotonic() - started < 5
    assert "cannot load board" in str(exc.value)


def test_slow_startup_reports_progress_once(monkeypatch, capsys):
    monkeypatch.setattr(demo, "time", Mock(monotonic=Mock(side_effect=[0, 0, 5, 6])))
    probe = Mock(side_effect=[ConnectionRefusedError, ConnectionRefusedError, MagicMock()])
    monkeypatch.setattr(demo.socket, "create_connection", probe)
    demo.wait_for_port("localhost", 1234, Mock(poll=Mock(return_value=None)), timeout=10)
    assert capsys.readouterr().out.splitlines() == ["waiting for AgentBoard server... (5s)"]


def test_startup_timeout_configuration(monkeypatch):
    monkeypatch.delenv("AGENTBOARD_DEMO_STARTUP_TIMEOUT", raising=False)
    assert demo.build_parser().parse_args([]).startup_timeout == 60
    monkeypatch.setenv("AGENTBOARD_DEMO_STARTUP_TIMEOUT", "90.5")
    parser = demo.build_parser()
    assert parser.parse_args([]).startup_timeout == 90.5
    assert parser.parse_args(["--startup-timeout", "120"]).startup_timeout == 120
