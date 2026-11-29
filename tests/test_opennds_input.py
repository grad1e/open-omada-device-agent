"""Portal URLs and walled-garden hosts from the controller are checked."""
import pytest

from open_omada_device_agent.adapters.outbound.openwrt.opennds import (
    opennds_portal_policy_from_free_policy,
    opennds_portal_policy_from_omada_config,
)
from open_omada_device_agent.contexts.portal.domain import PortalConfiguration, PortalFreePolicy


@pytest.mark.parametrize("url", ["https://portal.example:99999/p", "http://[x", "https://portal.example:port/p"])
def test_portal_url_that_cannot_be_parsed_is_ignored(url):
    policy = opennds_portal_policy_from_omada_config(
        free_policy=PortalFreePolicy(url_rules=({"url": url},)),
        portal_configs=(PortalConfiguration(external_portal_server=url, redirect_url=url),),
        controller_host="192.0.2.1",
    )

    # Falls back to the controller's own entry page.
    assert policy.portal_redirect_url == "http://192.0.2.1:8088/portal/entry"
    assert policy.walled_garden_fqdns == ()


def test_controller_host_that_cannot_be_parsed_gives_no_redirect():
    policy = opennds_portal_policy_from_omada_config(
        free_policy=None, portal_configs=(), controller_host="[x"
    )

    assert policy.portal_redirect_url is None


def test_walled_garden_takes_host_names_only(caplog):
    policy = opennds_portal_policy_from_free_policy(
        PortalFreePolicy(
            url_rules=(
                {"url": "a$(reboot)`x`;b.example"},
                {"url": "bad host.example"},
                {"url": "ok.example/path"},
                {"url": "*.cdn.example"},
                {"url": "café.example"},
            ),
        )
    )

    assert policy.walled_garden_fqdns == ("ok.example", "*.cdn.example")
    # A skipped entry is logged, so a missing walled-garden host can be traced.
    assert "café.example" in caplog.text
    assert caplog.text.count("skipping") == 3
