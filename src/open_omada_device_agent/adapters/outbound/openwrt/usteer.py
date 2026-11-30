"""Site roaming and band steering through usteer (SET keys ``roaming``, ``bandSteering``).

What each setting does here (usteer 2025.10.04, read from its source):
- Non-Stick Roaming with Force Disassociation (``forceDisassoc``) sets
  ``min_snr``. usteer then deauths a client whose signal stays below it for
  ``min_snr_kick_delay`` (5 s), and refuses new associations below it. The
  controller sends no level, so -75 dBm is the agent's choice (Inferred). It
  works without 802.11v.
- Non-Stick Roaming alone is logged, not applied. On an EAP it seems to send
  an 802.11v roam suggestion and let the client choose (Inferred: TP-Link
  community posts). usteer's ``roam_trigger_snr`` only suggests other usteer
  APs, so beside real EAPs it would do nothing, and a hard kick does not
  match. The 6.3 web UI has no Force Disassociation control (Observed: the
  site settings page keeps ``forceDisassociationEnable`` only in its data
  model), so in practice the kick stays off.
- Band Steering sets ``band_steering_interval``. Every 2 minutes usteer asks
  2.4 GHz clients with a good signal to move to 5 GHz with an 802.11v BSS
  Transition request. It never kicks. It needs hostapd with 802.11v (full
  ``wpad``), a 2.4 GHz and a 5 GHz radio, and clients that support it. Balance is applied like Prefer
  5 GHz: usteer only balances by client count by refusing associations,
  with no way back for the client.
- Ping-Pong Suppression and AI Roaming have no usteer counterpart. They are
  logged, not applied.

While nothing is on, usteer is stopped and its ``enabled`` option is 0. A
running usteer changes the AP even with every policy off: it adds 802.11k/v
to the beacons, delays each probe and association up to 100 ms, and
replaces hostapd's neighbour list. The same happens right after usteer is
installed: the first tick stops it until the controller turns something on.

The controller sends the two keys in different SETs, so each one is kept in
an ``openomada_`` option of the usteer section and the config is built from
both.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping

from ....application.commands import ApplyDeviceConfigurationCommand
from ....application.contracts import PlatformCapabilities
from ....contexts.wireless.steering import BandSteeringMode
from .command_runner import CommandRunner, ReconciliationResult, SubprocessRunner

log = logging.getLogger("open_omada.usteer")

NON_STICK_MIN_SNR = "-75"  # dBm; usteer reads a negative value as dBm
BAND_STEERING_INTERVAL = "120000"  # ms; usteer's own default

MARK_MANAGED = "openomada_managed"
MARK_BAND = "openomada_band_steering"
MARK_NON_STICK = "openomada_non_stick"  # 1 = Non-Stick with Force Disassociation
# Options the agent writes besides the markers. Anything else in the section
# (network, syslog, debug_level, hand-made tuning) is left alone.
OWNED = ("enabled", "band_steering_interval", "min_snr")

_SHOW_LINE = re.compile(r"^usteer\.([^.=]+)(?:\.([^=]+))?=(.*)$")


def parse_usteer_show(text: str) -> tuple[str | None, dict[str, str]]:
    """Return the name of the last ``usteer`` section and its options."""
    sections: dict[str, dict[str, str]] = {}
    order: list[str] = []
    for line in text.splitlines():
        match = _SHOW_LINE.match(line.strip())
        if match is None:
            continue
        name, option, value = match.groups()
        value = value.strip("'")
        if option is None:
            sections[name] = {".type": value}
            order.append(name)
        elif name in sections:
            sections[name][option] = value
    names = [name for name in order if sections[name].get(".type") == "usteer"]
    if not names:
        return None, {}
    # The init script reads @usteer[-1].
    return names[-1], sections[names[-1]]


def desired_options(
    band: BandSteeringMode, non_stick: bool, *, can_steer: bool
) -> dict[str, str | None]:
    """Values for the owned options; None deletes the option."""
    steer = band is not BandSteeringMode.DISABLE and can_steer
    running = steer or non_stick
    return {
        "enabled": "1" if running else "0",
        # The package default is on (120000), so off must be written as 0.
        "band_steering_interval": BAND_STEERING_INTERVAL if steer else "0",
        "min_snr": NON_STICK_MIN_SNR if non_stick else None,
    }


class OpenWrtUsteerAdapter:
    """Command port for SET keys ``roaming`` and ``bandSteering``."""

    def __init__(
        self,
        *,
        capabilities: PlatformCapabilities | None = None,
        runner: CommandRunner | None = None,
        init_script: str = "/etc/init.d/usteer",
    ) -> None:
        self._capabilities = capabilities
        self._runner = runner or SubprocessRunner()
        self._init_script = init_script
        self._baseline_checked = False

    def tick(self) -> None:
        """Stop a freshly installed usteer until the controller turns something on."""
        if self._baseline_checked:
            return
        self._baseline_checked = True
        if self._capabilities is None or not self._capabilities.supports_roaming:
            return
        section, options = self._read()
        if section is None or options.get(MARK_MANAGED) == "1":
            return
        log.info("usteer found but not set up by the agent yet; stopping it until the controller turns roaming or band steering on")
        self._write(section, options, BandSteeringMode.DISABLE, False, can_steer=False)

    def reconcile(
        self,
        update: ApplyDeviceConfigurationCommand,
        capabilities: PlatformCapabilities,
    ) -> ReconciliationResult:
        roaming, band_steering = update.roaming, update.band_steering
        if roaming is None and band_steering is None:
            return ReconciliationResult(applied=True, changed=False)
        if not capabilities.supports_roaming:
            log.info("Roaming or band steering settings received but usteer is not installed; not applied")
            return ReconciliationResult(applied=True, changed=False)
        if roaming is not None:
            log.info(
                "Site roaming: Non-Stick=%s, Force Disassociation=%s, Ping-Pong Suppression=%s (not applied), "
                "AI Roaming=%s (not applied), Fast Roaming=%s (802.11r is set per SSID)",
                roaming.non_stick,
                roaming.force_disassociation,
                roaming.ping_pong_suppression,
                roaming.ai_roaming,
                roaming.fast_roaming,
            )
            if roaming.non_stick and not roaming.force_disassociation:
                log.info("Non-Stick Roaming without Force Disassociation is not applied (no soft roam suggestion yet)")
        if band_steering is not None:
            if band_steering.mode is BandSteeringMode.BALANCE:
                log.info("Band Steering Balance is applied like Prefer 5 GHz (usteer has no safe balancing)")
            if band_steering.mode is not BandSteeringMode.DISABLE and not capabilities.supports_band_steering:
                log.info("Band Steering needs 2.4 and 5 GHz radios and 802.11v (full wpad); not applied")

        section, options = self._read()
        if section is None:
            # A soft error: refusing the SET would also skip the other
            # domains in it and, after a component change, ask for a full
            # sync again on every reconnect.
            log.warning("usteer has no config section (/etc/config/usteer); roaming settings not applied")
            return ReconciliationResult(
                applied=True, changed=False, error="usteer has no config section (/etc/config/usteer)"
            )
        band = (
            band_steering.mode
            if band_steering is not None
            else _stored_band(options.get(MARK_BAND))
        )
        non_stick = (
            roaming.non_stick and roaming.force_disassociation
            if roaming is not None
            else options.get(MARK_NON_STICK) == "1"
        )
        return self._write(section, options, band, non_stick, can_steer=capabilities.supports_band_steering)

    def _read(self) -> tuple[str | None, dict[str, str]]:
        shown = self._runner.run(["uci", "-q", "show", "usteer"])
        return parse_usteer_show(shown.stdout)

    def _write(
        self,
        section: str,
        options: Mapping[str, str],
        band: BandSteeringMode,
        non_stick: bool,
        *,
        can_steer: bool,
    ) -> ReconciliationResult:
        wanted: dict[str, str | None] = {
            MARK_MANAGED: "1",
            MARK_BAND: str(band.value),
            MARK_NON_STICK: "1" if non_stick else "0",
            **desired_options(band, non_stick, can_steer=can_steer),
        }
        lines = []
        for option, value in wanted.items():
            if value is None:
                if option in options:
                    lines.append(f"delete usteer.{section}.{option}")
            elif options.get(option) != value:
                lines.append(f"set usteer.{section}.{option}='{value}'")
        running_now = self._runner.run([self._init_script, "running"]).returncode == 0
        run = wanted["enabled"] == "1"
        if not lines and running_now == run:
            return ReconciliationResult(applied=True, changed=False)
        if lines:
            result = self._runner.run(
                ["uci", "-q", "batch"], input_text="\n".join([*lines, "commit usteer"]) + "\n"
            )
            if result.returncode != 0:
                self._runner.run(["uci", "revert", "usteer"])
                return ReconciliationResult(
                    applied=False, changed=False, error="uci batch for usteer failed"
                )
        if run:
            # reload starts usteerd when it is not running and loads the new
            # UCI values; it does not restart hostapd or drop clients.
            self._runner.run([self._init_script, "reload"])
        elif running_now:
            self._runner.run([self._init_script, "stop"])
        log.info(
            "usteer %s: band steering=%s, Non-Stick min_snr=%s",
            "running" if run else "stopped",
            wanted["band_steering_interval"] != "0",
            wanted["min_snr"] or "off",
        )
        return ReconciliationResult(applied=True, changed=True, command_count=len(lines))


def _stored_band(value: str | None) -> BandSteeringMode:
    try:
        return BandSteeringMode(int(value)) if value is not None else BandSteeringMode.DISABLE
    except ValueError:
        return BandSteeringMode.DISABLE
