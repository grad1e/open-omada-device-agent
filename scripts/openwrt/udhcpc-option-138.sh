#!/bin/sh
# DHCP option 138 (controller addresses) for the open-omada agent.
# deploy-openwrt.sh installs this as /etc/udhcpc.user.d/open-omada-option-138
# and asks the LAN's DHCP client for option 138. udhcpc exports an option it
# does not know as hex: opt138=c0000201 is 192.0.2.1. The agent reads the
# file and sends DISCOVERY to those addresses as well as the broadcast.
dir=${OMADA_OPTION_138_DIR:-/tmp/open-omada-agent}
file="$dir/dhcp-option-138"
case "$1" in
    bound|renew)
        if [ -n "${opt138:-}" ]; then
            mkdir -p "$dir"
            printf '%s\n' "$opt138" > "$file.tmp" && mv "$file.tmp" "$file"
        else
            rm -f "$file"
        fi
        ;;
    deconfig)
        rm -f "$file"
        ;;
esac
