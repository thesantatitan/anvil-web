"""The cameras resource: every camera the workcell states, opened once and read by whoever asks, each viewer and the
recorder through a reader of its own, and the rate each delivers worked out from the frames it has counted.

The cameras live apart from the robot, held open by whoever reads them: each page watching one, an episode being
recorded, a request for a frame. With nobody holding them they close, after `LINGER_S`, so the devices, their buffers
and their capture threads are free while no page is open. On metal they are the devices, and asking again is how one
that stopped, or was plugged in late, is opened. In the sim they are the robot's camera links rendered by the sim's
world, which stands the robot for them before anything drives it, as a bench stands an arm switched off.

A RealSense D405 found at USB 2, which it falls back to and stays at, is restarted once before it opens, which most
often brings it to USB 3. The most that adds to an open is `AUTO_RESTART_WAIT_S`, 4 s, however many cameras are due
one, since they are restarted at once. One not back by then is left out of that open, and no camera is restarted before
an open again in this run of the app; one that came back at USB 2, or could not be restarted, is not restarted before an
open again until Restart it brings it to USB 3. A restart is never run on a device another is under way on, and never
while an episode records; the only one that can outlive the open that started it is on a camera left out of that open.

A camera whose USB controller the kernel gave up on, as a devbox's can when a camera on it disconnects while streaming,
has nothing at its port until the controller is bound to its driver again. Before the cameras open, each such
controller is bound again, once: on a machine `anvil-web setup` set up that takes no password and about a second, and
the camera opens in the same open. One a rebind did not bring back is not rebound before an open again in this run of
the app, and on a machine not set up none is; Bring it back, which takes the password there, still rebinds one. Only a
controller the kernel log says died is rebound, and the root helper rebinds none with a device on it, so no camera that
streams is ever disconnected; none is rebound while an episode records, since no camera is opened then.
"""

import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path

import anvil.camera
import anvil.control
import anvil.hw
import anvil.sim
import anvil.workcell

from . import config, host
from .models import ApiError, CameraStatus
from .sim import Sim
from .stream import Hub

# How long a reader waits for a frame before asking again, or before a single frame is called missing.
FRAME_TIMEOUT_S = 1.0
# The window a camera's achieved rate is counted over.
RATE_WINDOW_NS = 2_000_000_000
# How long a device opened for one preview frame gets to hand it over: a camera's first frame takes about a second.
PREVIEW_TIMEOUT_S = 3.0
# How long the cameras stay open after the last holder lets go: a page reloading, or a check followed by a view, finds
# them still open rather than waiting out a second camera start.
LINGER_S = 5.0
# A camera found at USB 2 as the cameras open is restarted once, and given this long to be back: a D405 takes 1.3 s.
AUTO_RESTART_BACK_TIMEOUT_S = 3.0
# The most a restart before an open holds the open up, its back timeout and a second for the control requests that send
# it, which take a millisecond on a camera that answers. The cameras due one are restarted at once, so this is the most
# for all of them.
AUTO_RESTART_WAIT_S = AUTO_RESTART_BACK_TIMEOUT_S + 1.0
# How long a USB controller bound again before the cameras open gets to register and its camera to be back, which took
# 0.6 s on a devbox; the rebind itself is the helper's, half a second, and 5 s at most.
AUTO_RECOVER_TIMEOUT_S = 3.0
# How long a USB controller bound again as root, with the password, gets to show in the kernel log as registered and
# its camera to be back, and how often both are looked at: neither gives an event to wait on.
ROOT_REBIND_BACK_TIMEOUT_S = 5.0
BACK_POLL_S = 0.05

logger = logging.getLogger(__name__)


class Cameras:
    """The open cameras, or none, why each the workcell states that did not open did not, and who holds them open."""

    def __init__(
        self, hub: Hub, workcell: Callable[[], anvil.workcell.WorkcellConfig], in_sim: Callable[[], bool]
    ) -> None:
        self._hub = hub
        # The workcell the cameras open from: the robot's while it is up, else the saved one.
        self._workcell = workcell
        # Whether they are the robot's links rendered in the sim's world rather than the devices.
        self._in_sim = in_sim
        self._lock = threading.Lock()
        # Taken across closing cameras and opening them, before `_lock` and never by a reader: a device is free only
        # once closed, so what replaces it waits for that, and one whose sim stopped answering holds up no route but
        # another open or close.
        self._turnover = threading.Lock()
        # The cameras open, whether or not each still delivers: what a viewer or a recording reads.
        self.cameras: dict[str, anvil.camera.Camera] | None = None
        # What opened each open camera, one per camera since each opens alone, with the config it was opened from.
        self._opened: dict[str, tuple[anvil.camera.Cameras, anvil.workcell.CameraConfig]] = {}
        # Each camera the last open could not open, with why.
        self._unopened: dict[str, tuple[anvil.workcell.CameraConfig, str]] = {}
        # Each camera that has not opened since it last failed to: said once as it fails, not on every retry.
        self._failing: set[str] = set()
        # Each camera being opened that had not failed: new, changed, or following the sim's world into another, said
        # as opening rather than as stopped or missing until the open says how it went.
        self._opening: dict[str, anvil.workcell.CameraConfig] = {}
        self._rates: dict[str, _Rate] = {}
        # Each device opened apart from the workcell's cameras to preview it, by its path: the workcell's camera on it
        # takes it over as it opens, since a device streams to one opener only.
        self._previews: dict[str, anvil.camera.Camera] = {}
        # The robot the open sim cameras watch, as its wire: another stood in its place takes them with it.
        self._standing: str | None = None
        self._holders = 0
        # An episode is reading the cameras: none is opened again or closed under it, or it would be missing from it.
        self._recording = False
        self._linger: threading.Timer | None = None
        # Each device restarted before it opened that did not come back at USB 3, or could not be restarted: its cable
        # or port may not carry USB 3, so it is not restarted at every open again, only when someone asks.
        self._relink_failed: set[str] = set()
        # Each device a restart is under way on, which nothing restarts again until it is done.
        self._relinking: set[str] = set()
        # Why restarting cameras before they open was given up on for this run of the app: one restarted so was not
        # back in time, and a restart that lost a camera once is not tried on the next.
        self._restarts_given_up: str | None = None
        # Each camera the last open found nothing at whose USB controller had died and was not brought back, with the
        # controller's PCI address: what Bring it back is offered for.
        self._dead_controllers: dict[str, str] = {}
        # Each USB controller a rebind before an open did not bring back, which is not rebound before an open again.
        self._recover_failed: set[str] = set()
        # Whether this computer would not rebind a controller without a password, so none is rebound before an open.
        self._recovery_not_set_up = False
        # Where the restarts before an open run, apart from it, so one the kernel is slow to let go of holds it up no
        # longer than `AUTO_RESTART_WAIT_S`.
        self._restarter = ThreadPoolExecutor(thread_name_prefix="camera-restart")

    def hold(self) -> None:
        """Keeps the cameras open until `release`, opening none: `open` does."""
        with self._lock:
            self._holders += 1
            if self._linger is not None:
                self._linger.cancel()
                self._linger = None

    def release(self) -> None:
        """Lets go of a `hold`; the last to let go closes the cameras `LINGER_S` later, unless another holds them by
        then."""
        with self._lock:
            self._holders -= 1
            self._close_later()

    def hold_for_episode(self) -> tuple[dict[str, anvil.camera.Camera] | None, dict[str, str]]:
        """Holds the cameras open for an episode and hands over the ones open, which stay as they are until
        `release_episode`, and why each the workcell states that did not open did not, by name."""
        self.hold()
        self.open()
        with self._lock:
            self._recording = True
            return self.cameras, {name: reason for name, (_, reason) in self._unopened.items()}

    def release_episode(self) -> None:
        """Lets go of the episode's hold; a camera change saved while it read them applies now."""
        with self._lock:
            self._recording = False
        # The episode is over whether or not they open again, as when the sim is gone; the next open says why.
        with contextlib.suppress(anvil.Error):
            self.follow()
        self.release()

    def _close_later(self) -> None:
        """Closes the cameras `LINGER_S` from now, not when an earlier call said, unless someone holds them by then;
        holding the lock, so an earlier timer waiting on it finds itself replaced."""
        if self._linger is not None:
            self._linger.cancel()
            self._linger = None
        if self._holders > 0:
            return
        self._linger = threading.Timer(interval=LINGER_S, function=self._close_unheld)
        self._linger.daemon = True
        self._linger.start()

    def _close_unheld(self) -> None:
        with self._turnover:
            with self._lock:
                # A timer that fired as it was replaced waits here for the lock, and is no longer the one to close them.
                if threading.current_thread() is not self._linger or self._holders > 0:
                    return
                self._linger = None
                closing = [opened for opened, _ in self._opened.values()]
                self._opened, self._unopened, self._rates, self.cameras = {}, {}, {}, None
                self._dead_controllers = {}
            _close(closing=closing)

    def open(self) -> list[CameraStatus]:
        """Opens every camera the workcell states that is not open already, from its robot stood in the sim when the
        robot is in the sim, else the devices, each alone, one that will not left out, saying why: whether a run may go
        ahead without it is the readiness check's question, asked as the robot comes up. One that stopped delivering,
        or that the workcell now states otherwise, is opened again, and one it no longer states is closed, so asking
        again is how a camera plugged in late, or back in, is picked up. While an episode reads them, nothing changes.
        Opened with nobody holding them, they close `LINGER_S` later."""
        self._open()
        with self._lock:
            self._close_later()
        return self.status()

    def follow(self) -> None:
        """Opens the open cameras again from where they come from now, the sim's world or the devices, so none is left
        rendering a world being closed; none is opened while none is open."""
        if self.cameras is not None:
            self._open()

    def follow_world(self, robot: anvil.workcell.RobotConfig) -> None:
        """Stands `robot` in the sim's world as `Sim.follow` does, and the open cameras follow it into the new world,
        said to be opening from before the old one closes under them until they open in the new."""
        with self._turnover:
            if config.SIM_WORLD.stands(robot=robot):
                return
            with self._lock:
                if self._standing is not None:
                    self._opening |= {
                        name: camera_config
                        for name, (opened, camera_config) in self._opened.items()
                        if not _stopped(camera=opened[name])
                    }
            try:
                config.SIM_WORLD.follow(robot=robot)
            except anvil.Error:
                with self._lock:
                    self._opening = {}
                raise
        self.follow()

    def _open(self) -> None:
        """`open`. What goes is closed outside the lock, since one whose sim stopped answering takes as long to close as
        the sim takes to answer, and before what replaces it opens, since a device is free only once closed: the
        turnover lock keeps another open or close from coming between."""
        with self._turnover:
            try:
                self._turn_over()
            finally:
                with self._lock:
                    self._opening = {}

    def _turn_over(self) -> None:
        """`_open`, holding the turnover lock."""
        workcell, sim = self._workcell(), config.SIM_WORLD if self._in_sim() else None
        standing = None if sim is None else workcell.robot.to_json()
        wanted = {camera.name: camera for camera in workcell.cameras}
        with self._lock:
            if self._recording:
                return
            changed = [
                name
                for name, (_, camera_config) in self._opened.items()
                if wanted.get(name) != camera_config or standing != self._standing
            ]
            stopped = [
                name
                for name, (opened, _) in self._opened.items()
                if name not in changed and _stopped(camera=opened[name])
            ]
            # One that failed, here or as it was last opened, is said as it failed while it is tried again.
            self._opening |= {
                name: camera
                for name, camera in wanted.items()
                if name in changed or (name not in self._opened and name not in self._unopened)
            }
            going = changed + stopped
            # Out of what readers find before it is closed, so none takes a reader of a camera being closed.
            self.cameras = {name: camera for name, camera in (self.cameras or {}).items() if name not in going}
            closing: list[anvil.camera.Cameras | anvil.camera.Camera] = [self._opened.pop(name)[0] for name in going]
            for name in going:
                self._rates.pop(name, None)
            self._standing = standing
            opening = {camera.device for name, camera in wanted.items() if name not in self._opened}
            closing += [self._previews.pop(device) for device in opening & self._previews.keys()]
        _close(closing=closing)
        with self._lock:
            if not self._recording:
                self._open_missing(workcell=workcell, sim=sim, wanted=wanted)

    def _open_missing(
        self,
        workcell: anvil.workcell.WorkcellConfig,
        sim: Sim | None,
        wanted: dict[str, anvil.workcell.CameraConfig],
    ) -> None:
        """Opens each camera `wanted` that is not open, holding the lock."""
        missing = [camera for name, camera in wanted.items() if name not in self._opened]
        unopened: dict[str, tuple[anvil.workcell.CameraConfig, str]] = {}
        if missing:
            try:
                # Stood only for a camera to render it: a world takes most of a second to start.
                world = None if sim is None else sim.world(robot=workcell.robot)
            except anvil.Error as error:
                self._unopened = {
                    camera.name: (camera, f"the sim's world did not set up: {error}") for camera in missing
                }
                self.cameras = {name: opened[name] for name, (opened, _) in self._opened.items()}
                raise
            if world is None:
                self._recover_dead_controllers(cameras=missing)
            left_out = {} if world is not None else self._restart_fallen_back(cameras=missing)
            opening = [camera for camera in missing if camera.name not in left_out]
            # All at once: each waits for its first frame, about a second for a UVC camera.
            with ThreadPoolExecutor(max_workers=len(missing)) as pool:
                opened_alone = list(
                    pool.map(lambda camera: _open_alone(workcell=workcell, camera=camera, world=world), opening)
                )
            for camera, opened in [
                *zip(opening, opened_alone, strict=True),
                *((camera, left_out[camera.name]) for camera in missing if camera.name in left_out),
            ]:
                if isinstance(opened, str):
                    if camera.name not in self._failing:
                        logger.warning(
                            "the %s camera did not open; the others open without it, and it is tried again each time "
                            "the cameras are opened: %s",
                            camera.name,
                            opened,
                        )
                    self._failing.add(camera.name)
                    unopened[camera.name] = (camera, opened)
                    continue
                if camera.name in self._failing:
                    self._failing.discard(camera.name)
                    logger.info("the %s camera opened, after failing to", camera.name)
                self._opened[camera.name] = (opened, camera)
                self._rates[camera.name] = _Rate(camera=opened[camera.name])
        self._unopened = unopened
        self._dead_controllers = {name: pci for name, pci in self._dead_controllers.items() if name in unopened}
        self._opened = {name: self._opened[name] for name in wanted if name in self._opened}
        self.cameras = {name: opened[name] for name, (opened, _) in self._opened.items()}

    def _recover_dead_controllers(self, cameras: list[anvil.workcell.CameraConfig]) -> None:
        """Binds again, once, the USB controller behind each of `cameras` with nothing at its port that the kernel gave
        up as dead, unless the preferences say not to, a rebind of it failed before, or this computer is not set up to
        rebind one without a password, which is said once. Leaves in `_dead_controllers` each camera whose controller
        is still dead."""
        dead = {
            camera.name: (camera, controller.pci)
            for camera in cameras
            # The kernel log is read only for a camera with nothing at its port: one that is there has a controller.
            if camera.device and not Path(camera.device).exists()
            for controller in [anvil.camera.usb_controller(device=camera.device)]
            if controller.pci is not None
        }
        self._dead_controllers = {name: pci for name, (_, pci) in dead.items()}
        if not config.load_preferences().recover_usb_controllers:
            return
        # One controller under two cameras is bound once.
        for camera, pci in {pci: (camera, pci) for camera, pci in dead.values()}.values():
            if self._recovery_not_set_up or pci in self._recover_failed:
                continue
            try:
                self._recover(name=camera.name, device=camera.device, pci=pci, timeout_s=AUTO_RECOVER_TIMEOUT_S)
            except anvil.camera.NotSetUpError:
                self._recovery_not_set_up = True
                message = (
                    f"the USB controller behind the {camera.name} camera, {pci}, stopped responding, and this computer "
                    "is not set up to bring one back by itself, as anvil-web setup sets it up: Bring it back, on the "
                    "camera's card under Camera health, does, with your password"
                )
                self._hub.event(kind="fault", message=message, fields={"camera": camera.name, "controller": pci})
            except anvil.Error:
                continue  # said as a fault, and the open says what it finds of the camera

    def _recover(self, name: str | None, device: str, pci: str, timeout_s: float | None) -> None:
        """`anvil.camera.recover_usb_controller` of the controller `pci` behind `device`, the workcell's camera `name`
        on it, said once as an event; one it does not bring back is not rebound before an open again."""
        behind = (
            f"the USB controller behind the {name} camera, {pci}," if name is not None else f"the USB controller {pci}"
        )
        try:
            recovered = anvil.camera.recover_usb_controller(device=device, timeout_s=timeout_s)
        except anvil.camera.NotSetUpError:
            raise  # nothing was tried, which whoever asked says
        except anvil.Error as error:
            self._recover_failed.add(pci)
            self._hub.event(
                kind="fault",
                message=f"{behind} stopped responding and was not brought back: {error}",
                fields={"controller": pci},
            )
            raise
        self._recovered(behind=behind, pci=pci, camera_back=recovered.camera_back)

    def _recovered(self, behind: str, pci: str, camera_back: bool) -> None:
        """Says once, as an event, that the controller `pci` was brought back."""
        self._recover_failed.discard(pci)
        self._dead_controllers = {name: dead for name, dead in self._dead_controllers.items() if dead != pci}
        back = "" if camera_back else "; nothing is at its port yet, so plug the camera back in"
        self._hub.event(kind="camera", message=f"{behind} stopped responding and was brought back{back}")

    def recover_usb_controller(self, device: str, password: str | None) -> None:
        """Brings back the USB controller behind `device` that the kernel gave up as dead, as
        `anvil.camera.recover_usb_controller` does, then opens the cameras again. On a computer not set up to do that
        without a password the SDK's rebind helper is run as root through sudo, given `password`, the user's, on the
        controller the kernel log says died. Refused while an episode
        records, and for a controller that has not died; whether the preferences bring one back before the cameras
        open, and whether that failed, are no part of it."""
        try:
            with self._turnover:
                with self._lock:
                    if self._recording:
                        message = f"an episode is recording; stop it, then bring the USB controller for {device} back"
                        raise ApiError(status_code=409, code="in_use", message=message)
                    name = next((name for name, (camera, _) in self._unopened.items() if camera.device == device), None)
                controller = anvil.camera.usb_controller(device=device)
                if controller.pci is None:
                    why = "answers" if controller.why is None else f"could not be checked ({controller.why})"
                    message = f"the USB controller for {device} {why}, so it was left as it is"
                    raise ApiError(status_code=409, code="not_dead", message=message)
                try:
                    self._recover(name=name, device=device, pci=controller.pci, timeout_s=None)
                except anvil.camera.NotSetUpError:
                    host.rebind_usb_controller(pci=controller.pci, password=password)
                    camera_back = self._back_after_rebind(device=device, pci=controller.pci)
                    self._recovered(
                        behind=f"the USB controller {controller.pci}", pci=controller.pci, camera_back=camera_back
                    )
        finally:
            self.follow()

    def _back_after_rebind(self, device: str, pci: str) -> bool:
        """Waits `ROOT_REBIND_BACK_TIMEOUT_S` at most for the kernel log to show the controller `pci`, just bound again
        as root, registered, which an open reads too, then for the camera to be back at `device`: whether it is.
        Refused, and said as a fault, where the controller does not register."""
        deadline_s = time.monotonic() + ROOT_REBIND_BACK_TIMEOUT_S
        while anvil.camera.usb_controller(device=device).pci is not None:
            if time.monotonic() >= deadline_s:
                self._recover_failed.add(pci)
                message = (
                    f"the USB controller {pci} was bound again and the kernel log did not show it registered within "
                    f"{ROOT_REBIND_BACK_TIMEOUT_S:.0f} s: restart the computer to bring it back"
                )
                self._hub.event(kind="fault", message=message, fields={"controller": pci})
                raise ApiError(status_code=500, code="command_failed", message=message)
            time.sleep(BACK_POLL_S)
        while not Path(device).exists() and time.monotonic() < deadline_s:
            time.sleep(BACK_POLL_S)
        return Path(device).exists()

    def _restart_fallen_back(self, cameras: list[anvil.workcell.CameraConfig]) -> dict[str, str]:
        """Restarts each of `cameras` that came up at USB 2 though it links at USB 3, once, all at once, unless the
        preferences say not to or that was given up on, and waits `AUTO_RESTART_WAIT_S` at most for all of them. Why
        each to be left out of this open is, by name: one not back in time, which gives up on restarting any camera for
        the rest of this run of the app. A camera that only links at USB 2 is never restarted."""
        if self._restarts_given_up is not None:
            return {}
        due = {
            camera.name: camera
            for camera in cameras
            if camera.device not in self._relink_failed | self._relinking and _fell_back(device=camera.device)
        }
        # One device under two names is restarted once.
        due = {camera.device: camera for camera in due.values()}
        if not due or not config.load_preferences().restart_usb2_cameras:
            return {}
        self._relinking |= due.keys()
        restarting: dict[Future[bool], anvil.workcell.CameraConfig] = {
            self._restarter.submit(self._restart_before_open, camera=camera): camera for camera in due.values()
        }
        done, late = wait(restarting, timeout=AUTO_RESTART_WAIT_S)
        lost = [restarting[future] for future in late] + [restarting[future] for future in done if not future.result()]
        return {camera.name: self._give_up_restarts(camera=camera) for camera in lost}

    def _restart_before_open(self, camera: anvil.workcell.CameraConfig) -> bool:
        """Restarts `camera` once, as `_restart_fallen_back` does, saying how it went as an event; `False` for one not
        back in time."""
        try:
            self._relink(
                name=camera.name,
                device=camera.device,
                max_restarts=1,
                back_timeout_s=AUTO_RESTART_BACK_TIMEOUT_S,
            )
        except anvil.TimedOutError:
            return False
        except anvil.Error:
            return True  # said as an event, and the open says what it finds of the camera
        finally:
            self._relinking.discard(camera.device)
        return True

    def _give_up_restarts(self, camera: anvil.workcell.CameraConfig) -> str:
        """Gives up restarting cameras before they open, for the rest of this run of the app, as `camera` was not back
        in time, saying so once as a fault; why `camera` is left out of this open."""
        reason = (
            "came up at USB 2, was restarted to bring it to USB 3, and was not back within "
            f"{AUTO_RESTART_WAIT_S:.0f} s: unplug it and plug it back in"
        )
        if self._restarts_given_up is None:
            self._restarts_given_up = reason
            message = (
                f"the {camera.name} camera {reason}. No other camera found at USB 2 is restarted before it opens until "
                "anvil-web is restarted; Restart it on Settings > Cameras still restarts one"
            )
            self._hub.event(kind="fault", message=message, fields={"camera": camera.name, "device": camera.device})
        return f"the {camera.name} camera {reason}"

    def relink(self, device: str) -> anvil.camera.Relink:
        """Restarts the camera at `device` until it is at USB 3, as `anvil.camera.relink` does, with its own limits,
        which is the point of the call: a preview of it and the workcell's camera on it are closed first, and that
        camera opened again after. Refused while an episode records, or a restart of it is under way; whether the
        preferences restart cameras before they open, and whether that was given up on, are no part of it."""
        try:
            with self._turnover:
                with self._lock:
                    if self._recording:
                        message = f"an episode is recording; stop it, then restart {device}"
                        raise ApiError(status_code=409, code="in_use", message=message)
                    if device in self._relinking:
                        message = f"{device} is being restarted already; look again once it is back"
                        raise ApiError(status_code=409, code="busy", message=message)
                    going = [name for name, (_, config) in self._opened.items() if config.device == device]
                    self.cameras = {name: camera for name, camera in (self.cameras or {}).items() if name not in going}
                    closing: list[anvil.camera.Cameras | anvil.camera.Camera] = [
                        self._opened.pop(name)[0] for name in going
                    ]
                    for name in going:
                        self._rates.pop(name, None)
                    if device in self._previews:
                        closing.append(self._previews.pop(device))
                    self._relinking.add(device)
                try:
                    _close(closing=closing)
                    return self._relink(name=going[0] if going else None, device=device)
                finally:
                    self._relinking.discard(device)
        finally:
            self.follow()

    def _relink(
        self, name: str | None, device: str, max_restarts: int | None = None, back_timeout_s: float | None = None
    ) -> anvil.camera.Relink:
        """`anvil.camera.relink` of `device` with these limits, said once as an event, the workcell's camera `name` on
        it; one that does not come back at USB 3 is not restarted again before it opens."""
        called = f"the {name} camera" if name is not None else device
        try:
            relinked = anvil.camera.relink(device=device, max_restarts=max_restarts, back_timeout_s=back_timeout_s)
        except anvil.TimedOutError:
            self._relink_failed.add(device)
            raise  # a camera lost to a restart, which whoever asked says
        except anvil.Error as error:
            self._relink_failed.add(device)
            self._hub.event(kind="camera", message=f"{called} came up at USB 2 and could not be restarted: {error}")
            raise
        if relinked.restarts == 0:
            return relinked
        times = "once" if relinked.restarts == 1 else f"{relinked.restarts} times"
        if relinked.usb_link == anvil.camera.UsbLink.USB3:
            self._relink_failed.discard(device)
            self._hub.event(kind="camera", message=f"{called} came up at USB 2; restarted {times}, it is at USB 3 now")
        else:
            self._relink_failed.add(device)
            message = (
                f"{called} came up at USB 2 and came back at USB 2 each of the {times} it was restarted: unplug it and "
                "plug it back in, firmly, or try another cable or port"
            )
            self._hub.event(kind="camera", message=message)
        return relinked

    def status(self) -> list[CameraStatus]:
        """Every camera the last open was asked for: each open one, delivering or with why it stopped, each that did
        not open, with why, and each being opened that had not failed."""
        # Read first: one that finishes opening meanwhile is said as opening once more, never as missing.
        opening = dict(self._opening)
        statuses = [
            _status(name=name, camera=opened[name], camera_config=camera_config, rate=self._rates.get(name))
            for name, (opened, camera_config) in dict(self._opened).items()
            if name not in opening
        ]
        statuses += [
            _unopened_status(
                camera_config=camera_config, error=reason, opening=False, dead=self._dead_controllers.get(name)
            )
            for name, (camera_config, reason) in dict(self._unopened).items()
            if name not in opening
        ]
        statuses += [
            _unopened_status(camera_config=camera_config, error=None, opening=True, dead=None)
            for camera_config in opening.values()
        ]
        return statuses

    def opening(self, name: str) -> bool:
        """Whether the camera `name` is being opened, new, changed or following the sim's world into another, rather
        than failed: one read as it is closed for that is read again once it opens."""
        return name in self._opening

    def counts(self) -> dict[str, anvil.camera.FrameCounts]:
        """What each open camera that still delivers has delivered and dropped since it opened."""
        counted = {}
        for name, (opened, _) in dict(self._opened).items():
            try:
                camera = opened[name]
                if camera.error() is None:
                    counted[name] = camera.counts()
            except RuntimeError:  # closed as it is read, by an open or a close on another thread
                continue
        return counted

    def frame(self, name: str) -> bytes:
        """The camera `name`'s next frame, as its JPEG, opening it when it is not open or has stopped. Its newest is
        taken while no older than `FRAME_TIMEOUT_S`, else the next it sends."""
        self.hold()
        try:
            if _stopped(camera=(self.cameras or {}).get(name)):
                self.open()
            with self.camera(name=name).reader() as reader:
                frame = reader.frame(timeout_s=FRAME_TIMEOUT_S)
                now_ns = anvil.control.monotonic_ns()
                if frame is not None and now_ns - frame.stamps.published_ns > FRAME_TIMEOUT_S * 1e9:
                    frame = reader.frame(timeout_s=FRAME_TIMEOUT_S)
        finally:
            self.release()
        if frame is None:
            message = f"the {name} camera sent no frame in {FRAME_TIMEOUT_S} s"
            raise ApiError(status_code=504, code="no_frame", message=message)
        return frame.jpeg

    def device_frame(self, device: str) -> bytes:
        """One JPEG of what `device` sees, read as `device_reader` reads it."""
        with self.device_reader(device=device) as reader:
            frame = reader.frame(timeout_s=PREVIEW_TIMEOUT_S)
        if frame is None:
            message = f"{device} sent no frame in {PREVIEW_TIMEOUT_S} s"
            raise ApiError(status_code=504, code="no_frame", message=message)
        return frame.jpeg

    @contextlib.contextmanager
    def device_reader(self, device: str) -> Iterator[anvil.camera.FrameReader]:
        """A reader of what `device` sees, so a camera can be told apart before it is named: through the workcell's
        camera on it while that is open, held open meanwhile, else the device opened at its smallest mode for as long
        as it is read, or until the workcell's camera on it opens and takes it over, which ends the reader."""
        self.hold()
        try:
            for name, (opened, camera_config) in dict(self._opened).items():
                # One that stopped is no longer reading the device, which may be back and streaming.
                if camera_config.device == device and opened[name].error() is None:
                    with opened[name].reader() as reader:
                        yield reader
                    return
            offered = anvil.camera.modes(device=device)
            if not offered:
                message = f"{device} offers no mode, so it cannot be previewed"
                raise ApiError(status_code=422, code="no_mode", message=message)
            smallest = min(offered, key=lambda mode: mode.width_px * mode.height_px)
            with anvil.camera.Camera(device=device, mode=smallest) as camera:
                with self._lock:
                    self._previews[device] = camera
                try:
                    with camera.reader() as reader:
                        yield reader
                finally:
                    with self._lock:
                        if self._previews.get(device) is camera:
                            del self._previews[device]
        finally:
            self.release()

    def camera(self, name: str) -> anvil.camera.Camera:
        """The open camera `name`; refused naming the open ones when it is not one of them."""
        cameras = self.cameras
        if cameras is None:
            raise ApiError(status_code=409, code="no_cameras", message="no cameras are open; open them first")
        if name not in cameras:
            if (unopened := self._unopened.get(name)) is not None:
                message = f"the {name} camera did not open: {unopened[1]}"
                raise ApiError(status_code=503, code="camera_not_open", message=message)
            message = f"no {name} camera is open; the open ones are {', '.join(cameras) or 'none'}"
            raise ApiError(status_code=404, code="not_found", message=message)
        return cameras[name]


def _close(closing: list[anvil.camera.Cameras | anvil.camera.Camera]) -> None:
    for cameras in closing:
        cameras.close()


def _stopped(camera: anvil.camera.Camera | None) -> bool:
    """Whether `camera` is none, or has stopped or been closed, as one is on another thread as it is read."""
    try:
        return camera is None or camera.error() is not None
    except RuntimeError:
        return True


def _open_alone(
    workcell: anvil.workcell.WorkcellConfig, camera: anvil.workcell.CameraConfig, world: anvil.sim.World | None
) -> anvil.camera.Cameras | str:
    """`camera` opened on its own, or why it did not open, so one that will not leaves the others open."""
    alone = anvil.workcell.WorkcellConfig.from_json(wire=workcell.to_json())
    alone.cameras = [camera]
    try:
        return anvil.camera.Cameras(workcell=alone, world=world)
    except (RuntimeError, ValueError) as error:
        return str(error)


def _unopened_status(
    camera_config: anvil.workcell.CameraConfig, error: str | None, opening: bool, dead: str | None
) -> CameraStatus:
    """The status of a camera not open, from what the workcell states of it, `dead` the USB controller behind its port
    where the open found that dead."""
    return CameraStatus(
        name=camera_config.name,
        role=camera_config.role,
        link=camera_config.link,
        device=camera_config.device,
        serial=None,
        width_px=camera_config.mode.width_px,
        height_px=camera_config.mode.height_px,
        fps=camera_config.mode.fps,
        lens=camera_config.lens,
        achieved_fps=None,
        frames=0,
        frames_dropped=0,
        opening=opening,
        error=error,
        usb_link=_usb_link(device=camera_config.device),
        dead_usb_controller=dead,
    )


def _fell_back(device: str) -> bool:
    """Whether the camera at `device` came up at USB 2 though it links at USB 3; never for a natively USB 2 one."""
    return bool(device) and anvil.camera.usb_link(device=device) == anvil.camera.UsbLink.USB2_FALLBACK


def _usb_link(device: str | None) -> anvil.camera.UsbLink:
    """The USB link the camera at `device` came up at, read as it is asked for; unknown for a sim camera's none."""
    return anvil.camera.usb_link(device=device) if device else anvil.camera.UsbLink.UNKNOWN


def _status(
    name: str, camera: anvil.camera.Camera, camera_config: anvil.workcell.CameraConfig, rate: "_Rate | None"
) -> CameraStatus:
    """An open camera's status; one closed as it is read, by an open or a close on another thread, says so."""
    try:
        error, achieved_fps, serial = camera.error(), None if rate is None else rate.fps(), camera.serial
    except RuntimeError as closed:
        error, achieved_fps, serial = str(closed), None, None
    return CameraStatus(
        name=name,
        role=camera_config.role,
        link=camera_config.link,
        device=camera.device,
        serial=serial,
        width_px=camera.mode.width_px,
        height_px=camera.mode.height_px,
        fps=camera.mode.fps,
        lens=camera_config.lens,
        achieved_fps=achieved_fps,
        frames=0 if rate is None else rate.frames,
        frames_dropped=0 if rate is None else rate.dropped,
        opening=False,
        error=error,
        usb_link=_usb_link(device=camera.device),
        dead_usb_controller=None,
    )


class _Rate:
    """One open camera's achieved rate, from the frames it has counted: over the last `RATE_WINDOW_NS`, or since it
    opened if that is shorter. Read when asked, so nothing reads every frame to count it."""

    def __init__(self, camera: anvil.camera.Camera) -> None:
        self._camera = camera
        self._lock = threading.Lock()
        # (when, frames delivered by then): the oldest at or before the window's start, then every reading since.
        self._readings: deque[tuple[int, int]] = deque([(time.monotonic_ns(), camera.counts().frames)])
        self.frames = 0
        self.dropped = 0

    def fps(self) -> float | None:
        """Frames a second; `None` until the camera has delivered a frame since it opened or the window has passed."""
        counts = self._camera.counts()
        now_ns = time.monotonic_ns()
        with self._lock:
            self.frames = counts.frames
            self.dropped = counts.dropped
            self._readings.append((now_ns, counts.frames))
            while len(self._readings) > 1 and self._readings[1][0] <= now_ns - RATE_WINDOW_NS:
                self._readings.popleft()
            since_ns, frames = self._readings[0]
        # No time since is no rate: Python's clock on Windows can read the same for a tick of 16 ms.
        if now_ns == since_ns or (counts.frames == frames and now_ns - since_ns < RATE_WINDOW_NS):
            return None
        return (counts.frames - frames) * 1e9 / (now_ns - since_ns)
