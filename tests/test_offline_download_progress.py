"""Progress lines for the packages deploy-openwrt.sh downloads for an AP
with no internet, with a fake curl (no network or device needed)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "scripts" / "deploy-openwrt.sh"
BASH = shutil.which("bash") or "/bin/bash"

# A fake curl: -o FILE and the URL come from the arguments. A URL listed in
# $FAKE/missing fails like a 404; any other gets the size in $FAKE/sizes
# (URL SIZE per line) and prints it for -w '%{size_download}'.
FAKE_CURL = r"""#!/bin/sh
out=""; url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o) out=$2; shift 2 ;;
    -w) shift 2 ;;
    -*) shift ;;
    *) url=$1; shift ;;
  esac
done
grep -qx "$url" "$FAKE/missing" 2>/dev/null && exit 22
size=$(awk -v u="$url" '$1 == u { print $2 }' "$FAKE/sizes")
size=${size:-0}
head -c "$size" /dev/zero > "$out"
printf '%s' "$size"
"""

FEEDS = "https://feed.example/base/packages.adb https://feed.example/extra/packages.adb"


def _helpers() -> str:
    text = DEPLOY.read_text()
    start = text.index("# --- offline download helpers")
    end = text.index("# --- end of offline download helpers ---")
    return text[start:end]


def _run(tmp_path, names, sizes, missing=(), feeds=FEEDS):
    fake = tmp_path / "fake"
    (fake / "bin").mkdir(parents=True)
    curl = fake / "bin" / "curl"
    curl.write_text(FAKE_CURL)
    curl.chmod(0o755)
    (fake / "sizes").write_text("".join(f"{u} {n}\n" for u, n in sizes.items()))
    (fake / "missing").write_text("".join(f"{u}\n" for u in missing))
    work = tmp_path / "work"
    script = (
        "set -euo pipefail\n"
        + _helpers()
        + f'fetch_package_files "{work}" "{feeds}" "{names}"\n'
        + 'echo "COUNT=$FETCHED_COUNT BYTES=$FETCHED_BYTES TOTAL=$(human_size "$FETCHED_BYTES")"\n'
    )
    result = subprocess.run(
        [BASH, "-c", script],
        capture_output=True,
        text=True,
        env={"PATH": f"{fake / 'bin'}:/usr/bin:/bin", "FAKE": str(fake)},
        timeout=30,
    )
    return result, work


def test_prints_one_numbered_line_per_package(tmp_path):
    base = "https://feed.example/base/"
    result, work = _run(
        tmp_path,
        "python3-3.13.apk\nlldpd-1.0.apk",
        {base + "python3-3.13.apk": 2_500_000, base + "lldpd-1.0.apk": 4321},
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0] == "Downloading 2 packages on this computer"
    assert lines[1] == "[1/2] python3-3.13.apk  2.4 MB"
    assert lines[2] == "[2/2] lldpd-1.0.apk  5 KB"
    assert lines[3] == "COUNT=2 BYTES=2504321 TOTAL=2.4 MB"
    assert (work / "files" / "feed.example/base/python3-3.13.apk").stat().st_size == 2_500_000


def test_tries_the_next_feed_and_warns_when_none_has_it(tmp_path):
    base = "https://feed.example/base/"
    extra = "https://feed.example/extra/"
    result, work = _run(
        tmp_path,
        "usteer-1.apk\ngone-1.apk",
        {extra + "usteer-1.apk": 2048},
        missing=(base + "usteer-1.apk", base + "gone-1.apk", extra + "gone-1.apk"),
    )
    assert result.returncode == 0, result.stderr
    assert "[1/2] usteer-1.apk  2 KB" in result.stdout
    assert "gone-1.apk" not in result.stdout
    assert "Warning: could not download gone-1.apk" in result.stderr
    assert "COUNT=1 BYTES=2048" in result.stdout
    assert not (work / "files" / "feed.example/base/usteer-1.apk").exists()


def test_numbers_are_padded_to_the_total_width(tmp_path):
    base = "https://feed.example/base/"
    names = [f"p{i}.apk" for i in range(10)]
    result, _ = _run(tmp_path, "\n".join(names), {base + n: 100 for n in names})
    assert result.returncode == 0, result.stderr
    assert "[ 1/10] p0.apk  1 KB" in result.stdout
    assert "[10/10] p9.apk  1 KB" in result.stdout


@pytest.mark.parametrize(
    ("size", "shown"), [(0, "0 KB"), (1, "1 KB"), (1024, "1 KB"), (1048576, "1.0 MB")]
)
def test_human_size(size, shown):
    result = subprocess.run(
        [BASH, "-c", _helpers() + f'human_size "{size}"'],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.stdout == shown


def test_deploy_uses_the_helpers_and_shows_the_copy_size():
    text = DEPLOY.read_text()
    body = text[text.index("offline_packages() {") :]
    body = body[: body.index("\n}\n")]
    assert 'fetch_package_files "$work" "$feeds" "$names"' in body
    assert "($(human_size \"$FETCHED_BYTES\")) to the AP" in body


def test_a_package_in_two_feeds_of_the_same_kind_is_saved_for_both(tmp_path):
    # An image with OpenWrt's feeds and a mirror's: apk may pick either copy
    # (seen on a D-Link M30 with eko.one.pl feeds, 2026-12-18).
    feeds = (
        "https://downloads.example/releases/x/packages/arch/base/packages.adb "
        "https://downloads.example/releases/x/packages/arch/luci/packages.adb "
        "https://mirror.example/x/packages/arch/base/packages.adb"
    )
    sizes = {
        "https://downloads.example/releases/x/packages/arch/base/a-1.apk": 2048,
        "https://mirror.example/x/packages/arch/base/a-1.apk": 2048,
    }
    missing = ["https://downloads.example/releases/x/packages/arch/luci/a-1.apk"]
    result, work = _run(tmp_path, "a-1.apk", sizes, missing, feeds)
    assert result.returncode == 0, result.stderr
    files = work / "files"
    assert (files / "downloads.example/releases/x/packages/arch/base/a-1.apk").exists()
    assert (files / "mirror.example/x/packages/arch/base/a-1.apk").exists()
    # Not tried in a feed of another kind.
    assert not (files / "downloads.example/releases/x/packages/arch/luci/a-1.apk").exists()
    assert "[1/1] a-1.apk  2 KB" in result.stdout
    assert "COUNT=1 BYTES=4096" in result.stdout
