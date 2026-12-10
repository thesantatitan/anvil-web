"""The keyboard and mouse driver: a page's keys, clicks and on-screen sliders through `ee_pose`, polled on a thread of
its own.

The page says which keys are held and how far its sticks are pushed at `POST /driver/keyboard`, again and again while
any is, and the app holds them for a short lease: a page that stops saying, a tab hidden or a link dropped, stops the
arm. A spot clicked on the page's render is a goal the gripper glides to. Every poll's command goes out, so the
controller's staleness never holds an arm the operator is driving.
"""

import json
import logging
import queue
import threading
import time
from typing import Any

import anvil.apps
import anvil.control
import anvil.recorder
import anvil.workcell
from pydantic import Field

from anvil_web import config
from anvil_web.headset import Headset
from anvil_web.models import ApiError, RequestBody, RobotStatus
from anvil_web.recorder import Recording
from anvil_web.stream import Hub

NAME = "keyboard"
TITLE = "Keyboard and mouse"
CONTROLLER = anvil.control.EePoseController

# Where an episode keeps what the page said, each input as it arrived.
INPUT_TOPIC = "/keyboard/input"

logger = logging.getLogger(__name__)


class Options(RequestBody):
    """`command_hz` is how often the app is polled and its command sent."""

    command_hz: float = Field(default=100.0, ge=config.MIN_COMMAND_HZ, le=1000.0)


class Goal(RequestBody):
    """Where to send an arm's gripper, by the arm's name: x y z in the world frame, meters."""

    arm: str
    position_m: list[float] = Field(min_length=3, max_length=3)


class KeyboardInput(RequestBody):
    """What the page says, as often as it says it: every key `held` now, by name; how far its on-screen sliders are
    pushed, `move_view` and `turn_view` along and about the view's forward, left and up, each from -1 to 1; the keys
    `pressed` since it last said, once each; the way its view faces, `heading_rad` about world +z from +x, what W drives
    toward; and, where the operator chose one, the arm to `drive` or a spot clicked as a `goal`."""

    held: list[str] = Field(default=[])
    move_view: list[float] = Field(default=[0.0, 0.0, 0.0], min_length=3, max_length=3)
    turn_view: list[float] = Field(default=[0.0, 0.0, 0.0], min_length=3, max_length=3)
    pressed: list[str] = Field(default=[])
    heading_rad: float = 0.0
    drive: str | None = None
    goal: Goal | None = None


def fits(workcell: anvil.workcell.WorkcellConfig) -> list[str]:
    """A leader has no gripper for the keys to drive, so they drive a workcell of followers only."""
    return [
        f"{arm.name} is a leader arm; the keyboard drives followers only"
        for arm in workcell.robot.arms_where(role=anvil.workcell.Role.LEADER)
    ]


def preconditions(robot_status: RobotStatus) -> list[str]:
    return [] if robot_status.homed else ["the robot is not homed; POST /robot/home first"]


class Keyboard:
    """The page's keys and clicks driving the arms. One lock is taken by every poll and by every input, so an input
    lands between two polls and `pause` returns with no command in flight."""

    def __init__(
        self,
        runtime: anvil.control.Runtime,
        robot_config: anvil.workcell.RobotConfig,
        options: Options,
        recording: Recording,
    ) -> None:
        self._runtime = runtime
        self._recording = recording
        recording.declare(channel=anvil.recorder.Channel(topic=INPUT_TOPIC, message_encoding="json"))
        self._period_s = 1.0 / options.command_hz
        self._arm_names = [arm.name for arm in robot_config.arms]
        # Seeded with what the loop is commanding, so the first command changes nothing.
        q_commanded = runtime.latest().q_commanded
        self._app = anvil.apps.KeyboardTeleop(config=configured(), robot=robot_config, q=q_commanded)
        self.kind = CONTROLLER
        runtime.activate(controller=runtime.controller(kind=CONTROLLER))
        self._lock = threading.Lock()
        self._paused = False
        self._last: anvil.apps.KeyboardAppOutput | None = None
        self._error: str | None = None
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="keyboard", daemon=True)
        self._thread.start()

    def input(self, keyboard_input: KeyboardInput) -> None:
        """Takes what the page said, whole or, refused, none of it."""
        drive = None if keyboard_input.drive is None else self._arm(name=keyboard_input.drive)
        goal = keyboard_input.goal
        goal_at = None if goal is None else (self._arm(name=goal.arm), goal.position_m)
        with self._lock:
            if self._paused:
                raise ApiError(
                    status_code=409, code="paused", message="the robot is moving on its own; drive again after"
                )
            self._app.input(
                keys=keyboard_input.held,
                heading_rad=keyboard_input.heading_rad,
                t_ns=anvil.control.monotonic_ns(),
                move_view=keyboard_input.move_view,
                turn_view=keyboard_input.turn_view,
                pressed=keyboard_input.pressed,
                drive=drive,
                goal=goal_at,
            )
        self._recording.log(topic=INPUT_TOPIC, message=keyboard_input.model_dump_json().encode())

    def config_json(self) -> str:
        with self._lock:
            return self._app.config.to_json()

    def set_config(self, keyboard_config: anvil.apps.KeyboardConfig) -> None:
        """Takes the configuration from the next poll; keeping it for the next attach is the caller's."""
        with self._lock:
            self._app.config = keyboard_config

    def _arm(self, name: str) -> int:
        if name not in self._arm_names:
            message = f"no arm {name}; the workcell's arms are {', '.join(self._arm_names)}"
            raise ApiError(status_code=422, code="refused", message=message)
        return self._arm_names.index(name)

    def detach(self) -> None:
        self._stopped.set()
        self._thread.join()

    def pause(self) -> None:
        with self._lock:
            self._paused = True

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def reset(self) -> None:
        """Every target back to where the arms are, holding, since the arms were moved under the app."""
        with self._lock:
            self._app.reset(q=list(self._runtime.latest().q))

    def status(self) -> dict[str, Any]:
        with self._lock:
            app_output, paused = self._last, self._paused
        arms: list[dict[str, Any]] = [
            {"name": name, "target_m": None, "grip_m": None, "goal_m": None, "blocked": False, "speed_mps": 0.0}
            for name in self._arm_names
        ]
        if app_output is not None:
            arms = [
                {
                    "name": name,
                    "target_m": list(arm_target.pose.position),
                    "grip_m": arm_target.grip_m,
                    "goal_m": goal_m,
                    "blocked": blocked,
                    "speed_mps": speed_mps,
                }
                for name, arm_target, goal_m, blocked, speed_mps in zip(
                    self._arm_names,
                    app_output.command.arms,
                    app_output.goals,
                    app_output.blocked,
                    app_output.speeds_mps,
                    strict=True,
                )
            ]
        return {
            "driven": None if app_output is None else self._arm_names[app_output.driven],
            "arms": arms,
            "paused": paused,
            "error": self._error,
        }

    def _run(self) -> None:
        """Polls at the command rate. The deadline advances by the period, not from now, so a late pass is caught up
        rather than compounded."""
        deadline_s = time.perf_counter()
        try:
            while not self._stopped.is_set():
                with self._lock:
                    if not self._paused:
                        self._last = self._app.poll(q=self._runtime.latest().q, t_ns=anvil.control.monotonic_ns())
                        self._runtime.send_command(command=self._last.command)
                deadline_s += self._period_s
                now_s = time.perf_counter()
                if now_s < deadline_s:
                    self._stopped.wait(timeout=deadline_s - now_s)
                else:
                    deadline_s = now_s
        except anvil.control.HwFaultError as error:
            # A hw fault surfaces here first; the robot's status reports it, and this says why the keys stopped.
            logger.warning("the %s driver stopped: the hw interface failed: %s", NAME, error)
            self._error = str(error)
        except Exception as error:
            logger.exception("the %s driver stopped", NAME)
            self._error = str(error)


def configured() -> anvil.apps.KeyboardConfig:
    """The configuration the driver attaches with: the one last edited, else the shipped one. One kept from a build that
    no longer reads it is passed over for the shipped one, saying why."""
    kept = config.load_preferences().keyboard_config
    if kept is not None:
        shipped = json.loads(anvil.apps.KeyboardConfig().to_json())
        try:
            return anvil.apps.KeyboardConfig.from_json(wire=json.dumps({**shipped, **kept}))
        except (ValueError, TypeError) as error:
            logger.warning("the keyboard configuration kept in the preferences does not read (%s); shipped", error)
    return anvil.apps.KeyboardConfig()


def kept(preferences: config.Preferences, keyboard_config: anvil.apps.KeyboardConfig) -> config.Preferences:
    """`preferences` keeping `keyboard_config` as the one the driver attaches with."""
    differing = config.differences(
        shipped=json.loads(anvil.apps.KeyboardConfig().to_json()), kept=json.loads(keyboard_config.to_json())
    )
    return preferences.model_copy(update={"keyboard_config": differing})


def attach(  # noqa: PLR0913, PLR0917  every driver is attached with the same parts
    runtime: anvil.control.Runtime,
    robot_config: anvil.workcell.RobotConfig,
    options: Options,
    requests: queue.SimpleQueue,  # noqa: ARG001  nothing here asks the backend for anything
    headset: Headset,  # noqa: ARG001  nothing here drives the headset
    recording: Recording,
    hub: Hub,  # noqa: ARG001  nothing here has more to say than the loop does
) -> Keyboard:
    return Keyboard(runtime=runtime, robot_config=robot_config, options=options, recording=recording)
