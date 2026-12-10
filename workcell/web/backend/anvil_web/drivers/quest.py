"""The Quest driver: the headset through `ee_pose`, polled on a thread of its own at the command rate.

The headset's manager provisions it over adb on its own thread and nothing waits on it, so the headset may be plugged
in before or after the attach. Every poll's command goes out, driving or not: the one a clutch closes on reseeds IK,
and the one it opens on holds the arm where it is. Paused, while a motion or a policy has the arms, it goes on reading
the headset, so its buttons still work, and sends nothing.
"""

import contextlib
import json
import logging
import queue
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated, Any

import anvil.apps
import anvil.control
import anvil.recorder
import anvil.workcell
from pydantic import Field

from anvil_web import config
from anvil_web.headset import Headset
from anvil_web.models import LAX, Driving, RequestBody, RobotStatus
from anvil_web.recorder import Recording

NAME = "quest"
TITLE = "Meta Quest headset"
CONTROLLER = anvil.control.EePoseController

# What the headset's buttons ask the backend to do rather than doing it themselves.
REQUESTED = (
    "rehome",
    "record_start",
    "record_stop",
    "toggle_recording",
    "mark_success",
    "mark_failure",
    "annotate",
    "switch_profile",
    "controller_on",
    "controller_off",
    "toggle_controller",
    "take_arms",
    "hand_back",
    "take_over",
)
# Where an episode keeps the headset's raw input, each frame as the app read it.
INPUT_TOPIC = "/quest/input"
# The modes the app's own buttons switch, as the configuration's wire names them, each said on the page as it changes.
MODES = ("motion_frame", "position_scale", "velocity_ff", "rigid", "axis_locks")

logger = logging.getLogger(__name__)

type GripChange = Callable[[Driving, anvil.control.Snapshot], bool]
type GripSession = Callable[[Quest], AbstractContextManager[GripChange | None]]

# Which controllers may drive, for every attach until the backend stops; each starts enabled. Not a preference: one
# kept disabled would start the next session with a controller that does nothing.
_enabled = dict.fromkeys(anvil.apps.QuestHand, True)


class Options(RequestBody):
    """`gripper` reads a controller's motion along the gripper's own axes; `world` reads the headset stage's axes as
    the robot's world axes, forward being where the left controller points when it starts. Left out, the frame is the
    configuration's: the one last set through `PATCH /quest/config`, else the shipped one."""

    motion_frame: Annotated[anvil.apps.QuestMotionFrame, LAX] | None = None
    command_hz: float = Field(default=90.0, ge=config.MIN_COMMAND_HZ, le=1000.0)


def fits(workcell: anvil.workcell.WorkcellConfig) -> list[str]:
    """A leader has no gripper for a hand to drive, so the headset drives a workcell of followers only."""
    return [
        f"{arm.name} is a leader arm; the headset drives followers only"
        for arm in workcell.robot.arms_where(role=anvil.workcell.Role.LEADER)
    ]


def preconditions(robot_status: RobotStatus) -> list[str]:
    return [] if robot_status.homed else ["the robot is not homed; POST /robot/home first"]


class Quest:
    """The headset driving the arms. One lock is taken by every pass and by every call that reaches the app, so a
    route's edit lands between two polls and `pause` returns with no command in flight. A route holds the driver it
    read, which may be detached by the time it calls; each call then answers as if none were attached."""

    def __init__(  # noqa: PLR0913, PLR0917  as attach
        self,
        runtime: anvil.control.Runtime,
        robot_config: anvil.workcell.RobotConfig,
        options: Options,
        requests: queue.SimpleQueue,
        headset: Headset,
        recording: Recording,
    ) -> None:
        self._runtime = runtime
        self._requests = requests
        self._recording = recording
        recording.declare(channel=anvil.recorder.Channel(topic=INPUT_TOPIC, message_encoding="json"))
        # Whether an episode was recording at the last poll: each start and stop, from the page or a button, is cued.
        self._was_recording = recording.recording
        # The headset's stamp on the last frame logged, so a frame polled twice is logged once.
        self._logged_us: int | None = None
        self._period_s = 1.0 / options.command_hz
        self._headsets = headset
        self._family = robot_config.arms[0].description.family
        quest_config = configured(family=self._family)
        if options.motion_frame is not None:
            quest_config.motion_frame = options.motion_frame
        # Seeded with what the loop is commanding, so the first command changes nothing.
        q_commanded = runtime.latest().q_commanded
        self._headset = headset.acquire()
        try:
            self._app = anvil.apps.QuestTeleop(config=quest_config, robot=robot_config, q=q_commanded)
        except BaseException:
            del self._headset
            headset.release()
            raise
        for hand, enabled in _enabled.items():
            self._app.set_enabled(hand=hand, enabled=enabled)
        # The modes as last said, so a button's change is told from the configuration rather than from its name.
        self._modes = _modes(quest_config=self._app.config)
        self.kind = CONTROLLER
        runtime.activate(controller=runtime.controller(kind=CONTROLLER))
        self._arm_names = [arm.name for arm in robot_config.arms]
        self._lock = threading.Lock()
        self._detached = False
        self._paused = False
        self._grip_session: GripSession | None = None
        self._grip_takeover_active = False
        self._grip_frame: int | None = None
        self._recentered = False
        self._last: anvil.apps.QuestAppOutput | None = None
        self._error: str | None = None
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="quest", daemon=True)
        self._thread.start()

    def detach(self) -> None:
        self._stopped.set()
        self._thread.join()
        # The listener and the headset's manager go now, so a dev script can take the headset, unless a page watches it.
        with self._lock:
            self._detached = True
            del self._app, self._headset
        self._headsets.release()

    def pause(self) -> None:
        with self._lock:
            self._paused = True
            self._grip_session = None
            self._grip_takeover_active = False

    def pause_for_policy(self, grip_session: GripSession) -> None:
        with self._lock:
            self._paused = True
            self._grip_takeover_active = False
            # A grip held through manual handback must open before it can clutch again.
            self._app.reset()
            self._grip_frame = None if self._last is None else self._last.headset_us
            self._grip_session = grip_session

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def reset(self) -> None:
        """Latches every arm until the operator re-clutches, since the arms were moved under the app."""
        with self._lock:
            if not self._detached:
                self._app.reset()
                self._grip_session = None
                self._grip_takeover_active = False

    def status(self) -> dict[str, Any] | None:
        """`None` once detached."""
        with self._lock:
            if self._detached:
                return None
            headset, batteries, ready = self._headset.status(), self._headset.batteries(), self._headset.ready()
            about = self._headset.about()
            app_output = self._last
        arms: list[dict[str, Any]] = [{"name": name, "state": None, "hand": None} for name in self._arm_names]
        if app_output is not None:
            arms = [
                {"name": name, "state": state, "hand": hand}
                for name, state, hand in zip(self._arm_names, app_output.states, app_output.drivers, strict=True)
            ]
        return {
            "headset": headset,
            "batteries": batteries,
            "about": about,
            "left_tracked": None if app_output is None else app_output.left_tracked,
            "right_tracked": None if app_output is None else app_output.right_tracked,
            "ready": ready,
            "connected": app_output is not None and app_output.connected,
            "frame_hz": None if app_output is None else app_output.frame_hz,
            "protocol": None if app_output is None else app_output.protocol,
            "operator": None if app_output is None else _operator(app_output=app_output),
            "arms": arms,
            "paused": self._paused,
            "error": self._error,
        }

    def config_json(self) -> str | None:
        """`None` once detached."""
        with self._lock:
            return None if self._detached else self._app.config.to_json()

    def set_config(self, quest_config: anvil.apps.QuestConfig) -> bool:
        """Takes the configuration from the next poll; keeping it for the next attach is the caller's. `False`, taking
        nothing, once detached."""
        with self._lock:
            if self._detached:
                return False
            self._set_config(quest_config=quest_config)
        return True

    def play(self, cue: anvil.apps.QuestCue, hand: anvil.apps.QuestHand | None = None) -> bool:
        """Plays `cue` on `hand`'s controller, or on both for `None`; raises when no headset that takes commands is
        connected. `False`, playing nothing, once detached."""
        with self._lock:
            if self._detached:
                return False
            self._app.play(cue=cue, hand=hand)
            return True

    def set_enabled(self, hand: anvil.apps.QuestHand, enabled: bool) -> None:
        with self._lock:
            if not self._detached:
                self._app.set_enabled(hand=hand, enabled=enabled)

    def _set_config(self, quest_config: anvil.apps.QuestConfig) -> None:
        """Takes `quest_config`, called holding the lock. A frame newly world is recentered on the next poll."""
        was = self._app.config.motion_frame
        self._app.config = quest_config
        self._modes = _modes(quest_config=self._app.config)
        if quest_config.motion_frame != was:
            self._recentered = False

    def _say_changes(self, fired: list[anvil.apps.QuestFired]) -> None:
        """Asks the backend to say each mode the buttons just `fired` changed, as the configuration reads, whichever
        actions they were bound to."""
        if not fired:
            return
        modes = _modes(quest_config=self._app.config)
        for message in _changes(before=self._modes, after=modes, arm_names=self._arm_names):
            self._requests.put(f"say:{message}")
        self._modes = modes

    def _run(self) -> None:
        """Polls at the command rate. The deadline advances by the period, not from now, so a late pass is caught up
        rather than compounded."""
        deadline_s = time.perf_counter()
        try:
            while not self._stopped.is_set():
                with self._lock:
                    if self._grip_session is None:
                        self._poll()
                    else:
                        # Don't consume a clutch-in while a route has the transition lock. Its first command
                        # and IK reseed must go out together if the hand takes the arms.
                        with self._grip_session(self) as change:
                            if change is not None:
                                self._poll(change=change)
                deadline_s += self._period_s
                now_s = time.perf_counter()
                if now_s < deadline_s:
                    self._stopped.wait(timeout=deadline_s - now_s)
                else:
                    deadline_s = now_s
        except anvil.control.HwFaultError as error:
            # A hw fault surfaces here first; the robot's status reports it, and this says why the headset stopped.
            logger.warning("the %s driver stopped: the hw interface failed: %s", NAME, error)
            self._error = str(error)
        except Exception as error:
            logger.exception("the %s driver stopped", NAME)
            self._error = str(error)

    def _poll(self, change: GripChange | None = None) -> None:
        snapshot = self._runtime.latest()
        app_output = self._app.poll(q=snapshot.q, q_commanded=snapshot.q_commanded)
        self._last = app_output
        frame = app_output.frame()
        if frame is not None and frame["headset_us"] != self._logged_us:
            self._logged_us = frame["headset_us"]
            self._recording.log(topic=INPUT_TOPIC, message=json.dumps(frame).encode())
        # World frame only: forward is where the left controller points, taken once before any press of the button
        # bound to it.
        if self._app.config.motion_frame == anvil.apps.QuestMotionFrame.WORLD and not self._recentered:
            with contextlib.suppress(ValueError):
                self._app.recenter(hand=anvil.apps.QuestHand.LEFT)
                self._recentered = True
        self._send(output=app_output, snapshot=snapshot, change=change)
        if self._recording.recording != self._was_recording:
            self._was_recording = not self._was_recording
            with contextlib.suppress(ValueError):
                recording = self._was_recording
                self._app.play(
                    cue=anvil.apps.QuestCue.RECORDING_START if recording else anvil.apps.QuestCue.RECORDING_STOP
                )
        # The app has already done what the other buttons ask, and says here when it could not.
        for fired in app_output.fired:
            if fired.refused:
                logger.info(
                    "the operator pressed the headset's %s button, which was refused: %s", fired.action, fired.refused
                )
            elif fired.action.name in REQUESTED:
                # With what it carries as the binding table writes it, a profile's number or an outcome:
                # switch_profile:3, record_stop:success.
                bound = isinstance(fired.action, anvil.apps.QuestBoundAction)
                self._requests.put(f"{fired.action.name}:{fired.action.argument}" if bound else fired.action.name)
            else:
                logger.info("the operator pressed the headset's %s button", fired.action)
        self._say_changes(fired=app_output.fired)
        if change is None and self._headset.take_reset():
            self._app.reset()

    def _send(
        self, output: anvil.apps.QuestAppOutput, snapshot: anvil.control.Snapshot, change: GripChange | None
    ) -> None:
        if change is not None:
            if self._headset.take_reset():
                self._app.reset()
                # A reconnect has no release edge. Leave the arms with their current owner.
                if self._grip_takeover_active:
                    self._grip_takeover_active = False
                    self._grip_session = None
                return
            self._grip_change(output=output, snapshot=snapshot, change=change)
        if not self._paused:
            self._runtime.send_command(command=output.command)

    def _grip_change(
        self, output: anvil.apps.QuestAppOutput, snapshot: anvil.control.Snapshot, change: GripChange
    ) -> None:
        if not output.connected or output.headset_us is None or output.headset_us == self._grip_frame:
            return
        self._grip_frame = output.headset_us
        grips = {
            anvil.apps.QuestHand.LEFT: (output.left_tracked, output.left_grip),
            anvil.apps.QuestHand.RIGHT: (output.right_tracked, output.right_grip),
        }
        enabled_grips = {hand: value for hand, value in grips.items() if self._app.enabled(hand=hand)}
        if self._paused:
            # A native clutch-in uses this poll's measured q for its anchor and asks IK to reseed. Keep this
            # exact command, including its reseed, rather than resetting the app and requiring a second squeeze.
            threshold = self._app.config.engage_above
            pressed = {
                hand
                for hand, (tracked, grip) in enabled_grips.items()
                if tracked and grip is not None and grip > threshold
            }
            clutched = any(
                hand in pressed and target.reseed_ik
                for hand, target in zip(output.drivers, output.command.arms, strict=True)
            )
            if clutched:
                if change(Driving.TELEOP, snapshot):
                    self._paused = False
                    self._grip_takeover_active = True
                else:
                    self._app.reset()
        elif self._grip_takeover_active:
            release = self._app.config.disengage_below
            if all(tracked and grip is not None and grip < release for tracked, grip in enabled_grips.values()):
                if change(Driving.POLICY, snapshot):
                    # The native clutches already opened, so a new squeeze can engage without a reset.
                    self._paused = True
                else:
                    # A safety refusal ends the automatic release path. The operator can still hand back manually.
                    self._grip_session = None
                self._grip_takeover_active = False


def enabled() -> dict[anvil.apps.QuestHand, bool]:
    """Which controllers may drive, at this attach or the next."""
    return dict(_enabled)


def set_enabled(hand: anvil.apps.QuestHand, enabled: bool, driver: Quest | None) -> None:
    """Lets `hand`'s controller drive, or stops it, for every attach until the backend stops, and at once on `driver`,
    the attached one."""
    _enabled[hand] = enabled
    if driver is not None:
        driver.set_enabled(hand=hand, enabled=enabled)


def configured(family: str) -> anvil.apps.QuestConfig:
    """The configuration the driver attaches with to an arm of `family`: the one last edited for it, else the shipped
    one. A binding kept by a build whose action this one does not know leaves its button unbound. One kept from a build
    that no longer reads it is read again with the shipped haptics, which change shape most often, and failing that
    passed over for the shipped one, saying why."""
    kept = config.load_preferences().quest_configs.get(family)
    if kept is None:
        return anvil.apps.QuestConfig.shipped(family=family)
    shipped = json.loads(anvil.apps.QuestConfig.shipped(family=family).to_json())
    unhaptic = {name: value for name, value in kept.items() if name != "haptics"}
    for wire in ({**shipped, **kept}, {**shipped, **unhaptic}):
        try:
            return anvil.apps.QuestConfig.from_saved(wire=json.dumps(wire))
        except (ValueError, TypeError) as error:
            logger.warning("the %s Quest configuration kept in the preferences does not read (%s)", family, error)
    return anvil.apps.QuestConfig.shipped(family=family)


def kept(preferences: config.Preferences, family: str, quest_config: anvil.apps.QuestConfig) -> config.Preferences:
    """`preferences` keeping `quest_config` as the one the driver attaches with to an arm of `family`. A binding kept by
    a build whose action this one does not know stays kept for that build, unless `quest_config` binds its button."""
    shipped = json.loads(anvil.apps.QuestConfig.shipped(family=family).to_json())
    written = json.loads(quest_config.to_json())
    unread = _unread(shipped=shipped, kept=preferences.quest_configs.get(family, {}))
    wire = written | {table: names | written[table] for table, names in unread.items()}
    differing = config.differences(shipped=shipped, kept=wire)
    return preferences.model_copy(update={"quest_configs": {**preferences.quest_configs, family: differing}})


def _unread(shipped: dict[str, Any], kept: dict[str, Any]) -> dict[str, dict[str, str]]:
    """Of the binding tables `kept` holds, the bindings this release cannot read, which `configured` leaves unbound."""
    tables = {table: kept[table] for table in ("bindings", "holds") if table in kept}
    try:
        read = json.loads(anvil.apps.QuestConfig.from_saved(wire=json.dumps(shipped | tables)).to_json())
    except (ValueError, TypeError):
        # None of it reads, which `configured` has said; there is no telling the bindings apart.
        return {}
    return {
        table: {button: name for button, name in names.items() if button not in read[table]}
        for table, names in tables.items()
    }


def attach(  # noqa: PLR0913, PLR0917  every driver is attached with the same parts
    runtime: anvil.control.Runtime,
    robot_config: anvil.workcell.RobotConfig,
    options: Options,
    requests: queue.SimpleQueue,
    headset: Headset,
    recording: Recording,
) -> Quest:
    return Quest(
        runtime=runtime,
        robot_config=robot_config,
        options=options,
        requests=requests,
        headset=headset,
        recording=recording,
    )


def _modes(quest_config: anvil.apps.QuestConfig) -> dict[str, Any]:
    wire = json.loads(quest_config.to_json())
    return {name: wire[name] for name in MODES}


def _changes(before: dict[str, Any], after: dict[str, Any], arm_names: list[str]) -> list[str]:
    """What changed between two reads of the modes, a line each, as the page says it."""
    said = []
    if after["motion_frame"] != before["motion_frame"]:
        said.append(f"the motion frame is now {after['motion_frame']}")
    if after["position_scale"] != before["position_scale"]:
        said.append(f"the reach scale is now {after['position_scale']:g}")
    if after["velocity_ff"] != before["velocity_ff"]:
        said.append(f"velocity feed-forward is now {'on' if after['velocity_ff'] else 'off'}")
    if after["rigid"] != before["rigid"]:
        said.append("the arms are now rigid" if after["rigid"] else "the arms are no longer rigid")
    for arm, was, lock in zip(arm_names, before["axis_locks"], after["axis_locks"], strict=False):
        if lock != was:
            said.append(f"axis lock is now {'off' if lock is None else 'on'} for the {arm} arm")
    return said


def _operator(app_output: anvil.apps.QuestAppOutput) -> dict[str, Any] | None:
    """Where the headset and each controller stand in the headset's stage frame and whether each is tracked, as the
    recorded frame has them, for the page to draw the operator by; `None` until the first frame."""
    frame = app_output.frame()
    if frame is None:
        return None
    return {
        "head": frame["head"],
        **{hand: {"pose": frame[hand]["pose"], "tracked": frame[hand]["tracked"]} for hand in ("left", "right")},
    }
