import plistlib
from pathlib import Path

import pytest

from agentstack.daemon import launchd, systemd

ARGV = ["/opt/homebrew/bin/ollama", "serve"]
ENV = {"OLLAMA_HOST": "127.0.0.1:8000", "PATH": "/usr/bin"}
VLLM_JSON = '{"method":"mtp","num_speculative_tokens":3}'


def test_plist_is_valid_and_keeps_server_alive(tmp_path: Path) -> None:
    data = plistlib.loads(launchd.render_plist(ARGV, ENV, tmp_path / "b.log"))
    assert data["Label"] == "com.agentstack.model"
    assert data["ProgramArguments"] == ARGV
    assert data["EnvironmentVariables"]["OLLAMA_HOST"] == "127.0.0.1:8000"
    assert data["RunAtLoad"] is True
    assert data["KeepAlive"] is True
    assert data["StandardOutPath"] == str(tmp_path / "b.log")


def test_launchd_plist_path_is_in_launch_agents(tmp_path: Path) -> None:
    expected = tmp_path / "Library/LaunchAgents/com.agentstack.model.plist"
    assert launchd.plist_path(tmp_path) == expected


def test_launchd_install_writes_plist_and_bootstraps(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str]) -> int:
        calls.append(argv)
        return 0

    path = launchd.install(ARGV, ENV, home=tmp_path, run=run, log_path=tmp_path / "log" / "b.log")
    assert plistlib.loads(path.read_bytes())["ProgramArguments"] == ARGV
    assert calls[-1][:2] == ["launchctl", "bootstrap"]
    assert calls[-1][-1] == str(path)


def test_launchd_install_fails_when_bootstrap_fails(tmp_path: Path) -> None:
    def run(argv: list[str]) -> int:
        return 1 if argv[1] == "bootstrap" else 0

    with pytest.raises(RuntimeError, match="bootstrap failed"):
        launchd.install(ARGV, ENV, home=tmp_path, run=run, log_path=tmp_path / "b.log")


def test_launchd_uninstall_removes_plist(tmp_path: Path) -> None:
    path = launchd.install(ARGV, ENV, home=tmp_path, run=lambda _a: 0, log_path=tmp_path / "b.log")
    launchd.uninstall(home=tmp_path, run=lambda _a: 0)
    assert not path.exists()


def test_launchd_status_reports_installed_and_loaded(tmp_path: Path) -> None:
    launchd.install(ARGV, ENV, home=tmp_path, run=lambda _a: 0, log_path=tmp_path / "b.log")
    state = launchd.status(home=tmp_path, run=lambda _a: 0)
    assert (state.installed, state.loaded) == (True, True)


def test_systemd_unit_has_sections_and_restart(tmp_path: Path) -> None:
    unit = systemd.render_unit(ARGV, ENV, tmp_path / "b.log")
    assert "[Unit]" in unit
    assert "[Service]" in unit
    assert "WantedBy=default.target" in unit
    assert 'ExecStart="/opt/homebrew/bin/ollama" "serve"' in unit
    assert 'Environment="OLLAMA_HOST=127.0.0.1:8000"' in unit
    assert "Restart=on-failure" in unit
    assert f"StandardOutput=append:{tmp_path / 'b.log'}" in unit


def test_systemd_unit_escapes_specifiers_and_quotes() -> None:
    unit = systemd.render_unit(["run", VLLM_JSON, "100%", "$HOME"], {})
    assert '"{\\"method\\":\\"mtp\\",\\"num_speculative_tokens\\":3}"' in unit
    assert '"100%%"' in unit
    assert '"$$HOME"' in unit


def test_systemd_install_reloads_and_enables(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str]) -> int:
        calls.append(argv)
        return 0

    path = systemd.install(ARGV, ENV, home=tmp_path, run=run, log_path=tmp_path / "b.log")
    assert path == tmp_path / ".config/systemd/user/agentstack-model.service"
    assert calls[0] == ["systemctl", "--user", "daemon-reload"]
    assert calls[1][:4] == ["systemctl", "--user", "enable", "--now"]


def test_systemd_status_reports_inactive(tmp_path: Path) -> None:
    state = systemd.status(home=tmp_path, run=lambda _a: 3)
    assert (state.installed, state.loaded) == (False, False)
