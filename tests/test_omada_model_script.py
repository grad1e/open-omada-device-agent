"""scripts/omada_model.py and the deploy script's "Shows in the controller as" line."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "omada_model.py"
IW_LIST = ROOT / "tests" / "fixtures" / "iw_list_jio_6101_ax3000.txt"


def _model(stdin: str, bands: str = "2g,5g") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), bands],
        input=stdin, capture_output=True, text=True, timeout=30,
    )


def test_prints_the_model_the_agent_picks():
    result = _model(IW_LIST.read_text())
    assert result.returncode == 0, result.stderr
    assert result.stdout == "EAP683 UR\texact\n"


def test_no_radios_prints_nothing():
    result = _model("")
    assert result.returncode == 1
    assert result.stdout == ""


def _model_line_snippet() -> str:
    text = (ROOT / "scripts" / "deploy-openwrt.sh").read_text()
    match = re.search(r"# --- model line .*?\n(.*?)# --- end of model line ---", text, re.S)
    assert match
    return match.group(1)


def _run_snippet(tmp_path: Path, env_lines: str, country: str = "00") -> str:
    remote = tmp_path / "agent"
    (remote / "scripts").mkdir(parents=True)
    (remote / "scripts" / "omada_model.py").symlink_to(SCRIPT)
    (remote / "src").symlink_to(ROOT / "src")
    (remote / ".env").write_text(env_lines)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    iw = bin_dir / "iw"
    iw.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{tmp_path}/iw-calls"\n'
        f'if [ "$1 $2" = "reg get" ]; then printf "global\\ncountry {country}: DFS-UNSET\\n"; exit 0; fi\n'
        'if [ "$1" = reg ]; then exit 0; fi\n'
        f"cat '{IW_LIST}'\n"
    )
    iw.chmod(0o755)
    sleep = bin_dir / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}",
               REMOTE_DIR=str(remote), REMOTE_PYTHON=sys.executable)
    result = subprocess.run(["sh", "-s"], input=_model_line_snippet(), capture_output=True,
                            text=True, env=env, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_deploy_shows_the_matched_model_with_auto(tmp_path):
    assert _run_snippet(tmp_path, "OMADA_DEVICE_MODEL=auto\nOMADA_RADIO_BANDS=2g,5g\n") == "EAP683 UR\n"


def test_deploy_shows_a_model_set_in_the_env(tmp_path):
    assert _run_snippet(tmp_path, 'OMADA_DEVICE_MODEL="EAP650"\n') == "EAP650\n"


def test_deploy_shows_the_model_when_the_country_is_already_set(tmp_path):
    env = "OMADA_DEVICE_MODEL=auto\nOMADA_RADIO_BANDS=2g,5g\nOMADA_WIFI_COUNTRY=de\n"
    assert _run_snippet(tmp_path, env, country="DE") == "EAP683 UR\n"
    assert "reg set" not in (tmp_path / "iw-calls").read_text()


def test_deploy_leaves_a_running_ap_with_another_country_alone(tmp_path):
    # Switching the country of an AP that serves clients can drop them or
    # restart a DFS wait, so the line says nothing instead.
    env = "OMADA_DEVICE_MODEL=auto\nOMADA_RADIO_BANDS=2g,5g\nOMADA_WIFI_COUNTRY=IN\n"
    assert _run_snippet(tmp_path, env, country="DE") == ""
    assert "reg set" not in (tmp_path / "iw-calls").read_text()


def test_deploy_reads_the_radios_under_the_country_the_agent_will_set(tmp_path):
    # Power limits change with the country, and the match uses them: a fresh
    # D-Link M30 matched AP7650 with no country and EAP650 under IN. A fresh
    # AP has no country yet, so the line must switch to it for the read.
    env = "OMADA_DEVICE_MODEL=auto\nOMADA_RADIO_BANDS=2g,5g\nOMADA_WIFI_COUNTRY=IN\n"
    assert _run_snippet(tmp_path, env) == "EAP683 UR\n"
    calls = (tmp_path / "iw-calls").read_text().splitlines()
    assert calls == ["reg get", "reg set IN", "list", "reg set 00"]
