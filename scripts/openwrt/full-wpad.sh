#!/bin/sh
# Replace wpad-basic with the full wpad, and add usteer, on an OpenWrt AP.
#
# An EAP always has 802.11v roaming and WPA-Enterprise. wpad-basic has
# neither, so the agent cannot offer Non-Stick Roaming, Band Steering or
# WPA-Enterprise SSIDs to the controller. The deploy script copies this file
# to the AP and runs it detached: removing wpad-basic stops hostapd, so Wi-Fi
# is down until the new wpad starts, and an SSH session over that Wi-Fi would
# end in the middle.
#
# apk swaps both packages in one transaction, so a failed swap changes
# nothing. opkg cannot: there both the full and the basic package are
# downloaded before anything is removed, so a failed install puts
# wpad-basic back. (apk cannot install a downloaded file: OpenWrt signs the
# package index, not each file.)
#
# Usage: full-wpad.sh [WORK_DIR]. Writes "done", "skipped: ..." or
# "failed: ..." to WORK_DIR/status when it ends.
set -u

WORK="${1:-/tmp/open-omada-wpad}"
INIT_DIR="${OPEN_OMADA_INIT_DIR:-/etc/init.d}"
WAIT_SECONDS="${OPEN_OMADA_WPAD_WAIT:-20}"
mkdir -p "$WORK"
STATUS="$WORK/status"
rm -f "$STATUS"

finish() {
    echo "$1" > "$STATUS"
    echo "full-wpad: $1"
    exit 0
}

if command -v apk >/dev/null 2>&1; then
    PM=apk
elif command -v opkg >/dev/null 2>&1; then
    PM=opkg
else
    finish "skipped: neither apk nor opkg found"
fi

installed() {
    if [ "$PM" = apk ]; then
        apk info 2>/dev/null
    else
        opkg list-installed 2>/dev/null | cut -d' ' -f1
    fi
}

download() {
    # opkg only: download package $1 into $WORK; print the file's path.
    (cd "$WORK" && opkg download "$1" >/dev/null 2>&1) || return 1
    ls "$WORK/$1"_*.ipk 2>/dev/null | head -n 1
}

hostapd_running() {
    i=0
    while [ "$i" -lt "$WAIT_SECONDS" ]; do
        pgrep hostapd >/dev/null 2>&1 && return 0
        sleep 1
        i=$((i + 1))
    done
    return 1
}

start_wpad() {
    "$INIT_DIR/wpad" enable >/dev/null 2>&1 || true
    "$INIT_DIR/wpad" restart >/dev/null 2>&1 || true
    wifi up >/dev/null 2>&1 || true
    if ! hostapd_running; then
        wifi up >/dev/null 2>&1 || true
        hostapd_running
    fi
}

# After a failed step: restart Wi-Fi only if the packages changed, so a deploy
# to an AP without internet does not drop its Wi-Fi for nothing.
recover_wpad() {
    if installed | grep -qx "$basic" && ! installed | grep -qx "$full"; then
        return 0
    fi
    start_wpad
}

# usteer: Band Steering. The agent keeps it stopped until the controller
# turns Band Steering on.
add_usteer() {
    installed | grep -qx usteer && return 0
    if [ "$PM" = apk ]; then
        apk add usteer >/dev/null 2>&1 || return 0
    else
        opkg install usteer >/dev/null 2>&1 || return 0
    fi
    "$INIT_DIR/usteer" stop >/dev/null 2>&1 || true
    "$INIT_DIR/usteer" disable >/dev/null 2>&1 || true
    echo "full-wpad: usteer installed"
}

basic=$(installed | grep -E '^wpad-basic(-[a-z0-9]+)?$' | head -n 1)
if [ -z "$basic" ]; then
    add_usteer
    if installed | grep -qE '^wpad(-[a-z0-9]+)?$'; then
        finish "skipped: full wpad already installed"
    fi
    finish "skipped: no wpad-basic package installed"
fi
full="wpad${basic#wpad-basic}"

if [ "$PM" = apk ]; then
    apk update >/dev/null 2>&1 || true
    echo "full-wpad: replacing $basic with $full (Wi-Fi is down for a few seconds)"
    if ! apk add "$full" "!$basic"; then
        recover_wpad
        finish "failed: could not install $full; kept $basic"
    fi
else
    opkg update >/dev/null 2>&1 || true
    full_file=$(download "$full")
    [ -n "$full_file" ] || finish "failed: could not download $full; kept $basic"
    basic_file=$(download "$basic")
    [ -n "$basic_file" ] || finish "failed: could not download $basic to roll back to; kept $basic"
    echo "full-wpad: replacing $basic with $full (Wi-Fi is down for a few seconds)"
    if ! opkg remove "$basic"; then
        recover_wpad
        finish "failed: could not remove $basic; kept it"
    fi
    if ! opkg install "$full_file"; then
        opkg install "$basic_file" || true
        start_wpad
        finish "failed: could not install $full; put $basic back"
    fi
fi
if ! start_wpad; then
    finish "failed: hostapd did not start after installing $full; run: $INIT_DIR/wpad restart && wifi up"
fi
add_usteer
finish "done"
