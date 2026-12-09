import pytest

from open_omada_device_agent.contexts.wireless.domain import RadioBand
from open_omada_device_agent.adapters.outbound.openwrt.capabilities import (
    capability_summary,
    detect_platform_capabilities,
)


def test_detects_openwrt_wlan_capability_from_tools():
    def which(name):
        return f"/sbin/{name}" if name in {"uci", "ubus", "nft", "hostapd"} else None

    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "auto",
            "OMADA_RADIO_BANDS": "2g,5g",
            "OMADA_MAX_SSIDS": "8",
        },
        command_exists=which,
    )

    assert caps.platform == "openwrt"
    assert caps.has_uci is True
    assert caps.has_ubus is True
    assert caps.has_nft is True
    assert caps.has_dnsmasq is False
    assert caps.has_opennds is False
    assert caps.radio_bands == (RadioBand.TWO_G, RadioBand.FIVE_G)
    assert caps.max_ssids == 8
    assert caps.supports_wlan_config is True
    assert caps.supports_wpa2_psk is True
    assert caps.supports_portal is False
    assert caps.supports_dynamic_vlan is False
    assert caps.supports_client_operations is True


def test_caps_openwrt_ssids_when_iw_reports_no_interface_combinations():
    def which(name):
        return f"/sbin/{name}" if name in {"uci", "ubus", "iw"} else None

    def output(args):
        assert args == ("/sbin/iw", "list")
        return """
Wiphy phy0
        Supported interface modes:
                 * IBSS
                 * managed
                 * AP
                 * AP/VLAN
                 * monitor
        interface combinations are not supported
"""

    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "openwrt",
            "OMADA_MAX_SSIDS": "4",
            "OMADA_RADIO_BANDS": "2g",
        },
        command_exists=which,
        command_output=output,
    )

    assert caps.max_ssids == 1


def test_caps_openwrt_ssids_from_iw_valid_interface_combinations():
    def which(name):
        return f"/usr/sbin/{name}" if name in {"uci", "ubus", "iw"} else None

    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "openwrt",
            "OMADA_MAX_SSIDS": "8",
        },
        command_exists=which,
        command_output=lambda _args: """
valid interface combinations:
         * #{ managed } <= 1, #{ AP, mesh point } <= 2,
           total <= 3, #channels <= 1
""",
    )

    assert caps.max_ssids == 2


def test_caps_openwrt_keeps_lower_configured_ssid_limit():
    def which(name):
        return f"/usr/sbin/{name}" if name in {"uci", "ubus", "iw"} else None

    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "openwrt",
            "OMADA_MAX_SSIDS": "2",
        },
        command_exists=which,
        command_output=lambda _args: """
valid interface combinations:
         * #{ managed } <= 1, #{ AP } <= 8,
           total <= 9, #channels <= 1
""",
    )

    assert caps.max_ssids == 2


def test_detects_opennds_as_openwrt_portal_engine():
    def which(name):
        return f"/usr/bin/{name}" if name in {"uci", "ubus", "opennds", "ndsctl"} else None

    caps = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt"},
        command_exists=which,
    )

    assert caps.has_opennds is True
    assert caps.supports_portal is True
    assert "opennds:1" in capability_summary(caps)


def test_capability_overrides_do_not_infer_unsupported_features():
    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "generic",
            "OMADA_CAP_WLAN": "true",
            "OMADA_CAP_DYNAMIC_VLAN": "true",
            "OMADA_CAP_PORTAL": "true",
        },
        command_exists=lambda _name: None,
    )

    assert caps.platform == "generic"
    assert caps.supports_wlan_config is True
    assert caps.supports_dynamic_vlan is True
    assert caps.supports_portal is True


def test_led_capability_is_enabled_by_configured_brightness_path():
    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "generic",
            "OMADA_LED_BRIGHTNESS_PATH": "/sys/class/leds/status/brightness",
        },
        command_exists=lambda _name: None,
    )

    assert caps.supports_led_control is True


def test_led_capability_is_enabled_by_configured_trigger_path():
    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "generic",
            "OMADA_LED_TRIGGER_PATH": "/sys/class/leds/status/trigger",
        },
        command_exists=lambda _name: None,
    )

    assert caps.supports_led_control is True


def test_client_rate_limits_follow_the_bridge_nft_probe():
    which = lambda name: f"/usr/sbin/{name}" if name in {"uci", "ubus", "nft"} else None  # noqa: E731

    def caps(probe_ok, env=None):
        return detect_platform_capabilities(
            env={"OMADA_PLATFORM": "openwrt", **(env or {})},
            command_exists=which,
            command_succeeds=lambda args: probe_ok if args[0] == "sh" else False,
        )

    assert caps(True).supports_client_rate_limits
    # nft is on every OpenWrt (fw4); the kernel must also take the table.
    assert not caps(False).supports_client_rate_limits
    assert not caps(True, {"OMADA_CAP_CLIENT_RATE_LIMITS": "false"}).supports_client_rate_limits
    no_nft = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt"},
        command_exists=lambda name: f"/usr/sbin/{name}" if name in {"uci", "ubus"} else None,
        command_succeeds=lambda args: True,
    )
    assert not no_nft.supports_client_rate_limits


def test_client_rate_limit_capability_can_be_forced_on():
    caps = detect_platform_capabilities(
        env={
            "OMADA_PLATFORM": "openwrt",
            "OMADA_CAP_CLIENT_RATE_LIMITS": "true",
        },
        command_exists=lambda name: f"/sbin/{name}" if name == "ubus" else None,
    )

    assert caps.supports_client_operations is True
    assert caps.supports_client_rate_limits is True


def test_capability_summary_is_secret_free_and_stable():
    caps = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "generic", "OMADA_CAP_RADIUS": "true"},
        command_exists=lambda _name: None,
    )

    summary = capability_summary(caps)

    assert "platform=generic" in summary
    assert "radius" in summary
    assert "password" not in summary.lower()
    assert "secret" not in summary.lower()


def test_rejects_unknown_platform_and_radio_band():
    with pytest.raises(ValueError, match="OMADA_PLATFORM"):
        detect_platform_capabilities(env={"OMADA_PLATFORM": "linux"})

    with pytest.raises(ValueError, match="OMADA_RADIO_BANDS"):
        detect_platform_capabilities(env={"OMADA_RADIO_BANDS": "7g"})


def test_roaming_follows_usteer_or_80211v_and_can_be_turned_off():
    def which(name):
        tools = {"uci", "ubus", "hostapd", "usteerd"}
        return f"/usr/bin/{name}" if name in tools else None

    def without_usteer(name):
        return None if name == "usteerd" else which(name)

    def full_wpad(args):
        return args[:2] == ("grep", "-q") and args[2] == "wnm_sleep_mode"

    env = {"OMADA_PLATFORM": "openwrt"}
    on = detect_platform_capabilities(env=env, command_exists=which)
    off = detect_platform_capabilities(env={**env, "OMADA_CAP_ROAMING": "false"}, command_exists=which)
    missing = detect_platform_capabilities(env=env, command_exists=without_usteer, command_succeeds=lambda a: False)
    wpad_only = detect_platform_capabilities(env=env, command_exists=without_usteer, command_succeeds=full_wpad)

    assert on.supports_roaming is True and on.has_usteer is True
    assert "roaming" in capability_summary(on)
    assert "usteer:1" in capability_summary(on)
    assert off.supports_roaming is False
    assert missing.supports_roaming is False
    assert wpad_only.supports_roaming is True and wpad_only.has_usteer is False


def test_radio_bands_come_from_uci_when_unset():
    from open_omada_device_agent.adapters.outbound.openwrt.capabilities import uci_radio_bands

    show = (
        "wireless.radio0=wifi-device\n"
        "wireless.radio0.band='2g'\n"
        "wireless.radio1=wifi-device\n"
        "wireless.radio1.band='5g'\n"
        "wireless.radio2.band='5g'\n"
        "wireless.radio3.band='6g'\n"
        "wireless.default_radio0.ssid='example'\n"
    )
    assert uci_radio_bands(show) == "2g,5g,5g2,6g"
    assert uci_radio_bands("") == ""

    calls = []

    def output(args):
        calls.append(args)
        return show if args[:2] == ("uci", "-q") else ""

    caps = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt"},
        command_exists=lambda name: f"/sbin/{name}" if name in {"uci", "ubus"} else None,
        command_output=output,
        command_succeeds=lambda *_a, **_k: False,
    )
    assert [band.value for band in caps.radio_bands] == ["2g", "5g", "5g2", "6g"]
    assert ("uci", "-q", "show", "wireless") in calls


def test_set_radio_bands_win_over_uci():
    caps = detect_platform_capabilities(
        env={"OMADA_PLATFORM": "openwrt", "OMADA_RADIO_BANDS": "2g"},
        command_exists=lambda name: f"/sbin/{name}" if name in {"uci", "ubus"} else None,
        command_output=lambda args: "wireless.radio1.band='5g'\n",
        command_succeeds=lambda *_a, **_k: False,
    )
    assert [band.value for band in caps.radio_bands] == ["2g"]
