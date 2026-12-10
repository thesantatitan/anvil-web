"""The episode replay driver: a recorded episode played on the robot again, through `anvil.apps.EpisodeReplay` polled on
a thread of its own. The app eases the arms to where the episode began under `joint_trajectory`, plays it, and holds
where it ended under `joint`; each poll names the controller to have active and the command due, and this sends it.

A motion under the replay, a rehome say, ends it where the motion left the arms, holding under `joint`: the episode's
timeline does not survive the arms moving under it. Recording is the operator's, with the usual buttons, as for any
driver.
"""

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Annotated, Any

import anvil.apps
import anvil.control
import anvil.hw
import anvil.workcell
from pydantic import Field

from anvil_web import config, recorder
from anvil_web.headset import Headset
from anvil_web.models import LAX, ApiError, ReplayCheck, RequestBody, RobotStatus
from anvil_web.recorder import Recording
from anvil_web.stream import Hub

NAME = "episode_replay"
TITLE = "Episode replay"
# How often the app is polled: twice the rate an episode records the loop at by default, so every sample goes out.
COMMAND_HZ = 200.0

logger = logging.getLogger(__name__)


class Options(RequestBody):
    """The episode, by its session and index, and how to replay it: `mode` what of it, `speed` how fast, 1 the pace it
    was recorded at, and in `commands` mode `overrides`, whether each command's own tuning overrides and IK parameters
    go out with it."""

    session: str
    index: int
    mode: Annotated[anvil.apps.ReplayMode, LAX] = anvil.apps.ReplayMode.JOINT_ANGLES
    speed: float = Field(default=1.0, gt=0.0, le=1.0)
    overrides: Annotated[anvil.apps.ReplayOverrides, LAX] = anvil.apps.ReplayOverrides.APPLY


def fits(workcell: anvil.workcell.WorkcellConfig) -> list[str]:  # noqa: ARG001  an episode is checked against it on attach
    return []


def preconditions(robot_status: RobotStatus) -> list[str]:
    """Homed once since up, so every joint is calibrated, and no drive faulted, since one would not follow. The
    approach runs from wherever the arms stand, in one straight joint-space segment with no collision check."""
    reasons = [] if robot_status.homed else ["the robot is not homed; POST /robot/home first"]
    reasons += [
        f"{fault.arm} {fault.joint} reports {fault.status}; clear the fault first" for fault in robot_status.faults
    ]
    return reasons


def _path(options: Options, recording: Recording) -> Path:
    return recording.finished(
        path=recorder.episode_path(
            root=config.load_preferences().episodes_root, session=options.session, index=options.index
        )
    )


def _opened(
    options: Options, robot_config: anvil.workcell.RobotConfig, recording: Recording
) -> anvil.apps.EpisodeReplay:
    """The replay `options` asks for on `robot_config`; a 422 saying why the app refused it."""
    try:
        return anvil.apps.EpisodeReplay(
            path=_path(options=options, recording=recording),
            robot=robot_config,
            mode=options.mode,
            speed=options.speed,
            overrides=options.overrides,
        )
    except ValueError as error:
        raise ApiError(status_code=422, code="refused", message=str(error)) from error


def hardware_warnings(recorded: list[dict[str, Any]] | None, running: list[dict[str, Any]] | None) -> list[str]:
    """Each arm whose drives, by their identity records' UUIDs, are not the ones the episode was recorded on. Nothing
    to say of an episode recorded without a readiness check."""
    if recorded is None:
        return []
    if running is None:
        return ["the episode was recorded on physical drives, and this robot has no readiness check of its own"]
    running_uuids = {arm.get("arm"): _uuids(arm=arm) for arm in running}
    return [
        f"{arm.get('arm')}'s drives are not the ones the episode was recorded on: it is another physical robot"
        for arm in recorded
        if _uuids(arm=arm) != running_uuids.get(arm.get("arm"))
    ]


def _uuids(arm: dict[str, Any]) -> set[str | None]:
    """The identity records' UUIDs of an arm's drives, as the readiness report states them: read for what is there,
    since an episode keeps the report of the release that recorded it."""
    return {motor.get("uuid") for motor in arm.get("motors", [])}


def check(
    options: Options,
    robot_config: anvil.workcell.RobotConfig | None,
    robot_status: RobotStatus,
    readiness: anvil.hw.Report | None,
    recording: Recording,
) -> ReplayCheck:
    """What replaying the episode would do, before anything moves: how long it plays, what is worth a look first, and
    every reason an attach would refuse it."""
    if robot_config is None:
        return ReplayCheck(plan="", duration_s=0.0, warnings=[], refusals=["the robot is not up; activate it first"])
    refusals = preconditions(robot_status=robot_status)
    try:
        replay = _opened(options=options, robot_config=robot_config, recording=recording)
    except ApiError as error:
        return ReplayCheck(plan="", duration_s=0.0, warnings=[], refusals=[*refusals, error.body.message])
    duration_s = replay.duration_s / options.speed
    plan = f"Plays for {duration_s:.1f} s at {options.speed:g}x."
    warnings = hardware_warnings(recorded=replay.hardware, running=None if readiness is None else readiness.hardware)
    if leaders := robot_config.arms_where(role=anvil.workcell.Role.LEADER):
        names = " and ".join(arm.name for arm in leaders)
        warnings.append(f"leader arms move too, on their own ({names}): stand clear of them")
    return ReplayCheck(plan=plan, duration_s=duration_s, warnings=warnings, refusals=refusals)


class EpisodeReplay:
    """The episode playing. One lock is taken by every pass and by `pause`, so `pause` returns with no command in
    flight."""

    def __init__(
        self,
        runtime: anvil.control.Runtime,
        robot_config: anvil.workcell.RobotConfig,
        options: Options,
        recording: Recording,
    ) -> None:
        self._runtime = runtime
        self._replay = _opened(options=options, robot_config=robot_config, recording=recording)
        self._num_actuators = robot_config.num_actuators
        self._options = options
        self._kind: type = anvil.control.JointTrajectoryController
        runtime.activate(controller=runtime.controller(kind=self._kind))
        self._lock = threading.Lock()
        self._paused = False
        # A motion moved the arms under the replay, which then holds where it left them.
        self._interrupted = False
        self._started_ns: int | None = None
        self._last: anvil.apps.ReplayPoll | None = None
        self._error: str | None = None
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name="episode-replay", daemon=True)
        self._thread.start()

    @property
    def kind(self) -> type:
        """The controller a motion makes active again once it is done: `joint`, holding where the motion left the
        arms, since the replay does not go on from there."""
        with self._lock:
            return anvil.control.JointController if self._paused or self._interrupted else self._kind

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
        """Ends the replay: the arms moved under it."""
        with self._lock:
            self._interrupted = True

    def status(self) -> dict[str, Any]:
        with self._lock:
            polled = self._last
            phase = "interrupted" if self._interrupted else None if polled is None else str(polled.phase)
            return {
                "session": self._options.session,
                "index": self._options.index,
                "mode": self._options.mode,
                "speed": self._options.speed,
                "phase": phase,
                "episode_s": None if polled is None else polled.episode_ns / 1e9,
                "duration_s": self._replay.duration_s,
                "paused": self._paused,
                "error": self._error,
            }

    def _run(self) -> None:
        """Polls at the command rate until the replay holds where it ended, or ends. The deadline advances by the
        period, not from now, so a late pass is caught up rather than compounded."""
        period_s = 1.0 / COMMAND_HZ
        deadline_s = time.perf_counter()
        ended: str | None = None
        try:
            while not self._stopped.is_set():
                with self._lock:
                    ended = self._ended()
                    if ended is not None:
                        break
                    if not self._paused:
                        self._poll()
                deadline_s += period_s
                now_s = time.perf_counter()
                if now_s < deadline_s:
                    self._stopped.wait(timeout=deadline_s - now_s)
                else:
                    deadline_s = now_s
        except anvil.control.HwFaultError as error:
            # A hw fault surfaces here first; the robot's status reports it, and this says why the replay stopped.
            logger.warning("the %s driver stopped: the hw interface failed: %s", NAME, error)
            self._error = str(error)
        except Exception as error:
            logger.exception("the %s driver stopped", NAME)
            self._error = str(error)
        if ended is not None:
            logger.info("%s", ended)

    def _ended(self) -> str | None:
        """What to say of the replay once it is over, called holding the lock; `None` while it goes on."""
        polled, options = self._last, self._options
        if not self._interrupted and (polled is None or polled.phase != anvil.apps.ReplayPhase.HOLDING):
            return None
        replay = f"the replay of {options.session}/{options.index} ({options.mode} at {options.speed:g}x)"
        elapsed_s = 0.0 if self._started_ns is None else (time.monotonic_ns() - self._started_ns) / 1e9
        if not self._interrupted:
            return f"{replay} finished after {elapsed_s:.0f} s; the arms hold where it ended"
        episode_s = 0.0 if polled is None else polled.episode_ns / 1e9
        return (
            f"{replay} was ended by a motion {elapsed_s:.0f} s in, at {episode_s:.1f} s of the episode; the arms hold "
            "where the motion left them"
        )

    def _poll(self) -> None:
        now_ns = time.monotonic_ns()
        if self._started_ns is None:
            self._started_ns = now_ns
        q = self._runtime.latest().q[: self._num_actuators]
        polled = self._replay.poll(elapsed_ns=now_ns - self._started_ns, q=q)
        if polled.controller is not self._kind:
            self._runtime.activate(controller=self._runtime.controller(kind=polled.controller))
            self._kind = polled.controller
        command = polled.command
        if command is not None:
            self._runtime.send_command(command=command)
        self._last = polled


def attach(  # noqa: PLR0913, PLR0917  every driver is attached with the same parts
    runtime: anvil.control.Runtime,
    robot_config: anvil.workcell.RobotConfig,
    options: Options,
    requests: queue.SimpleQueue,  # noqa: ARG001  nothing here asks the backend for anything
    headset: Headset,  # noqa: ARG001  nothing here drives the headset
    recording: Recording,
    hub: Hub,  # noqa: ARG001  nothing here has more to say than the loop does
) -> EpisodeReplay:
    return EpisodeReplay(runtime=runtime, robot_config=robot_config, options=options, recording=recording)
