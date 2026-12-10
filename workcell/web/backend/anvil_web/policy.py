"""The policy: a client off the box, a trained model say, sends commands to `POST /policy/command`, which move the arms
only once teleop has handed it them, with `PUT /driving` or a headset button; until then each is refused, saying so.

Each command names its controller, which the policy makes active when it changes, the arms holding where they are as it
does, once the command is found to fit it: one that does not is refused with the active controller left as it was.
Nothing runs here between commands. `ee_pose` and `joint` are streamed: the arms go to the last one's target and
hold there, so a client sends small steps at 10 Hz or faster for a path. A `joint_trajectory` is sent once and played
through, ending at rest.

A command's positions are absolute, or deltas from the `state` the stream sent that its `relative_to_t_ns` names, which
the backend applies them to before the loop sees them: joint positions are added to that state's, and an `ee_pose`
delta moves each arm's tool frame from where that state put it, in the world frame or the gripper's own. The loop only
ever gets absolute targets, so one it passes over for a newer loses nothing.
"""

import threading
import time
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

import anvil.control
import anvil.kinematics
from anvil._telemetry import track
from pydantic import Field, model_validator

from anvil_web.models import LAX, ApiError, RequestBody

# By the controller a command names, the class it drives through.
CONTROLLERS = {
    "ee_pose": anvil.control.EePoseController,
    "joint": anvil.control.JointController,
    "joint_trajectory": anvil.control.JointTrajectoryController,
}


# What `GET /policy` says of each arm's last `ee_pose` target.
EE_TARGET_FIELDS = {"position_m", "orientation", "grip_m"}

# Why a policy let go of the arms: teleop took them, a hold, the e-stop, a motor protection parked them, the robot went
# down.
PolicyEnd = Literal["teleop", "hold", "estop", "parked", "down"]


class PolicyController(StrEnum):
    """What a policy commands: end-effector poses through IK, paced; joint positions, tracked as sent; or timed joint
    waypoints, played through."""

    EE_POSE = "ee_pose"
    JOINT = "joint"
    JOINT_TRAJECTORY = "joint_trajectory"


class PolicyNaming(RequestBody):
    """`PUT /policy`: who sends the commands, e.g. a policy and its checkpoint, which every episode recorded from then
    on says, telling its rollouts from an operator's demonstrations; `None` names nobody."""

    client: str | None = None


class GripTarget(RequestBody):
    """One arm's gripper: how far open, in meters, and the rate the jaws are opening at as they pass it, meters per
    second, 0 to arrive at rest. For an arm whose gripper the stack does not drive, which `GET /robot` reports with a
    `grip_m` of `None`, send `None` in its place: nothing reads it."""

    opening_m: float
    speed_mps: float = 0.0


class JointTarget(RequestBody):
    """`joint`'s command: a position per actuator of the robot, in actuator order, as `GET /robot`'s `q_rad`, an
    optional velocity per actuator, each held to its arm's speed limits, and one grip per arm in the workcell's arm
    order. Every arm the robot has is commanded, a leader arm's included. A gripper's actuator in `q_rad` and
    `qd_radps` is not read: its arm's grip says where it goes. With `relative_to_t_ns`, the `t_ns` of a `state` message
    from `WS /stream`, `q_rad` is a delta from the positions measured in that state; grips and velocities stay as they
    are."""

    controller: Literal["joint"]
    q_rad: list[float]
    qd_radps: list[float] | None = None
    grips: list[GripTarget | None]
    relative_to_t_ns: int | None = None


class Waypoint(RequestBody):
    """Where every actuator is `time_from_start_ns` after the trajectory starts, and how fast it passes, at rest if left
    out."""

    time_from_start_ns: int = Field(ge=0, lt=2**63)
    q_rad: list[float]
    qd_radps: list[float] | None = None


class TrajectoryTarget(RequestBody):
    """`joint_trajectory`'s command: waypoints in time order, at most as many as the controller holds, actuators as
    `joint`'s but with no grips: a gripper's actuator is read, its motor's angle in radians. The first after zero and
    the last at rest. With `relative_to_t_ns`, as `joint`'s, every waypoint's `q_rad` is a delta from the positions
    measured in that state."""

    controller: Literal["joint_trajectory"]
    points: list[Waypoint] = Field(min_length=1, max_length=anvil.control.MAX_WAYPOINTS)
    relative_to_t_ns: int | None = None


class PoseFrame(StrEnum):
    """The frame an `ee_pose` delta is in: the world's axes, or the gripper's own as the observed state had them."""

    WORLD = "world"
    GRIPPER = "gripper"


class ArmPoseTarget(RequestBody):
    """One arm's end-effector target in the world frame: `position_m` x y z, `orientation` a unit quaternion x y z w,
    and the gripper's opening, `None` for an arm whose gripper the stack does not drive. `hand_speed_mps` is how fast
    the target is moving, which the controller lets the links keep up with; `hold` stops the arm where it is. In a
    delta, `position_m` is how far the tool frame moves and `rotation_rad` how it turns, a rotation vector: about its
    direction, by its length in radians; both along the command's `frame`, and `orientation` is not sent. The grip
    stays absolute."""

    position_m: list[float]
    orientation: list[float] | None = None
    rotation_rad: list[float] | None = Field(default=None, min_length=3, max_length=3)
    grip_m: float | None = None
    hand_speed_mps: float = 0.0
    hold: bool = False


class EePoseTarget(RequestBody):
    """`ee_pose`'s command: one target per arm, in the workcell's arm order, a leader arm's included. With
    `relative_to_t_ns`, the `t_ns` of a `state` message from `WS /stream`, each arm's pose is a delta from where that
    state put its tool frame, in `frame`: `world` moves along and turns about the world's axes, `gripper` along and
    about the gripper's own."""

    controller: Literal["ee_pose"]
    arms: list[ArmPoseTarget]
    relative_to_t_ns: int | None = None
    frame: Annotated[PoseFrame, LAX] | None = None

    @model_validator(mode="after")
    def _absolute_or_delta(self) -> Self:
        """Refuses a field that belongs to the other kind of command, or one missing from this kind."""
        if self.relative_to_t_ns is not None and self.frame is None:
            message = "relative_to_t_ns makes the arms' poses deltas; say the frame they are in, world or gripper"
            raise ValueError(message)
        if self.relative_to_t_ns is None and self.frame is not None:
            message = "frame says what a delta is in; send it with relative_to_t_ns, the state the delta is from"
            raise ValueError(message)
        for index, arm in enumerate(self.arms):
            if self.relative_to_t_ns is not None and arm.orientation is not None:
                message = f"arms[{index}].orientation is an absolute pose's; a delta turns by rotation_rad instead"
                raise ValueError(message)
            if self.relative_to_t_ns is None and arm.orientation is None:
                message = f"arms[{index}] has no orientation; an absolute pose needs one, a unit quaternion x y z w"
                raise ValueError(message)
            if self.relative_to_t_ns is None and arm.rotation_rad is not None:
                message = f"arms[{index}].rotation_rad is a delta's; send it with relative_to_t_ns, or send orientation"
                raise ValueError(message)
        return self


class Policy:
    """The policy's hold on the arms while the robot is up: the controller its last command named, fed whatever the
    client sends while it drives, and every send refused while teleop drives."""

    def __init__(self, runtime: anvil.control.Runtime, sim: bool) -> None:
        self._runtime = runtime
        self._sim = sim
        # By arm, whether the stack drives its gripper: a grip is asked of those alone.
        self._driven_grips = [arm.gripper is not None for arm in runtime.latest().arms]
        # The controller the last command named, `None` before the first; `kind` is its class, `joint` before then,
        # holding the arms where they are once the policy is handed them.
        self.controller: PolicyController | None = None
        self.kind: type = anvil.control.JointController
        self._lock = threading.Lock()
        self._paused = False
        self._driving = False
        # Commands taken, and refused while teleop drives or a motion has the arms: a policy keeps running, observing
        # the arms, whoever drives them.
        self._commands = 0
        self._blocked = 0
        # When the client last sent a command, taken or blocked, `time.monotonic()`; `None` before the first.
        self._last_sent_at: float | None = None
        # When it was last handed the arms, `time.monotonic()`, and the commands taken by then: what a run is told from.
        self._drove_at = 0.0
        self._commands_at_drive = 0
        # Each arm's absolute target in the last `ee_pose` command taken, `None` for one it held, while that controller
        # still drives the arms toward it; `None` otherwise.
        self._ee_targets: list[ArmPoseTarget | None] | None = None

    def drive(self) -> None:
        """Takes the arms: its controller active, holding where they are until the client's next command."""
        with self._lock:
            self._runtime.activate(controller=self._runtime.controller(kind=self.kind))
            self._driving = True
            self._ee_targets = None
            self._drove_at, self._commands_at_drive = time.monotonic(), self._commands

    def give_way(self, ended: PolicyEnd) -> None:
        """Lets go of the arms for teleop, recording the run that `ended` so; returns once no send of its own will reach
        the loop."""
        with self._lock:
            self._driving = False
            self._ee_targets = None
            properties = {
                "duration_s": round(time.monotonic() - self._drove_at, 1),
                "commands": self._commands - self._commands_at_drive,
                "controller": self.controller,
                "ended": ended,
                "sim": self._sim,
            }
        track(event="Policy Ran", properties=properties)

    def send(self, target: "JointTarget | EePoseTarget | TrajectoryTarget", driver: str | None) -> bool:
        """Hands `target` to the loop, its controller made active first when it is not already, saying whether it did:
        not while the teleop driver attached, `driver` by name, drives, so a policy runs on through an intervention.
        Refused while nothing drives and while paused, and as a 422 when it does not fit its controller, before that is
        made active."""
        ctrl_cmd = _command(target=target, driven_grips=self._driven_grips)
        try:
            self._runtime.check_command(command=ctrl_cmd)
        except ValueError as refused:
            raise ApiError(status_code=422, code="refused", message=str(refused)) from refused
        with self._lock:
            self._last_sent_at = time.monotonic()
            if not self._driving or self._paused:
                self._blocked += 1
            if not self._driving and driver is not None:
                return False
            if not self._driving:
                message = (
                    "nothing drives the arms, which hold where they are, as after the e-stop's Release or a hold; "
                    'PUT /driving {"by": "policy"} hands them to the policy'
                )
                raise ApiError(status_code=409, code="nothing_driving", message=message)
            if self._paused:
                raise ApiError(
                    status_code=409, code="paused", message="the robot is moving on its own; send again after"
                )
            if (kind := CONTROLLERS[target.controller]) is not self.kind:
                self._runtime.activate(controller=self._runtime.controller(kind=kind))
                self.kind = kind
            self.controller = PolicyController(target.controller)
            self._runtime.send_command(command=ctrl_cmd)
            self._commands += 1
            self._ee_targets = (
                [None if arm.hold else arm for arm in target.arms] if isinstance(target, EePoseTarget) else None
            )
            return True

    def pause(self) -> None:
        """Refuses commands until `resume`; the motion pausing it moves the arms off any target it sent."""
        with self._lock:
            self._paused = True
            self._ee_targets = None

    def resume(self) -> None:
        with self._lock:
            self._paused = False

    def reset(self) -> None:
        """Nothing is kept between commands to reset."""

    def status(self) -> dict[str, Any]:
        with self._lock:
            last = self._last_sent_at
            return {
                "controller": self.controller,
                "commands": self._commands,
                "blocked": self._blocked,
                "since_last_sent_s": None if last is None else time.monotonic() - last,
                "paused": self._paused,
                "ee_targets": None
                if self._ee_targets is None
                else [None if arm is None else arm.model_dump(include=EE_TARGET_FIELDS) for arm in self._ee_targets],
            }


def absolute(target: JointTarget | TrajectoryTarget, measured_q: list[float]) -> JointTarget | TrajectoryTarget:
    """`target`, whose positions are deltas from `measured_q`, with them added to it."""

    def offset(q_rad: list[float]) -> list[float]:
        if len(q_rad) != len(measured_q):
            message = (
                f"q_rad has {len(q_rad)} entries but the state it is relative to has {len(measured_q)} actuators; "
                "send one delta per actuator"
            )
            raise ApiError(status_code=422, code="refused", message=message)
        return [q + delta_q for q, delta_q in zip(measured_q, q_rad, strict=True)]

    if isinstance(target, JointTarget):
        return target.model_copy(update={"q_rad": offset(q_rad=target.q_rad), "relative_to_t_ns": None})
    points = [point.model_copy(update={"q_rad": offset(q_rad=point.q_rad)}) for point in target.points]
    return target.model_copy(update={"points": points, "relative_to_t_ns": None})


def absolute_pose(target: EePoseTarget, observed: list[anvil.kinematics.Pose]) -> EePoseTarget:
    """`target`, whose poses are deltas in its frame from each arm's tool frame at `observed`, made absolute."""
    if len(target.arms) != len(observed):
        message = f"arms has {len(target.arms)} targets but the robot has {len(observed)} arms; send one per arm"
        raise ApiError(status_code=422, code="refused", message=message)
    arms = []
    for index, (arm, pose) in enumerate(zip(target.arms, observed, strict=True)):
        if len(arm.position_m) != len(pose.position):
            message = f"arms[{index}].position_m has {len(arm.position_m)} entries; a delta moves x y z"
            raise ApiError(status_code=422, code="refused", message=message)
        rotation_rad = arm.rotation_rad or [0.0, 0.0, 0.0]
        try:
            if target.frame == PoseFrame.GRIPPER:
                delta = anvil.kinematics.Pose.from_rotation_vector(position=arm.position_m, rotation_rad=rotation_rad)
                moved = pose.compose(other=delta)
            else:
                # The turn is about the tool frame's origin, not the world's, so it turns the orientation alone.
                position_m = [at_m + by_m for at_m, by_m in zip(pose.position, arm.position_m, strict=True)]
                turned = anvil.kinematics.Pose.from_rotation_vector(position=position_m, rotation_rad=rotation_rad)
                moved = turned.compose(other=anvil.kinematics.Pose(position=[0.0] * 3, orientation=pose.orientation))
        except (ValueError, RuntimeError) as refused:
            raise ApiError(status_code=422, code="refused", message=f"arms[{index}]: {refused}") from refused
        update = {"position_m": moved.position, "orientation": moved.orientation, "rotation_rad": None}
        arms.append(arm.model_copy(update=update))
    return target.model_copy(update={"arms": arms, "relative_to_t_ns": None, "frame": None})


def _grip(field: str, index: int, grip: GripTarget | None, driven_grips: list[bool]) -> anvil.control.GripperCommand:
    """The SDK's grip for arm `index`, sent as `field`: `grip`, or for `None` one nothing reads, refused for an arm
    whose gripper the stack drives."""
    if grip is not None:
        return anvil.control.GripperCommand(opening_m=grip.opening_m, speed_mps=grip.speed_mps)
    if index < len(driven_grips) and driven_grips[index]:
        message = (
            f"{field} is null, but the stack drives that arm's gripper; send its opening, GET /robot's "
            f"tcp[{index}].grip_m to keep it as it is"
        )
        raise ApiError(status_code=422, code="refused", message=message)
    return anvil.control.GripperCommand()


def _command(
    target: JointTarget | EePoseTarget | TrajectoryTarget, driven_grips: list[bool]
) -> anvil.control.JointCommand | anvil.control.EePoseCommand | anvil.control.JointTrajectoryCommand:
    """The SDK's command for `target`, given which arms' grippers are driven; its constructor refuses one the
    controller could not drive, naming why."""
    try:
        if isinstance(target, JointTarget):
            return anvil.control.JointCommand(
                q=target.q_rad,
                qd=target.qd_radps if target.qd_radps is not None else [0.0] * len(target.q_rad),
                grips=[
                    _grip(field=f"grips[{index}]", index=index, grip=grip, driven_grips=driven_grips)
                    for index, grip in enumerate(target.grips)
                ],
            )
        if isinstance(target, TrajectoryTarget):
            points = [
                anvil.control.Waypoint(
                    time_from_start_s=point.time_from_start_ns / 1e9, q=point.q_rad, qd=point.qd_radps
                )
                for point in target.points
            ]
            return anvil.control.JointTrajectoryCommand(num_actuators=len(target.points[0].q_rad), points=points)
        return anvil.control.EePoseCommand(
            targets=[
                anvil.control.ArmTarget(
                    pose=anvil.kinematics.Pose(position=arm.position_m, orientation=arm.orientation),
                    grip_m=_grip(
                        field=f"arms[{index}].grip_m",
                        index=index,
                        grip=None if arm.grip_m is None else GripTarget(opening_m=arm.grip_m),
                        driven_grips=driven_grips,
                    ).opening_m,
                    hand_speed_mps=arm.hand_speed_mps,
                    hold=arm.hold,
                )
                for index, arm in enumerate(target.arms)
            ]
        )
    except (ValueError, RuntimeError) as refused:
        raise ApiError(status_code=422, code="refused", message=str(refused)) from refused
