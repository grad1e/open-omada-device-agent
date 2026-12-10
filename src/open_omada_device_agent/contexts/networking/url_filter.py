"""EAP URL filtering (SET ``urlFiltering``).

``{"rules": [{"id", "index", "operation", "policy", "sources": [{"ssidId",
"radioId"}], "urls": [...]}]}``, sent as a change (``configVersionInc``) and
in full syncs (Observed: lab, EAP225, 6.3.0.112). ``policy`` 0 is Deny
(Observed). 1 is Permit (Inferred: the same codes as the EAP ACL).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .acl import OPERATION_DELETE

URL_POLICY_DENY = 0
URL_POLICY_PERMIT = 1


@dataclass(frozen=True)
class UrlFilterRule:
    rule_id: int
    index: int
    policy: int
    # (ssidId, radioId)
    sources: tuple[tuple[int, int], ...]
    urls: tuple[str, ...]


@dataclass(frozen=True)
class UrlFilterRuleChange:
    operation: int
    rule_id: int
    rule: UrlFilterRule | None = None


@dataclass(frozen=True)
class UrlFilterChange:
    # A full sync lists every rule; a change lists only what changed.
    full: bool
    rules: tuple[UrlFilterRuleChange, ...] = ()


@dataclass(frozen=True)
class UrlFilterState:
    rules: Mapping[int, UrlFilterRule] = field(default_factory=dict)

    def apply(self, change: UrlFilterChange) -> "UrlFilterState":
        rules = {} if change.full else dict(self.rules)
        for item in change.rules:
            if item.operation == OPERATION_DELETE or item.rule is None:
                rules.pop(item.rule_id, None)
            else:
                rules[item.rule_id] = item.rule
        return UrlFilterState(rules=rules)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rules": [
                {
                    "id": rule.rule_id,
                    "index": rule.index,
                    "policy": rule.policy,
                    "sources": [{"ssidId": ssid, "radioId": radio} for ssid, radio in rule.sources],
                    "urls": list(rule.urls),
                }
                for rule in self.rules.values()
            ]
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "UrlFilterState":
        rules = {}
        for item in data.get("rules", []):
            rule = UrlFilterRule(
                rule_id=int(item["id"]),
                index=int(item["index"]),
                policy=int(item["policy"]),
                sources=tuple((int(s["ssidId"]), int(s["radioId"])) for s in item["sources"]),
                urls=tuple(str(url) for url in item["urls"]),
            )
            rules[rule.rule_id] = rule
        return cls(rules=rules)
