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
# Both the full and the basic package are downloaded before anything is
# removed, so a failed install puts wpad-basic back.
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
    # Download package $1 into $WORK; print the file's path.
    if [ "$PM" = apk ]; then
        (cd "$WORK" && apk fetch "$1" >/dev/null 2>&1) || return 1
        ls "$WORK/$1"-[0-9]*.apk 2>/dev/null | head -n 1
    else
        (cd "$WORK" && opkg download "$1" >/dev/null 2>&1) || return 1
        ls "$WORK/$1"_*.ipk 2>/dev/null | head -n 1
    fi
}

install_file() {
    if [ "$PM" = apk ]; then
        apk add "$1"
    else
        opkg install "$1"
    fi
}

remove_pkg() {
    if [ "$PM" = apk ]; then
        apk del "$1"
    else
        opkg remove "$1"
    fi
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

# usteer: Band Steering. The agent keeps it stopped until the controller
# turns Band Steering on.
add_usteer() {
    installed | grep -qx usteer && return 0
    file=$(download usteer) || return 0
    [ -n "$file" ] || return 0
    install_file "$file" >/dev/null 2>&1 || return 0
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

if [ "$PM" = opkg ]; then
    opkg update >/dev/null 2>&1 || true
fi
full_file=$(download "$full")
[ -n "$full_file" ] || finish "failed: could not download $full; kept $basic"
basic_file=$(download "$basic")
[ -n "$basic_file" ] || finish "failed: could not download $basic to roll back to; kept $basic"

echo "full-wpad: replacing $basic with $full (Wi-Fi is down for a few seconds)"
if ! remove_pkg "$basic"; then
    start_wpad
    finish "failed: could not remove $basic; kept it"
fi
if ! install_file "$full_file"; then
    install_file "$basic_file" || true
    start_wpad
    finish "failed: could not install $full; put $basic back"
fi
if ! start_wpad; then
    finish "failed: hostapd did not start after installing $full; run: $INIT_DIR/wpad restart && wifi up"
fi
add_usteer
finish "done"
