#!/usr/bin/env bash
# Setup wizard: asks a few questions, writes .env.ap, sets up the access
# point's network if needed, then runs scripts/deploy-openwrt.sh.
#
# Runs on your computer (macOS, Linux, or Git Bash on Windows), not on the AP.
# Works with the bash 3.2 that ships with macOS.
set -euo pipefail

ENV_FILE=".env.ap"
AP_USER="root"
AP=""
MARK=""
ACCOUNT_ONLY=0
STEP=0
STEPS=8
PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY="${DEPLOY_SCRIPT:-$PROJECT_ROOT/scripts/deploy-openwrt.sh}"
# Same shared connection as deploy-openwrt.sh, kept open longer, so the AP's
# root password is asked for once.
SSH_OPTS="${SSH_OPTS:--o StrictHostKeyChecking=accept-new -o ControlMaster=auto -o ControlPath=/tmp/open-omada-ssh-%C -o ControlPersist=900 -o ConnectTimeout=8}"
export SSH_OPTS

usage() {
    cat <<'EOF'
Usage: scripts/setup-openwrt.sh [--env FILE] [--device-account]

Asks a few questions, then sets up Open Omada Device Agent on an OpenWrt
access point:

  1. connects to the AP over SSH and finds out what it is
  2. sets a root password if it has none and offers to copy your SSH key
  3. gives it an address on your network (optional)
  4. writes the settings file (.env.ap)
  5. installs the agent with scripts/deploy-openwrt.sh
  6. tells you what to click in the Omada controller

Nothing on the AP changes before you confirm. Passwords are typed at the
SSH prompt or hidden, never shown.

Options:
  --env FILE          Settings file to write. Default: .env.ap
  --device-account    Only set the Device Account username and password in
                      an existing settings file, push it and check it
  -h, --help          Show this help
EOF
}

# ---- output ---------------------------------------------------------------

if [ -t 1 ]; then
    BOLD=$'\033[1m'; DIM=$'\033[2m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RED=$'\033[31m'; RESET=$'\033[0m'
else
    BOLD=""; DIM=""; GREEN=""; YELLOW=""; RED=""; RESET=""
fi

step() {
    STEP=$((STEP + 1))
    printf '\n%sStep %d of %d: %s%s\n' "$BOLD" "$STEP" "$STEPS" "$1" "$RESET"
}
ok()   { printf '%s✓ %s%s\n' "$GREEN" "$1" "$RESET"; }
warn() { printf '%s! %s%s\n' "$YELLOW" "$1" "$RESET"; }
err()  { printf '%s✗ %s%s\n' "$RED" "$1" "$RESET" >&2; }
die()  { err "$1"; exit 1; }
note() { printf '%s%s%s\n' "$DIM" "$1" "$RESET"; }

# ---- input ----------------------------------------------------------------

# ask VAR "Question" [default] [validator]
# Asks until the answer passes the validator. An empty answer takes the default.
ask() {
    local __var="$1" question="$2" default="${3:-}" check="${4:-}" answer
    while :; do
        if [ -n "$default" ]; then
            printf '%s [%s]: ' "$question" "$default"
        else
            printf '%s: ' "$question"
        fi
        IFS= read -r answer || die "No more input."
        answer="$(printf '%s' "$answer" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"
        [ -z "$answer" ] && answer="$default"
        if [ -z "$answer" ]; then
            warn "This one is needed."
            continue
        fi
        if [ -n "$check" ] && ! "$check" "$answer"; then
            continue
        fi
        printf -v "$__var" '%s' "$answer"
        return 0
    done
}

# choose VAR "Question" default "option 1" "option 2" ...
# Sets VAR to the number of the chosen option.
choose() {
    local __var="$1" question="$2" default="$3" i answer
    shift 3
    printf '%s\n' "$question"
    i=1
    for opt in "$@"; do
        printf '  %d) %s\n' "$i" "$opt"
        i=$((i + 1))
    done
    while :; do
        printf 'Choose 1-%d [%s]: ' "$#" "$default"
        IFS= read -r answer || die "No more input."
        [ -z "$answer" ] && answer="$default"
        case "$answer" in
            *[!0-9]*) ;;
            *) if [ "$answer" -ge 1 ] && [ "$answer" -le "$#" ]; then
                   printf -v "$__var" '%s' "$answer"
                   return 0
               fi ;;
        esac
        warn "Type a number from 1 to $#."
    done
}

# confirm "Question" [Y|N]  -> returns 0 for yes
confirm() {
    local question="$1" default="${2:-Y}" answer hint="[Y/n]"
    [ "$default" = "N" ] && hint="[y/N]"
    while :; do
        printf '%s %s: ' "$question" "$hint"
        IFS= read -r answer || die "No more input."
        [ -z "$answer" ] && answer="$default"
        case "$answer" in
            [Yy]|[Yy][Ee][Ss]) return 0 ;;
            [Nn]|[Nn][Oo]) return 1 ;;
        esac
        warn "Type y or n."
    done
}

pause() {
    printf '%s' "$1"
    IFS= read -r _ || die "No more input."
}

# ---- validators (print why, return 1 when the value is wrong) -------------

valid_ipv4() {
    local ip="$1" IFS=. part n=0
    case "$ip" in
        *[!0-9.]*|.*|*.|*..*) warn "That's not an IPv4 address (example: 192.168.10.2)."; return 1 ;;
    esac
    for part in $ip; do
        n=$((n + 1))
        case "$part" in
            0?*) warn "Write the address without leading zeros (192.168.10.2, not 192.168.10.02)."; return 1 ;;
        esac
        if [ "${#part}" -gt 3 ] || [ "$part" -gt 255 ]; then
            warn "Each part of an IPv4 address is 0 to 255."
            return 1
        fi
    done
    if [ "$n" -ne 4 ]; then
        warn "An IPv4 address has 4 parts (example: 192.168.10.2)."
        return 1
    fi
}

valid_host() {
    case "$1" in
        *[!0-9.]*) ;;
        *) valid_ipv4 "$1"; return ;;
    esac
    case "$1" in
        *[!A-Za-z0-9.-]*|-*|.*) warn "Use an IP address or a host name (example: 192.168.10.10)."; return 1 ;;
    esac
}

valid_prefix() {
    case "$1" in
        *[!0-9]*) ;;
        *) [ "$1" -ge 8 ] && [ "$1" -le 30 ] && return 0 ;;
    esac
    warn "Type the prefix length, 8 to 30 (24 means 255.255.255.0)."
    return 1
}

valid_mac() {
    if [ -z "$(normalize_mac "$1")" ]; then
        warn "That's not a MAC address (example: 02:AA:BB:CC:DD:01)."
        return 1
    fi
}

valid_country() {
    case "$1" in
        [A-Za-z][A-Za-z]) return 0 ;;
    esac
    warn "Use the two-letter country code (examples: IN, US, DE)."
    return 1
}

valid_username() {
    case "$1" in
        *[[:space:]\"\'\\\$\`]*) warn "The username can't contain spaces, quotes, backslashes, \$ or backticks."; return 1 ;;
    esac
}

# ---- helpers --------------------------------------------------------------

# 02-aa-bb-cc-dd-01, 02aabbccdd01, 02:AA:... -> 02:aa:bb:cc:dd:01 (empty if invalid)
normalize_mac() {
    local hex
    hex="$(printf '%s' "$1" | tr -d ':.-' | tr 'A-F' 'a-f')"
    case "$hex" in
        *[!0-9a-f]*) return 0 ;;
    esac
    [ "${#hex}" -eq 12 ] || return 0
    printf '%s\n' "$hex" | sed 's/\(..\)/\1:/g; s/:$//'
}

upper() { printf '%s' "$1" | tr 'a-z' 'A-Z'; }

# 192.168.10.2 -> 192.168.10.1
gateway_guess() {
    printf '%s.1\n' "${1%.*}"
}

# The AP's wireless bands ("2g 5g", from uci) -> OMADA_RADIO_BANDS ("2g,5g").
# A second 5 GHz radio becomes 5g2.
radio_bands() {
    local out="" seen5=0 b
    for b in $1; do
        case "$b" in
            2g|6g) case ",$out," in *",$b,"*) continue ;; esac ;;
            5g) if [ "$seen5" -eq 1 ]; then b=5g2; fi; seen5=1 ;;
            *) continue ;;
        esac
        out="${out:+$out,}$b"
    done
    printf '%s\n' "${out:-2g}"
}

is_jidu6101() {
    case "$1" in
        *jidu6101*) return 0 ;;
    esac
    return 1
}

# Writes the settings file to stdout from the wizard's answers.
render_env() {
    cat <<EOF
# Written by scripts/setup-openwrt.sh. All settings: docs/configuration.md
OMADA_CONTROLLER_HOST=$CONTROLLER
OMADA_PLATFORM=openwrt

# Device Account. A new access point is adopted with admin / admin.
OMADA_DEVICE_USERNAME=$DEV_USER
OMADA_DEVICE_PASSWORD=$DEV_PASS

EOF
    if is_jidu6101 "$BOARD"; then
        cat <<'EOF'
OMADA_DEVICE_MODEL=EAP683 UR
OMADA_DEVICE_MODEL_VERSION=1.0
OMADA_DEVICE_HARDWARE_VERSION=1.0
OMADA_DEVICE_FIRMWARE_VERSION=1.0.13
EOF
    else
        echo "OMADA_DEVICE_MODEL=auto"
    fi
    cat <<EOF
OMADA_RADIO_BANDS=$BANDS
OMADA_WIFI_COUNTRY=$COUNTRY

# Build a guest network for portal SSIDs (docs/configuration.md).
OMADA_OPENWRT_BOOTSTRAP_GUEST=true
EOF
    if [ -n "$LABEL_MAC" ]; then
        printf '\n# MAC from the label (this unit has none in flash).\nOMADA_DEVICE_MAC=%s\n' "$LABEL_MAC"
    fi
    if [ -n "$LED" ]; then
        printf '\n# LED used for Locate.\nOMADA_LED_BRIGHTNESS_PATH=/sys/class/leds/%s/brightness\nOMADA_LED_TRIGGER_PATH=/sys/class/leds/%s/trigger\n' "$LED" "$LED"
    fi
}

write_env() {
    if [ -f "$ENV_FILE" ]; then
        cp "$ENV_FILE" "$ENV_FILE.bak"
        note "Saved the old $ENV_FILE as $ENV_FILE.bak."
    fi
    (umask 077; render_env > "$ENV_FILE")
    chmod 600 "$ENV_FILE" 2>/dev/null || true
}

# Sets OMADA_DEVICE_USERNAME and OMADA_DEVICE_PASSWORD in the settings file,
# keeping every other line.
update_account() {
    local tmp="$ENV_FILE.tmp"
    (umask 077
     WIZ_USER="$DEV_USER" WIZ_PASS="$DEV_PASS" awk '
        /^OMADA_DEVICE_USERNAME=/ { print "OMADA_DEVICE_USERNAME=" ENVIRON["WIZ_USER"]; u = 1; next }
        /^OMADA_DEVICE_PASSWORD=/ { print "OMADA_DEVICE_PASSWORD=" ENVIRON["WIZ_PASS"]; p = 1; next }
        { print }
        END {
            if (!u) print "OMADA_DEVICE_USERNAME=" ENVIRON["WIZ_USER"]
            if (!p) print "OMADA_DEVICE_PASSWORD=" ENVIRON["WIZ_PASS"]
        }' "$ENV_FILE" > "$tmp")
    mv "$tmp" "$ENV_FILE"
    chmod 600 "$ENV_FILE" 2>/dev/null || true
}

# ap [-n] COMMAND: runs COMMAND on the AP. -n keeps ssh off the terminal's input.
ap() {
    if [ "${1:-}" = "-n" ]; then
        shift
        ssh -n $SSH_OPTS "$AP_USER@$AP" "$@"
    else
        ssh $SSH_OPTS "$AP_USER@$AP" "$@"
    fi
}

# forget_host_key HOST: offers to remove the saved SSH host key for HOST.
# A reset or a new image gives the AP a new key, and SSH then refuses it.
forget_host_key() {
    local host="$1"
    warn "SSH refuses $host: this computer saved another host key for that address."
    note "That is expected after you reset the AP or flashed a new image. If you didn't, stop here."
    confirm "Remove the old key for $host from your known_hosts file?" Y || return 1
    ssh-keygen -R "$host" >/dev/null 2>&1 || true
    close_ssh
    ok "Removed the old host key for $host."
}

close_ssh() {
    [ -n "$AP" ] || return 0
    ssh -n $SSH_OPTS -O exit "$AP_USER@$AP" >/dev/null 2>&1 || true
}

# Waits up to $2 seconds for SSH on $1. Returns 1 on timeout, 2 when SSH
# refuses because this computer has another host key saved for $1.
wait_for_ssh() {
    local host="$1" limit="$2" waited=0 out
    while [ "$waited" -lt "$limit" ]; do
        # Up when SSH logs in, or when it only refuses for want of a password.
        if out="$(ssh -n $SSH_OPTS -o BatchMode=yes "$AP_USER@$host" true 2>&1)"; then
            return 0
        fi
        case "$out" in
            *[Pp]ermission\ denied*) return 0 ;;
            *"HOST IDENTIFICATION HAS CHANGED"*) return 2 ;;
        esac
        sleep 5
        waited=$((waited + 5))
        printf '.'
    done
    return 1
}

# Reads what the wizard needs from the AP in one SSH call, as KEY=value lines.
DETECT_SCRIPT='
. /etc/openwrt_release 2>/dev/null || { echo NOT_OPENWRT=1; exit 0; }
echo "RELEASE=$DISTRIB_RELEASE"
echo "BOARD=$(cat /tmp/sysinfo/board_name 2>/dev/null)"
echo "MODEL=$(cat /tmp/sysinfo/model 2>/dev/null)"
echo "LAN_PROTO=$(uci -q get network.lan.proto)"
echo "LAN_IP=$(uci -q get network.lan.ipaddr)"
echo "BANDS=$(uci -q show wireless | sed -n "s/^wireless\.[^.]*\.band=.\(.*\).$/\1/p" | tr "\n" " ")"
echo "COUNTRY=$(uci -q show wireless | sed -n "s/^wireless\.[^.]*\.country=.\(.*\).$/\1/p" | head -n 1)"
echo "FREE_KB=$(df -k /overlay 2>/dev/null | awk "NR==2 {print \$4}")"
pw=$(sed -n "s/^root:\([^:]*\):.*/\1/p" /etc/shadow 2>/dev/null)
[ -z "$pw" ] && echo NO_ROOT_PASSWORD=1
if grep -q u-boot-env /proc/mtd 2>/dev/null && [ -f /lib/functions/system.sh ]; then
    . /lib/functions/system.sh
    echo "FLASH_MAC=$(mtd_get_mac_ascii u-boot-env mac 2>/dev/null)"
fi
[ -e /sys/class/leds/red:status/brightness ] && echo "LED=red:status"
true
'

# ---- the steps ------------------------------------------------------------

connect() {
    step "Connect to the access point"
    note "A freshly reset OpenWrt AP is at 192.168.1.1. Connect your computer to one of its LAN ports."
    ask AP "Address of the AP right now" "192.168.1.1" valid_ipv4
    echo "Connecting to $AP_USER@$AP. If SSH asks for the AP's root password, type it there."
    local out
    if ! out="$(ap "sh -s" <<<"$DETECT_SCRIPT" 2>&1)"; then
        case "$out" in
            *"HOST IDENTIFICATION HAS CHANGED"*)
                forget_host_key "$AP" || die "Stopped. Nothing on the AP changed."
                out="$(ap "sh -s" <<<"$DETECT_SCRIPT" 2>&1)" || {
                    err "Could not connect over SSH:"
                    printf '%s\n' "$out" | tail -n 5 >&2
                    exit 1
                } ;;
            *)
                err "Could not connect over SSH:"
                printf '%s\n' "$out" | tail -n 5 >&2
                note "Check the cable and the address, then run the wizard again."
                exit 1 ;;
        esac
    fi
    if printf '%s\n' "$out" | grep -q '^NOT_OPENWRT=1'; then
        die "$AP is not running OpenWrt. Install OpenWrt first."
    fi
    RELEASE=""; BOARD=""; MODEL=""; LAN_PROTO=""; LAN_IP=""; AP_BANDS=""
    AP_COUNTRY=""; FREE_KB=""; NO_ROOT_PASSWORD=""; FLASH_MAC="unknown"; LED=""
    local line key value
    while IFS= read -r line; do
        key="${line%%=*}"; value="${line#*=}"
        case "$key" in
            RELEASE) RELEASE="$value" ;;
            BOARD) BOARD="$value" ;;
            MODEL) MODEL="$value" ;;
            LAN_PROTO) LAN_PROTO="$value" ;;
            LAN_IP) LAN_IP="$value" ;;
            BANDS) AP_BANDS="$value" ;;
            COUNTRY) AP_COUNTRY="$value" ;;
            FREE_KB) FREE_KB="$value" ;;
            NO_ROOT_PASSWORD) NO_ROOT_PASSWORD=1 ;;
            FLASH_MAC) FLASH_MAC="$value" ;;
            LED) LED="$value" ;;
        esac
    done <<EOF
$out
EOF
    ok "Found: ${MODEL:-unknown model} (${BOARD:-unknown board}), OpenWrt ${RELEASE:-?}"
    if [ -n "$FREE_KB" ] && [ "$FREE_KB" -lt 30720 ] 2>/dev/null; then
        warn "Only $((FREE_KB / 1024)) MB free on the AP. The agent and its packages need about 30 MB."
        confirm "Continue anyway?" N || exit 1
    fi
    if is_jidu6101 "$BOARD"; then
        note "JioRouter AX6000: the wizard uses its settings from docs/install-openwrt.md."
    fi
}

root_password() {
    step "Root password and SSH key"
    if [ -z "$NO_ROOT_PASSWORD" ]; then
        ok "The AP already has a root password."
    else
        warn "The AP has no root password, so anyone on your network can log in."
        echo "Set one now. You type it twice at the AP's prompt; it isn't shown or saved here."
        ssh -t $SSH_OPTS "$AP_USER@$AP" passwd || die "Setting the password failed. Run 'ssh root@$AP passwd' yourself, then the wizard again."
        ok "Root password set."
    fi
    ssh_key
}

# Finds your public SSH keys: key files in ~/.ssh (the usual names first),
# then the keys your SSH agent holds (for example a password manager's agent,
# which keeps no file). A key found twice is listed once. Fills KEYS_TEXT
# (one key line each) and KEYS_FROM (where each came from).
public_keys() {
    local f line body shown seen=" "
    KEYS_TEXT=()
    KEYS_FROM=()
    for f in "$HOME/.ssh/id_ed25519.pub" "$HOME/.ssh/id_ecdsa.pub" "$HOME/.ssh/id_rsa.pub" "$HOME"/.ssh/*.pub; do
        [ -f "$f" ] || continue
        line="$(sed -n '1p' "$f")"
        valid_public_key "$line" || continue
        body="$(key_body "$line")"
        case "$seen" in *" $body "*) continue ;; esac
        seen="$seen$body "
        shown="$f"
        case "$f" in "$HOME"/*) shown='~'/"${f#"$HOME"/}" ;; esac
        KEYS_TEXT+=("$line")
        KEYS_FROM+=("$shown")
    done
    if command -v ssh-add >/dev/null 2>&1; then
        while IFS= read -r line; do
            valid_public_key "$line" || continue
            body="$(key_body "$line")"
            case "$seen" in *" $body "*) continue ;; esac
            seen="$seen$body "
            KEYS_TEXT+=("$line")
            KEYS_FROM+=("your SSH agent")
        done < <(ssh-add -L 2>/dev/null || true)
    fi
    [ "${#KEYS_TEXT[@]}" -gt 0 ]
}

# The base64 part of a key line, which tells keys apart.
key_body() {
    local rest="${1#* }"
    printf '%s' "${rest%% *}"
}

# "comment (type, from where)" for the questions below.
key_label() {
    local text="$1" from="$2" comment="${1#* * }"
    [ "$comment" = "$text" ] && comment="no comment"
    printf '%s (%s, from %s)' "$comment" "${text%% *}" "$from"
}

# One OpenSSH public key line: type, base64 key, optional comment.
valid_public_key() {
    # A certificate (type ...-cert-v01@openssh.com) is not a key the AP can
    # check, so it is never offered.
    case "${1%% *}" in
        *-cert-*) return 1 ;;
    esac
    case "$1" in
        ssh-ed25519\ ?*|ssh-rsa\ ?*|ecdsa-sha2-*\ ?*|sk-ssh-ed25519@openssh.com\ ?*|sk-ecdsa-sha2-*\ ?*) ;;
        *) return 1 ;;
    esac
    case "$1" in
        *"
"*) return 1 ;;
    esac
    return 0
}

# Offers to copy your SSH key to the AP, so later updates don't ask for the
# root password.
ssh_key() {
    # A login without the shared connection or a password shows whether the
    # AP already takes a key.
    if ssh -n -o ControlPath=none -o ControlMaster=no -o BatchMode=yes $SSH_OPTS "$AP_USER@$AP" true >/dev/null 2>&1; then
        ok "The AP already accepts your SSH key."
        return
    fi
    if ! public_keys; then
        note "You have no SSH key, so later updates ask for the AP's root password."
        note "To make one: ssh-keygen -t ed25519. Then run the wizard again."
        return
    fi
    local count="${#KEYS_TEXT[@]}" pick=1 i=0 labels=()
    if [ "$count" -eq 1 ]; then
        confirm "Copy your SSH key, $(key_label "${KEYS_TEXT[0]}" "${KEYS_FROM[0]}"), to the AP, so later updates don't ask for the root password?" Y || return 0
    else
        while [ "$i" -lt "$count" ]; do
            labels+=("$(key_label "${KEYS_TEXT[$i]}" "${KEYS_FROM[$i]}")")
            i=$((i + 1))
        done
        choose pick "Which SSH key should the AP accept, so later updates don't ask for the root password?" 1 \
            "${labels[@]}" "Don't copy a key"
        [ "$pick" -gt "$count" ] && return 0
    fi
    local KEY_TEXT="${KEYS_TEXT[$((pick - 1))]}"
    # The key goes over stdin, so nothing from it lands in the command line.
    if printf '%s\n' "$KEY_TEXT" | ap 'f=/etc/dropbear/authorized_keys; k=$(cat); [ -n "$k" ] || exit 1; touch "$f" && chmod 600 "$f" && { grep -qxF "$k" "$f" || printf "%s\n" "$k" >> "$f"; }'; then
        ok "Copied your SSH key to the AP."
    else
        warn "Could not copy the key. Later updates ask for the root password."
    fi
}

label_mac() {
    LABEL_MAC=""
    PIN_MAC=0
    is_jidu6101 "$BOARD" || return 0
    if [ -n "$FLASH_MAC" ] && [ "$FLASH_MAC" != "unknown" ]; then
        ok "This unit keeps its MAC address in flash, so the controller sees the same AP after every reboot."
        return
    fi
    warn "This unit has no MAC address in flash, so OpenWrt makes up a new one at every boot."
    echo "The controller needs a fixed one. Use the MAC printed on the label under the router."
    local mac
    ask mac "MAC address on the label" "" valid_mac
    LABEL_MAC="$(normalize_mac "$mac")"
    echo "The agent will use $(upper "$LABEL_MAC") for the controller."
    if confirm "Also fix the AP's own LAN MAC to it, so a DHCP reservation keeps matching? (needs a reboot)" Y; then
        PIN_MAC=1
    fi
    note "The Wi-Fi MACs still change at every boot. See the JIDU6101 notes in docs/install-openwrt.md."
}

network() {
    step "Address on your network"
    NEW_AP="$AP"
    echo "The AP is at $AP now (${LAN_PROTO:-unknown} ${LAN_IP:-})."
    local default=1
    if [ "$AP" != "192.168.1.1" ]; then
        default=3
    fi
    local how
    choose how "How should the AP get its address on your network?" "$default" \
        "A fixed address you pick (recommended)" \
        "From your router (DHCP)" \
        "Keep it as it is"
    local cmds=""
    case "$how" in
        1)
            local ip prefix gw dns
            ask ip "Fixed address for the AP" "" valid_ipv4
            ask prefix "Prefix length" "24" valid_prefix
            ask gw "Your router (gateway)" "$(gateway_guess "$ip")" valid_ipv4
            ask dns "DNS server" "$gw" valid_ipv4
            cmds="uci set network.lan.proto='static'
uci -q delete network.lan.netmask
uci set network.lan.ipaddr='$ip/$prefix'
uci set network.lan.gateway='$gw'
uci -q delete network.lan.dns
uci add_list network.lan.dns='$dns'"
            NEW_AP="$ip"
            ;;
        2)
            cmds="uci set network.lan.proto='dhcp'
uci -q delete network.lan.ipaddr
uci -q delete network.lan.netmask
uci -q delete network.lan.gateway
uci -q delete network.lan.dns"
            NEW_AP=""
            ;;
        3) ;;
    esac
    if [ "$how" != 3 ]; then
        # The AP sits behind your router, so it must not hand out addresses.
        cmds="$cmds
uci set dhcp.lan.ignore='1'
uci set dhcp.lan.dhcpv6='disabled'
uci set dhcp.lan.ra='disabled'"
    fi
    if [ "$PIN_MAC" -eq 1 ]; then
        cmds="${cmds:+$cmds
}uci set network.@device[0].macaddr='$LABEL_MAC'"
        # On DHCP a new MAC gets a new lease, so the address can change.
        if [ "$how" = 3 ] && [ "$LAN_PROTO" = "dhcp" ]; then
            NEW_AP=""
        fi
    fi
    if [ -z "$cmds" ]; then
        ok "Keeping the AP at $AP."
        return
    fi
    cmds="$cmds
uci commit network
uci commit dhcp
reboot"
    echo
    echo "These commands will run on the AP, then it reboots:"
    printf '%s\n' "$cmds" | sed 's/^/    /'
    if ! confirm "Run them now?" Y; then
        warn "Skipped. The AP stays at $AP."
        NEW_AP="$AP"
        return
    fi
    ap "sh -s" <<<"$cmds" >/dev/null 2>&1 || true
    close_ssh
    ok "Settings saved. The AP is rebooting."
    if [ "$how" != 3 ]; then
        echo "Now plug one of the AP's LAN ports into your network (your router or switch),"
        echo "and connect your computer back to your network."
        pause "Press Enter when that's done. "
    fi
    if [ -z "$NEW_AP" ]; then
        echo "Find the AP's new address in your router's list of clients."
        [ "$PIN_MAC" -eq 1 ] && echo "Its MAC is $(upper "$LABEL_MAC")."
        ask NEW_AP "The AP's new address" "" valid_ipv4
    fi
    local rc
    while :; do
        printf 'Waiting for %s (up to 3 minutes)' "$NEW_AP"
        rc=0
        wait_for_ssh "$NEW_AP" 180 || rc=$?
        echo
        case "$rc" in
            0) ok "The AP answers at $NEW_AP."; break ;;
            2) forget_host_key "$NEW_AP" || die "Stopped. The AP is at $NEW_AP; run the wizard again with that address." ;;
            *)
                warn "The AP doesn't answer at $NEW_AP yet."
                note "Check that its LAN port is on your network and that your computer is back on it too."
                confirm "Keep waiting?" Y || die "Stopped. Run the wizard again with the AP's address when it answers."
                ;;
        esac
    done
    AP="$NEW_AP"
}

controller() {
    step "Omada controller"
    ask CONTROLLER "IP address of your Omada controller" "" valid_host
    if command -v nc >/dev/null 2>&1; then
        if nc -z -w 3 "$CONTROLLER" 29814 >/dev/null 2>&1; then
            ok "The controller answers on port 29814."
        else
            warn "Nothing answers on $CONTROLLER port 29814 from this computer."
            note "The AP needs UDP 29810 and TCP 29814 to the controller. Check the address and any firewall."
            confirm "Continue anyway?" N || exit 1
        fi
    fi
}

details() {
    step "Wi-Fi country"
    local default_country="$AP_COUNTRY"
    [ "$default_country" = "00" ] && default_country=""
    if [ -z "$default_country" ] && is_jidu6101 "$BOARD"; then
        default_country="IN"
    fi
    note "Wi-Fi rules differ by country. A wrong country can make the controller's channels fail."
    ask COUNTRY "Two-letter Wi-Fi country code" "$default_country" valid_country
    COUNTRY="$(upper "$COUNTRY")"
    BANDS="$(radio_bands "$AP_BANDS")"
    DEV_USER="admin"
    DEV_PASS="admin"
}

review_and_write() {
    step "Check and save"
    local model_line="auto (closest Omada model to the radios)"
    is_jidu6101 "$BOARD" && model_line="EAP683 UR"
    echo "  AP address        $AP"
    echo "  Controller        $CONTROLLER"
    echo "  Shown as model    $model_line"
    echo "  Radios            $BANDS"
    echo "  Wi-Fi country     $COUNTRY"
    [ -n "$LABEL_MAC" ] && echo "  MAC for Omada     $(upper "$LABEL_MAC")"
    [ -n "$LED" ] && echo "  Locate LED        $LED"
    echo
    confirm "Save these settings to $ENV_FILE and install the agent?" Y || die "Stopped. Nothing was installed."
    write_env
    ok "Wrote $ENV_FILE."
}

install() {
    step "Install the agent"
    echo "Running: scripts/deploy-openwrt.sh --host $AP_USER@$AP --env $ENV_FILE"
    note "The AP downloads its packages from the internet. This takes a few minutes."
    if ! "$DEPLOY" --host "$AP_USER@$AP" --env "$ENV_FILE"; then
        err "The install failed. The lines above say why."
        note "Fix the problem, then run the same command again:"
        note "  scripts/deploy-openwrt.sh --host $AP_USER@$AP --env $ENV_FILE"
        exit 1
    fi
    ok "The agent is installed and running."
}

adopt() {
    step "Adopt it in the controller"
    echo "  1. Open your Omada controller and go to Devices."
    echo "  2. The AP shows as Pending within a few seconds, named by its MAC address."
    echo "     Click Adopt."
    echo "  3. If it asks for a username and password, enter admin / admin."
    echo "  4. To give it a name, click the AP and edit its name in the controller."
    echo
    if ! confirm "Wait here until it shows Connected?" Y; then
        finish_later
        return
    fi
    pause "Press Enter once it shows Connected. "
    echo
    if ap -n "ls /root/open-omada-device-agent/.omada-device-account-*.json" >/dev/null 2>&1; then
        ok "The agent saved the site Device Account the controller sent. The AP reconnects by itself after restarts."
    else
        warn "The agent has not saved the site Device Account. Check the log:"
        note "  ssh $AP_USER@$AP 'logread -e open_omada | grep -i \"device account\"'"
        note "To set it by hand, run: scripts/setup-openwrt.sh --device-account"
    fi
}

device_account() {
    local tries=0
    while :; do
        tries=$((tries + 1))
        ask_account || return 0
        update_account
        DEV_PASS=""
        echo "Pushing the new settings to the AP."
        # Marks the log, so the check below only reads what the restarted agent writes.
        MARK="setup-$(date +%s)-$$-$tries"
        ap -n "logger -t open_omada_setup $MARK" >/dev/null 2>&1 || true
        if ! "$DEPLOY" --host "$AP_USER@$AP" --env "$ENV_FILE" --no-packages >/dev/null; then
            err "Pushing the settings failed. Run this again later:"
            note "  scripts/deploy-openwrt.sh --host $AP_USER@$AP --env $ENV_FILE --no-packages"
            return 0
        fi
        printf 'Checking that the controller accepts it'
        case "$(check_account)" in
            ok)
                echo
                ok "The controller accepted the Device Account. The AP reconnects by itself after restarts."
                return 0 ;;
            rejected)
                echo
                err "The controller rejected this username or password."
                if [ "$tries" -ge 3 ] || ! confirm "Type them again?" Y; then
                    finish_later
                    return 0
                fi ;;
            *)
                echo
                warn "No answer from the controller yet. Check the log in a minute:"
                note "  ssh $AP_USER@$AP 'logread -e open_omada | tail -n 30'"
                note "If it says the Device Account was rejected, fix it in $ENV_FILE and run:"
                note "  scripts/deploy-openwrt.sh --host $AP_USER@$AP --env $ENV_FILE --no-packages"
                return 0 ;;
        esac
    done
}

# Asks for the Device Account and sets DEV_USER and DEV_PASS.
# Returns 1 when the user should finish by hand instead.
ask_account() {
    local user pass pass2
    while :; do
        ask user "Device Account username" "admin" valid_username
        if confirm "Username is \"$user\". Is that right?" Y; then
            break
        fi
    done
    while :; do
        printf 'Device Account password (hidden): '
        IFS= read -rs pass || die "No more input."
        echo
        printf 'Type it again: '
        IFS= read -rs pass2 || die "No more input."
        echo
        if [ -z "$pass" ]; then
            warn "The password can't be empty."
        elif [ "$pass" != "$pass2" ]; then
            warn "They don't match. Try again."
        else
            break
        fi
    done
    case "$pass" in
        *\"*|*\'*|*\\*|*\$*|*\`*|*[[:space:]]*)
            warn "This password has a space, quote, backslash, \$ or backtick."
            note "Put it in $ENV_FILE yourself as OMADA_DEVICE_PASSWORD, then run:"
            note "  scripts/deploy-openwrt.sh --host $AP_USER@$AP --env $ENV_FILE --no-packages"
            return 1 ;;
    esac
    DEV_USER="$user"
    DEV_PASS="$pass"
}

# After a push, reads the agent log on the AP until the restarted agent's
# reconnect is accepted (INFORM_RESPONSE) or rejected (Device Account
# authentication rejected). Only lines after the wizard's mark ($1) from the
# agent's current process (procd tags them open-omada-agent[PID]) count, so a
# stopped agent's lines can't answer. Prints ok, rejected or unknown.
CHECK_SCRIPT='
pid=$(ubus call service list "{\"name\":\"open-omada-agent\"}" 2>/dev/null \
    | jsonfilter -e "@[\"open-omada-agent\"].instances.*.pid" 2>/dev/null | head -n 1)
[ -n "$pid" ] || { echo unknown; exit 0; }
rest=$(logread 2>/dev/null | sed -n "/$1/,\$p" | grep "open-omada-agent\[$pid\]")
case "$rest" in
  *"authentication rejected"*) echo rejected ;;
  *INFORM_RESPONSE*) echo ok ;;
  *) echo unknown ;;
esac
'

check_account() {
    local waited=0 result
    while [ "$waited" -lt 60 ]; do
        result="$(ap "sh -s -- $MARK" <<<"$CHECK_SCRIPT" 2>/dev/null | tail -n 1)"
        case "$result" in
            ok|rejected) echo "$result"; return 0 ;;
        esac
        sleep 3
        waited=$((waited + 3))
        printf '.' >&2
    done
    echo unknown
}

finish_later() {
    echo "Adopt it whenever you like. Once it shows Connected, the agent keeps the"
    echo "site Device Account the controller sends; there is nothing else to set."
}

goodbye() {
    echo
    printf '%sAll done.%s\n' "$BOLD" "$RESET"
    echo "  Agent log:  ssh $AP_USER@$AP 'logread -e open_omada | tail -n 30'"
    echo "  Update:     git pull && scripts/deploy-openwrt.sh --host $AP_USER@$AP"
}

account_only() {
    [ -f "$ENV_FILE" ] || die "No $ENV_FILE here. Run the wizard without --device-account first."
    printf '\n%sDevice Account%s\n' "$BOLD" "$RESET"
    echo "Use your site's Device Account (Site Settings > Device Account in the controller)."
    ask AP "Address of the AP" "" valid_ipv4
    device_account
}

main() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --env) ENV_FILE="${2:?missing value for --env}"; shift 2 ;;
            --device-account) ACCOUNT_ONLY=1; shift ;;
            -h|--help) usage; exit 0 ;;
            *) err "Unknown option: $1"; usage >&2; exit 2 ;;
        esac
    done
    command -v ssh >/dev/null 2>&1 || die "ssh is not installed on this computer."
    [ -x "$DEPLOY" ] || die "Can't find $DEPLOY. Run the wizard from the repository folder."
    printf '%sOpen Omada setup%s\n' "$BOLD" "$RESET"
    echo "Press Enter to take the value in [brackets]. Ctrl+C stops at any point."
    trap close_ssh EXIT
    if [ "$ACCOUNT_ONLY" -eq 1 ]; then
        account_only
        return
    fi
    connect
    root_password
    label_mac
    network
    controller
    details
    review_and_write
    install
    adopt
    goodbye
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
    main "$@"
fi
