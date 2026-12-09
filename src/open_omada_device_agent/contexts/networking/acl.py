"""EAP ACL rules and the IP groups they point at.

The controller sends Network Config > ACL > EAP ACL as SET key ``acl`` and
the groups as their own keys (Observed: lab, Controller 6.3.0.112, EAP225
5.3.2; codes from the controller's message classes, Inferred):

- ``acl.acls[{id, operation, priority, policy, service, srcType, source,
  sourceIpv6, dstType, destination, destinationIpv6}]``. ``action`` 1 sends
  the whole list; without it only the rules that changed come.
- ``ipGroup.ipGroups[{id, operation, ipSubnets}]``, ``ipPortGroup.
  ipPortGroups[{.., portRanges}]``, ``ipv6Group.ipv6Groups[{id, operation,
  ipv6Subnets}]`` and ``ipv6PortGroup.ipv6PortGroups[{.., portRanges}]``.

``operation`` is 1 add, 2 delete, 3 edit. ``policy`` is 0 deny, 1 permit.
``service`` holds IP protocol numbers, and 256 means all (Observed).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

OPERATION_ADD = 1
OPERATION_DELETE = 2
OPERATION_EDIT = 3

POLICY_DENY = 0
POLICY_PERMIT = 1

SERVICE_ALL = 256

TYPE_NETWORK = 0
TYPE_IP_GROUP = 1
TYPE_IP_PORT_GROUP = 2
TYPE_SSID = 4
TYPE_IPV6_GROUP = 6
TYPE_IPV6_PORT_GROUP = 7
# The types the controller offers for EAP rules (source: 0 1 2 4 6 7,
# destination: 0 1 2 6 7; Inferred from the controller's API).
SOURCE_TYPES = frozenset({TYPE_NETWORK, TYPE_IP_GROUP, TYPE_IP_PORT_GROUP, TYPE_SSID, TYPE_IPV6_GROUP, TYPE_IPV6_PORT_GROUP})
DESTINATION_TYPES = frozenset({TYPE_NETWORK, TYPE_IP_GROUP, TYPE_IP_PORT_GROUP, TYPE_IPV6_GROUP, TYPE_IPV6_PORT_GROUP})
GROUP_TYPES = frozenset({TYPE_IP_GROUP, TYPE_IP_PORT_GROUP, TYPE_IPV6_GROUP, TYPE_IPV6_PORT_GROUP})

# Group keys in the SET body and the list each one holds.
GROUP_KEYS = {
    "ipGroup": ("ipGroups", TYPE_IP_GROUP),
    "ipPortGroup": ("ipPortGroups", TYPE_IP_PORT_GROUP),
    "ipv6Group": ("ipv6Groups", TYPE_IPV6_GROUP),
    "ipv6PortGroup": ("ipv6PortGroups", TYPE_IPV6_PORT_GROUP),
}


@dataclass(frozen=True)
class AddressGroup:
    """An IP, IP-Port, IPv6 or IPv6-Port group."""
    kind: int
    subnets: tuple[str, ...] = ()
    # Inclusive (first, last) port ranges; empty for a group without ports.
    ports: tuple[tuple[int, int], ...] = ()
    # An IPv6-Port group may give ports as port/mask pairs. The agent does
    # not apply those, so a rule that uses such a group is refused.
    port_masks: bool = False


@dataclass(frozen=True)
class SsidRef:
    ssid_id: int
    radio_id: int


@dataclass(frozen=True)
class AclRule:
    rule_id: int
    priority: int
    policy: int
    services: tuple[int, ...]
    src_type: int
    dst_type: int
    # Group ids for group types, subnets for the network type.
    sources: tuple[Any, ...] = ()
    destinations: tuple[Any, ...] = ()
    sources_ipv6: tuple[str, ...] = ()
    destinations_ipv6: tuple[str, ...] = ()
    ssids: tuple[SsidRef, ...] = ()

    @property
    def all_services(self) -> bool:
        return not self.services or SERVICE_ALL in self.services


@dataclass(frozen=True)
class AclRuleChange:
    operation: int
    rule_id: int
    rule: AclRule | None = None


@dataclass(frozen=True)
class GroupChange:
    operation: int
    kind: int
    group_id: int
    group: AddressGroup | None = None


@dataclass(frozen=True)
class AclChange:
    """One SET's ACL keys. ``full`` replaces everything (a full sync)."""
    full: bool = False
    # True when ``acl.action`` is 1: ``rules`` is the whole rule list.
    rules_complete: bool = False
    rules: tuple[AclRuleChange, ...] = ()
    groups: tuple[GroupChange, ...] = ()
    # Group keys whose list is complete (sent with ``action`` 1).
    groups_complete: tuple[int, ...] = ()

    @property
    def touches_rules(self) -> bool:
        return self.full or self.rules_complete or bool(self.rules)


@dataclass(frozen=True)
class AclState:
    rules: Mapping[int, AclRule] = field(default_factory=dict)
    # (kind, group id) -> group
    groups: Mapping[tuple[int, int], AddressGroup] = field(default_factory=dict)

    def apply(self, change: AclChange) -> "AclState":
        rules = {} if change.full or change.rules_complete else dict(self.rules)
        groups = {} if change.full else dict(self.groups)
        for kind in change.groups_complete:
            groups = {key: value for key, value in groups.items() if key[0] != kind}
        for item in change.groups:
            key = (item.kind, item.group_id)
            if item.operation == OPERATION_DELETE or item.group is None:
                groups.pop(key, None)
            else:
                groups[key] = item.group
        for item in change.rules:
            if item.operation == OPERATION_DELETE or item.rule is None:
                rules.pop(item.rule_id, None)
            else:
                rules[item.rule_id] = item.rule
        return AclState(rules=rules, groups=groups)

    def ordered_rules(self) -> list[AclRule]:
        return sorted(self.rules.values(), key=lambda rule: (rule.priority, rule.rule_id))

    def group(self, kind: int, group_id: Any) -> AddressGroup | None:
        try:
            return self.groups.get((kind, int(group_id)))
        except (TypeError, ValueError):
            return None

    def to_dict(self) -> dict[str, Any]:
        """A JSON-safe copy, for saving between agent restarts."""
        return {
            "rules": [
                {
                    "id": rule.rule_id,
                    "priority": rule.priority,
                    "policy": rule.policy,
                    "services": list(rule.services),
                    "srcType": rule.src_type,
                    "dstType": rule.dst_type,
                    "sources": list(rule.sources),
                    "destinations": list(rule.destinations),
                    "sourcesIpv6": list(rule.sources_ipv6),
                    "destinationsIpv6": list(rule.destinations_ipv6),
                    "ssids": [[ref.ssid_id, ref.radio_id] for ref in rule.ssids],
                }
                for rule in self.ordered_rules()
            ],
            "groups": [
                {
                    "kind": kind,
                    "id": group_id,
                    "subnets": list(group.subnets),
                    "ports": [list(span) for span in group.ports],
                    "portMasks": group.port_masks,
                }
                for (kind, group_id), group in sorted(self.groups.items())
            ],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AclState":
        """Rebuild a state saved by ``to_dict``; raises on a malformed file."""
        rules = {}
        for item in data.get("rules", []):
            rule = AclRule(
                rule_id=int(item["id"]),
                priority=int(item["priority"]),
                policy=int(item["policy"]),
                services=tuple(int(value) for value in item.get("services", [])),
                src_type=int(item["srcType"]),
                dst_type=int(item["dstType"]),
                sources=tuple(item.get("sources", [])),
                destinations=tuple(item.get("destinations", [])),
                sources_ipv6=tuple(str(value) for value in item.get("sourcesIpv6", [])),
                destinations_ipv6=tuple(str(value) for value in item.get("destinationsIpv6", [])),
                ssids=tuple(SsidRef(int(ssid), int(radio)) for ssid, radio in item.get("ssids", [])),
            )
            rules[rule.rule_id] = rule
        groups = {
            (int(item["kind"]), int(item["id"])): AddressGroup(
                kind=int(item["kind"]),
                subnets=tuple(str(value) for value in item.get("subnets", [])),
                ports=tuple((int(first), int(last)) for first, last in item.get("ports", [])),
                port_masks=bool(item.get("portMasks", False)),
            )
            for item in data.get("groups", [])
        }
        return cls(rules=rules, groups=groups)
