"""What the box's network interfaces say about themselves. `GET /system/network`: the connectivity the backend can see,
each interface and its addresses, which carries the default route, and whether a well-known address on the internet
answers. A CAN link's counters and controller state, for the hardware report. Read with `ip`, `iwgetid` and `/sys`,
which every supported platform has; joining a network is not done here."""

import json
import shutil
import socket
import subprocess
from collections.abc import Mapping
from pathlib import Path

from .models import CanCard, CanLink, NetworkInterface, NetworkStatus

# Where an interface's kind is read from.
SYS_NET = Path("/sys/class/net")
# Where the PCI devices the box has are read from, and the one CAN card known, the SUNIX SDC a devbox carries, by
# vendor and device id.
PCI_DEVICES = Path("/sys/bus/pci/devices")
CAN_CARD_ID = ("0x1fd4", "0x2000")
# The card's address, where `POST /system/can-card/recover` took it off the bus and it did not come back; in /run, so a
# restart, which brings the card back, forgets it.
CARD_OFF_BUS = Path("/run/anvil-web/can-card-off-bus")
# What a PCI device's config space reads, its vendor id first, once it has dropped off the bus: all ones.
VENDOR_GONE = 0xFFFF
# What a CAN controller's error counters read, all ones of a 9-bit register, once the device behind them has dropped
# off the PCIe bus while the kernel still has the link up; a counter counting never reaches it.
COUNTER_GONE = 511
# A TCP port on the internet nearly every network lets through, and how long it may take to answer.
INTERNET_PROBE = ("1.1.1.1", 443)
INTERNET_TIMEOUT_S = 1.5
COMMAND_TIMEOUT_S = 2.0


def status(port: int) -> NetworkStatus:
    interfaces = _interfaces()
    default = next((interface.name for interface in interfaces if interface.default_route), None)
    return NetworkStatus(
        interfaces=interfaces, default_route=default, internet=_internet(), page_urls=page_urls(port=port)
    )


def page_urls(port: int) -> list[str]:
    """Where another machine on the box's network opens the page served on `port`: each IPv4 address of a Wi-Fi or
    Ethernet interface that is up, Wi-Fi first, the default route's first of each."""
    lan = [interface for interface in _interfaces() if interface.up and interface.kind in {"wifi", "ethernet"}]
    lan.sort(key=lambda interface: (interface.kind != "wifi", not interface.default_route))
    return [f"http://{address}:{port}" for interface in lan for address in interface.addresses if ":" not in address]


def _interfaces() -> list[NetworkInterface]:
    routes = _ip(args=["route", "show", "default"])
    default = next((route["dev"] for route in routes if "dev" in route), None)
    return [
        _interface(link=link, default=default)
        for link in _ip(args=["address", "show"])
        if link.get("link_type") != "loopback"
    ]


def ifindex(interface: str) -> int | None:
    """The kernel's index of `interface`, new each time its adapter is plugged in; `None` while it has none."""
    try:
        return int((SYS_NET / interface / "ifindex").read_text())
    except (OSError, ValueError):
        return None


def can_card() -> CanCard | None:
    """The PCIe CAN card the box has, `None` on a box without one, and why it is lost where it is: its config space
    reading all ones, a CAN link's error counters doing so, or Recover having taken it off the bus without bringing it
    back. Read fresh each time, since a card knocked off the bus stays enumerated, and said whole, so the page and a
    refused start say the same thing."""
    address = _can_card_address()
    recover = "POST /system/can-card/recover, a suspend to RAM, brings it back, as a reboot does."
    if address is None:
        taken_off = _text(path=CARD_OFF_BUS)
        if taken_off is None:
            return None
        lost = f"The CAN card at {taken_off} was taken off the PCIe bus to recover it and did not come back. {recover}"
        return CanCard(address=taken_off, lost=lost)
    lost = f"The CAN card at {address} has dropped off the PCIe bus"
    try:
        vendor = int.from_bytes((PCI_DEVICES / address / "config").read_bytes()[:2], "little")
    except OSError as error:
        return CanCard(address=address, lost=f"{lost}: its config space would not read ({error}). {recover}")
    if vendor == VENDOR_GONE:
        return CanCard(address=address, lost=f"{lost}: its config space reads all ones. {recover}")
    for link in _ip(args=["-details", "link", "show", "type", "can"]):
        info = (link.get("linkinfo") or {}).get("info_data") or {}
        errors = info.get("berr_counter") or {}
        if COUNTER_GONE in (errors.get("rx"), errors.get("tx")):
            sign = f"{link['ifname']}'s error counters read {errors.get('rx')} rx / {errors.get('tx')} tx, all ones"
            return CanCard(
                address=address, lost=f"{lost}: {sign}, while the link reports {info.get('state')}. {recover}"
            )
    return CanCard(address=address, lost=None)


def _can_card_address() -> str | None:
    if not PCI_DEVICES.is_dir():
        return None
    for device in sorted(PCI_DEVICES.iterdir()):
        if (_text(path=device / "vendor"), _text(path=device / "device")) == CAN_CARD_ID:
            return device.name
    return None


def _text(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def can_links(at_up: Mapping[str, int | None]) -> list[CanLink]:
    """Every CAN interface the box has, by name, as `ip -details -statistics link show type can` lists it: whether it
    is up, its bitrate, its controller's state and counters and the kernel's counts since it came up, each `None` where
    its driver does not say. `at_up` is each link the robot came up on with its index then, `None` in a sim: such a link
    is listed whether or not the box still has it, all `None` where it does not, and one with an index says whether
    its adapter is still plugged in, and whether it is the same one: an adapter plugged back in comes back under its
    name, but the robot's drives are no longer reached through it."""
    listed = {link["ifname"]: link for link in _ip(args=["-details", "-statistics", "link", "show", "type", "can"])}
    return [
        _can_link(interface=interface, link=listed.get(interface), ifindex_at_up=at_up.get(interface))
        for interface in sorted({*listed, *at_up})
    ]


def _can_link(interface: str, link: dict | None, ifindex_at_up: int | None) -> CanLink:
    now = ifindex(interface=interface)
    linkinfo = (link or {}).get("linkinfo") or {}
    info = linkinfo.get("info_data") or {}
    changes = linkinfo.get("info_xstats") or {}
    errors = info.get("berr_counter") or {}
    counts = (link or {}).get("stats64") or {}
    rx, tx = counts.get("rx") or {}, counts.get("tx") or {}
    return CanLink(
        interface=interface,
        present=None if ifindex_at_up is None else now is not None,
        replugged=None if ifindex_at_up is None or now is None else now != ifindex_at_up,
        up=None if link is None else "UP" in link.get("flags", []),
        bus=(link or {}).get("parentbus"),
        bitrate=(info.get("bittiming") or {}).get("bitrate"),
        state=info.get("state"),
        rx_packets=rx.get("packets"),
        tx_packets=tx.get("packets"),
        rx_errors=rx.get("errors"),
        tx_errors=tx.get("errors"),
        rx_dropped=rx.get("dropped"),
        tx_dropped=tx.get("dropped"),
        rx_error_counter=errors.get("rx"),
        tx_error_counter=errors.get("tx"),
        entered_warning=changes.get("error_warning"),
        entered_passive=changes.get("error_passive"),
        entered_bus_off=changes.get("bus_off"),
    )


def _interface(link: dict, default: str | None) -> NetworkInterface:
    name = link["ifname"]
    sys = SYS_NET / name
    if (sys / "wireless").exists():
        kind = "wifi"
    elif link.get("link_type") == "can":
        kind = "can"
    elif link.get("link_type") == "ether" and (sys / "device").exists():
        kind = "ethernet"
    else:
        kind = "virtual"
    return NetworkInterface(
        name=name,
        kind=kind,
        # The carrier, which a link the kernel cannot say the state of, such as a tunnel, still reports.
        up="LOWER_UP" in link.get("flags", []),
        addresses=[address["local"] for address in link.get("addr_info", []) if address.get("scope") != "link"],
        ssid=_ssid(interface=name) if kind == "wifi" else None,
        default_route=name == default,
    )


def _ip(args: list[str]) -> list[dict]:
    """What `ip -json` says; nothing where the host has no `ip`. Its empty objects are dropped: `ip` prints one for
    each link a `type` filter rules out when the kernel has not loaded that kind's module, `can_dev` off a CAN box."""
    ip = shutil.which("ip")
    if ip is None:
        return []
    done = subprocess.run(  # noqa: S603  a fixed command, no shell
        [ip, "-json", *args], capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False
    )
    if done.returncode != 0:
        return []
    return [entry for entry in json.loads(done.stdout or "[]") if entry]


def _ssid(interface: str) -> str | None:
    iwgetid = shutil.which("iwgetid")
    if iwgetid is None:
        return None
    done = subprocess.run(  # noqa: S603  a fixed command, no shell
        [iwgetid, "--raw", interface], capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False
    )
    return done.stdout.strip() or None


def _internet() -> bool:
    try:
        with socket.create_connection(address=INTERNET_PROBE, timeout=INTERNET_TIMEOUT_S):
            return True
    except OSError:
        return False
