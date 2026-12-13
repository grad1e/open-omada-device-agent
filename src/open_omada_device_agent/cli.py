"""Command-line entry point for Open Omada Device Agent."""
from __future__ import annotations

import argparse
import logging
import os

from . import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="open-omada-agent",
        description="Experimental device-side Omada ECSP V2 agent",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--once",
        action="store_true",
        help="send one discovery and exit after a short receive window",
    )
    parser.add_argument(
        "--dump-tx",
        action="store_true",
        help="log outgoing and incoming ECSP JSON payloads",
    )
    parser.add_argument(
        "--no-adopt",
        action="store_true",
        help="stop at PRE_ADOPT_REQUEST and do not open the management channel",
    )
    parser.add_argument(
        "--clear-state",
        action="store_true",
        help="delete local managed-reconnect state and force discovery for this run",
    )
    parser.add_argument(
        "--factory-reset",
        action="store_true",
        help="put the AP in factory state as an EAP after a Forget (open Omada_ SSIDs, "
        "LAN on DHCP, no DHCP server, radios on defaults), then reboot",
    )
    parser.add_argument("--debug", action="store_true", help="enable debug logging")
    parser.add_argument(
        "--workdir",
        metavar="DIR",
        help="change to DIR before loading .env and the managed state file",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    log = logging.getLogger("open_omada.cli")

    if args.workdir:
        try:
            os.chdir(args.workdir)
        except OSError as exc:
            log.error("cannot use --workdir %s: %s", args.workdir, exc)
            raise SystemExit(2) from exc

    try:
        # Imported after --workdir: configuration reads .env when it is
        # imported, and a bad value (a MAC, a number) raises ValueError then.
        from . import discovery
        from .bootstrap import AgentSettings, build_runtime

        settings = AgentSettings.from_environment()
        settings.validate()
        runtime = build_runtime(settings)
    except (RuntimeError, ValueError) as exc:
        log.error("configuration error: %s", exc)
        raise SystemExit(2) from exc

    if os.getenv("OMADA_CONTROLLER_HOST", "").strip():
        log.warning(
            "OMADA_CONTROLLER_HOST is no longer used and is ignored: the agent finds "
            "the controller by broadcast on the LAN, as an EAP does"
        )

    if args.factory_reset:
        _factory_reset(runtime, log)
        return

    if args.clear_state:
        if runtime.state_repository.clear():
            log.warning("Cleared local managed reconnect state; forcing discovery/adoption")
        else:
            log.info("No local managed reconnect state existed; forcing discovery/adoption")

    try:
        discovery.run(
            services=runtime,
            once=args.once,
            dump_tx=args.dump_tx,
            no_adopt=args.no_adopt,
            force_discovery=args.clear_state,
        )
    except KeyboardInterrupt:
        log.info("Stopped")
    except discovery.DiscoveryUnreachable as exc:
        log.error("%s", exc)
        raise SystemExit(1) from exc
    except Exception:
        log.exception("Fatal ECSP state-machine error")
        raise SystemExit(1)


def _factory_reset(runtime, log: logging.Logger) -> None:
    """Fresh install: the same factory state a Forget leaves, then a reboot."""
    from .adapters.inbound.ecsp.mappers.configuration import parse_config_body

    if runtime.factory_reset is None:
        log.error("factory reset is off (OMADA_CAP_FACTORY_RESET=false, or not OpenWrt)")
        raise SystemExit(2)
    runtime.state_repository.clear()
    runtime.factory_reset.reset_now(
        lambda body: runtime.configuration.execute(parse_config_body(body)).applied
    )
