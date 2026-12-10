"""The cameras resource against stand-ins for the devices: one that died, or was missing, is opened again when asked."""

import contextlib
import json
import logging
import threading
import time
from collections.abc import Callable
from typing import ClassVar, Self

import anvil.camera
import anvil.sim
import anvil.workcell
import pytest
from anvil.camera import Mode
from conftest import POLL_S, ROBOT
from fastapi.testclient import TestClient

from anvil_web import app, cameras, config, viewers
from anvil_web import cameras as cameras_module
from anvil_web.cameras import Cameras
from anvil_web.models import ApiError
from anvil_web.stream import Hub

MODE = Mode(width_px=160, height_px=120, fps=30)
JPEG_START = b"\xff\xd8"
# How many frames a socket may get after its cameras are made private, at most, before it is told.
FRAMES_IN_FLIGHT = 20
# How many frames a page watching a camera gets once it has followed the sim's world into another: some may be from
# the old world, sent before it closed, and at least one is from the new.
FRAMES_PAST_A_TURNOVER = 10


class _Camera:
    def __init__(self) -> None:
        self.device = "/dev/video0"
        self.mode = MODE
        self.serial = None
        self.stopped: str | None = None

    def error(self) -> str | None:
        return self.stopped

    def counts(self) -> anvil.camera.FrameCounts:
        return anvil.camera.FrameCounts(frames=0, dropped=0)


class _Opened(dict):
    """Stands in for `anvil.camera.Cameras`: refuses a camera whose name or device is in `unplugged`, and keeps every
    one it opened."""

    unplugged: ClassVar[set[str]] = set()
    made: ClassVar[list["_Opened"]] = []

    def __init__(self, workcell: anvil.workcell.WorkcellConfig, world: object) -> None:  # noqa: ARG002  the real one's signature
        [camera] = workcell.cameras
        if {camera.name, camera.device} & _Opened.unplugged:
            message = f"the workcell's {camera.name} camera did not open: cannot open {camera.device}"
            raise RuntimeError(message)
        super().__init__({camera.name: _Camera()})
        self.closed = False
        _Opened.made.append(self)

    def close(self) -> None:
        self.closed = True


def test_a_camera_that_died_or_was_missing_is_opened_again_when_asked(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(anvil.camera, "Cameras", _Opened)
    _Opened.unplugged, _Opened.made = {"wrist"}, []
    workcell = anvil.workcell.WorkcellConfig.presets()["OPENYAM_V1_SINGLE"]
    workcell.cameras = [
        anvil.workcell.CameraConfig(name=name, device=f"/dev/{name}", mode=MODE) for name in ("head", "wrist")
    ]
    cameras = Cameras(hub=Hub(), workcell=lambda: workcell, in_sim=lambda: False)

    opened = cameras.open()
    assert [(status.name, status.error) for status in opened] == [
        ("head", None),
        ("wrist", "the workcell's wrist camera did not open: cannot open /dev/wrist"),
    ]
    cameras.open()
    warned = [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert len(warned) == 1, "a camera still out is said as it fails, not on every retry"
    [head] = _Opened.made
    head["head"].stopped = "head: stopped delivering: No such device"
    assert cameras.status()[0].error == "head: stopped delivering: No such device"

    _Opened.unplugged = set()
    reopened = cameras.open()
    assert [(status.name, status.error) for status in reopened] == [("head", None), ("wrist", None)]
    assert head.closed, "the dead one was let go before it was opened again"
    cameras.open()
    assert len(_Opened.made) == 3, "a camera that streams is left open"


class _Usb:
    """Stands in for the USB links `anvil.camera` reads, and for its restarts: each device's link, what each restart
    brings it back at, and each restart asked for, with its limits."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, links: dict[str, anvil.camera.UsbLink]) -> None:
        self.links = links
        self.came_back: dict[str, anvil.camera.UsbLink | Exception] = {}
        self.restarted: list[tuple[str, int | None, float | None]] = []
        # Set to hold each restart up until it is set again.
        self.held: threading.Event | None = None
        monkeypatch.setattr(anvil.camera, "Cameras", _Opened)
        monkeypatch.setattr(anvil.camera, "usb_link", lambda device: links.get(device, anvil.camera.UsbLink.UNKNOWN))
        monkeypatch.setattr(anvil.camera, "relink", self.relink)
        # As they ship, whatever another test saved.
        monkeypatch.setattr(config, "load_preferences", config.Preferences)
        _Opened.unplugged, _Opened.made = set(), []

    def relink(self, device: str, max_restarts: int | None, back_timeout_s: float | None) -> anvil.camera.Relink:
        self.restarted.append((device, max_restarts, back_timeout_s))
        if self.held is not None:
            self.held.wait(timeout=5)  # bounded, so a test of an open that waits on it fails rather than hangs
        came_back = self.came_back.get(device, anvil.camera.UsbLink.USB2_FALLBACK)
        if isinstance(came_back, Exception):
            raise came_back
        self.links[device] = came_back
        return anvil.camera.Relink(usb_link=came_back, restarts=max_restarts or 3)


def _cameras(names: list[str]) -> tuple[Cameras, Hub]:
    workcell = anvil.workcell.WorkcellConfig.presets()["OPENYAM_V1_SINGLE"]
    workcell.cameras = [anvil.workcell.CameraConfig(name=name, device=f"/dev/{name}", mode=MODE) for name in names]
    hub = Hub()
    return Cameras(hub=hub, workcell=lambda: workcell, in_sim=lambda: False), hub


FELL_BACK, NATIVE_USB2 = anvil.camera.UsbLink.USB2_FALLBACK, anvil.camera.UsbLink.USB2


def test_a_d405_found_at_usb_2_is_restarted_once_before_it_opens_and_no_other_camera_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once, with a short wait for it to be back, and said once; one that comes back at USB 2 is not restarted at every
    open after, until Restart it brings it to USB 3; and a camera that only links at USB 2 is never restarted."""
    usb = _Usb(monkeypatch=monkeypatch, links={"/dev/head": FELL_BACK, "/dev/wrist": NATIVE_USB2})
    usb.came_back["/dev/head"] = anvil.camera.UsbLink.USB3
    cameras, hub = _cameras(names=["head", "wrist"])

    cameras.open()
    assert usb.restarted == [("/dev/head", 1, cameras_module.AUTO_RESTART_BACK_TIMEOUT_S)]
    assert [event.message for event in hub.recent()] == [
        "the head camera came up at USB 2; restarted once, it is at USB 3 now"
    ]

    usb.links["/dev/head"], usb.came_back = FELL_BACK, {}
    for _ in range(2):
        cameras.camera(name="head").stopped = "head: stopped delivering: No such device"
        cameras.open()
    assert len(usb.restarted) == 2, "one that came back at USB 2 is restarted again only when asked"
    usb.came_back["/dev/head"] = anvil.camera.UsbLink.USB3
    assert cameras.relink(device="/dev/head").restarts == 3
    assert usb.restarted[-1] == ("/dev/head", None, None), "Restart it takes the SDK's own limits"
    usb.links["/dev/head"] = FELL_BACK
    cameras.camera(name="head").stopped = "head: stopped delivering: No such device"
    cameras.open()
    assert len(usb.restarted) == 4, "brought to USB 3 by Restart it, it is restarted before it opens again"


def test_a_camera_a_restart_lost_stops_restarts_before_an_open_for_every_camera(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Not back in time, it is left out of the open, which goes on with the others, with a fault that says to plug it in
    again; no camera is restarted before an open after it, though Restart it still restarts one."""
    usb = _Usb(monkeypatch=monkeypatch, links={"/dev/head": FELL_BACK, "/dev/wrist": FELL_BACK})
    usb.came_back["/dev/head"] = anvil.TimedOutError("/dev/head was restarted and is not back")
    usb.came_back["/dev/wrist"] = anvil.camera.UsbLink.USB3
    cameras, hub = _cameras(names=["head", "wrist"])

    statuses = {status.name: status.error for status in cameras.open()}
    assert statuses["wrist"] is None
    assert "was restarted to bring it to USB 3, and was not back" in (statuses["head"] or "")
    [fault] = [event for event in hub.recent() if event.kind == "fault"]
    assert "unplug it and plug it back in" in fault.message
    assert fault.fields == {"camera": "head", "device": "/dev/head"}

    restarts = len(usb.restarted)
    usb.links["/dev/wrist"] = FELL_BACK
    cameras.camera(name="wrist").stopped = "wrist: stopped delivering: No such device"
    cameras.open()
    assert len(usb.restarted) == restarts, "given up on, no camera is restarted before it opens"
    cameras.relink(device="/dev/wrist")
    assert len(usb.restarted) == restarts + 1


def test_a_restart_holds_an_open_up_no_longer_than_its_wait_and_is_never_run_twice_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One the kernel is slow to let go of is left behind, which gives restarts up; a Restart it of the same device
    while it runs is refused, as one is while an episode records."""
    monkeypatch.setattr(cameras_module, "AUTO_RESTART_WAIT_S", 0.2)
    usb = _Usb(monkeypatch=monkeypatch, links={"/dev/head": FELL_BACK})
    usb.held = threading.Event()
    cameras, _ = _cameras(names=["head"])

    started = time.monotonic()
    [head] = cameras.open()
    assert time.monotonic() - started < 2, "the open waited on the restart past its wait"
    assert "was not back" in (head.error or "")
    with pytest.raises(ApiError, match="being restarted already"):
        cameras.relink(device="/dev/head")
    usb.held.set()
    cameras.hold_for_episode()
    with pytest.raises(ApiError, match="an episode is recording"):
        cameras.relink(device="/dev/head")
    cameras.release_episode()


def test_cameras_found_at_usb_2_are_not_restarted_before_they_open_when_the_preferences_say_not_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    usb = _Usb(monkeypatch=monkeypatch, links={"/dev/head": FELL_BACK})
    monkeypatch.setattr(config, "load_preferences", lambda: config.Preferences(restart_usb2_cameras=False))
    cameras, _ = _cameras(names=["head"])

    cameras.open()
    assert usb.restarted == []
    cameras.relink(device="/dev/head")
    assert len(usb.restarted) == 1, "Restart it is no part of the switch"


class _Controllers:
    """Stands in for the USB controllers `anvil.camera` judges and rebinds: the PCI address of the dead one behind each
    device, what a rebind of each does, and each rebind asked for, with its timeout. A device with a dead controller
    has nothing at its path and does not open; one brought back opens."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, dead: dict[str, str]) -> None:
        self.dead = dead
        self.fails: dict[str, Exception] = {}
        self.rebound: list[tuple[str, float | None]] = []
        # Each command run as root through sudo, and the password it was given.
        self.as_root: list[tuple[list[str], str | None]] = []
        monkeypatch.setattr(anvil.camera, "Cameras", _Opened)
        monkeypatch.setattr(anvil.camera, "usb_controller", self.usb_controller)
        monkeypatch.setattr(anvil.camera, "recover_usb_controller", self.recover)
        monkeypatch.setattr(cameras_module.host, "sudo", self.sudo)
        monkeypatch.setattr(cameras_module, "ROOT_REBIND_BACK_TIMEOUT_S", 0.1)  # no camera's node appears here
        monkeypatch.setattr(config, "load_preferences", config.Preferences)
        _Opened.unplugged, _Opened.made = set(dead), []

    def usb_controller(self, device: str) -> anvil.camera.UsbController:
        state = (
            anvil.camera.UsbControllerState.DIED if device in self.dead else anvil.camera.UsbControllerState.ANSWERING
        )
        return anvil.camera.UsbController(state=state, pci=self.dead.get(device), why=None)

    def recover(self, device: str, timeout_s: float | None) -> anvil.camera.UsbRecovery:
        self.rebound.append((device, timeout_s))
        if device in self.fails:
            raise self.fails[device]
        return self._back(pci=self.dead[device])

    def sudo(self, args: list[str], password: str | None, doing: str, timeout_s: float) -> None:  # noqa: ARG002  the real one's signature
        self.as_root.append((args, password))
        if password is None:
            raise ApiError(status_code=403, code="password_required", message="this needs a password")
        self._back(pci=args[-1])

    def _back(self, pci: str) -> anvil.camera.UsbRecovery:
        back = {device for device, dead in self.dead.items() if dead == pci}
        self.dead = {device: dead for device, dead in self.dead.items() if dead != pci}
        _Opened.unplugged -= back
        return anvil.camera.UsbRecovery(pci=pci, camera_back=True)


PCI = "0000:06:00.0"


def test_a_dead_usb_controller_is_bound_again_once_before_its_camera_opens(monkeypatch: pytest.MonkeyPatch) -> None:
    """In the same open, said once; a controller that answers is never rebound; one a rebind did not bring back is not
    rebound at every open after, and is offered to Bring it back, which rebinds it; and none is while the preferences
    say not to or an episode records."""
    controllers = _Controllers(monkeypatch=monkeypatch, dead={"/dev/head": PCI})
    _Opened.unplugged.add("/dev/wrist")  # unplugged, on a controller that answers
    cameras, hub = _cameras(names=["head", "wrist"])

    statuses = {status.name: status for status in cameras.open()}
    assert (statuses["head"].error, statuses["head"].dead_usb_controller) == (None, None)
    assert statuses["wrist"].error is not None
    assert statuses["wrist"].dead_usb_controller is None
    assert controllers.rebound == [("/dev/head", cameras_module.AUTO_RECOVER_TIMEOUT_S)]
    assert [event.message for event in hub.recent()] == [
        f"the USB controller behind the head camera, {PCI}, stopped responding and was brought back"
    ]

    controllers.dead, controllers.fails = {"/dev/head": PCI}, {"/dev/head": anvil.TimedOutError("not registered")}
    _Opened.unplugged.add("/dev/head")
    cameras.camera(name="head").stopped = "head: stopped delivering: No such device"
    for _ in range(2):
        [head] = [status for status in cameras.open() if status.name == "head"]
    assert head.dead_usb_controller == PCI
    assert len(controllers.rebound) == 2, "one a rebind did not bring back is rebound again only when asked"
    [fault] = [event for event in hub.recent() if event.kind == "fault"]
    assert "was not brought back: not registered" in fault.message

    cameras.hold_for_episode()
    with pytest.raises(ApiError, match="an episode is recording"):
        cameras.recover_usb_controller(device="/dev/head", password=None)
    cameras.release_episode()
    with pytest.raises(ApiError, match="/dev/wrist answers, so it was left as it is"):
        cameras.recover_usb_controller(device="/dev/wrist", password=None)
    controllers.fails = {}
    cameras.hold()  # as the page showing them does
    cameras.recover_usb_controller(device="/dev/head", password=None)
    assert controllers.rebound[-1] == ("/dev/head", None), "Bring it back takes the SDK's own timeout"
    [head] = [status for status in cameras.status() if status.name == "head"]
    assert (head.error, head.dead_usb_controller) == (None, None), "and the camera is opened at once"

    monkeypatch.setattr(config, "load_preferences", lambda: config.Preferences(recover_usb_controllers=False))
    controllers.dead = {"/dev/head": PCI}
    _Opened.unplugged.add("/dev/head")
    cameras.camera(name="head").stopped = "head: stopped delivering: No such device"
    [head] = [status for status in cameras.open() if status.name == "head"]
    assert head.dead_usb_controller == PCI
    assert len(controllers.rebound) == 3, "switched off, none is rebound before an open"


def test_a_computer_not_set_up_rebinds_no_controller_by_itself_and_takes_the_password_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Said once, as a fault that names Bring it back, and never tried before an open again; Bring it back is refused
    for a password, then runs the rebind as root with it."""
    controllers = _Controllers(monkeypatch=monkeypatch, dead={"/dev/head": PCI, "/dev/wrist": "0000:07:00.0"})
    not_set_up = anvil.camera.NotSetUpError("sudo: a password is required")
    controllers.fails = {"/dev/head": not_set_up, "/dev/wrist": not_set_up}
    cameras, hub = _cameras(names=["head", "wrist"])

    cameras.hold()
    for _ in range(2):
        cameras.open()
    assert controllers.rebound == [("/dev/head", cameras_module.AUTO_RECOVER_TIMEOUT_S)]
    [fault] = hub.recent()
    assert "not set up to bring one back by itself" in fault.message
    assert "Bring it back" in fault.message

    with pytest.raises(ApiError) as refused:
        cameras.recover_usb_controller(device="/dev/head", password=None)
    assert refused.value.body.code == "password_required"
    cameras.recover_usb_controller(device="/dev/head", password="secret")  # noqa: S106  a stand-in
    helper = anvil.camera.usb_controller_rebind_helper()
    assert helper.is_file(), "the helper the SDK carries is what runs"
    assert controllers.as_root[-1] == (["bash", str(helper), PCI], "secret")
    controllers.fails = {}
    _Opened.unplugged.add("/dev/chest")  # unplugged, on a controller that answers
    with pytest.raises(ApiError, match="/dev/chest answers, so it was left as it is"):
        cameras.recover_usb_controller(device="/dev/chest", password="secret")  # noqa: S106  a stand-in
    assert len(controllers.as_root) == 2, "nothing is run as root on a controller that answers"
    statuses = {status.name: status.dead_usb_controller for status in cameras.status()}
    assert statuses == {"head": None, "wrist": "0000:07:00.0"}


class _Preview(_Camera):
    """Stands in for `anvil.camera.Camera`, a device opened on its own to preview it; it holds the device until
    closed."""

    def __init__(self, device: str, mode: Mode) -> None:
        super().__init__()
        self.device, self.mode = device, mode
        _Opened.unplugged.add(device)

    def close(self) -> None:
        _Opened.unplugged.discard(self.device)

    def reader(self) -> contextlib.nullcontext[None]:
        return contextlib.nullcontext()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def test_the_workcell_camera_on_a_previewed_device_takes_it_over(monkeypatch: pytest.MonkeyPatch) -> None:
    """A camera told apart on the setup guide is streamed by its device while the workcell does not name it yet:
    the workcell's camera on it opens all the same once saved, rather than finding the device in use."""
    monkeypatch.setattr(anvil.camera, "Cameras", _Opened)
    monkeypatch.setattr(anvil.camera, "Camera", _Preview)
    monkeypatch.setattr(anvil.camera, "modes", lambda device: [MODE])  # noqa: ARG005  the real one's signature
    _Opened.unplugged, _Opened.made = set(), []
    workcell = anvil.workcell.WorkcellConfig.presets()["OPENYAM_V1_SINGLE"]
    workcell.cameras = [anvil.workcell.CameraConfig(name="head", device="/dev/head", mode=MODE)]
    cameras = Cameras(hub=Hub(), workcell=lambda: workcell, in_sim=lambda: False)

    with cameras.device_reader(device="/dev/head"):
        opened = cameras.open()
    assert [(status.name, status.error) for status in opened] == [("head", None)]


def test_a_camera_on_a_link_of_the_robot_opens_in_the_sim_with_the_robot_down(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lone openyam has one camera link, `wrist_cam`: a camera riding on it opens there under a name of the
    workcell's, its device left alone, the robot stood in the sim for it before anything drives it. With the robot up,
    one saved while the cameras are closed is the one the next open opens, and the robot itself is not changed."""
    assert client.get("/api/v1/workcell/camera-links").json() == ["wrist_cam"]
    workcell = client.get("/api/v1/workcell").json()
    workcell["cameras"] = [
        {"name": "front", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": MODE.__dict__}
    ]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200

    opened = client.post("/api/v1/cameras").json()
    assert [(camera["name"], camera["link"], camera["error"]) for camera in opened] == [("front", "wrist_cam", None)]
    assert client.get("/api/v1/cameras/front/frame").content.startswith(JPEG_START)

    # Saved again while open, the cameras follow at once: this one under another name, then one on no link, then none.
    workcell["cameras"] = [
        {"name": "hand", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": MODE.__dict__}
    ]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    assert [camera["name"] for camera in client.get("/api/v1/cameras").json()] == ["hand"]
    workcell["cameras"] = [{"name": "tripod", "device": "/dev/v4l/by-id/tripod", "mode": MODE.__dict__}]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    [tripod] = client.get("/api/v1/cameras").json()
    assert tripod["name"] == "tripod"
    assert "no link of the robot" in tripod["error"]
    monkeypatch.setattr(cameras, "LINGER_S", 0.0)
    workcell["cameras"] = []
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    assert client.get("/api/v1/cameras").json() == []

    assert client.post(ROBOT).status_code == 200
    while app.cameras.cameras is not None:
        time.sleep(POLL_S)
    workcell["cameras"] = [
        {"name": "front", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": MODE.__dict__}
    ]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    assert [camera["name"] for camera in client.post("/api/v1/cameras").json()] == ["front"]
    swapped = client.put("/api/v1/workcell/version", json={"version": 2})
    assert (swapped.status_code, swapped.json()["code"]) == (409, "robot_up"), swapped.text


def test_a_sim_camera_following_the_robot_into_another_world_is_opening_not_out(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lift raised in the sim stands the robot in another world: its camera, stopped as the old world closes and
    missing as it opens in the new, is said to be opening all the while, never out, which the page would raise; and a
    page watching it goes on getting its frames, never told it stopped."""
    workcell = client.get("/api/v1/workcell").json()
    workcell["cameras"] = [
        {"name": "front", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": MODE.__dict__}
    ]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    assert [camera["error"] for camera in client.post("/api/v1/cameras").json()] == [None]

    seen = []

    def seen_as(made: type) -> Callable[..., object]:
        """`made`, the cameras' status seen as each is made: the new world once the old has closed, the camera opening
        in it."""

        def make(**kwargs: object) -> object:
            seen.append(app.cameras.status())
            return made(**kwargs)

        return make

    with client.websocket_connect("/api/v1/cameras/stream") as socket:
        socket.send_text(json.dumps({"subscribe": {"front": 30}}))
        socket.receive_bytes()
        monkeypatch.setattr(anvil.sim, "World", seen_as(made=anvil.sim.World))
        monkeypatch.setattr(anvil.camera, "Cameras", seen_as(made=anvil.camera.Cameras))
        workcell["robot"]["lift_raised_m"] = 0.1
        assert client.put("/api/v1/workcell", json=workcell).status_code == 200
        # A feed that stopped says so before the frames from the new world, which never come to it.
        for _ in range(FRAMES_PAST_A_TURNOVER):
            message = socket.receive()
            assert "text" not in message, message["text"]

    assert [[(status.opening, status.error) for status in statuses] for statuses in seen] == [[(True, None)]] * 2
    assert [(camera["opening"], camera["error"]) for camera in client.get("/api/v1/cameras").json()] == [(False, None)]


def test_cameras_kept_to_the_box_are_shown_on_its_screen_alone_and_only_it_says_so(client: TestClient) -> None:
    """The cameras kept to the box's own screen: a page anywhere else, the LAN's or remote support's, loses the frame
    it was being sent at once and is refused the next, while the box's screen still sees them; and only that screen
    changes who sees them."""
    workcell = client.get("/api/v1/workcell").json()
    workcell["cameras"] = [
        {"name": "front", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": MODE.__dict__}
    ]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    client.post("/api/v1/cameras")
    # Opened at localhost from the box itself; the test client's own is a page from elsewhere.
    box = TestClient(app=app.app, base_url="http://localhost:8000", client=("127.0.0.1", 50000))
    assert box.get("/api/v1/viewer").json() == {"on_the_box": True}
    assert client.get("/api/v1/viewer").json() == {"on_the_box": False}

    elsewhere = client.patch("/api/v1/preferences", json={"cameras_on_box_only": True})
    assert (elsewhere.status_code, elsewhere.json()["code"]) == (403, "cameras_private"), elsewhere.text
    with client.websocket_connect("/api/v1/cameras/stream") as socket:
        socket.send_text(json.dumps({"subscribe": {"front": 10}}))
        socket.receive_bytes()
        assert box.patch("/api/v1/preferences", json={"cameras_on_box_only": True}).status_code == 200
        # Frames already on their way may arrive first, a few at 10 Hz, never this many.
        said = next((said for _ in range(FRAMES_IN_FLIGHT) if "text" in (said := socket.receive())), None)
        assert said is not None, "frames went on being sent"
        assert json.loads(said["text"]) == {"camera": "front", "error": viewers.CAMERAS_PRIVATE}
    refused = client.get("/api/v1/cameras/front/frame")
    assert (refused.status_code, refused.json()["code"]) == (403, "cameras_private"), refused.text
    assert box.get("/api/v1/cameras/front/frame").content.startswith(JPEG_START)


def test_a_device_is_streamed_by_its_path_through_the_workcell_camera_on_it(client: TestClient) -> None:
    """A page telling cameras apart asks for a device by its path: one the workcell has open is read through that
    camera, and one that is not there says why rather than staying silent."""
    workcell = client.get("/api/v1/workcell").json()
    workcell["cameras"] = [
        {"name": "front", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": MODE.__dict__}
    ]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    with client.websocket_connect("/api/v1/cameras/stream") as socket:
        socket.send_text(json.dumps({"subscribe": {"/dev/v4l/by-id/front": 10, "/dev/v4l/by-id/nothing": 10}}))
        said: dict[str, str] = {}
        seen: set[str] = set()
        while "/dev/v4l/by-id/front" not in seen or "/dev/v4l/by-id/nothing" not in said:
            message = socket.receive()
            if "text" in message:
                note = json.loads(message["text"])
                said[note["camera"]] = note["error"]
            else:
                header_length = int.from_bytes(message["bytes"][:4], "big")
                seen.add(json.loads(message["bytes"][4 : 4 + header_length])["camera"])
    assert "/dev/v4l/by-id/front" not in said
    assert "/dev/v4l/by-id/nothing" in said["/dev/v4l/by-id/nothing"]
