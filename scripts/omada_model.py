"""Print the Omada model the agent will report for an AP.

The setup wizard runs this on the computer, before the install, so the user
sees the model the controller will show. It reads ``iw list`` from the AP on
stdin and uses the agent's own matching code, so the answer is the same one
the agent picks with ``OMADA_DEVICE_MODEL=auto``.

    ssh root@<ap> iw list | python3 scripts/omada_model.py 2g,5g

Prints the model and ``exact`` or ``closest`` on one line. Prints nothing and
exits 1 when no radio or model matches.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from open_omada_device_agent.adapters.outbound.openwrt.iw_phy import parse_iw_list  # noqa: E402
from open_omada_device_agent.adapters.outbound.openwrt.model_select import (  # noqa: E402
    generation,
    radio_facts,
)
from open_omada_device_agent.contexts.device.model_match import best_model  # noqa: E402


def main(argv: list[str]) -> int:
    bands = {b.strip() for b in (argv[1] if len(argv) > 1 else "").split(",") if b.strip()}
    radios = tuple(
        hw for hw in parse_iw_list(sys.stdin.read()) if not bands or hw.band.value in bands
    )
    if not radios:
        return 1
    match = best_model(generation(radios), [radio_facts(r) for r in radios])
    if match is None:
        return 1
    print(f"{match.model}\t{'exact' if match.exact else 'closest'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
