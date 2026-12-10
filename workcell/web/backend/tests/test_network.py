"""The box's PCIe CAN card and its CAN interfaces, read off a sysfs tree and a link listing of the test's own."""

import sys
from pathlib import Path

import pytest
from conftest import ROBOT, wait_for_phase
from fastapi.testclient import TestClient

from anvil_web import host, network, service

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a PCI address, a sysfs name, is no Windows file name")

CARD = "0000:03:00.0"
# A healthy card's config space begins with its vendor id, little-endian; a lost one's reads all ones.
ANSWERING = b"\xd4\x1f\x00\x20" + b"\x00" * 60
GONE = b"\xff" * 64


def _pci(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: bytes = ANSWERING, with_card: bool = True) -> None:
    devices = tmp_path / "pci"
    cards = {"0000:00:1f.0": ("0x8086", "0xa348"), **({CARD: ("0x1fd4", "0x2000")} if with_card else {})}
    for address, (vendor, device) in cards.items():
        (devices / address).mkdir(parents=True)
        (devices / address / "vendor").write_text(f"{vendor}\n")
        (devices / address / "device").write_text(f"{device}\n")
        (devices / address / "config").write_bytes(config)
    monkeypatch.setattr(network, "PCI_DEVICES", devices)


def _links(monkeypatch: pytest.MonkeyPatch, counters: dict[str, tuple[int, int]]) -> None:
    """What `ip -json -details link show type can` says of each link, its berr counters rx then tx."""
    links = [
        {"ifname": name, "linkinfo": {"info_data": {"state": "ERROR-ACTIVE", "berr_counter": {"rx": rx, "tx": tx}}}}
        for name, (rx, tx) in counters.items()
    ]
    monkeypatch.setattr(network, "_ip", lambda **_: links)


# One link as `ip -details -statistics -json link show type can` listed it on a bench box, a USB adapter mid-run, less
# what nothing reads.
LISTED = {
    "ifindex": 18,
    "ifname": "follower_l",
    "flags": ["NOARP", "UP", "LOWER_UP", "ECHO"],
    "operstate": "UP",
    "link_type": "can",
    "linkinfo": {
        "info_kind": "can",
        "info_data": {
            "state": "ERROR-ACTIVE",
            "restart_ms": 0,
            "bittiming": {"bitrate": 1000000, "sample_point": "0.747"},
            "clock": 170000000,
        },
        "info_xstats": {
            "restarts": 1,
            "bus_error": 0,
            "arbitration_lost": 0,
            "error_warning": 4,
            "error_passive": 3,
            "bus_off": 2,
        },
    },
    "parentbus": "usb",
    "parentdev": "1-7.1:1.0",
    "stats64": {
        "rx": {"bytes": 41066735856, "packets": 5133341982, "errors": 5, "dropped": 6, "over_errors": 0},
        "tx": {"bytes": 20533367928, "packets": 2566670991, "errors": 7, "dropped": 8, "carrier_errors": 0},
    },
}


def test_every_can_interface_is_listed_as_the_kernel_has_it_and_one_the_robot_came_up_on_even_once_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    down = {"ifindex": 12, "ifname": "follower_r", "flags": ["NOARP"], "link_type": "can"}
    monkeypatch.setattr(network, "_ip", lambda **_: [LISTED, down])
    monkeypatch.setattr(network, "SYS_NET", tmp_path)
    for name, index in (("follower_l", 18), ("follower_r", 12)):
        (tmp_path / name).mkdir()
        (tmp_path / name / "ifindex").write_text(f"{index}\n")

    gone, driven, unused = network.can_links(at_up={"follower_l": 17, "anvil_can0": 3})
    assert driven == network.CanLink(
        interface="follower_l",
        present=True,
        replugged=True,
        up=True,
        bus="usb",
        bitrate=1000000,
        state="ERROR-ACTIVE",
        rx_packets=5133341982,
        tx_packets=2566670991,
        rx_errors=5,
        tx_errors=7,
        rx_dropped=6,
        tx_dropped=8,
        rx_error_counter=None,
        tx_error_counter=None,
        entered_warning=4,
        entered_passive=3,
        entered_bus_off=2,
    )
    assert (unused.interface, unused.up, unused.present, unused.state) == ("follower_r", False, None, None)
    assert (gone.interface, gone.up, gone.present, gone.replugged) == ("anvil_can0", None, False, None)


def test_a_box_without_the_card_has_none_and_one_whose_card_answers_has_it_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pci(tmp_path, monkeypatch, with_card=False)
    assert network.can_card() is None
    _pci(tmp_path / "again", monkeypatch)
    _links(monkeypatch, {"anvil_can0": (0, 0), "anvil_can1": (3, 0)})
    assert network.can_card() == network.CanCard(address=CARD, lost=None)


def test_a_card_off_the_bus_is_lost_by_its_config_space_or_by_a_links_counters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pci(tmp_path, monkeypatch, config=GONE)
    _links(monkeypatch, {"anvil_can0": (0, 0)})
    card = network.can_card()
    assert card is not None
    assert card.lost is not None
    assert "0000:03:00.0" in card.lost, card.lost
    assert "all ones" in card.lost, card.lost
    assert "reboot" in card.lost, card.lost

    _pci(tmp_path / "again", monkeypatch)
    _links(monkeypatch, {"anvil_can0": (0, 0), "anvil_can1": (511, 0)})
    card = network.can_card()
    assert card is not None
    assert card.lost is not None
    assert "anvil_can1" in card.lost, card.lost
    assert "511 rx" in card.lost, card.lost
    assert "ERROR-ACTIVE" in card.lost, card.lost


def test_a_lost_card_is_on_system_and_refuses_a_start_in_its_own_words(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pci(tmp_path, monkeypatch, config=GONE)
    _links(monkeypatch, {})
    # A start on metal is what the card refuses; the sim has no card to lose.
    assert client.put("/api/v1/robot/sim", json={"sim": False}).status_code == 200
    card = client.get("/api/v1/system").json()["can_card"]
    assert card["address"] == CARD, card
    assert "all ones" in card["lost"], card
    refused = client.post(ROBOT)
    assert refused.status_code == 422, refused.text
    assert refused.json() == {"code": "can_card_lost", "message": card["lost"]}, refused.text
    assert client.get(ROBOT).json()["phase"] == "down"


def test_the_card_is_recovered_through_sudo_only_while_the_robot_is_down(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pci(tmp_path, monkeypatch, config=GONE)
    _links(monkeypatch, {})
    run: list[list[str]] = []
    # The suspend brings the card back, which the route reads afterward.
    monkeypatch.setattr(host, "held_links", list)
    monkeypatch.setattr(host, "sudo", lambda args, **_: run.append(args) or _pci(tmp_path / "again", monkeypatch))
    recover = "/api/v1/system/can-card/recover"

    # The sim, which the card does not refuse, stands in for a robot up on the drives.
    assert client.post(ROBOT).status_code == 200
    refused = client.post(recover, json={"password": "pw"})
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "robot_up", refused.text
    assert run == []

    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client, "down")
    recovered = client.post(recover, json={"password": "pw"})
    assert recovered.status_code == 200, recovered.text
    assert recovered.json() == {"address": CARD, "lost": None}
    assert run == [service.helper(name=host.RECOVER_CAN_CARD)]
