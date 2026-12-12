import json
from dataclasses import dataclass

from open_omada_device_agent.adapters.inbound.ecsp.mappers.configuration import parse_config_body
from open_omada_device_agent.adapters.outbound.openwrt.wifi_country import (
    OpenWrtWifiCountryAdapter,
    country_code,
    load_saved_country,
)
from open_omada_device_agent.application.contracts import PlatformCapabilities
from open_omada_device_agent.capabilities import ap_components_v2


@dataclass
class Applied:
    applied: bool = True
    changed: bool = True
    warnings: tuple[str, ...] = ()


class FakeBootstrap:
    def __init__(self, result=None):
        self.calls = []
        self.result = result or Applied()

    def apply(self, code):
        self.calls.append(code)
        return self.result


def _caps(**overrides):
    values = {"platform": "openwrt", "supports_wifi_country": True}
    values.update(overrides)
    return PlatformCapabilities(**values)


def _set(country):
    # The controller sends the name base64-encoded (Observed: 6.3.0.112).
    return parse_config_body({"common": {"name": "YXAtdGVzdC1yZWFy", "country": country}})


def test_site_country_sets_the_wifi_country_and_is_saved(tmp_path):
    bootstrap = FakeBootstrap()
    state = tmp_path / "country.json"

    result = OpenWrtWifiCountryAdapter(bootstrap.apply, state).reconcile(_set(356), _caps())

    assert result.applied and result.changed
    assert bootstrap.calls == ["IN"]
    assert json.loads(state.read_text()) == {"country": "IN"}
    assert load_saved_country(state) == "IN"


def test_controller_specific_codes_map_to_the_right_country():
    assert country_code(841) == "US"  # the controller's United States
    assert country_code(840) == "US"
    assert country_code(412) == "KR"  # "Korea Republic3" in the controller list
    assert country_code(826) == "GB"
    assert country_code(530) is None  # Netherlands Antilles: no Wi-Fi country


def test_unknown_country_changes_nothing(tmp_path, caplog):
    bootstrap = FakeBootstrap()
    state = tmp_path / "country.json"

    result = OpenWrtWifiCountryAdapter(bootstrap.apply, state).reconcile(_set(999), _caps())

    assert result.applied and not result.changed
    assert bootstrap.calls == []
    assert not state.exists()
    assert "999 is not known" in caplog.text


def test_switch_off_or_no_country_changes_nothing(tmp_path):
    bootstrap = FakeBootstrap()
    state = tmp_path / "country.json"
    adapter = OpenWrtWifiCountryAdapter(bootstrap.apply, state)

    assert adapter.reconcile(_set(356), _caps(supports_wifi_country=False)).changed is False
    # A full sync sends common with the name only.
    assert adapter.reconcile(parse_config_body({"common": {"name": "YXAtdGVzdC1yZWFy"}}), _caps()).changed is False
    assert bootstrap.calls == []
    assert not state.exists()


def test_same_country_again_reports_no_change(tmp_path):
    bootstrap = FakeBootstrap(Applied(changed=False))
    state = tmp_path / "country.json"
    state.write_text('{"country": "IN"}\n')

    result = OpenWrtWifiCountryAdapter(bootstrap.apply, state).reconcile(_set(356), _caps())

    assert result.applied and not result.changed
    assert bootstrap.calls == ["IN"]  # the UCI check runs; it finds nothing to do


def test_saved_country_ignores_a_missing_or_bad_file(tmp_path):
    assert load_saved_country(tmp_path / "missing.json") == ""
    bad = tmp_path / "bad.json"
    bad.write_text("not json")
    assert load_saved_country(bad) == ""
    bad.write_text('{"country": "INDIA"}')
    assert load_saved_country(bad) == ""
    bad.write_text('{"country": "de"}')
    assert load_saved_country(bad) == "DE"


def test_common_component_is_reported_for_the_country_alone():
    assert ap_components_v2(_caps())["common"] == "1.1"
    assert "common" not in ap_components_v2(_caps(supports_wifi_country=False))
