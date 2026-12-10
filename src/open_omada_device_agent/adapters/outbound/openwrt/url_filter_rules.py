"""URL filtering as DNS answers: which domains each SSID interface blocks.

The controller sends rules with a policy (0 Deny, 1 Permit), the SSIDs and
radios they apply to, and a list of URLs (Observed: lab, EAP225, 6.3.0.112).
An AP that only bridges cannot read HTTP or TLS host names with nftables, so
the agent answers the SSID's DNS queries itself, from a dnsmasq instance that
returns 0.0.0.0 and :: for a blocked domain (see url_filter.py).

Matching follows dnsmasq (Observed: dnsmasq 2.93 on the Jio):

- ``example.com`` blocks the domain and all its subdomains.
- ``*.example.com`` blocks the subdomains only.
- A path, port or scheme in a URL is dropped: DNS sees only the host.
- dnsmasq picks the most specific domain, not the first rule. A Permit rule
  for ``a.example.com`` beats a Deny rule for ``example.com`` in any order.
  When the same domain is in both, the rule with the lower index wins.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from ....contexts.networking.url_filter import URL_POLICY_DENY, UrlFilterRule

_HOST = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def url_host(url: str) -> str | None:
    """The host pattern of one URL entry, or None when it has none."""
    text = url.strip().lower()
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0].split("?", 1)[0]
    if text.count(":") == 1:
        text = text.split(":", 1)[0]
    text = text.rstrip(".")
    return text if text and len(text) <= 253 and _HOST.fullmatch(text) else None


def domain_policies(rules: Iterable[UrlFilterRule], source: tuple[int, int]) -> tuple[tuple[str, int], ...]:
    """(host pattern, policy) for one SSID on one radio, first rule wins."""
    chosen: dict[str, int] = {}
    for rule in sorted(rules, key=lambda rule: (rule.index, rule.rule_id)):
        if source not in rule.sources:
            continue
        for url in rule.urls:
            host = url_host(url)
            if host is not None and host not in chosen:
                chosen[host] = rule.policy
    return tuple(sorted(chosen.items()))


def dnsmasq_options(policies: Iterable[tuple[str, int]]) -> tuple[str, ...]:
    """dnsmasq options for one set of domain policies."""
    options = []
    for host, policy in policies:
        if policy == URL_POLICY_DENY:
            options.append(f"--address=/{host}/0.0.0.0")
            options.append(f"--address=/{host}/::")
        else:
            options.append(f"--server=/{host}/#")
    return tuple(options)


def interface_groups(
    rules: Iterable[UrlFilterRule], interfaces: Mapping[str, tuple[int, int]]
) -> dict[tuple[tuple[str, int], ...], tuple[str, ...]]:
    """Group interfaces that block the same domains.

    ``interfaces`` maps an interface name to its (ssidId, radioId). Only
    groups with at least one Deny entry are returned: without one there is
    nothing to answer.
    """
    rules = tuple(rules)
    groups: dict[tuple[tuple[str, int], ...], list[str]] = {}
    for ifname, source in sorted(interfaces.items()):
        policies = domain_policies(rules, source)
        if any(policy == URL_POLICY_DENY for _, policy in policies):
            groups.setdefault(policies, []).append(ifname)
    return {policies: tuple(names) for policies, names in groups.items()}
