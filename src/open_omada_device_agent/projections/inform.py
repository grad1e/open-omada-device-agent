"""Assemble domain observations into the ECSP inform read model."""
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from ..contexts.clients.domain import ClientPortalState, ClientReadIncomplete, WirelessClientState

# Keys the wireless collector returns that belong in deviceInfo.
WIRELESS_DEVICE_INFO_KEYS = ("nf", "temp", "txRate", "rxRate")
# Key families the wireless collector returns, one per band (wSettings_2G).
WIRELESS_FAMILIES = ("wSettings", "ssidStats", "radioTraffic")


@dataclass(frozen=True)
class LanObservation:
    rate: float
    duplex: int
    port: str

class InformAssembler:
    def __init__(
        self,
        *,
        device_info: Callable[[], Mapping[str, Any]],
        lan: LanObservation,
        clients: Callable[[], tuple[WirelessClientState, ...]],
        client_projection: Callable[[tuple[WirelessClientState, ...]], list[dict[str, Any]]],
        wireless_projection: Callable[[], Mapping[str, Any]],
        rogue_aps: Callable[[], list[dict[str, Any]]] | None = None,
        lldp: Callable[[], Mapping[str, Any] | None] | None = None,
        connection_records: Callable[[], Mapping[str, Any] | None] | None = None,
        radio_access: Callable[[], list[dict[str, int]] | None] | None = None,
        lan_traffic: Callable[[], Mapping[str, int] | None] | None = None,
        lan_multicast: Callable[[], Mapping[str, Any] | None] | None = None,
        roam_records: Callable[[], list[dict[str, Any]] | None] | None = None,
    ) -> None:
        self._device_info = device_info
        self._lan = lan
        self._clients = clients
        self._client_projection = client_projection
        self._wireless_projection = wireless_projection
        self._rogue_aps = rogue_aps
        self._lldp = lldp
        self._connection_records = connection_records
        self._radio_access = radio_access
        self._lan_traffic = lan_traffic
        self._lan_multicast = lan_multicast
        # deviceInfo values from the last wireless read, kept for the INFORMs
        # in between: deviceInfo goes in every INFORM.
        self._wireless_info: dict[str, Any] = {}
        self._sent_lldp: Mapping[str, Any] | None = None
        self._roam_records = roam_records

    def build(
        self,
        *,
        need_reply: bool,
        uptime: int,
        take: Callable[[str], bool] = lambda _key: True,
    ) -> dict[str, Any]:
        """Build an INFORM body with the keys that ``take`` says are due.

        A collector whose key is not due is not called, so counts it keeps
        "since the last read" (``badfcs``, channel use, ``connRec``) cover
        the whole time since that key was last sent.
        """
        info = dict(self._device_info())
        info["isFactory"] = False
        info["upTime"] = _uptime_value(info.get("upTime"), fallback=uptime)
        body: dict[str, Any] = {
            "needReply": 1 if need_reply else 0,
            "deviceInfo": info,
        }
        if take("lanInfo"):
            body["lanInfo"] = {
                "rate": _rate_value(self._lan.rate),
                "duplex": self._lan.duplex,
                "port": self._lan.port,
            }
        if self._lan_traffic is not None and take("lanTraffic"):
            traffic = self._lan_traffic()
            if traffic is not None:
                body["lanTraffic"] = dict(traffic)
        if self._lan_multicast is not None and take("lanMCastStat"):
            multicast = self._lan_multicast()
            if multicast is not None:
                body["lanMCastStat"] = dict(multicast)
        # Controller 6.3.0.111 client insights unbox ``rssi`` for every client;
        # hostapd reports a station without ``signal`` for a moment after it
        # (re)associates, so it is reported again from the next inform.
        try:
            seen = tuple(self._clients()) if take("clients") else None
        except ClientReadIncomplete:
            # Unknown, not empty: leave the lists out.
            seen = None
        clients = tuple(client for client in seen or () if client.rssi is not None)
        if seen is not None and not seen:
            # No client at all: say so with empty lists, as the EAP225 does
            # (Observed: lab, 6.3.0.112). A client that only lacks ``rssi``
            # for a moment leaves the lists out instead, so it does not drop
            # off the controller and come back.
            body["clients"] = []
            body["portalAuthClients"] = []
        if clients:
            projected_clients = self._client_projection(clients)
            body["clients"] = projected_clients
            # The controller treats every entry as logged in. Listing a client
            # openNDS still holds as preauthenticated made Controller 6.3.0.111
            # log "is PENDING but informed as portalAuthed" on every inform.
            portal_clients = [
                projected
                for client, projected in zip(clients, projected_clients, strict=False)
                if client.portal_state is ClientPortalState.AUTHENTICATED
            ]
            if portal_clients:
                # Left out when empty: a failed openNDS read must not log
                # every portal guest out on the controller.
                body["portalAuthClients"] = portal_clients
        # One read gives all of these; they share one interval on the EAP.
        wireless_due = [take(family) for family in WIRELESS_FAMILIES]
        if any(wireless_due):
            wireless = dict(self._wireless_projection())
            # The wireless collector reads the noise floor, radio temperatures
            # and Wi-Fi rates; the controller expects them in deviceInfo.
            self._wireless_info = {
                key: value for key in WIRELESS_DEVICE_INFO_KEYS if (value := wireless.pop(key, None)) is not None
            }
            body.update(wireless)
        info.update(self._wireless_info)
        rogue_aps = self._rogue_aps() if self._rogue_aps is not None else []
        if rogue_aps:
            body["rogueApList"] = rogue_aps
        if self._lldp is not None:
            # Once per session, as on the EAP, and again when it changes:
            # lldpd may not answer, or know the uplink switch, at first.
            first = take("lldp")
            lldp = self._lldp()
            if lldp is not None and (first or lldp != self._sent_lldp):
                body["lldp"] = lldp
                self._sent_lldp = lldp
        # After the clients: their read starts the join watchers. Each join is
        # sent once; a lost INFORM loses its records.
        records = (
            self._connection_records() if self._connection_records is not None and take("connRec") else None
        )
        if records is not None:
            body["connRec"] = records
        access = self._radio_access() if self._radio_access is not None and take("radioAccess") else None
        if access is not None:
            body["radioAccess"] = access
        # On the controller's roamRec schedule; records wait until it is due.
        roams = self._roam_records() if self._roam_records is not None and take("roamRec") else None
        if roams is not None:
            body["roamRec"] = roams
        return body


def _rate_value(rate: float) -> str:
    # The controller parses lanInfo.rate with Integer.parseInt; "100.0" breaks topology.
    return str(int(round(rate)))


def _uptime_value(value: Any, *, fallback: int) -> str:
    seconds = max(0, fallback)
    if value not in (None, ""):
        try:
            seconds = max(0, int(float(value)))
        except (TypeError, ValueError):
            return str(value)
    return format_uptime(seconds)


def format_uptime(seconds: int) -> str:
    """Render uptime as "<days> days HH:MM:SS".

    Controller statistics (monitor.statistic and the anomaly client-stat
    builder) parse deviceInfo.upTime with a StringTokenizer that expects this
    shape; a bare number raises NoSuchElementException on every inform.
    """
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{days} days {hours:02d}:{minutes:02d}:{secs:02d}"
