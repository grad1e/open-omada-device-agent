# Install on an OpenWrt access point

This guide takes a freshly reset OpenWrt device to an access point adopted by
your Omada controller. It was written and tested on a JioRouter AX6000
JIDU6101 with OpenWrt 25.12.6, and also tested on a JIDU6J01 and a D-Link
M30. See the [JIDU6101 notes](#jiorouter-ax6000-jidu6101-notes), the
[JIDU6J01 notes](#jiorouter-ax6000-jidu6j01-notes) and the
[D-Link M30 notes](#d-link-aquila-pro-ai-m30-a1-notes) for what is specific
to each.

You need:

- An access point running OpenWrt 23.05 or newer (tested on 25.12) with
  about 30 MB of free flash for Python.
- A computer with `git`, `bash` and `ssh` on the same network.
- An Omada controller on the same network (LAN) as the access point. The AP
  finds it by broadcast on UDP 29810, as an EAP does, then connects on TCP
  29814. A controller behind a router or in the cloud cannot find it.

The quickest way is the setup wizard. Reset the device to plain OpenWrt,
cable your computer to one of its LAN ports, and run the wizard. The AP does
not need internet: if it has none, your computer downloads its packages.

```bash
git clone https://github.com/grad1e/open-omada-device-agent.git
cd open-omada-device-agent
scripts/setup-openwrt.sh
```

It asks for a root password, your SSH key and the Wi-Fi country. Then it
installs the agent and puts the AP in factory state, as a new EAP:

- open SSIDs `Omada_2.4GHz_<last 6 of MAC>` and `Omada_5GHz_<...>`,
- the LAN on DHCP, with the EAP's fallback address 192.168.0.254 when no DHCP
  server answers, and OpenWrt's own DHCP server off,
- radios on, Auto channel, full power.

The AP reboots. If it is not back within 3 minutes, unplug its power for 10
seconds (seen once on a Jio). Plug one of its LAN ports into your network. It shows as
Pending in the controller; click Adopt. To give it a fixed address, use its
IP Settings in the controller, as for an EAP.

The wizard also:

- offers to remove an old SSH host key for the AP's address. A reset or a new
  image gives the AP a new key, and SSH then refuses to connect.
- offers to copy your SSH key to the AP, so later updates don't ask for the
  root password. It looks at the `.pub` files in `~/.ssh` and the keys your
  SSH agent holds (for example a password manager's agent). With one key it
  asks yes or no. With more than one it lists them and you pick one, or none.
- lets you say no to the factory state, for an AP that is already set up. It
  then keeps its address and Wi-Fi.
- shows the Omada model the AP will report, before it installs anything. It
  works this out on your computer with Python 3.11 or newer. Without it, the
  install shows the model instead (`Shows in the controller as: ...`). A
  freshly reset AP has no Wi-Fi country yet, so both set the one you chose
  for a few seconds to read its radios, then put the old one back. The
  install does not change the country of an AP that already has another
  one: it then shows no model.
- saves each run to `logs/setup-<date>-<time>.log` in the repository folder:
  what it and the installer print, and your answers. Passwords you type at a
  hidden prompt are not in it. Send this file when you report a problem. To
  run without a log, add `--no-log`.

The rest of this guide does the same steps by hand.

## 1. Make OpenWrt an access point on your network

Skip this step if you install with `--factory-reset` (step 3), which puts the
AP on DHCP and turns off its DHCP server for you, or if the device already
works as an access point on your LAN.

A freshly reset OpenWrt device is a router at `192.168.1.1` with its own DHCP
server. Keep it off your network until this step is done. Connect your
computer straight to one of its LAN ports, then log in:

```bash
ssh root@192.168.1.1
```

Set a root password (`passwd`), then give the LAN an address on your network
and turn off the device's own DHCP server. Replace the addresses with your
network's:

```sh
uci set network.lan.proto='static'
uci set network.lan.ipaddr='192.168.10.2/24'
uci set network.lan.gateway='192.168.10.1'
uci add_list network.lan.dns='192.168.10.1'
uci set dhcp.lan.ignore='1'
uci set dhcp.lan.dhcpv6='disabled'
uci set dhcp.lan.ra='disabled'
uci commit
reboot
```

For an address from your router instead (for example an Omada gateway's
"Use Fixed IP Address" reservation), use `proto='dhcp'` and leave out
`ipaddr`, `gateway` and `dns`. Some devices make up a new `br-lan` MAC at
every boot, so a reservation would never match. The agent log tells you if
yours does and which `macaddr` line to add to `/etc/config/network`.

Plug the access point into your network with a LAN port and check that it
answers at its new address: `ssh root@192.168.10.2`.

## 2. Write the agent settings

On your computer:

```bash
git clone https://github.com/grad1e/open-omada-device-agent.git
cd open-omada-device-agent
```

Create a file named `.env.ap` (it holds a password; Git ignores
`.env.*` files):

```dotenv
OMADA_PLATFORM=openwrt

# Device Account. A new access point is adopted with admin / admin.
OMADA_DEVICE_USERNAME=admin
OMADA_DEVICE_PASSWORD=admin

# The model the controller shows. Use a dual-band model for a dual-band AP, or
# OMADA_DEVICE_MODEL=auto to pick the closest model from the radios.
OMADA_DEVICE_MODEL=EAP683 UR
OMADA_DEVICE_MODEL_VERSION=1.0
OMADA_DEVICE_HARDWARE_VERSION=1.0
OMADA_DEVICE_FIRMWARE_VERSION=1.0.13
OMADA_RADIO_BANDS=2g,5g

# Two-letter Wi-Fi country code, e.g. US, DE, IN.
OMADA_WIFI_COUNTRY=US
```

Optional settings are listed in [docs/configuration.md](configuration.md).
Useful ones:

- `OMADA_CAP_IP_SETTINGS=false`: keep the IP settings made on OpenWrt. By
  default the controller sets them (Device Config → IP Settings), as on an
  EAP. Its default is DHCP, so an AP with a static address on OpenWrt moves
  to DHCP after adoption. Changes roll back after 3 minutes if the AP cannot
  reach the controller from the new address. A rollback restores all of
  `/etc/config/network`, so avoid other network changes on the AP during
  those 3 minutes.
- `OMADA_LED_BRIGHTNESS_PATH` / `OMADA_LED_TRIGGER_PATH`: the LED used for
  Locate, e.g. `/sys/class/leds/<name>/brightness` (`ls /sys/class/leds`).

## 3. Install

```bash
scripts/deploy-openwrt.sh --host root@192.168.10.2 --env .env.ap
```

SSH asks for the AP's root password once. If you reset this AP before, first
remove its old SSH key with `ssh-keygen -R 192.168.10.2`.

For a new AP still cabled to your computer at `192.168.1.1`, add
`--factory-reset`. After the install the AP goes to factory state as a new EAP
(open `Omada_` SSIDs, LAN on DHCP with fallback 192.168.0.254, no DHCP
server, radios on defaults) and reboots. Then plug it into your network. The
script checks first that the agent runs, and leaves the AP as it is if not.

The script installs `python3`, `python3-dotenv` and `python3-psutil`, plus
`snmpd-ssl` (`snmpd` on opkg systems), `lldpd`, `opennds`, `dnsmasq-full`,
`conntrack`, `tcpdump` and `ethtool` for SNMP, LLDP, the captive portal,
Packet Capture and Prohibit Wi-Fi Sharing. It copies the agent to
`/root/open-omada-device-agent`, copies `.env.ap` there as `.env`, installs
the `open-omada-agent` boot service and starts it.
openNDS stays off until the controller configures a portal.

If the AP has no internet, your computer downloads the packages instead: it
fetches the AP's package indexes and the packages the AP is missing from
`downloads.openwrt.org`, and copies them to the AP over SSH. The indexes are
signed, so the AP still checks every package. It prints one line per
package with its size, for example `[ 7/42] python3-psutil-7.0.0-r1.apk  412 KB`.
This needs `curl` on your
computer and `apk` on the AP (OpenWrt 25.12 and later). With `opkg`, the AP
still needs internet.

The script also replaces `wpad-basic` with the full `wpad` and adds
`usteer`, as an EAP always has 802.11v roaming and WPA-Enterprise. Without
them the controller cannot turn on Non-Stick Roaming, Band Steering or
WPA-Enterprise SSIDs. Band Steering also needs both a 2.4 GHz and a 5 GHz
radio (see [protocol status](protocol-status.md#site-roaming-settings-wireless-features)).

- Wi-Fi is down for a few seconds during the swap. The swap runs on the AP by
  itself, so it finishes even if your SSH session goes over that Wi-Fi and
  drops.
- If the swap fails, `wpad-basic` stays (apk swaps both in one step; with
  opkg both packages are downloaded first and `wpad-basic` is put back).
- The agent keeps usteer stopped until the controller turns Band Steering on.
- After the swap, `apk` keeps `!wpad-basic-mbedtls` in its package list, so a later `apk add wpad-basic-mbedtls` is blocked until you remove that line (Observed: OpenWrt 25.12).
- The `opkg` paths (OpenWrt 24.10 and older) are covered by unit tests only. They have not run on an AP. The plan is to drop `opkg` support once OpenWrt 24.10 reaches end of life.
- To keep `wpad-basic`, pass `--keep-wpad-basic`. Set `OMADA_CAP_ROAMING=false`
  to leave usteer alone and turn off all site roaming settings.

To swap by hand later, run `sh /root/open-omada-device-agent/scripts/openwrt/full-wpad.sh`
on the AP over a wired link (it works with `apk` and `opkg`). Without the full
`wpad`, the agent refuses WPA-Enterprise SSIDs and logs a warning.

## 4. Adopt it in the controller

The AP appears in the controller under **Devices** as **Pending** within a
few seconds, listed by its MAC address. Click **Adopt**. If the controller
asks for a username and password, enter `admin` / `admin`. To give the AP a
name, click it and rename it in the controller.

After it shows **Connected**, the controller has given the AP your site's
Device Account (Site Settings → Device Account). The agent saves it and uses
it to reconnect, so you don't need to type it anywhere.

An AP adopted with an older agent has no saved account. For that AP, put the
site password in `.env.ap` as `OMADA_DEVICE_PASSWORD` and push it:

```bash
scripts/deploy-openwrt.sh --host root@192.168.10.2 --env .env.ap --no-packages
```

Or let the wizard do it. It asks for the account, pushes it and checks that
the controller accepts it:

```bash
scripts/setup-openwrt.sh --device-account
```

If you adopt the AP again later (after forgetting it, or after its MAC
changed), the controller first tries `admin` / `admin` and shows **Adopt
Failed**. Click **Adopt** again and enter the site Device Account.

## Check and update

On the AP:

```sh
logread -e open_omada | tail -n 30      # agent log
/etc/init.d/open-omada-agent restart    # restart the agent
```

If the log says the AP serves DHCP on its LAN, step 1 was skipped. Run the
commands from that warning, or the ones in step 1.

To update, pull the latest code and run the script again without `--env`
(the AP keeps its `.env`):

```bash
git pull
scripts/deploy-openwrt.sh --host root@192.168.10.2
```

To remove the agent, run on the AP:

```sh
/etc/init.d/open-omada-agent disable
/etc/init.d/open-omada-agent stop
rm -rf /etc/init.d/open-omada-agent /usr/bin/open-omada-agent /root/open-omada-device-agent
```

Then forget the device in the controller.

## The deploy script

`scripts/deploy-openwrt.sh` copies the current source to an OpenWrt access
point and restarts the agent:

```bash
scripts/deploy-openwrt.sh --host root@192.168.10.2
```

It installs the packages the agent uses (`python3`, `python3-dotenv`,
`python3-psutil`, `snmpd-ssl` with `apk` or `snmpd` with `opkg`, `lldpd`,
`opennds`, `dnsmasq-full`, `conntrack`, `tcpdump`, `ethtool`) and replaces `wpad-basic` with the
full `wpad` and `usteer`. Pass `--no-packages` to skip all of that, or
`--keep-wpad-basic` to skip only the wpad swap.

It copies the source tree with `tar` over SSH and keeps the AP's `.env`
unless you pass `--env FILE`. It writes the `/usr/bin/open-omada-agent`
launcher, installs and enables the `open-omada-agent` boot service if it is
missing, restarts it, and prints the last lines of `logread -e open_omada`.
Run `scripts/deploy-openwrt.sh --help` for all options, such as
`--remote-dir` and `--no-restart`.

## D-Link AQUILA PRO AI M30 A1 notes

- Validated (OpenWrt 25.12-SNAPSHOT image with the OpenWrt U-Boot layout,
  board `dlink,aquila-pro-ai-m30-a1-ubootmod`, Controller 6.3.0.112,
  2026-12-18): the setup wizard installed the agent with no internet on the
  M30. 5 packages failed there (the feed problem below, since fixed), and a
  second install with internet added them. The M30 was then adopted, applied
  the site's settings and ran its SSIDs on both bands. Neither the M30 nor the
  controller logged an error.
- It shows as an EAP650. Its radios (Wi-Fi 6, 2x2 on both bands, up to 160
  MHz on 5 GHz) match the EAP650 and the AP7650 equally. The agent then picks
  the one whose power is closest under the Wi-Fi country, which was the
  EAP650 under IN and under US.
- The tested image came from eko.one.pl, not from OpenWrt's own downloads,
  which have only the stock layout. Its package list has both OpenWrt's
  feeds and eko.one.pl's. Use a version of this repository from 2026-12-18
  or later, which installs packages correctly with both.
- Validated (same image, 2026-12-19): after a firstboot, the setup wizard
  installed the agent with no internet in one run. The computer downloaded
  all 63 packages and none failed. The M30 showed as Pending within about
  30 s of booting on a home LAN, was adopted as an EAP650 and ran its SSIDs
  on both bands under country IN, with no errors on the M30 or the
  controller.
- Validated (home controller 6.3.0.112, country IN, 2026-12-19): the M30's
  own radio settings in the controller apply on both bands, each with
  `error=0`: channel, width, Tx power (Low gave 5 dBm, High 26 dBm, Custom
  15 dBm), and turning the 2.4 GHz radio off and on. Under IN the controller
  offers no DFS channels for it (only 36-48 and 149-165), so the widest 5 GHz
  width is 80 MHz.
- Validated (same day, the M30 alone set to country US with
  `OMADA_WIFI_COUNTRY=US` and `OMADA_CAP_WIFI_COUNTRY=false`): the controller
  then showed the DFS bands (52-64, 100-144) and offered 160 MHz. To pick a
  DFS channel by hand, first turn its chips on in Channel Range. Channel 100
  at 80 MHz and then at 160 MHz each ran a 60 s radar check (CAC), found no
  radar and came up, with `error=0`. 5 GHz was off the air during each check.
  This was a short test. In normal use, set the country where the AP is.
- With 2.4 GHz on Auto (40 MHz), the radio ran at 20 MHz (Observed: home).
  The likely cause is OpenWrt's 20/40 MHz rule, which steps down when other
  networks are near (Inferred).
- The OpenWrt image with the stock layout is not tested.
- Do not use Attended Sysupgrade on the OpenWrt U-Boot layout. It may install
  OpenWrt's stock-layout image (Inferred: not tried). Update the same way you
  installed the image.

## JioRouter AX6000 (JIDU6J01) notes

OpenWrt has one image, JIDU6J01, for the JIDU6201, JIDU6401, JIDU6601 and
JIDU6701. Use it for any of them.

- Validated (JIDU6401, OpenWrt 25.12.6, Controller 6.3.0.112, 2026-12-17):
  the setup wizard installed the agent with no internet on the router (63
  packages through the computer). The router came up in factory state, was
  adopted, and ran the site's SSIDs on both bands with no errors on the
  router or the controller.
- OpenWrt reports the board as `jiorouter,ax6000-jidu6j01`. Both radios are
  4x4, one for each of its 8 antennas. The agent shows it as an EAP683 UR,
  the same model as the JIDU6101.
- The tested unit has its MAC in flash, so the wizard did not ask for the
  label MAC. If yours asks, see the JIDU6101 notes below.
- A fresh OpenWrt has no Wi-Fi country, so the wizard asks you to type it.
- The other models (JIDU6201, JIDU6601, JIDU6701) are not tested (Inferred
  to work: same OpenWrt image).

## JioRouter AX6000 (JIDU6101) notes

- **Random MAC on some units.** Units with the December 2024 bootloader
  (`MTKJIO_ATF_U-Boot_6148e527`) have no `mac=` line in the `u-boot-env`
  partition, so OpenWrt makes up new Ethernet and Wi-Fi MACs at every boot
  ([openwrt/openwrt#26967](https://github.com/openwrt/openwrt/issues/26967);
  Observed on a lab unit). The agent warns about it. Before you adopt, give
  the agent the MAC from the label on the router in `.env.ap`:

  ```sh
  OMADA_DEVICE_MAC=<label MAC>
  ```

  That keeps the AP's identity in the controller stable. For a fixed
  `br-lan` MAC too (for DHCP reservations), pin it as well:

  ```sh
  uci set network.@device[0].macaddr='<label MAC>'   # the br-lan device
  uci commit network
  reboot
  ```

  Neither setting fixes the Wi-Fi MACs, which still change at every boot.
  Adding the label MAC as `mac=` in `u-boot-env` fixes all of them at the
  source.

  If the AP was already adopted with a random MAC, push the new `.env.ap`
  (`scripts/deploy-openwrt.sh --host ... --env .env.ap`), forget the AP in the
  controller and adopt it again. `OMADA_DEVICE_MAC` overrides the saved
  `/root/open-omada-device-agent/.omada-device-mac`; delete that file too, so
  the random MAC cannot come back if you remove the setting later.
- **Use a stock image.** An image with `https-dns-proxy` built in left the AP
  unable to look up names when the proxy did not answer, so every package
  download failed (Observed on one unit). The stock 25.12.6 image from the
  [Firmware Selector](https://firmware-selector.openwrt.org) installed every
  package on the first try.
- **Locate LED:** `OMADA_LED_BRIGHTNESS_PATH=/sys/class/leds/red:status/brightness`
  and `OMADA_LED_TRIGGER_PATH=/sys/class/leds/red:status/trigger`.
- **Model to advertise:** `EAP683 UR` (dual-band Wi-Fi 6, 4x4, 160 MHz), as in
  the example settings above. Set `OMADA_WIFI_COUNTRY=IN` in India.
