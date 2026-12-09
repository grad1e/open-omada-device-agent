"""The dnsmasq -> dnsmasq-full swap in deploy-openwrt.sh, with a fake opkg."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SH = shutil.which("sh") or "/bin/sh"

FAKE_OPKG = r"""#!/bin/sh
echo "opkg $*" >> "$FAKE/calls"
case "$1" in
  list-installed) grep -x "$2" "$FAKE/installed" | sed 's/$/ - 1.0/' ;;
  download)
    grep -qx "$2" "$FAKE/fetch_fails" 2>/dev/null && exit 1
    touch "$2_2.90-r1_aarch64.ipk" ;;
  remove)
    grep -vx "$2" "$FAKE/installed" > "$FAKE/i2"; mv "$FAKE/i2" "$FAKE/installed" ;;
  install)
    name=$(basename "$2" | sed 's/_.*//')
    grep -qx "$name" "$FAKE/add_fails" 2>/dev/null && exit 1
    echo "$name" >> "$FAKE/installed" ;;
esac
exit 0
"""


def _swap_block(work: Path) -> str:
    text = (ROOT / "scripts" / "deploy-openwrt.sh").read_text()
    start = text.index("# dnsmasq-full replaces dnsmasq")
    end = text.index("# openNDS starts on br-lan")
    block = text[start:end].replace("/tmp/open-omada-packages", str(work / "pkgs"))
    return (
        "set -eu\nPM=opkg\n"
        'pm_installed() { [ -n "$(opkg list-installed "$1" 2>/dev/null)" ]; }\n'
        + block
    )


def _run(tmp_path, *, fetch_fails=(), add_fails=()):
    fake = tmp_path / "fake"
    (fake / "bin").mkdir(parents=True)
    (fake / "bin" / "opkg").write_text(FAKE_OPKG)
    (fake / "bin" / "opkg").chmod(0o755)
    (fake / "installed").write_text("dnsmasq\n")
    (fake / "fetch_fails").write_text("".join(f"{p}\n" for p in fetch_fails))
    (fake / "add_fails").write_text("".join(f"{p}\n" for p in add_fails))
    result = subprocess.run(
        [SH, "-c", _swap_block(tmp_path)],
        capture_output=True,
        text=True,
        env={"PATH": f"{fake / 'bin'}:/usr/bin:/bin", "FAKE": str(fake)},
        timeout=30,
    )
    return result, (fake / "installed").read_text().split()


def test_swap_installs_dnsmasq_full(tmp_path):
    result, installed = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert installed == ["dnsmasq-full"]


def test_failed_install_puts_dnsmasq_back(tmp_path):
    result, installed = _run(tmp_path, add_fails=("dnsmasq-full",))
    assert result.returncode == 0, result.stderr
    assert installed == ["dnsmasq"]
    assert "putting dnsmasq back" in result.stderr


@pytest.mark.parametrize("missing", ["dnsmasq-full", "dnsmasq"])
def test_nothing_is_removed_without_both_downloads(tmp_path, missing):
    result, installed = _run(tmp_path, fetch_fails=(missing,))
    assert result.returncode == 0, result.stderr
    assert installed == ["dnsmasq"]
    assert "keeping dnsmasq" in result.stderr
