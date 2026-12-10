"""The leader-follower driver: the `leader_follower` controller copies each leader's joints onto its follower every
tick, so there is no loop here, only the controller made active and the followers' lag read back off its trace. The
force feedback each leader pushes back with is the controller's to apply; the page sets it, live while a robot with
leaders is up and at any time for the next one, and the preferences keep it for every robot brought up next."""

import json
import logging
import queue
from typing import Any

import anvil.control
import anvil.workcell

from anvil_web import config
from anvil_web.headset import Headset
from anvil_web.models import RequestBody, RobotStatus
from anvil_web.recorder import Recording
from anvil_web.stream import Hub

NAME = "leader_follower"
TITLE = "Leader arms"
CONTROLLER = anvil.control.LeaderFollowerController

logger = logging.getLogger(__name__)


class Options(RequestBody):
    """Nothing to choose: the follower gains are each arm's description's."""


def fits(workcell: anvil.workcell.WorkcellConfig) -> list[str]:
    if workcell.robot.arms_where(role=anvil.workcell.Role.LEADER):
        return []
    return ["the workcell has no leader arms to follow"]


def preconditions(robot_status: RobotStatus) -> list[str]:
    """Homed, so each follower starts where its leader stands rather than jumping to it."""
    return [] if robot_status.homed else ["the robot is not homed; POST /robot/home first"]


def configure_kept(runtime: anvil.control.Runtime, controllers: list[str]) -> None:
    """Gives the `leader_follower` controller the force feedback last kept, if any and if `controllers`, the ones the
    runtime holds, include it. One kept from a build that no longer reads it is passed over for the library's, saying
    why."""
    kept = config.load_preferences().force_feedback
    if kept is None or NAME not in controllers:
        return
    handle = runtime.controller(kind=CONTROLLER)
    settings = json.loads(handle.settings_json())
    settings["force_feedback"] = {**settings["force_feedback"], **kept}
    try:
        handle.configure_json(settings=json.dumps(settings))
    except ValueError as error:
        logger.warning("the force feedback kept in the preferences does not read (%s); the library's", error)


def keep(patch: dict[str, Any]) -> None:
    """Keeps what `patch`, a merge-patch of the force feedback, sets, over what was kept before, for every robot with
    leaders to come up with; a field it sets to null goes back to the library's."""

    def kept(preferences: config.Preferences) -> config.Preferences:
        merged = {**(preferences.force_feedback or {}), **patch}
        set_fields = {name: value for name, value in merged.items() if value is not None}
        return preferences.model_copy(update={"force_feedback": set_fields})

    config.update_preferences(change=kept)


def kept(patch: dict[str, Any] | None = None) -> dict[str, Any]:
    """The force feedback the next robot with leaders comes up with, as the controller's `ForceFeedback` JSON: the
    controller's own, what an operator set laid over it, and `patch`, a merge-patch, over that, a field it sets to null
    back at the controller's. Refused, naming why, for a field `patch` has that it does not, or a value the controller
    refuses."""
    default = anvil.control.ForceFeedback()
    shipped = {"enabled": default.enabled, "stiffness_share": default.stiffness_share}
    # What was kept is read as a saved file is, a field a newer release kept passed over; only `patch` is refused one.
    saved = {name: value for name, value in (config.load_preferences().force_feedback or {}).items() if name in shipped}
    merged = {**shipped, **saved, **(patch or {})}
    resolved = {name: shipped.get(name) if value is None else value for name, value in merged.items()}
    feedback = anvil.control.ForceFeedback.from_json(wire=json.dumps(resolved))
    feedback.validate()
    return {"enabled": feedback.enabled, "stiffness_share": feedback.stiffness_share}


class LeaderFollower:
    """The followers following their leaders."""

    def __init__(self, runtime: anvil.control.Runtime, robot_config: anvil.workcell.RobotConfig) -> None:
        self._runtime = runtime
        layouts = dict(zip((arm.name for arm in robot_config.arms), robot_config.layout().arms, strict=True))
        # Each follower's chain, and every actuator of the one leader on its side, which it alone copies.
        self._followers: list[tuple[str, list[int], list[int]]] = []
        for arm in robot_config.arms_where(role=anvil.workcell.Role.FOLLOWER):
            (leader,) = robot_config.arms_where(side=arm.side, role=anvil.workcell.Role.LEADER)
            leader_layout = layouts[leader.name]
            gripper = [] if leader_layout.gripper_actuator is None else [leader_layout.gripper_actuator]
            self._followers.append(
                (arm.name, list(layouts[arm.name].chain_actuators), [*leader_layout.chain_actuators, *gripper])
            )
        self.kind = CONTROLLER
        self._controller = runtime.controller(kind=CONTROLLER)
        runtime.activate(controller=self._controller)

    def detach(self) -> None:
        """Nothing to stop: the loop runs `leader_follower` itself, until the robot hands the arms on."""

    def pause(self) -> None:
        """Nothing to stop: a motion takes the loop off `leader_follower` itself."""

    def resume(self) -> None:
        """Nothing to start: the motion's end makes `leader_follower` active again."""

    def reset(self) -> None:
        """Nothing to take in: every tick copies the leaders as they stand."""

    def status(self) -> dict[str, Any]:
        """By follower, how far its worst chain joint stands from its leader's, and which of its leader's actuators it
        holds for, while `leader_follower` is ticking: a leader actuator out holds only the follower copying it."""
        try:
            snapshot = self._runtime.latest()
        except anvil.control.HwFaultError:
            # The robot's status reports the fault; a status that raised would take the page's stream down with it.
            snapshot = None
        following = snapshot is not None and snapshot.active == self._controller.name and snapshot.trace is not None
        return {
            "followers": [
                {
                    "name": name,
                    "lag_rad": max(
                        abs(snapshot.trace.q_leader[actuator] - snapshot.q[actuator]) for actuator in actuators
                    )
                    if following
                    else None,
                    "holding": {
                        "unmeasured": [a for a in snapshot.trace.leaders_unmeasured_actuators if a in leader],
                        "undriven": [a for a in snapshot.trace.leaders_undriven_actuators if a in leader],
                    }
                    if following
                    else {"unmeasured": [], "undriven": []},
                }
                for name, actuators, leader in self._followers
            ]
        }


def attach(  # noqa: PLR0913, PLR0917  every driver is attached with the same parts
    runtime: anvil.control.Runtime,
    robot_config: anvil.workcell.RobotConfig,
    options: Options,  # noqa: ARG001  every driver is attached with its options
    requests: queue.SimpleQueue,  # noqa: ARG001  nothing here asks the backend for anything
    headset: Headset,  # noqa: ARG001  nothing here drives the headset
    recording: Recording,  # noqa: ARG001  nothing here sees more than the loop does
    hub: Hub,  # noqa: ARG001  nothing here has more to say than the loop does
) -> LeaderFollower:
    return LeaderFollower(runtime=runtime, robot_config=robot_config)
