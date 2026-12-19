#!/usr/bin/env bash
set -euo pipefail

OPENWRT_HOST="${OPENWRT_HOST:-}"
REMOTE_DIR="${REMOTE_DIR:-/root/open-omada-device-agent}"
ENV_FILE="${ENV_FILE:-}"
REMOTE_PYTHON="${REMOTE_PYTHON:-/usr/bin/python3}"
REMOTE_AGENT="${REMOTE_AGENT:-/usr/bin/open-omada-agent}"
AGENT_ARGS="${AGENT_ARGS:---debug}"
LOG_FILE="${LOG_FILE:-/tmp/open-omada-agent.log}"
# One shared SSH connection, so a password is asked for once. A new AP's host
# key is saved to known_hosts; after a factory reset remove the old one with
# ssh-keygen -R <host>.
SSH_OPTS="${SSH_OPTS:--o StrictHostKeyChecking=accept-new -o ControlMaster=auto -o ControlPath=/tmp/open-omada-ssh-%C -o ControlPersist=60}"
RESTART=1
FACTORY_RESET=0
# Where packages fetched by this computer go when the AP has no internet.
OFFLINE_DIR=/tmp/open-omada-repo
REMOTE_PATH=""
INSTALL_PACKAGES="${INSTALL_PACKAGES:-1}"
FULL_WPAD="${FULL_WPAD:-1}"

usage() {
    cat <<'EOF'
Usage: scripts/deploy-openwrt.sh --host USER@HOST [options]

Installs or updates the agent on an OpenWrt access point over SSH: installs
Python and the optional packages, copies the source, creates the
open-omada-agent launcher, installs the boot service, then (re)starts it.

Options:
  --host USER@HOST      SSH target, e.g. root@192.168.1.2 (required)
  --env FILE            Copy this local file to the AP as .env (first install,
                        or to replace the AP's settings)
  --remote-dir PATH     Remote install path. Default: /root/open-omada-device-agent
  --agent-args ARGS     Arguments passed to open-omada-agent. Default: --debug
  --log-file PATH       Remote log file. Default: /tmp/open-omada-agent.log
  --no-restart          Copy files but do not restart the agent
  --factory-reset       New AP: after the install, put it in factory state as
                        an EAP (open Omada_ SSIDs, LAN on DHCP with fallback
                        192.168.0.254, no DHCP server, radios on defaults),
                        then reboot. Plug it into your network after that
  --no-packages         Do not install OpenWrt packages (python3,
                        python3-dotenv, python3-psutil, snmpd, lldpd,
                        opennds, dnsmasq-full, conntrack, tcpdump, ethtool)
                        with
                        apk or opkg
                        and keep wpad-basic
  --keep-wpad-basic     Do not replace wpad-basic with the full wpad and
                        usteer. Without them the controller cannot turn on
                        Non-Stick Roaming, Band Steering or WPA-Enterprise
  -h, --help            Show this help

Environment overrides:
  OPENWRT_HOST, ENV_FILE, REMOTE_DIR, REMOTE_PYTHON, REMOTE_AGENT, AGENT_ARGS, LOG_FILE, SSH_OPTS,
  INSTALL_PACKAGES (0 skips the package step, like --no-packages),
  FULL_WPAD (0 keeps wpad-basic, like --keep-wpad-basic)
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --host)
            OPENWRT_HOST="${2:?missing value for --host}"
            shift 2
            ;;
        --env)
            ENV_FILE="${2:?missing value for --env}"
            shift 2
            ;;
        --remote-dir)
            REMOTE_DIR="${2:?missing value for --remote-dir}"
            shift 2
            ;;
        --agent-args)
            AGENT_ARGS="${2:?missing value for --agent-args}"
            shift 2
            ;;
        --log-file)
            LOG_FILE="${2:?missing value for --log-file}"
            shift 2
            ;;
        --no-restart)
            RESTART=0
            shift
            ;;
        --factory-reset)
            FACTORY_RESET=1
            shift
            ;;
        --no-packages)
            INSTALL_PACKAGES=0
            shift
            ;;
        --keep-wpad-basic)
            FULL_WPAD=0
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [ -z "$OPENWRT_HOST" ]; then
    echo "Missing --host USER@HOST (the access point's SSH address)" >&2
    usage >&2
    exit 2
fi
if [ -n "$ENV_FILE" ] && [ ! -f "$ENV_FILE" ]; then
    echo "No such file: $ENV_FILE" >&2
    exit 2
fi

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [ ! -d "$PROJECT_ROOT/src/open_omada_device_agent" ]; then
    echo "Could not find src/open_omada_device_agent under $PROJECT_ROOT" >&2
    exit 1
fi

echo "Deploying Open Omada agent source to $OPENWRT_HOST:$REMOTE_DIR"

# shellcheck disable=SC2086
COPYFILE_DISABLE=1 tar --no-xattrs -C "$PROJECT_ROOT" -cf - src/open_omada_device_agent agent.py pyproject.toml README.md docs \
    .env.example scripts/openwrt/open-omada-agent.init scripts/openwrt/full-wpad.sh \
    scripts/openwrt/udhcpc-option-138.sh scripts/omada_model.py \
    | ssh $SSH_OPTS "$OPENWRT_HOST" "mkdir -p '$REMOTE_DIR' && tar -C '$REMOTE_DIR' -xf -"

# --- offline download helpers (tests/test_offline_download_progress.py) ---
# 1234567 -> "1.2 MB", 4321 -> "5 KB".
human_size() {
    awk -v b="$1" 'BEGIN { if (b >= 1048576) printf "%.1f MB", b / 1048576; else printf "%d KB", (b + 1023) / 1024 }'
}

# The last two folders of a feed URL: "aarch64_cortex-a53/base" for
# .../packages/aarch64_cortex-a53/base/packages.adb.
feed_kind() {
    printf '%s\n' "$1" | awk -F/ '{ print $(NF - 2) "/" $(NF - 1) }'
}

# Downloads each package in $3 from the first feed in $2 that has it, into
# $1/files. Prints one line per package, so a slow download shows how far it
# got. Sets FETCHED_COUNT and FETCHED_BYTES.
# Some images list two feeds of the same kind (OpenWrt's and a third-party
# mirror) with the same package. apk may take it from either, and looks for
# the file next to that feed's index. So the package is also fetched from the
# other feeds of the same kind.
fetch_package_files() {
    local work=$1 feeds=$2 names=$3 total i=0 file url base rel found bytes kind more
    total=$(printf '%s\n' "$names" | grep -c . || true)
    FETCHED_COUNT=0
    FETCHED_BYTES=0
    echo "Downloading $total packages on this computer"
    for file in $names; do
        i=$((i + 1))
        found=0
        for url in $feeds; do
            base=${url%packages.adb}
            rel=${base#*://}
            mkdir -p "$work/files/$rel"
            if bytes=$(curl -fsS -w '%{size_download}' -o "$work/files/$rel$file" "$base$file" 2>/dev/null); then
                found=1
                kind=$(feed_kind "$url")
                break
            fi
            rm -f "$work/files/$rel$file"
        done
        if [ "$found" -eq 1 ]; then
            bytes=${bytes%%.*}
            bytes=${bytes:-0}
            FETCHED_COUNT=$((FETCHED_COUNT + 1))
            FETCHED_BYTES=$((FETCHED_BYTES + bytes))
            for url in $feeds; do
                base=${url%packages.adb}
                rel=${base#*://}
                [ -e "$work/files/$rel$file" ] && continue
                [ "$(feed_kind "$url")" = "$kind" ] || continue
                mkdir -p "$work/files/$rel"
                if more=$(curl -fsS -w '%{size_download}' -o "$work/files/$rel$file" "$base$file" 2>/dev/null); then
                    more=${more%%.*}
                    FETCHED_BYTES=$((FETCHED_BYTES + ${more:-0}))
                else
                    rm -f "$work/files/$rel$file"
                fi
            done
            printf '[%*d/%d] %s  %s\n' "${#total}" "$i" "$total" "$file" "$(human_size "$bytes")"
        else
            echo "Warning: could not download $file" >&2
        fi
    done
}
# --- end of offline download helpers ---

# The AP has no internet (a new AP cabled only to this computer): this
# computer downloads the AP's package indexes and the packages it needs, and
# copies them to $OFFLINE_DIR on the AP. An apk wrapper there points apk at
# those local copies. The indexes are signed, so apk still checks every
# package. apk (OpenWrt 25.12 and later) only.
offline_packages() {
    local work feeds url rel names
    command -v curl >/dev/null 2>&1 || { echo "Warning: curl is not installed on this computer" >&2; return 1; }
    # shellcheck disable=SC2086
    feeds=$(ssh $SSH_OPTS "$OPENWRT_HOST" "cat /etc/apk/repositories.d/*.list /etc/apk/repositories 2>/dev/null" | grep -E '^https?://' || true)
    [ -n "$feeds" ] || { echo "Warning: no apk package feeds on the AP" >&2; return 1; }
    work=$(mktemp -d)
    echo "Downloading the AP's package indexes on this computer"
    for url in $feeds; do
        rel=${url#*://}
        mkdir -p "$work/$(dirname "$rel")"
        curl -fsS -o "$work/$rel" "$url" || { echo "Warning: could not download $url" >&2; rm -rf "$work"; return 1; }
    done
    # The indexes go in on stdin, so the commands go on the command line.
    # shellcheck disable=SC2086
    if ! COPYFILE_DISABLE=1 tar -C "$work" -cf - . | ssh $SSH_OPTS "$OPENWRT_HOST" \
        "set -e; real=\$(command -v apk); rm -rf '$OFFLINE_DIR'; mkdir -p '$OFFLINE_DIR/bin'; \
        tar -C '$OFFLINE_DIR' -xf -; find '$OFFLINE_DIR' -name packages.adb > '$OFFLINE_DIR/repos.list'; \
        printf '#!/bin/sh\\nexec %s --repositories-file %s \"\$@\"\\n' \"\$real\" '$OFFLINE_DIR/repos.list' > '$OFFLINE_DIR/bin/apk'; \
        chmod 755 '$OFFLINE_DIR/bin/apk'"; then
        echo "Warning: could not copy the package indexes to the AP" >&2
        rm -rf "$work"
        return 1
    fi
    # Each package on its own, so one conflict does not hide the others.
    # shellcheck disable=SC2086
    names=$(ssh $SSH_OPTS "$OPENWRT_HOST" "PATH='$OFFLINE_DIR/bin':\$PATH /bin/ash -s" <<'SIMULATE'
basic=$(apk info 2>/dev/null | grep -E '^wpad-basic(-[a-z0-9]+)?$' | head -n 1)
for pkg in python3 python3-dotenv python3-psutil snmpd-ssl lldpd conntrack tcpdump ethtool dnsmasq-full opennds usteer; do
    apk add --simulate "$pkg" 2>/dev/null
done
[ -n "$basic" ] && apk add --simulate "wpad${basic#wpad-basic}" "!$basic" 2>/dev/null
true
SIMULATE
    )
    if [ -z "$names" ]; then
        echo "Warning: the AP could not work out which packages it needs" >&2
        rm -rf "$work"
        return 1
    fi
    # apk pads short counters, "( 1/50) Installing name (1.0-r0)", so the
    # action word is found by name, not by position.
    names=$(printf '%s\n' "$names" | awk '{ for (i = 1; i < NF; i++) if ($i ~ /^(Installing|Upgrading|Replacing|Downgrading)$/) { v = $NF; gsub(/[()]/, "", v); print $(i + 1) "-" v ".apk"; break } }' | sort -u)
    rm -rf "$work/files"
    mkdir -p "$work/files"
    fetch_package_files "$work" "$feeds" "$names"
    echo "Copying $FETCHED_COUNT packages ($(human_size "$FETCHED_BYTES")) to the AP"
    # shellcheck disable=SC2086
    if ! COPYFILE_DISABLE=1 tar -C "$work/files" -cf - . | ssh $SSH_OPTS "$OPENWRT_HOST" "tar -C '$OFFLINE_DIR' -xf -"; then
        echo "Warning: could not copy the packages to the AP" >&2
        rm -rf "$work"
        return 1
    fi
    rm -rf "$work"
    REMOTE_PATH="PATH='$OFFLINE_DIR/bin':\$PATH "
}

if [ "$INSTALL_PACKAGES" -ne 0 ]; then
    # shellcheck disable=SC2086
    if ssh $SSH_OPTS "$OPENWRT_HOST" "command -v apk >/dev/null 2>&1 && ! apk update >/dev/null 2>&1"; then
        echo "The AP has no internet: this computer fetches its packages"
        offline_packages || echo "Warning: could not fetch the packages here; trying on the AP" >&2
    fi
    echo "Installing OpenWrt packages (skip with --no-packages)"
    # read -d '' rather than $(cat <<...): macOS bash 3.2 misparses a here-doc
    # with case patterns inside $(...).
    IFS= read -r -d '' PACKAGES_SCRIPT <<'PACKAGES' || true
set -eu

# python3, python3-dotenv, python3-psutil: the agent itself.
# snmpd: Device Config -> Services -> SNMP. It stays stopped until the
# controller enables SNMP; the agent then starts it.
# lldpd: Device Config -> Services -> LLDP, likewise started by the agent.
# opennds, dnsmasq-full, conntrack: captive portal.
# tcpdump: Tools -> Packet Capture, which an EAP always offers.
# ethtool: Prohibit Wi-Fi Sharing turns rx-gro-list off with it.
if command -v apk >/dev/null 2>&1; then
    PM=apk
    SNMPD=snmpd-ssl   # the SSL build supports SNMPv3 privacy (DES/AES)
elif command -v opkg >/dev/null 2>&1; then
    PM=opkg
    SNMPD=snmpd
else
    echo "Warning: neither apk nor opkg found; install python3, python3-dotenv, python3-psutil, snmpd, lldpd, opennds, dnsmasq-full, conntrack, tcpdump and ethtool by hand" >&2
    exit 0
fi

pm_installed() {
    if [ "$PM" = apk ]; then
        apk info -e "$1" >/dev/null 2>&1
    else
        [ -n "$(opkg list-installed "$1" 2>/dev/null)" ]
    fi
}

had_snmpd=0
[ -x /usr/sbin/snmpd ] && had_snmpd=1
had_lldpd=0
[ -x /usr/sbin/lldpd ] && had_lldpd=1

if [ "$PM" = apk ]; then
    apk update >/dev/null
else
    opkg update >/dev/null
fi

missing=""
for pkg in python3 python3-dotenv python3-psutil "$SNMPD" lldpd conntrack tcpdump ethtool; do
    pm_installed "$pkg" || missing="$missing $pkg"
done
# A package that provides /usr/sbin/snmpd (e.g. snmpd-nossl) is enough.
if [ "$had_snmpd" -eq 1 ]; then
    missing=$(echo "$missing" | sed "s/ $SNMPD//")
fi
if [ -n "$missing" ]; then
    echo "Installing:$missing"
    if [ "$PM" = apk ]; then
        # shellcheck disable=SC2086
        apk add $missing
    else
        # shellcheck disable=SC2086
        opkg install $missing
    fi
fi

# dnsmasq-full replaces dnsmasq (both ship /usr/sbin/dnsmasq). apk swaps them
# in one transaction after downloading, so a failed swap changes nothing.
# opkg cannot, and removing dnsmasq stops local DNS, so download both
# packages before removing dnsmasq, and put dnsmasq back if the install
# fails. The dhcp config is restored and dnsmasq restarted either way.
if ! pm_installed dnsmasq-full; then
    echo "Replacing dnsmasq with dnsmasq-full"
    dir=/tmp/open-omada-packages
    rm -rf "$dir"
    mkdir -p "$dir"
    cp /etc/config/dhcp "$dir/dhcp.config" 2>/dev/null || true
    if [ "$PM" = apk ]; then
        apk add dnsmasq-full || echo "Warning: could not install dnsmasq-full; keeping dnsmasq" >&2
    else
        (cd "$dir" && opkg download dnsmasq-full >/dev/null 2>&1) || true
        pkgfile=$(ls "$dir"/dnsmasq-full*.ipk 2>/dev/null | head -n 1)
        basicfile=""
        if pm_installed dnsmasq; then
            (cd "$dir" && opkg download dnsmasq >/dev/null 2>&1) || true
            basicfile=$(ls "$dir"/dnsmasq_*.ipk 2>/dev/null | head -n 1)
        fi
        if [ -z "$pkgfile" ]; then
            echo "Warning: could not download dnsmasq-full; keeping dnsmasq" >&2
        elif pm_installed dnsmasq && [ -z "$basicfile" ]; then
            echo "Warning: could not download dnsmasq to roll back to; keeping dnsmasq" >&2
        else
            if pm_installed dnsmasq; then
                opkg remove dnsmasq || echo "Warning: could not remove dnsmasq" >&2
            fi
            if ! opkg install "$pkgfile"; then
                echo "Warning: could not install dnsmasq-full; putting dnsmasq back" >&2
                if [ -n "$basicfile" ]; then
                    opkg install "$basicfile" || echo "Warning: could not reinstall dnsmasq" >&2
                fi
            fi
        fi
    fi
    if [ ! -f /etc/config/dhcp ] && [ -f "$dir/dhcp.config" ]; then
        cp "$dir/dhcp.config" /etc/config/dhcp
    fi
    /etc/init.d/dnsmasq restart >/dev/null 2>&1 || true
    rm -rf "$dir"
fi

# openNDS starts on br-lan as soon as it is installed, which cuts the AP's
# own traffic (and any later download). Install it last and switch it off;
# the agent turns it on when the controller configures a portal.
if ! pm_installed opennds; then
    echo "Installing: opennds"
    if [ "$PM" = apk ]; then
        apk add opennds
    else
        opkg install opennds
    fi
    uci -q set opennds.@opennds[0].enabled='0' && uci commit opennds
    /etc/init.d/opennds stop >/dev/null 2>&1 || true
    echo "opennds installed; it starts when the controller configures a portal"
fi

if [ "$had_snmpd" -eq 0 ] && [ -x /etc/init.d/snmpd ]; then
    /etc/init.d/snmpd stop >/dev/null 2>&1 || true
    /etc/init.d/snmpd disable >/dev/null 2>&1 || true
    echo "snmpd installed; it starts when SNMP is enabled in the controller"
fi
if [ "$had_lldpd" -eq 0 ] && [ -x /etc/init.d/lldpd ]; then
    /etc/init.d/lldpd stop >/dev/null 2>&1 || true
    /etc/init.d/lldpd disable >/dev/null 2>&1 || true
    echo "lldpd installed; it starts when LLDP is enabled in the controller"
fi
echo "Packages ready: python3 python3-dotenv python3-psutil $SNMPD lldpd opennds dnsmasq-full conntrack tcpdump ethtool"
PACKAGES
    # shellcheck disable=SC2086
    if ! ssh $SSH_OPTS "$OPENWRT_HOST" "${REMOTE_PATH}/bin/ash -s" <<<"$PACKAGES_SCRIPT"; then
        # Offline: fetch whatever the AP still lacks and try once more.
        if [ -n "$REMOTE_PATH" ] && echo "Fetching the missing packages again" && offline_packages \
            && ssh $SSH_OPTS "$OPENWRT_HOST" "${REMOTE_PATH}/bin/ash -s" <<<"$PACKAGES_SCRIPT"; then
            :
        else
            echo "Warning: package step failed (no internet on the AP?); deploying anyway" >&2
        fi
    fi
fi

# An EAP always has 802.11v roaming and WPA-Enterprise; wpad-basic has
# neither. The swap runs detached on the AP, because Wi-Fi is down for a few
# seconds and an SSH session over that Wi-Fi would end in the middle.
if [ "$INSTALL_PACKAGES" -ne 0 ] && [ "$FULL_WPAD" -ne 0 ]; then
    echo "Replacing wpad-basic with the full wpad and usteer (skip with --keep-wpad-basic)"
    WPAD_WORK=/tmp/open-omada-wpad
    WPAD_SCRIPT="$REMOTE_DIR/scripts/openwrt/full-wpad.sh"
    # shellcheck disable=SC2086
    if ssh $SSH_OPTS "$OPENWRT_HOST" "${REMOTE_PATH:+export $REMOTE_PATH; }rm -rf '$WPAD_WORK' && mkdir -p '$WPAD_WORK' && \
        if command -v start-stop-daemon >/dev/null 2>&1; then \
            start-stop-daemon -S -b -m -p '$WPAD_WORK/pid' -x /bin/sh -- -c \"sh '$WPAD_SCRIPT' '$WPAD_WORK' > '$WPAD_WORK/log' 2>&1\"; \
        else sh '$WPAD_SCRIPT' '$WPAD_WORK' > '$WPAD_WORK/log' 2>&1; fi"; then
        wpad_status=""
        for _ in $(seq 1 60); do
            # shellcheck disable=SC2086
            wpad_status=$(ssh $SSH_OPTS -o ConnectTimeout=5 "$OPENWRT_HOST" "cat '$WPAD_WORK/status' 2>/dev/null" 2>/dev/null || true)
            [ -n "$wpad_status" ] && break
            sleep 3
        done
        # shellcheck disable=SC2086
        ssh $SSH_OPTS "$OPENWRT_HOST" "grep '^full-wpad:' '$WPAD_WORK/log' 2>/dev/null" 2>/dev/null || true
        case "$wpad_status" in
            done|skipped:*) ;;
            "") echo "Warning: the wpad swap did not finish in 3 minutes; see $WPAD_WORK/log on the AP" >&2 ;;
            *) echo "Warning: $wpad_status" >&2 ;;
        esac
    else
        echo "Warning: could not start the wpad swap; Non-Stick, Band Steering and WPA-Enterprise stay off" >&2
    fi
fi

if [ -n "$REMOTE_PATH" ]; then
    # shellcheck disable=SC2086
    ssh $SSH_OPTS "$OPENWRT_HOST" "rm -rf '$OFFLINE_DIR'" || true
fi

if [ -n "$ENV_FILE" ]; then
    echo "Copying $ENV_FILE to $REMOTE_DIR/.env"
    # shellcheck disable=SC2086
    ssh $SSH_OPTS "$OPENWRT_HOST" "umask 077 && cat > '$REMOTE_DIR/.env'" < "$ENV_FILE"
fi

# Launcher and boot service. The launcher runs the copied source directly, so
# no pip install is needed on the AP.
# shellcheck disable=SC2086
ssh $SSH_OPTS "$OPENWRT_HOST" \
    "REMOTE_DIR='$REMOTE_DIR' REMOTE_PYTHON='$REMOTE_PYTHON' REMOTE_AGENT='$REMOTE_AGENT' /bin/ash -s" <<'SETUP'
set -eu

if [ ! -f "$REMOTE_DIR/.env" ]; then
    echo "No $REMOTE_DIR/.env on the AP. Create one from .env.example and pass it with --env FILE." >&2
    exit 1
fi

cat > "$REMOTE_AGENT" <<LAUNCHER
#!$REMOTE_PYTHON
# Generated by scripts/deploy-openwrt.sh
import sys
sys.path.insert(0, "$REMOTE_DIR/src")
from open_omada_device_agent.cli import main
sys.exit(main())
LAUNCHER
chmod 755 "$REMOTE_AGENT"

# DHCP option 138: a controller in another subnet is found from the
# address the DHCP server names, as on an EAP. Install the udhcpc hook and
# ask the LAN's DHCP client for option 138. netifd applies the change at
# the next network reload, which the agent's start does: the LAN restarts
# once for a few seconds.
mkdir -p /etc/udhcpc.user.d
cp "$REMOTE_DIR/scripts/openwrt/udhcpc-option-138.sh" /etc/udhcpc.user.d/open-omada-option-138
chmod 755 /etc/udhcpc.user.d/open-omada-option-138
if [ "$(uci -q get network.lan.proto || true)" = dhcp ]; then
    reqopts=$(uci -q get network.lan.reqopts || true)
    case " $reqopts " in
        *" 138 "*) ;;
        *)
            uci set network.lan.reqopts="${reqopts:+$reqopts }138"
            uci commit network
            echo "Asking DHCP for option 138 (controller address); the LAN restarts once for a few seconds"
            ;;
    esac
fi

# Boot service: install it, or replace it when the repository's version
# changed. A local AGENT_ARGS line (e.g. --debug) is kept.
SERVICE=/etc/init.d/open-omada-agent
NEW_SERVICE=$(mktemp)
sed -e "s|^AGENT_DIR=.*|AGENT_DIR=$REMOTE_DIR|" -e "s|^AGENT=.*|AGENT=$REMOTE_AGENT|" \
    "$REMOTE_DIR/scripts/openwrt/open-omada-agent.init" > "$NEW_SERVICE"
if [ -f "$SERVICE" ]; then
    args=$(grep '^AGENT_ARGS=' "$SERVICE" | head -n 1 || true)
    if [ -n "$args" ]; then
        awk -v line="$args" '/^AGENT_ARGS=/ { print line; next } { print }' \
            "$NEW_SERVICE" > "$NEW_SERVICE.args" && mv "$NEW_SERVICE.args" "$NEW_SERVICE"
    fi
fi
if [ ! -f "$SERVICE" ]; then
    mv "$NEW_SERVICE" "$SERVICE"
    chmod 755 "$SERVICE"
    "$SERVICE" enable
    echo "Installed and enabled the $SERVICE boot service"
elif ! cmp -s "$NEW_SERVICE" "$SERVICE"; then
    mv "$NEW_SERVICE" "$SERVICE"
    chmod 755 "$SERVICE"
    echo "Updated the $SERVICE boot service"
else
    rm -f "$NEW_SERVICE"
fi
SETUP

# The model the controller will show: the .env's, or with auto the agent's
# own match for the radios (scripts/omada_model.py).
# shellcheck disable=SC2086
model=$(ssh $SSH_OPTS "$OPENWRT_HOST" "REMOTE_DIR='$REMOTE_DIR' REMOTE_PYTHON='$REMOTE_PYTHON' /bin/ash -s" <<'MODEL' 2>/dev/null || true
# --- model line (tests/test_omada_model_script.py) ---
cd "$REMOTE_DIR" 2>/dev/null || exit 0
m=$(sed -n 's/^OMADA_DEVICE_MODEL=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"'")
# The match uses the power limits of the Wi-Fi country. A freshly reset AP
# has none yet (00), so read its radios under the country the agent will set
# and put the old one back, as the setup wizard does. An AP that already has
# another country may be serving clients: leave its radios alone and say
# nothing rather than a model that may be wrong.
want=$(sed -n 's/^OMADA_WIFI_COUNTRY=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"' " | tr 'a-z' 'A-Z')
cur=$(iw reg get 2>/dev/null | sed -n 's/^country \([A-Z0-9]*\):.*/\1/p' | head -n 1)
case "$m" in
    (""|auto|AUTO|Auto)
        bands=$(sed -n 's/^OMADA_RADIO_BANDS=//p' .env 2>/dev/null | tail -n 1 | tr -d "\"'")
        if [ -n "$want" ] && [ "$want" != "$cur" ]; then
            case "$cur" in (""|00) ;; (*) exit 0 ;; esac
            iw reg set "$want" 2>/dev/null || exit 0
            sleep 2
            radios=$(iw list 2>/dev/null)
            iw reg set "${cur:-00}" 2>/dev/null
        else
            radios=$(iw list 2>/dev/null)
        fi
        printf '%s\n' "$radios" | "$REMOTE_PYTHON" -I scripts/omada_model.py "$bands" 2>/dev/null | cut -f1
        ;;
    (*) echo "$m" ;;
esac
# --- end of model line ---
MODEL
)
[ -n "$model" ] && echo "Shows in the controller as: $model"

if [ "$FACTORY_RESET" -eq 1 ]; then
    echo "Putting the AP in factory state; it reboots in a few seconds"
    # Detached: the reboot ends this SSH session.
    # Only with a working agent: without one the AP would stay as it is,
    # but the user would be told to look for it on DHCP.
    # shellcheck disable=SC2086
    if ! ssh $SSH_OPTS "$OPENWRT_HOST" "cd '$REMOTE_DIR' && '$REMOTE_PYTHON' '$REMOTE_AGENT' --version" >/dev/null 2>&1; then
        echo "The agent cannot run on the AP (are python3 and its packages installed?)." >&2
        echo "The AP was not reset; it keeps its current address. Fix the package step and run this again." >&2
        exit 1
    fi
    # shellcheck disable=SC2086
    ssh $SSH_OPTS "$OPENWRT_HOST" "/etc/init.d/open-omada-agent stop >/dev/null 2>&1 || true; \
        cd '$REMOTE_DIR' && setsid /bin/ash -c \"'$REMOTE_PYTHON' '$REMOTE_AGENT' --factory-reset >/tmp/open-omada-factory.log 2>&1 </dev/null\" >/dev/null 2>&1 </dev/null &" || true
    echo "Factory reset started. After the reboot the AP is on DHCP, with fallback address 192.168.0.254."
    echo "Plug one of its LAN ports into your network. It shows as Pending in the controller."
    echo "If it is not back within 3 minutes, unplug its power for 10 seconds."
    exit 0
fi

if [ "$RESTART" -eq 0 ]; then
    echo "Copied source. Restart skipped by --no-restart."
    exit 0
fi

# shellcheck disable=SC2086
ssh $SSH_OPTS "$OPENWRT_HOST" \
    "REMOTE_DIR='$REMOTE_DIR' REMOTE_PYTHON='$REMOTE_PYTHON' REMOTE_AGENT='$REMOTE_AGENT' AGENT_ARGS='$AGENT_ARGS' LOG_FILE='$LOG_FILE' /bin/ash -s" <<'REMOTE'
set -eu

if [ ! -x "$REMOTE_PYTHON" ]; then
    echo "Missing Python interpreter: $REMOTE_PYTHON" >&2
    exit 1
fi

if [ ! -x "$REMOTE_AGENT" ]; then
    echo "Missing agent entrypoint: $REMOTE_AGENT" >&2
    exit 1
fi

if ! command -v ubus >/dev/null 2>&1; then
    echo "Warning: ubus not found; OpenWrt telemetry and WLAN control will be limited" >&2
fi

if ! command -v uci >/dev/null 2>&1; then
    echo "Warning: uci not found; OpenWrt configuration control will be limited" >&2
fi

if ! command -v ndsctl >/dev/null 2>&1; then
    echo "Warning: ndsctl not found; openNDS portal telemetry/control will be limited" >&2
fi

SERVICE=/etc/init.d/open-omada-agent
if [ -x "$SERVICE" ] && "$SERVICE" enabled; then
    # procd respawns a killed agent, so a manual restart would leave two running.
    # The service uses its own AGENT, AGENT_ARGS and logd, not this script's
    # REMOTE_AGENT, AGENT_ARGS or LOG_FILE.
    SERVICE_AGENT=$(sed -n "s/^AGENT=//p" "$SERVICE" | tr -d "'\"")
    echo "Restarting the $SERVICE service (its own AGENT_ARGS apply; output in logread)"
    # Before the first start procd has no service to delete and says so
    # ("Command failed: ubus call service delete ... Not found"); hide that.
    "$SERVICE" restart 2>/tmp/open-omada-restart.err || true
    grep -v "ubus call service delete" /tmp/open-omada-restart.err >&2 || true
    rm -f /tmp/open-omada-restart.err
    sleep 5
    if ! ps w | grep -v grep | grep -q "${SERVICE_AGENT:-open-omada-agent}"; then
        echo "open-omada-agent did not stay running. Last log lines:" >&2
        logread -e open_omada 2>/dev/null | tail -80 || true
        exit 1
    fi
    echo "Last log lines (logread -e open_omada):"
    logread -e open_omada 2>/dev/null | tail -80 || true
    exit 0
fi

agent_pids() {
    ps w | awk -v agent="$REMOTE_AGENT" '
        $1 ~ /^[0-9]+$/ && index($0, agent) && !index($0, " awk ") && !index($0, " grep ") {print $1}
    '
}

pids="$(agent_pids)"
if [ -n "$pids" ]; then
    echo "Stopping existing open-omada-agent process(es): $pids"
    for pid in $pids; do
        kill "$pid" 2>/dev/null || true
    done
    sleep 2
    remaining_pids="$(agent_pids)"
    if [ -n "$remaining_pids" ]; then
        echo "Force-stopping existing open-omada-agent process(es): $remaining_pids"
        for pid in $remaining_pids; do
            kill -9 "$pid" 2>/dev/null || true
        done
        sleep 1
    fi
fi

stamp="$(date +%Y%m%d-%H%M%S 2>/dev/null || echo now)"
if [ -f "$LOG_FILE" ]; then
    mv "$LOG_FILE" "$LOG_FILE.before-deploy-$stamp"
fi

cmd="cd '$REMOTE_DIR' && exec '$REMOTE_AGENT' $AGENT_ARGS >'$LOG_FILE' 2>&1 </dev/null"
if command -v setsid >/dev/null 2>&1; then
    setsid /bin/ash -c "$cmd" &
elif [ -x /sbin/start-stop-daemon ]; then
    # With a pid file: without one, BusyBox start-stop-daemon refuses to start
    # while any /bin/ash runs, which is always the case here.
    /sbin/start-stop-daemon -S -b -m -p /var/run/open-omada-agent-deploy.pid -x /bin/ash -- -c "$cmd"
else
    /bin/ash -c "$cmd" &
fi

sleep 5
new_pids="$(agent_pids)"
if [ -z "$new_pids" ]; then
    echo "open-omada-agent did not stay running. Last log lines:" >&2
    tail -80 "$LOG_FILE" 2>/dev/null || true
    exit 1
fi

echo "open-omada-agent running with PID(s): $new_pids"
echo "Last log lines from $LOG_FILE:"
tail -80 "$LOG_FILE" 2>/dev/null || true
REMOTE
