"""Keep portal guests off the AP's own services.

openNDS adds an unconditional accept for the guest bridge at the top of
fw4's ``input_guest`` chain, so the zone's REJECT no longer applies. While
openNDS runs, its own ``users_to_router`` list decides what guests may reach
on the AP. openNDS 10.3.1's default list includes SSH (TCP 22) and HTTPS
(TCP 443). When openNDS stops, its accept stays and its own chain is empty,
so guests could reach every service on the AP (Observed: lab Jio,
2026-12-13).

An EAP gives portal guests DNS, DHCP and the portal pages only. The agent
does the same twice:

- it keeps ``users_to_router`` to DNS and DHCP (and the logout port), and
- it loads its own nftables table that drops guest traffic to the AP other
  than those ports. HTTPS is refused with a TCP reset, so a browser that
  tries it first falls back to HTTP at once. In nftables a drop in any base
  chain is final, so this holds whatever openNDS does. The file sits in fw4's ``ruleset-post``
  include directory, so it is loaded again on every firewall reload and at
  boot, before the agent starts.
"""

from __future__ import annotations

from .command_runner import CommandRunner
from .nftables import replace_table_script

# The guest Log Out listener (see ``portal_logout``).
LOGOUT_PORT = 2080

# What guests may reach on the AP through openNDS.
USERS_TO_ROUTER = ("allow udp port 53", "allow udp port 67")
# openNDS 10.3.1 defaults an EAP does not give guests.
USERS_TO_ROUTER_REMOVED = ("allow tcp port 22", "allow tcp port 443")

GUARD_TABLE = "openomada_guest_guard"
GUARD_DIR = "/usr/share/nftables.d/ruleset-post"
GUARD_PATH = f"{GUARD_DIR}/openomada-guest-guard.nft"


def users_to_router_lines(path: str, listed: list[str], extra: tuple[str, ...] = ()) -> list[str]:
    """``uci batch`` lines that make the list at ``path`` safe.

    Removes SSH and HTTPS and adds DNS, DHCP and ``extra`` when missing.
    Other entries are left alone. Empty when nothing needs to change.
    """
    lines = [f"del_list {path}='{rule}'" for rule in USERS_TO_ROUTER_REMOVED if rule in listed]
    lines.extend(
        f"add_list {path}='{rule}'"
        for rule in (*USERS_TO_ROUTER, *extra)
        if rule not in listed
    )
    return lines


def build_guest_guard_table(interface: str, tcp_ports: tuple[int, ...]) -> str:
    """The nft table that limits what ``interface`` may reach on the AP."""
    tcp = ", ".join(str(port) for port in sorted({53, *tcp_ports}))
    return (
        f"table inet {GUARD_TABLE} {{\n"
        "\tchain input {\n"
        "\t\ttype filter hook input priority filter + 10; policy accept;\n"
        f'\t\tiifname != "{interface}" accept\n'
        "\t\tmeta l4proto { icmp, ipv6-icmp } accept\n"
        "\t\tudp dport { 53, 67, 547 } accept\n"
        f"\t\ttcp dport {{ {tcp} }} accept\n"
        # Browsers try HTTPS before HTTP. Dropped packets made the Log Out page
        # wait about 7 s for that try to fail, so refuse it at once.
        '\t\ttcp dport 443 counter reject with tcp reset comment "no HTTPS on the AP for guests"\n'
        '\t\tcounter drop comment "guests may not reach other services on the AP"\n'
        "\t}\n"
        "}\n"
    )


def guest_guard_script(interface: str, tcp_ports: tuple[int, ...]) -> str:
    """The file content: swaps the table in, so loading it twice is safe."""
    return replace_table_script("inet", GUARD_TABLE, build_guest_guard_table(interface, tcp_ports))


class RequiredGuard:
    """The rules bootstrap wants loaded, kept for when the file is not there."""

    script: str | None = None


def ensure_guest_guard_loaded(runner: CommandRunner, interface: str) -> str | None:
    """Load the guard table for ``interface`` if it is not; the error if that fails.

    Called before openNDS is used. With no table, no file and nothing required
    by bootstrap, the user set openNDS up, so there is nothing to check.
    """
    match = f'iifname != "{interface}"'
    listed = runner.run(["nft", "list", "table", "inet", GUARD_TABLE])
    if listed.returncode == 0 and match in listed.stdout:
        return None
    script = RequiredGuard.script
    command = ["nft", "-f", "-"]  # the file may be missing or unreadable (flash full)
    if script is None:
        saved = runner.run(["cat", GUARD_PATH])
        if saved.returncode != 0 and listed.returncode != 0:
            return None
        script = saved.stdout if saved.returncode == 0 else ""
        command = ["nft", "-f", GUARD_PATH]
    if match not in script:
        return f"openNDS not used: the rules that keep guests off the AP are not for its bridge {interface}"
    result = runner.run(command, input_text=script if command[-1] == "-" else None)
    if result.returncode == 0:
        return None
    detail = (result.stderr or result.stdout or "nft failed").strip()
    return f"openNDS not started: the rules that keep guests off the AP did not load: {detail}"
