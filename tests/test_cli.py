import os

import pytest

from open_omada_device_agent import bootstrap, cli


def _fail_settings():
    raise RuntimeError("stop after --workdir")


def test_workdir_changes_directory_before_loading_settings(tmp_path, monkeypatch):
    monkeypatch.chdir(os.getcwd())
    monkeypatch.setattr(bootstrap.AgentSettings, "from_environment", staticmethod(_fail_settings))
    monkeypatch.setattr("sys.argv", ["open-omada-agent", "--workdir", str(tmp_path)])

    with pytest.raises(SystemExit) as exit_info:
        cli.main()

    assert exit_info.value.code == 2
    assert os.path.realpath(os.getcwd()) == os.path.realpath(tmp_path)


def test_missing_workdir_exits_with_configuration_error(tmp_path, monkeypatch):
    monkeypatch.chdir(os.getcwd())
    monkeypatch.setattr("sys.argv", ["open-omada-agent", "--workdir", str(tmp_path / "missing")])

    with pytest.raises(SystemExit) as exit_info:
        cli.main()

    assert exit_info.value.code == 2


def test_bad_env_value_is_a_configuration_error_not_a_traceback(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    src = Path(cli.__file__).resolve().parents[1]
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(src), "OMADA_DISCOVERY_PORT": "not-a-number"}
    result = subprocess.run(
        [sys.executable, "-c", "from open_omada_device_agent import cli; cli.main()", "--workdir", str(tmp_path)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )

    assert result.returncode == 2
    assert "configuration error" in result.stderr
    assert "Traceback" not in result.stderr
