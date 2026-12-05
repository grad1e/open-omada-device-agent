"""scripts/openwrt/full-wpad.sh with fake package managers (no device needed)."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "openwrt" / "full-wpad.sh"
SH = shutil.which("sh") or "/bin/sh"

# A fake apk: installed packages live in $FAKE/installed, one per line.
FAKE_APK = r"""#!/bin/sh
echo "apk $*" >> "$FAKE/calls"
case "$1" in
  info) cat "$FAKE/installed" ;;
  update) ;;
  add)
    shift
    # One transaction: fail before changing anything.
    for p in "$@"; do
      case "$p" in !*) ;; *) grep -qx "$p" "$FAKE/add_fails" 2>/dev/null && exit 1 ;; esac
    done
    for p in "$@"; do
      case "$p" in
        !*) grep -vx "${p#!}" "$FAKE/installed" > "$FAKE/i2"; mv "$FAKE/i2" "$FAKE/installed"
            rm -f "$FAKE/hostapd" ;;
        *) echo "$p" >> "$FAKE/installed" ;;
      esac
    done ;;
esac
exit 0
"""

FAKE_OPKG = r"""#!/bin/sh
echo "opkg $*" >> "$FAKE/calls"
case "$1" in
  list-installed) sed 's/$/ - 1.0/' "$FAKE/installed" ;;
  update) ;;
  download)
    grep -qx "$2" "$FAKE/fetch_fails" 2>/dev/null && exit 1
    touch "$2_2023.09.01-r1_aarch64.ipk" ;;
  remove)
    grep -qx "$2" "$FAKE/remove_fails" 2>/dev/null && exit 1
    grep -vx "$2" "$FAKE/installed" > "$FAKE/i2"; mv "$FAKE/i2" "$FAKE/installed"
    rm -f "$FAKE/hostapd" ;;
  install)
    name=$(basename "$2" | sed 's/_.*//')
    grep -qx "$name" "$FAKE/add_fails" 2>/dev/null && exit 1
    echo "$name" >> "$FAKE/installed" ;;
esac
exit 0
"""

FAKE_WIFI = r"""#!/bin/sh
echo "wifi $*" >> "$FAKE/calls"
[ -f "$FAKE/hostapd_never" ] || touch "$FAKE/hostapd"
"""

FAKE_PGREP = r"""#!/bin/sh
[ -f "$FAKE/hostapd" ]
"""

FAKE_INIT = r"""#!/bin/sh
echo "init $(basename "$0") $*" >> "$FAKE/calls"
"""


def _write(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def fake(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    init = tmp_path / "init.d"
    bin_dir.mkdir()
    init.mkdir()
    _write(bin_dir / "wifi", FAKE_WIFI)
    _write(bin_dir / "pgrep", FAKE_PGREP)
    _write(bin_dir / "sleep", "#!/bin/sh\nexit 0\n")
    _write(init / "wpad", FAKE_INIT)
    _write(init / "usteer", FAKE_INIT)
    (tmp_path / "hostapd").touch()
    return tmp_path


def run(fake: Path, pm: str | None, installed: list[str]) -> tuple[str, list[str], list[str]]:
    if pm is not None:
        _write(fake / "bin" / pm, FAKE_APK if pm == "apk" else FAKE_OPKG)
    (fake / "installed").write_text("".join(f"{p}\n" for p in installed))
    env = dict(os.environ)
    # Only the fake tools and the basics a shell script needs.
    basics = fake / "basics"
    basics.mkdir(exist_ok=True)
    for tool in ("cat", "grep", "ls", "head", "mkdir", "rm", "touch", "mv", "sed", "cut", "basename"):
        found = shutil.which(tool)
        if found and not (basics / tool).exists():
            (basics / tool).symlink_to(found)
    env.update(
        PATH=f"{fake / 'bin'}:{basics}",
        FAKE=str(fake),
        OPEN_OMADA_INIT_DIR=str(fake / "init.d"),
        OPEN_OMADA_WPAD_WAIT="2",
    )
    work = fake / "work"
    result = subprocess.run([SH, str(SCRIPT), str(work)], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    status = (work / "status").read_text().strip()
    calls = (fake / "calls").read_text().splitlines() if (fake / "calls").exists() else []
    return status, (fake / "installed").read_text().split(), calls


def test_replaces_wpad_basic_with_full_wpad_and_adds_usteer(fake):
    status, installed, calls = run(fake, "apk", ["python3", "wpad-basic-mbedtls"])
    assert status == "done"
    assert "wpad-basic-mbedtls" not in installed
    assert "wpad-mbedtls" in installed and "usteer" in installed
    # One apk transaction swaps them, so a failure changes nothing.
    assert "apk add wpad-mbedtls !wpad-basic-mbedtls" in calls
    assert not any(c.startswith("apk del") for c in calls)
    assert "init wpad enable" in calls and "init wpad restart" in calls and "wifi up" in calls
    # usteer stays off until the controller turns Band Steering on.
    assert "init usteer stop" in calls and "init usteer disable" in calls


def test_works_with_opkg(fake):
    status, installed, calls = run(fake, "opkg", ["wpad-basic-wolfssl"])
    assert status == "done"
    assert "wpad-wolfssl" in installed and "wpad-basic-wolfssl" not in installed
    # opkg cannot swap in one go: both packages are downloaded first.
    assert calls.index("opkg download wpad-wolfssl") < calls.index("opkg remove wpad-basic-wolfssl")
    assert calls.index("opkg download wpad-basic-wolfssl") < calls.index("opkg remove wpad-basic-wolfssl")


def test_plain_wpad_basic_becomes_wpad(fake):
    status, installed, _ = run(fake, "apk", ["wpad-basic"])
    assert status == "done"
    assert "wpad" in installed


def test_full_wpad_already_installed_only_adds_usteer(fake):
    status, installed, calls = run(fake, "apk", ["wpad-mbedtls"])
    assert status == "skipped: full wpad already installed"
    assert "usteer" in installed
    assert not any(c.startswith("apk del") for c in calls)


def test_failed_apk_swap_keeps_wpad_basic(fake):
    (fake / "add_fails").write_text("wpad-mbedtls\n")
    status, installed, calls = run(fake, "apk", ["wpad-basic-mbedtls"])
    assert status == "failed: could not install wpad-mbedtls; kept wpad-basic-mbedtls"
    assert "wpad-basic-mbedtls" in installed
    # Nothing changed (no internet, for example), so Wi-Fi is left alone.
    assert "wifi up" not in calls
    assert "init wpad restart" not in calls


def test_opkg_failed_download_keeps_wpad_basic(fake):
    (fake / "fetch_fails").write_text("wpad-wolfssl\n")
    status, installed, calls = run(fake, "opkg", ["wpad-basic-wolfssl"])
    assert status.startswith("failed: could not download wpad-wolfssl")
    assert "wpad-basic-wolfssl" in installed
    assert not any(c.startswith("opkg remove") for c in calls)


def test_opkg_no_rollback_package_means_no_swap(fake):
    (fake / "fetch_fails").write_text("wpad-basic-wolfssl\n")
    status, installed, calls = run(fake, "opkg", ["wpad-basic-wolfssl"])
    assert status.startswith("failed: could not download wpad-basic-wolfssl")
    assert "wpad-basic-wolfssl" in installed
    assert not any(c.startswith("opkg remove") for c in calls)


def test_opkg_failed_remove_leaves_wifi_alone(fake):
    (fake / "remove_fails").write_text("wpad-basic-wolfssl\n")
    status, installed, calls = run(fake, "opkg", ["wpad-basic-wolfssl"])
    assert status == "failed: could not remove wpad-basic-wolfssl; kept it"
    assert "wpad-basic-wolfssl" in installed
    assert "wifi up" not in calls


def test_opkg_failed_install_puts_wpad_basic_back_and_starts_wifi(fake):
    (fake / "add_fails").write_text("wpad-wolfssl\n")
    status, installed, calls = run(fake, "opkg", ["wpad-basic-wolfssl"])
    assert status == "failed: could not install wpad-wolfssl; put wpad-basic-wolfssl back"
    assert "wpad-basic-wolfssl" in installed
    assert "wifi up" in calls


def test_hostapd_not_starting_is_reported(fake):
    (fake / "hostapd_never").touch()
    status, _, calls = run(fake, "apk", ["wpad-basic-mbedtls"])
    assert status.startswith("failed: hostapd did not start")
    # It tries wifi up a second time before giving up.
    assert calls.count("wifi up") == 2


def test_no_package_manager_is_skipped(fake):
    status, _, calls = run(fake, None, [])
    assert status == "skipped: neither apk nor opkg found"
    assert calls == []


def test_deploy_runs_the_swap_detached_and_can_skip_it():
    text = (ROOT / "scripts" / "deploy-openwrt.sh").read_text()
    assert "scripts/openwrt/full-wpad.sh" in text
    # With a pid file: without one, start-stop-daemon refuses while any
    # /bin/sh runs (Observed on OpenWrt 25.12).
    assert "start-stop-daemon -S -b -m -p" in text
    assert "--keep-wpad-basic" in text


def test_deploy_fallback_start_uses_a_pid_file():
    # The agent start without setsid has the same start-stop-daemon trap.
    text = (ROOT / "scripts" / "deploy-openwrt.sh").read_text()
    assert "start-stop-daemon -S -b -x" not in text
    assert "/sbin/start-stop-daemon -S -b -m -p /var/run/open-omada-agent-deploy.pid -x /bin/ash" in text
