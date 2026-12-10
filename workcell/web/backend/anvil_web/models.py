"""The backend's own shapes: its request bodies, its status objects and its errors. What the SDK already shapes —
settings, the workcell, a readiness report — crosses as the SDK gives it, never as a copy written here."""

import base64
import binascii
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

import anvil.apps
import anvil.camera
import anvil.control
import anvil.hw
import anvil.recorder
import anvil.workcell
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    PlainValidator,
    Strict,
    StringConstraints,
    WithJsonSchema,
    field_validator,
)
from pydantic_core import PydanticCustomError

from . import config
from .config import ArmKindGains, ArmPreset, GripperPreset, GripperSettings, TuningProfile
from .port import MAX_PORT, MIN_PORT
from .sdk_schemas import CompressSettings, GripperImport, KeyboardConfig, ProtectionLimits, QuestConfig

# On a request field whose type JSON can only state as its value, an enum given as its text or a tuple as an array,
# which strict parsing refuses as not that type; what such a field holds is parsed strictly still.
LAX = Strict(strict=False)


class RequestBody(BaseModel):
    """A request's body, parsed strictly: a `"yes"` is no bool and a `"1"` no number, and a field it does not have is
    refused rather than passed over."""

    model_config = ConfigDict(strict=True, extra="forbid")


# What a profile or a preset is called: how the operator tells them apart, so never blank.
type Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


def _from_base64(value: object) -> bytes:
    """Bytes a client sent as base64, refused unless every character is base64's, where pydantic's own drops them; bytes
    the backend hands a model are taken as they are."""
    if isinstance(value, bytes):
        return value
    if not isinstance(value, str):
        message = "give the bytes as base64 text"
        raise ValueError(message)  # noqa: TRY004  pydantic answers a ValueError with a 422
    try:
        return base64.b64decode(value, validate=True)
    except binascii.Error as error:
        message = f"not base64: {error}; encode the bytes, as base64.b64encode(data).decode() does in Python"
        raise ValueError(message) from None


# Bytes in JSON, which carries none: base64, strictly.
type Base64 = Annotated[
    bytes,
    PlainValidator(_from_base64),
    PlainSerializer(lambda data: base64.b64encode(data).decode(), return_type=str),
    WithJsonSchema({"type": "string", "format": "base64"}),
]


class Phase(StrEnum):
    """Where the robot is in its life: `down` holds no hardware, `up` has the loop ticking and the drives enabled,
    `burning_in` has a burn-in driving it, which `DELETE /burn-in` stops. `estopped` has the e-stop holding the arms
    frozen, torque on, which `POST /robot/release` undoes; `failed` stopped on a fault, which only bringing the robot
    down recovers."""

    DOWN = "down"
    STARTING = "starting"
    UP = "up"
    HOMING = "homing"
    BURNING_IN = "burning_in"
    STOPPING = "stopping"
    ESTOPPED = "estopped"
    FAILED = "failed"


class PresetShape(BaseModel):
    """One shipped workcell: its name, as `GET /workcell/presets/{name}` takes it, and the shape it is."""

    name: str
    variant: str
    arms: anvil.workcell.ArmCount
    leaders: bool


class UploadedEndEffector(BaseModel):
    """An end effector of the customer's own uploaded from the page, by the name its folder was given from the file
    uploaded. `imported` is what it reads as: the `gripper` a follower's description carries, on our motor or
    `{"external": {...}}` the customer's code drives with its CAN IDs empty; the settings its folder `stated` and those
    `resolved`, its moving `joints`, its `mass_kg`, the joints of its URDF that seat it on the flange and place its tool
    point, and every `assumptions` entry reading it made. `camera_links` are
    the links of its URDF a camera rides on. A folder that no longer reads has `error` saying why instead. `wants`,
    on the upload's own reply alone, says what its URDF could not tell of one meant for our motor, for a form to ask;
    and `in_use` whether the saved workcell's robot carries it, which keeps it from being removed."""

    name: str
    imported: GripperImport | None
    camera_links: list[str]
    error: str | None
    wants: str | None
    in_use: bool


class DrawnRobot(BaseModel):
    """A robot as a page draws it before it is saved: its composed `urdf`, each moving joint of it as `GET
    /workcell/urdf/joints` gives the saved one's, and each arm's tool frame link, in actuator order."""

    urdf: str
    joints: list["UrdfJoint"]
    tcp_links: list[str]


class RobotDown(RequestBody):
    """`DELETE /robot`. `dehome` plays the homing run backwards to rest first, when the robot is homed."""

    dehome: bool = True


class ZeroInPlace(RequestBody):
    """`POST /zeroing/zero`: every joint of the workcell's arm `arm` zeroed and saved, `kind` being `working`, zeroed
    where it stands, or `restore`, its working zero put back to the factory zero; the factory zero itself is never
    written. `interface` is the link, else the one the arm is found on."""

    arm: str
    interface: str | None = None
    kind: Literal["working", "restore"] = "working"


class ZeroingStart(RequestBody):
    """`POST /zeroing`: a `sweep`, the arm held passive while someone moves each joint through its range by hand, or the
    `auto` run, which drives the arm into its hard stops by itself once started. `joints` limits a sweep to those
    joints, as `["joint_1", "gripper"]`, and the automatic run to `["joint_1"]`, an OpenYAM's base alone;
    `allow_missing` lets a sweep go on without one that does not answer. `version` zeroes against that version of the
    arm's family rather than the saved workcell's, the build a mount switch makes it."""

    arm: str
    interface: str | None = None
    run: Literal["sweep", "auto"]
    joints: list[str] | None = None
    allow_missing: bool = False
    version: int | None = None


class WorkcellVersion(RequestBody):
    """`PUT /workcell/version`: the saved workcell's arms rebuilt as `version` of their family."""

    version: int


class ZeroingCommit(RequestBody):
    """`POST /zeroing/commit`: `joint` zeroes that one joint of a sweep, which carries on; without it, the run whole."""

    joint: str | None = None


class ZeroingStatus(BaseModel):
    """`GET /zeroing`: the run under way, if any, on which arm and link, and the library's own reports: `armed`, each
    swept joint and whether arming it passive took; `gripper_left_out`, why an automatic run zeroes the arm without its
    gripper; `progress`, the latest poll; `result`, what the last commit zeroed; `stamped`, each motor's record it
    stamped, for a run zeroing against another version; `error`, why reading the run stopped. `polling` while the run
    is being read."""

    run: Literal["sweep", "auto"] | None
    arm: str | None
    interface: str | None
    armed: list[dict[str, Any]] | None
    gripper_left_out: str | None
    polling: bool
    progress: Any
    result: Any
    stamped: Any
    error: str | None


class MotorAddress(RequestBody):
    """A motor on a link, by the address it listens on and the one it replies from."""

    slave: int = Field(ge=0, le=255)
    master: int = Field(ge=0, le=255)


class EnableLink(RequestBody):
    """`PUT /hardware/enabled`: the link and its motors to enable limp, as `GET /hardware` surveyed them, so lighting
    them does not wait on a sweep of the link's every address again."""

    interface: str
    motors: list[MotorAddress]


class ControllerChoice(RequestBody):
    """`POST /robot/controller`: the controller to make active, by the name the runtime knows it by."""

    controller: str


class SimChoice(RequestBody):
    """`PUT /robot/sim`: whether Activate brings the robot up in the sim, rather than on the drives."""

    sim: bool


class SimPick(RequestBody):
    """`POST /robot/sim/pick`: a point of a picture `GET /robot/sim/view` sent, each fraction 0 to 1 from the top left,
    and the picture's width over its height."""

    x_frac: float
    y_frac: float
    aspect_ratio: float


class SimPicked(BaseModel):
    """What the sim's free camera sees at a point of its picture: the body there, by name, the point on it in the sim's
    world frame, and the same point in the robot's own, the frame `tcp` is in and an `ee_pose` target is written in."""

    body: str
    point_m: tuple[float, float, float]
    robot_point_m: tuple[float, float, float]


class ActuatorJoint(BaseModel):
    """An actuator, by its index in actuator order and the arm and joint it drives."""

    actuator: int
    arm: str
    joint: str


class JointFault(BaseModel):
    """A drive reporting a fault: its actuator, its arm and joint, and the status it reports, e.g.
    `CommunicationLoss`."""

    actuator: int
    arm: str
    joint: str
    status: str


class KeepOutBox(RequestBody):
    """A box in the workcell the robot is kept out of, as `anvil.workcell.KeepOutBox` states it: square to the robot
    URDF's root frame, `center_m` its middle and `size_m` its length along each of that frame's axes."""

    name: str
    center_m: Annotated[tuple[float, float, float], LAX]
    size_m: Annotated[tuple[float, float, float], LAX]


class CollisionBox(KeepOutBox):
    """A keep-out box with what happens as the arms close on it."""

    rule: config.CollisionRule = config.CollisionRule()


class Collisions(RequestBody):
    """What happens as a link of one arm closes on one of another arm or of the torso, `self_collision`, as two links
    of one arm close, `within_arm_collision`, and as the arms close on every keep-out box of the workcell, each with its
    own rule, in the workcell's order. Box names are unique: a rule is kept by its box's name. `default_margins_m` is
    the margin a rule doing each action holds unless it states its own. `collision_avoidance` is whether the rules act
    at all: while it is off, as the experimental preference ships, every rule does nothing whatever its action says,
    until `PATCH /preferences` turns it on. A request's last two are passed over."""

    self_collision: config.CollisionRule
    within_arm_collision: config.CollisionRule
    boxes: list[CollisionBox]
    default_margins_m: dict[Annotated[config.CollisionAction, LAX], float] = {
        action: config.default_margin_m(action=action) for action in config.CollisionAction
    }
    collision_avoidance: bool = False


class KeepOutGap(BaseModel):
    """How near the robot stands to one keep-out box: the box, by name, its nearest link, and the gap, meters, zero
    where the robot is inside it."""

    name: str
    link: str
    distance_m: float


class CollisionState(StrEnum):
    """What a collision rule does about something near now: the collision stop holds the arms for it, a rule that only
    warns warns of it, or a rule that holds would hold the arms for it but the run under way, homing or its way back,
    passes the stop by."""

    HOLDING = "holding"
    WARNING = "warning"
    EXEMPT = "exempt"


class NearCollision(BaseModel):
    """One thing a collision rule acts on now: `link` closing on `other_link`, another of the robot's links, or on the
    keep-out box `keep_out`, the other `None`. `distance_m` is the gap as the watch last measured it at the arms'
    measured joints, and `points_m` its two ends, x y z in the world frame, `link`'s first, meters; both `None` where
    it stands farther than the watch measures a hold's gap. `margin_m` and `action` are the rule's, `since` when the
    hold or the warning began, and `why` it as a person reads it. A hold the collision stop took after failing names
    no link."""

    state: CollisionState
    link: str | None
    other_link: str | None
    keep_out: str | None
    distance_m: float | None
    points_m: list[list[float]] | None
    margin_m: float
    action: config.CollisionAction
    since: datetime
    why: str


class NearestPair(BaseModel):
    """The robot's nearest two links that may not touch, and the gap between them, meters, zero where they touch."""

    link_a: str
    link_b: str
    distance_m: float


class PlacedMount(BaseModel):
    """Where one copy of the workcell's unit stands, as `anvil.workcell.Mount` states it — `prefix` names the copy,
    `xyz_m` is its base in the robot URDF's root frame, `yaw_rad` its turn about the vertical and `roll_rad` and
    `pitch_rad` its tilt — and `joint`, the URDF joint that stands it, which the page drags to move it."""

    prefix: str
    xyz_m: tuple[float, float, float]
    yaw_rad: float
    roll_rad: float
    pitch_rad: float
    joint: str


class Preferences(config.Preferences):
    """`GET /preferences` and `PATCH /preferences`: the saved preferences, and `position_limits`, which is no
    preference: every controller holds every joint to its travel, so it is always true and a patch cannot set it."""

    position_limits: Literal[True] = True


class ArmFingers(BaseModel):
    """One arm's gripper, `family/vN`, the finger set it carries, `None` for a gripper whose fingers are its own, and
    every set it takes."""

    arm: str
    gripper: str
    fingers: str | None
    sets: list[str]


class Placement(BaseModel):
    """`GET /workcell/placement`: where each copy of the saved workcell's unit stands, none for one saved before units
    could be placed, which fingers each arm's gripper carries where the stack drives it, and the nearest two links that
    may not touch with every joint at zero, the pose the URDF draws: a gap of zero there is two placed units
    overlapping."""

    mounts: list[PlacedMount]
    fingers: list[ArmFingers]
    nearest_pair: NearestPair | None


class JointMotionLimits(BaseModel):
    """One chain joint's limits: its travel, in the joint's own frame, which its arm's description fixes, and the
    fastest its target moves, degrees per second. `max_dps` is what the workcell holds, every controller's alike;
    `default_max_dps` what the arm ships with, none for an arm Anvil ships no description of; and `top_dps` the most it
    may be set to, the joint's own top speed, none for a joint that states none."""

    name: str
    min_deg: float
    max_deg: float
    max_dps: float
    default_max_dps: float | None
    top_dps: float | None


class ArmMotionLimits(BaseModel):
    """One arm's limits: each chain joint's, in chain order, and the fastest its tool frame moves, meters per second,
    as the workcell holds it and as the arm ships, none for an arm Anvil ships no description of. A leader, moved by
    hand, has no tool frame a controller moves, and its `tcp_max_mps` limits nothing."""

    arm: str
    variant: str
    role: anvil.workcell.Role
    joints: list[JointMotionLimits]
    tcp_max_mps: float
    default_tcp_max_mps: float | None


class MotionLimits(BaseModel):
    """`GET /workcell/limits`: the limits of each arm of the saved workcell's robot, in its order."""

    arms: list[ArmMotionLimits]


# A speed a target moves at: more than nothing, and a number.
type Speed = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class ArmSpeedLimits(RequestBody):
    """How fast one arm moves: each chain joint's target, degrees per second, in chain order, and its tool frame,
    meters per second."""

    max_dps: list[Speed]
    tcp_max_mps: Speed


class SpeedLimitsChange(RequestBody):
    """`PUT /workcell/limits`: how fast each arm of the saved workcell's robot moves, an entry per arm in its order."""

    arms: list[ArmSpeedLimits]


class MountChange(RequestBody):
    """Where the copy of the unit `prefix` names now stands, how far it is turned about the vertical, and how far it is
    tilted, as `anvil.workcell.Mount` states each; one left out keeps what it had."""

    prefix: str
    xyz_m: Annotated[tuple[float, float, float], LAX] | None = None
    yaw_rad: float | None = None
    roll_rad: float | None = None
    pitch_rad: float | None = None


class PlacementChange(RequestBody):
    """`PATCH /workcell/placement`: each mount moved, by its prefix, and each arm's new finger set, by the arm's name; a
    mount or an arm left out keeps what it had."""

    mounts: list[MountChange] = []
    fingers: dict[str, str] = {}


class ReplayFrame(BaseModel):
    """One sample of the loop in a fault replay: `state` is the `state` topic's data, `t_ns` its hw stamp."""

    t_ns: int
    state: dict[str, Any]


class FaultReplay(BaseModel):
    """`GET /robot/fault-replay`: the loop's last seconds before the robot's latest fault, oldest first, sampled at the
    rate the page plays them back at; `at` is when the fault was seen, on the backend's wall clock, and `why` what
    faulted."""

    at: datetime
    why: str
    frames: list[ReplayFrame]


class ArmHomeRow(BaseModel):
    """Where one row of the homing run stands one arm: its chain joints, degrees, as the left or only arm sees them, and
    its gripper's opening, meters."""

    arm: str
    q_deg: list[float]
    grip_m: float


class HomingRow(BaseModel):
    """One row of the homing run, every arm's."""

    arms: list[ArmHomeRow]


class Homing(BaseModel):
    """`GET /workcell/homing`: the saved workcell's homing run, first row the park pose and last the home pose, none
    for arms that ship none; and whether every arm runs the run it ships with rather than one the workcell taught."""

    rows: list[HomingRow]
    shipped: bool


class TcpPose(BaseModel):
    """One arm's tool frame where its measured joints put it, in the world frame, as an `ee_pose` target is written:
    `position_m` x y z and `orientation` a unit quaternion x y z w. On a gripper the stack drives it sits between the
    jaws just back from the fingertips, its z out along the fingers and the jaws closing along its y, so a grasp puts
    it where the object is to be held; on an arm without one it is the flange. `ik_residual_m` is how far from its
    target the `ee_pose` controller's latest solve for the arm ended, meters, which a target out of reach leaves large:
    the arm goes to the nearest pose it can reach instead. 0 before its first solve, `None` while another controller is
    active. `grip_m` is the jaw opening its gripper's measured angle comes to, as an `ee_pose` target's `grip_m` is
    written, `None` for an arm whose gripper the stack does not drive: a little below 0 while the jaws squeeze shut
    past the closed angle the description maps."""

    position_m: list[float]
    orientation: list[float]
    ik_residual_m: float | None = None
    grip_m: float | None = None


class HotMotor(BaseModel):
    """One motor over a protection level now, as `anvil.control.HotMotor` reports it, with the arm and joint its
    actuator is: `sensor` is which of its temperatures is over, `temp_c` what it read, `trips_at_c` where the level
    trips and `cutoff_c` where its drive lets go of the joint."""

    actuator: int
    arm: str
    joint: str
    sensor: anvil.control.TemperatureSensor
    temp_c: int
    trips_at_c: float
    cutoff_c: float
    action: anvil.control.ProtectionAction


class OverloadedMotor(BaseModel):
    """One motor over a torque level now, as `anvil.control.OverloadedMotor` reports it, with the arm and joint its
    actuator is: `tau_nm` what its drive reported, `trips_at_nm` where the level trips, `full_scale_nm` its model's
    torque full scale and `over_for_s` how long it has been over."""

    actuator: int
    arm: str
    joint: str
    tau_nm: float
    trips_at_nm: float
    full_scale_nm: float
    over_for_s: float
    action: anvil.control.ProtectionAction


class UnwatchedMotor(BaseModel):
    """One motor no protection level can be judged for now, as `anvil.control.UnwatchedMotor` reports it, with the arm
    and joint its actuator is, and `why`: its drive has not said the temperature its windings or its driver stage cut
    out at, or has stopped answering."""

    actuator: int
    arm: str
    joint: str
    why: anvil.control.Unwatched


class MotorProtection(BaseModel):
    """What motor protection makes of the robot now: `action` the most severe any motor is over a level for, `None`
    while none is, since `since`; `hot` each motor over a temperature level, the nearest its cutoff first, and
    `overloaded` each over a torque level, the nearest its full scale first; `unwatched` each motor it cannot judge,
    which no level protects, and `unwatched_why` those as a person reads them; and `why` the one that asks for
    `action`, as a person reads it. While `action` is `hold`, `park` or `disable`, nothing new may drive the arms."""

    action: anvil.control.ProtectionAction | None = None
    hot: list[HotMotor] = []
    overloaded: list[OverloadedMotor] = []
    unwatched: list[UnwatchedMotor] = []
    unwatched_why: str | None = None
    since: datetime | None = None
    why: str | None = None


class ProtectionView(BaseModel):
    """`GET /protection`: the limits motor protection holds the robot to, and the ones the SDK ships, which a field
    patched to `null` goes back to."""

    limits: ProtectionLimits
    shipped: ProtectionLimits


class ActivationGuardValues(BaseModel):
    """An `anvil.control.ActivationGuard`: how far a joint may move on its own as Activate takes the arms up, beyond
    how far it was asked to, degrees, and for how long after the activation that is watched, seconds."""

    max_deg: float
    window_s: float


class ActivationGuardView(BaseModel):
    """`GET /activation-guard`: whether each Activate is watched for a joint moving on its own, the guard it is
    watched with, and the one the SDK ships, which a field patched to `null` goes back to."""

    on: bool
    guard: ActivationGuardValues
    shipped: ActivationGuardValues


class CompressionView(BaseModel):
    """`GET /compression`: the settings every compression runs at, and the SDK's defaults, which a field patched to
    `null` goes back to."""

    settings: CompressSettings
    defaults: CompressSettings


class Driving(StrEnum):
    """Who has the arms while the robot is up: the teleop driver, or the policy."""

    TELEOP = "teleop"
    POLICY = "policy"


class EeTarget(BaseModel):
    """One arm's absolute target in the policy's last `ee_pose` command, as an `ee_pose` target is written."""

    position_m: list[float]
    orientation: list[float]
    grip_m: float | None


class PolicyState(BaseModel):
    """`GET /policy`: who has the arms, the teleop driver or the policy, and the policy's side since the robot came up:
    the client it was last named as, the controller the last command it took named, `None` before the first, how many
    commands it took and how many it did not apply while teleop drove, nothing did or a motion had the arms, how long
    ago the client last sent one, either way, `None` before the first, and whether a motion has it paused. `ee_targets`
    is where the last command, an `ee_pose` one, sends each arm, while the policy still drives them there, `None` for an
    arm it held: what a move by a step goes on from, since the arm settles a little short of its target. `None` while
    there is no such command."""

    driving: Driving
    client: str | None
    controller: str | None
    commands: int
    blocked: int
    since_last_sent_s: float | None
    paused: bool
    ee_targets: list[EeTarget | None] | None = None


class CommandNotApplied(BaseModel):
    """`POST /policy/command`'s answer to a command sent while teleop has the arms: taken and dropped, so a policy runs
    on through an intervention and drives again with its first command once the arms are handed back."""

    driving: Driving
    message: str


class DrivingChange(RequestBody):
    """`PUT /driving`: who the arms go to."""

    by: Annotated[Driving, LAX]


class RobotStatus(BaseModel):
    """The robot as `GET /robot` reports it. The loop's numbers are `None` while there is no loop to read. `faults`
    is every drive reporting a fault right now: the robot stays `up` through one, and the page says what to do.
    `estoppable` is whether `POST /robot/estop` has something moving the arms to stop. `started_despite` is each part
    that did not answer when the robot came up with strict start off, which it would otherwise have refused on, and
    `started_with` each warning the readiness check gave of a whole CAN interface as it came up, a motor answering that
    the workcell drives nothing with among them.
    `position_limits` is whether the controllers hold the arms to their travel, which every one of them does, and
    `collision_avoidance` whether the collision rules act on the arms, each `None` while the robot is down.
    `keep_out` is how near the arms stand to each of the workcell's keep-out boxes, as the collision stop last
    looked. `collisions` is what the collision stop holds the arms for and each warning a rule gives now, and while a
    homing run plays each hold it passes by, the hold first, then nearest first; empty while nothing is that near or
    the robot is not up. `tcp` is each arm's tool frame, in the workcell's arm order, empty while there is no loop to
    read, and `q_rad` each actuator's measured position, as a `joint` command's `q_rad` is written, `None` while there
    is none. An actuator whose drive has not answered since the robot came up, or has gone silent, has no measured
    position: its `q_rad` entry is `None`, and so is its arm's `tcp`, or for a gripper's drive only the `tcp`'s
    `grip_m`. `sim` is whether the robot is in the sim: up,
    what it came up on; down, what Activate brings it up on, as `PUT /robot/sim` chose. `hardware_unsupported` is why
    this host cannot drive the hardware, as `anvil.hw.host_unsupported` says, `None` where it can; while it is set,
    `sim` is always true. `cameras_unsupported` is why no UVC camera opens or lists on this host, as
    `anvil.camera.host_unsupported` says, `None` where one can, and `hands_unsupported` why no RealHand opens or scans,
    as `anvil.hw.RealHand.host_unsupported` says. `protection` is what motor protection makes of the motors'
    temperatures and torques, nothing over any level while the robot is down.
    `policy` is who has the arms and what the policy has sent, `None` until the policy is first handed them since the
    robot came up. `t_ns` is the hw interface's stamp on the tick the loop's numbers, `tcp` and `q_rad` were read at, as
    a `state` message from `WS /stream` is stamped: `CLOCK_MONOTONIC` on real drives, simulated time in the sim.
    `achieved_hz` is the loop's ticks per second averaged since the robot came up, not its rate now. Those numbers,
    `t_ns`, `tcp` and `q_rad` are the tick the robot failed on, not live, while `fault_tick` is true.
    `guards_fired_since_activation` is a bitmask, bit n for actuator n as `q_rad` orders them, of the actuators a guard
    clamped since the active controller took over; `guards_fired_since_activation_joints` names the same actuators."""

    phase: Phase
    homed: bool
    sim: bool
    hardware_unsupported: str | None = None
    cameras_unsupported: str | None = None
    hands_unsupported: str | None = None
    estoppable: bool = False
    up_since: datetime | None = None
    active: str | None = None
    controllers: list[str]
    rate_hz: int | None = None
    achieved_hz: float | None = None
    late_us: int | None = None
    total_us: int | None = None
    most_late_us: int | None = None
    guards_fired_since_activation: int | None = None
    guards_fired_since_activation_joints: list[ActuatorJoint] = []
    t_ns: int | None = None
    fault_tick: bool = False
    faults: list[JointFault] = []
    error: str | None = None
    started_despite: list[str] = []
    started_with: list[str] = []
    position_limits: Literal[True] | None = None
    collision_avoidance: bool | None = None
    keep_out: list[KeepOutGap] = []
    collisions: list[NearCollision] = []
    protection: MotorProtection = MotorProtection()
    tcp: list[TcpPose | None] = []
    q_rad: list[float | None] | None = None
    policy: PolicyState | None = None


class ControllerStatus(BaseModel):
    """One controller the runtime holds."""

    name: str
    active: bool


class DriverInfo(BaseModel):
    """One driver the backend has, as `GET /drivers` lists it: whether it can drive the saved workcell and why not,
    what it waits on before it attaches, and the JSON schema of the options it takes."""

    name: str
    title: str
    fits: bool
    reasons: list[str]
    preconditions: list[str]
    options_schema: dict[str, Any]


class DriverAttach(RequestBody):
    """`PUT /driver`: the driver to attach, by name, and its options; those left out take its defaults."""

    name: str
    options: dict[str, Any] = {}


class ReplayCheck(BaseModel):
    """`POST /driver/replay-check`: what replaying an episode on the robot would do, before anything moves. `plan` is a
    line for the operator, `duration_s` how long the episode plays at the speed asked, `warnings` what is worth a look
    but holds nothing up, a different physical robot say, and `refusals` every reason attaching the driver would be
    refused."""

    plan: str
    duration_s: float
    warnings: list[str]
    refusals: list[str]


class DriverState(BaseModel):
    """The attached driver: its name, the options it was attached with, and its own status; with none attached, a
    `None` name and both empty."""

    name: str | None
    options: dict[str, Any]
    status: dict[str, Any]


class HeadsetStatus(BaseModel):
    """`GET /quest`: whether a page is watching the headset and the Quest driver driving with it, whether it is taken
    over to drive with, by the driver or for a page that asked, whether every check that asks for has passed, what
    each check last reported, in the order provisioning runs them, each battery's charge, and what the headset says it
    is. No checks, batteries or about while neither holds its manager."""

    watched: bool
    driving: bool
    prepared: bool
    ready: bool
    checks: list[anvil.apps.QuestCheckStatus]
    batteries: anvil.apps.QuestBatteries | None
    about: anvil.apps.QuestAbout | None


class Engagement(RequestBody):
    """`GET /engagement`: whether the followers mirror their leaders. Off, they hold still and the leaders float, so
    the leaders can be repositioned; turned on, each follower is moved to its leader before mirroring resumes."""

    engaged: bool


class TuningProfileView(TuningProfile):
    """One profile as `GET /tuning/profiles` lists it: why its arm preset cannot be applied to the workcell's robot,
    `null` when it can, whether its controller is on it, which the next robot up starts the controller on, and whether
    it is one every robot ships with, changed since or not."""

    unfit: str | None
    active: bool
    shipped: bool


class ArmPresetView(ArmPreset):
    """One arm preset as `GET /tuning/profiles` lists it: why it cannot be applied to the workcell's robot, `null` when
    it can, the profiles made with it, by number, the gains it holds for each arm of the workcell's robot, in the
    robot's order, `null` for an arm it holds none for and throughout with no workcell to judge it against, and whether
    it is one every robot ships with."""

    unfit: str | None
    profiles: list[int]
    on_arms: list[ArmKindGains | None] | None
    shipped: bool


class GripperPresetView(GripperPreset):
    """One gripper preset as `GET /tuning/profiles` lists it: whether an arm of the workcell carries its gripper,
    `null` with no workcell to judge it against, the profiles made with it, by number, the settings it holds for each
    arm of the workcell's robot, in the robot's order, `null` for an arm carrying another gripper and throughout with
    no workcell, and whether it is one every robot ships with."""

    fits: bool | None
    profiles: list[int]
    on_arms: list[GripperSettings | None] | None
    shipped: bool


class TuningProfiles(BaseModel):
    """`GET /tuning/profiles`: every tuning profile and the arm and gripper presets they are made of, judged against the
    workcell the robot is up with, else the saved one: its arms and the controllers its robot holds. `judged` is false
    with neither, every `unfit` and `fits` then `null`."""

    judged: bool
    profiles: list[TuningProfileView]
    arm_presets: list[ArmPresetView]
    gripper_presets: list[GripperPresetView]


class TuningProfileCreate(RequestBody):
    """`POST /tuning/profiles`: a profile of `controller` made of the arm preset `arm_preset` numbers, one of that
    controller's, and the gripper preset `gripper_preset` numbers, or none."""

    name: Name
    controller: str
    arm_preset: int
    gripper_preset: int | None = None


class TuningProfilePatch(RequestBody):
    """`PATCH /tuning/profiles/{id}`: a new name, another arm preset, another gripper preset (`null` for none); a field
    left out is kept, and a profile has a name and an arm preset, so `null` for either is refused. A profile its
    controller is on is applied again once edited."""

    name: Name | None = None
    arm_preset: int | None = None
    gripper_preset: int | None = None

    @field_validator("name", "arm_preset")
    @classmethod
    def _not_removed(cls, value: object) -> object:
        if value is None:
            # Worded as pydantic's own, which the error handler reads as `<field> should ...`.
            error_type, message = "kept", "Input should be left out to keep it, since a profile always has one"
            raise PydanticCustomError(error_type, message)
        return value


class CalibrationSaved(BaseModel):
    """`GET /controllers/{controller}/settings/calibration`: whether the saved workcell holds the calibration the
    controller runs."""

    saved: bool


class TunedJoint(RequestBody):
    """One chain joint's gains, as a preset takes them."""

    kp: float
    kd: float


class TunedGripper(RequestBody):
    """A gripper's gains and grip assist, as a preset takes them."""

    kp: float
    kd: float
    assist: dict[str, float]


class TunedArm(RequestBody):
    """One arm's tuning as a preset takes it, the parts of a controller's `tuning` entry a preset holds: each chain
    joint's gains and the gripper's settings, `null` for an arm whose gripper no controller tunes."""

    joints: list[TunedJoint]
    gripper: TunedGripper | None


class ArmPresetCreate(RequestBody):
    """`POST /tuning/arm-presets`: a preset of `controller`'s arm gains, those in `tuning`, an entry per arm
    of the workcell's robot in its order, `null` for an arm the controller does not drive; left out, those the
    controller runs now, which needs the robot up."""

    name: Name
    controller: str
    tuning: list[TunedArm | None] | None = None


class ArmPresetPatch(RequestBody):
    """`PATCH /tuning/arm-presets/{id}`: a new name, and new gains: those in `tuning`, as `POST` takes them,
    or with `capture` those its controller runs now. Every profile made with it that its controller is on is applied
    again once edited."""

    name: Name | None = None
    capture: bool = False
    tuning: list[TunedArm | None] | None = None


class GripperPresetCreate(RequestBody):
    """`POST /tuning/gripper-presets`: a preset of `gripper`'s settings (`family/vN`), the first arm's gripper when
    none is named: those in `tuning`, as `POST /tuning/arm-presets` takes it; left out, those `controller` runs now,
    which needs the robot up."""

    name: Name
    controller: str
    gripper: str | None = None
    tuning: list[TunedArm | None] | None = None


class GripperPresetPatch(RequestBody):
    """`PATCH /tuning/gripper-presets/{id}`: a new name, and new settings: those in `tuning`, as `POST
    /tuning/arm-presets` takes it, or those the controller `capture_from` names runs now. Every profile made with it
    that its controller is on is applied again once edited."""

    name: Name | None = None
    capture_from: str | None = None
    tuning: list[TunedArm | None] | None = None


class QuestConfigView(BaseModel):
    """`GET /quest/config`: the Quest's configuration as the attached Quest driver runs it, else as the next attach
    will, for the saved workcell's arm family; every button its `bindings` may bind and every action it may bind one
    to, `scale:<factor>`, `set_scale:<scale>`, `recenter:<left|right>`, `set_motion_frame:<gripper|world>`,
    `switch_profile:<number>`, `annotate:<number>`, the controller switches' `<left|right>` and the axis lock switches'
    `<left|right|both>` taking an argument, and `record_stop` and `toggle_recording` an optional
    `<unlabeled|success|failure>`, the outcome the episode is stopped with."""

    family: str
    attached: bool
    config: QuestConfig
    buttons: list[str]
    actions: list[str]


class AnnotationPresetEdit(RequestBody):
    """One annotation of `PUT /annotation-presets`: `id` as `GET` gave it, or `None` for a new one."""

    id: int | None = None
    key: str = Field(min_length=1)
    value: str = ""


class QuestFeel(RequestBody):
    """`POST /quest/feel`: play one cue on one controller as its haptic is set, as the Settings page lets it be felt."""

    cue: Annotated[anvil.apps.QuestCue, LAX]
    hand: Annotated[anvil.apps.QuestHand, LAX]


class GloveSlotView(BaseModel):
    """One slot of the glove receiver in `GET /gloves`: the glove paired into it, whether that glove has a calibration,
    whether it is streaming, and what it last made of its hand."""

    side: anvil.workcell.Side
    glove: str | None
    calibrated: bool
    streaming: bool
    angles: list[float] | None
    mode: anvil.apps.GloveMode


class FoundHandView(BaseModel):
    """A RealHand found on a CAN link in `GET /gloves`: whether it is open and sent its glove's angles, or why it could
    not be opened, tried again every few seconds; and whether the arm on its side is set up as carrying it: `mount` is
    `ok`, `differs` naming what in `differs`, `unsupported` for an arm its description has no mass on, or `no_arm` for a
    side with no follower."""

    side: anvil.workcell.Side
    link: str
    driven: bool
    error: str | None
    arm: str | None
    mount: Literal["ok", "differs", "unsupported", "no_arm"]
    differs: list[str]


class GloveJobView(BaseModel):
    """A pairing or calibration under way in `GET /gloves`, or the last one's outcome once `done`."""

    kind: Literal["pairing", "calibrating"]
    side: anvil.workcell.Side | None
    pose: anvil.apps.GlovePose | None
    seconds_left: float | None
    error: str | None
    done: bool


class GloveProcedureView(BaseModel):
    """How the gloves are paired and calibrated: the poses in order, how long each is held, and the pairing wait."""

    poses: list[anvil.apps.GlovePose]
    hold_s: float
    pairing_s: float


class GlovesStatus(BaseModel):
    """`GET /gloves`: the glove receiver's slots, or why it is not open; the RealHands found on the CAN links, and
    whether each is driven; and the pairing or calibration under way."""

    receiver_error: str | None
    slots: list[GloveSlotView]
    scanned: bool
    hands: list[FoundHandView]
    job: GloveJobView | None
    procedure: GloveProcedureView


class GloveSide(RequestBody):
    """`POST /gloves/pair`: the slot to pair a glove into."""

    side: Annotated[anvil.workcell.Side, LAX]


class GloveModeChange(RequestBody):
    """`PUT /gloves/mode`: the hand to switch, and the mode to put it in, as its glove's B would."""

    side: Annotated[anvil.workcell.Side, LAX]
    mode: Annotated[anvil.apps.GloveMode, LAX]


class QuestEnabled(RequestBody):
    """`GET /quest/enabled`: which controllers may drive. A disabled one's side trigger reads as released however far
    it is squeezed, as a controller strapped to a glove needs, its mount holding the trigger down; enabled again with
    the trigger squeezed, it clutches in from where the arm stands."""

    left: bool
    right: bool


class KeyboardConfigView(BaseModel):
    """`GET /keyboard/config`: the keyboard's configuration as the attached keyboard driver runs it, else as the next
    attach will; every key its `bindings` may bind and every action it may bind one to."""

    attached: bool
    config: KeyboardConfig
    keys: list[str]
    actions: list[str]


class CameraDevice(RequestBody):
    """`POST /cameras/devices/relink`: the device, as `GET /cameras/devices` lists it."""

    device: str


class UsbControllerRecovery(RequestBody):
    """`POST /cameras/usb-controller/recover`: the device of the camera whose USB controller died, as its status gives
    it, and, on a computer not set up to bring one back without it, the password of the user the web app runs as,
    which sudo asks for; never stored, and never logged."""

    device: str
    password: str | None = None


class CameraControlSet(RequestBody):
    """`PUT /cameras/devices/controls`: one of a device's settings, by the key `GET /cameras/devices/controls` gives it,
    and the value to set it to."""

    device: str
    key: str
    value: int = Field(ge=-(2**63), le=2**63 - 1)


class CameraStatus(BaseModel):
    """One open camera: its name in the workcell, what it looks at, its device (`None` in the sim), the mode it streams,
    the lens fitted to it, the frames a second it delivered over the last two seconds (`None` before its first), the
    frames it delivered and its driver dropped since it opened, whether it is being opened, new, changed or following
    the sim's world into another, and why it stopped delivering, once it has: unplugged, or its device failed, which
    `POST /cameras` opens again. One that failed is said as it failed while it is tried again, not as opening.
    `usb_link` is the USB link its device came up at as it is now, `unknown` in the sim or with nothing there. Its
    serial is the camera's own, `anvil.camera.Camera.serial`, the same at any port and link speed; `None` where it has
    none to give or is not open. `dead_usb_controller` is the PCI address of the USB controller behind its port where
    the last open found nothing there because the kernel gave that controller up, which
    `POST /cameras/usb-controller/recover` brings back; `None` otherwise."""

    name: str
    role: anvil.workcell.CameraRole
    link: str | None
    device: str | None
    serial: str | None
    width_px: int
    height_px: int
    fps: int
    lens: anvil.workcell.Lens
    achieved_fps: float | None
    frames: int
    frames_dropped: int
    opening: bool
    error: str | None
    usb_link: anvil.camera.UsbLink
    dead_usb_controller: str | None


class LensFov(BaseModel):
    """A lens a camera may have fitted, and its horizontal and vertical field of view in degrees."""

    lens: anvil.workcell.Lens
    fov_h_deg: float
    fov_v_deg: float


class RecordingStart(RequestBody):
    """`POST /recording`: the session the episode goes in, the pinned one when `None`, and what its episodes are of
    and who records them, each `None` keeping what the session last said."""

    name: str | None = None
    task: str | None = None
    operator: str | None = None


class SessionCreate(RequestBody):
    """`POST /sessions`: a session by name, a generated one when `None`, what its episodes are of and who records
    them, and whether recording goes into it from now on, the headset's record buttons included."""

    name: str | None = None
    task: str | None = None
    operator: str | None = None
    pin: bool = True


class SessionInfo(BaseModel):
    """One session under the episodes root: its episode count, when its newest episode was written, and whether it is
    the pinned one, where a recording goes when it names no session."""

    name: str
    task: str | None
    operator: str | None
    episodes: int
    modified_at: datetime
    pinned: bool


class SessionRename(RequestBody):
    """`POST /sessions/{name}/rename`: the session's new name, its directory's under the episodes root."""

    name: str


class EpisodesMove(RequestBody):
    """`POST /episodes/move`: each of `episodes`, `<session>/<index>`, into the session `session`, which is made when
    there is none."""

    episodes: list[str]
    session: str


class Discarded(BaseModel):
    """What `DELETE /sessions/{name}/episodes/last` deleted: the episode's index, as `/episodes/{session}/{index}` takes
    it."""

    index: int


class RecordingStop(RequestBody):
    """`DELETE /recording`. `outcome` is how the episode went, `success` or `failure`, and `note` why, both written into
    the file; left out, it is `unlabeled`. `discard` deletes the episode's file once it is finished."""

    discard: bool = False
    outcome: Annotated[anvil.recorder.Outcome, LAX] = anvil.recorder.Outcome.UNLABELED
    note: str | None = None


class ChannelSchema(RequestBody):
    """The schema a channel's messages follow, as `anvil.recorder.Schema` states it: the type it describes, e.g.
    `acme.WristForce`, how it is encoded, e.g. `protobuf` or `jsonschema`, and the schema itself, as base64."""

    name: str
    encoding: str
    data: Base64


class RecordingChannel(RequestBody):
    """`PUT /recording/channels`: a channel of a client's own, a sensor's say, as `anvil.recorder.Channel` states it:
    its topic, e.g. `/wrist/force`, how its messages are encoded, and the schema they follow, required for all but
    JSON, CBOR and msgpack. Preferred encodings: `json` and `protobuf`, the two an export to LeRobot reads fields of.
    Also recorded, and drawn by Foxglove, but never exported: `cdr`, `ros1`, `flatbuffer`, `cbor` and `msgpack`."""

    topic: str
    message_encoding: str
    channel_schema: ChannelSchema | None = Field(default=None, alias="schema")

    def channel(self) -> anvil.recorder.Channel:
        """As the SDK states it, refused as it refuses one."""
        schema = self.channel_schema
        return anvil.recorder.Channel(
            topic=self.topic,
            message_encoding=self.message_encoding,
            schema=None
            if schema is None
            else anvil.recorder.Schema(name=schema.name, encoding=schema.encoding, data=schema.data),
        )


class DeclaredChannel(RecordingChannel):
    """`GET /recording/channels`: a channel declared, and whether an export to LeRobot reads its fields, which it does
    of the encodings `anvil.recorder.EXPORTED_ENCODINGS` names."""

    exported: bool

    @classmethod
    def of(cls, channel: anvil.recorder.Channel) -> "DeclaredChannel":
        schema = channel.schema
        return cls(
            topic=channel.topic,
            message_encoding=channel.message_encoding,
            schema=None
            if schema is None
            else ChannelSchema(name=schema.name, encoding=schema.encoding, data=schema.data),
            exported=channel.message_encoding in anvil.recorder.EXPORTED_ENCODINGS,
        )


class LoggedMessage(RequestBody):
    """One message on a declared channel, encoded as it says, as base64, and `t_ns`, when its source took it on the
    box's `CLOCK_MONOTONIC`, and after the episode began; `None` stamps it as the web app writes it, all a program off
    the box can give."""

    topic: str
    data: Base64
    t_ns: int | None = Field(default=None, ge=0, lt=2**64)


class LoggedMessages(RequestBody):
    """`POST /recording/messages`: messages, written in order into the episode being recorded."""

    messages: list[LoggedMessage]


class LiveStatus(BaseModel):
    """The live view to Foxglove: the port it serves on, the preferences' `foxglove_live_port`, `None` while it does
    not, which is while the preferences' `foxglove_live` is off or the robot is down; and why its last start failed,
    until it is turned off, moved to another port or starts."""

    port: int | None
    error: str | None


class RecordingStatus(BaseModel):
    """The episode being recorded, if one is, and what went wrong, if anything did: why it stopped being written, or
    why the last start failed. `starting` while a start is under way, before the episode's file is open. `elapsed_s`
    is how long it has been recording on the box's monotonic clock, which neither a page's clock nor a step in the
    box's wall clock moves. `can_good_pct` and `frames_good_pct` are the episode's so far, as `Episode` has them, `None`
    while nothing is being recorded or nothing has been counted. An episode is stopped before the disk under it fills,
    and `error` says so."""

    recording: bool
    starting: bool
    path: str | None
    session: str | None
    started_at: datetime | None
    elapsed_s: float | None
    error: str | None
    can_good_pct: float | None
    frames_good_pct: float | None


class GoodShares(BaseModel):
    """The `shares` topic: of the frames the loop sent the drives, the share they answered, and of the frames the worst
    camera sent, the share that arrived, as percentages over `window`, what the header judges the CAN and the cameras
    by. Under `episode`, the episode being recorded's, as `RecordingStatus` has them, `None` between episodes; over the
    last few seconds, `None` while nothing was sent over them."""

    window: config.HealthWindow
    can_good_pct: float | None
    frames_good_pct: float | None


class Viewer(BaseModel):
    """`GET /viewer`: whether the page asking is the box's own screen, which sees the cameras however they are set and
    alone changes who else does."""

    on_the_box: bool


class Disk(BaseModel):
    """The disk the episodes root is on: what is free and how big it is, and `low` while it has less free than a
    recording needs to start."""

    free_bytes: int
    total_bytes: int
    low: bool


class Episode(BaseModel):
    """One episode on disk, `<episodes root>/<session>/<index>.mcap`. `recorded_at` is when its first message was
    logged, by the wall clock, and `modified_at` when its file was last written, which a relabel, an annotation or a
    compression moves. `duration_s` is its first message to its last;
    `can_good_pct` the share of the frames the drives were sent that they answered, and `frames_good_pct` the share of
    its worst camera's frames the recorder got. Each `None` for a file not finished, or one older than the count.
    `message_count` and `topic_count` are what the file holds, `None` for one not finished; `cameras` the cameras it
    recorded, by name; `outcome` how whoever stopped it, or relabeled it since, said it went, `None` for one never
    stopped, `note` why, where they said, and `relabeled` whether it was relabeled after it was stopped; `annotations`
    each thing said about it since, as `key: value`. `compressed` once its cameras are H.264 rather than the JPEGs
    recorded, `compressing` while that is being done, and `queued` while it waits to be, for a Compress or for
    auto-compress. `finished` once its file is whole: not while it is being recorded, and never for one cut off by a
    crash or a power cut, which can be downloaded or deleted and nothing more.
    """

    session: str
    index: int
    size_bytes: int
    modified_at: datetime
    recorded_at: datetime | None
    duration_s: float | None
    can_good_pct: float | None
    frames_good_pct: float | None
    message_count: int | None
    topic_count: int | None
    cameras: list[str]
    outcome: anvil.recorder.Outcome | None
    note: str | None
    annotations: list[str]
    relabeled: bool
    compressed: bool
    finished: bool
    compressing: bool
    queued: bool


class EpisodePick(RequestBody):
    """Every episode of each of `sessions` and each of `episodes`, `<session>/<index>`."""

    sessions: list[str] = []
    episodes: list[str] = []


class ExportChoicesAsk(EpisodePick):
    """`POST /lerobot/choices`: the episodes picked, and the `features` an export of them would be given, `None` for
    the ones it has when it is given none."""

    features: list[config.ExportFeature] | None = None


class DatasetExportStart(EpisodePick):
    """`POST /lerobot/datasets`: the episodes picked into one new LeRobot dataset named `name`, `None` for its first
    session's name and the time, its videos encoded with `codec`, its frames those of `anchor_camera`, `None` for the
    first camera by name, `fallback_task` the task of an episode recorded without one, `None` for `unspecified`, and
    its columns `features`, in order, `None` for the joints and every camera the episodes recorded, the `features` of
    `POST /lerobot/choices`."""

    name: str | None = None
    codec: Annotated[anvil.recorder.VideoCodec, LAX] = anvil.recorder.VideoCodec.H264
    anchor_camera: str | None = None
    fallback_task: str | None = None
    features: list[config.ExportFeature] | None = None


class ExportChannel(BaseModel):
    """One channel every episode picked holds, as `anvil.recorder.ExportChannel` states it: its topic, how its messages
    are encoded, whether a program of the customer's logged it rather than the recorder writing it, each number in it
    a feature can take, by its path, and why an export reads none of them, where it cannot, as for a channel that is
    neither JSON nor protobuf."""

    topic: str
    message_encoding: str
    logged: bool
    fields: list[str]
    refused: str | None


class ExportChoices(BaseModel):
    """What the episodes picked offer an export, as `anvil.recorder.ExportChoices` states it: the features an export
    of them has when it is given none, the cameras every one of them recorded, and every other channel they all
    hold; and why the SDK refuses an export of them with the features asked about, `None` where it does not."""

    features: list[config.ExportFeature]
    cameras: list[str]
    channels: list[ExportChannel]
    refused: str | None


class Dataset(BaseModel):
    """A LeRobot dataset on the box, `exporting` while it is being written, when it has nothing else to say yet: its
    episodes and frames at `fps`, and its size on disk."""

    name: str
    exporting: bool
    episodes: int | None = None
    frames: int | None = None
    fps: int | None = None
    size_bytes: int | None = None
    modified_at: datetime | None = None


class EpisodeOutcome(RequestBody):
    """`PUT /episodes/{session}/{index}/outcome`: how the episode went, and the note saying why, `None` for none."""

    outcome: Annotated[anvil.recorder.Outcome, LAX]
    note: str | None = None


class BurnInStart(RequestBody):
    """`POST /burn-in`: the mount a yam is bolted to, `None` for the default, `table`, and for a robot with one
    sequence; the pose to resume a run at, the poses before it counted as done in the first cycle, so a run stopped at
    `pose` resumes there with its `cycles` less the ones it finished; when to stop, at the end of a pose, after `cycles`
    passes or `duration_s` of running, whichever comes first, or never with neither; the average speed of each pose's
    largest joint move; how far off its target a chain joint, and a gripper, which a grip assist can hold a few degrees
    off by design, is said to be off target; and whether a drive down, or a joint off target, freezes the run where the
    arms are rather than being said as it goes on."""

    mount: Literal["table", "stand"] | None = None
    start_pose: int = Field(default=0, ge=0)
    cycles: int | None = Field(default=None, ge=1)
    duration_s: float | None = Field(default=None, gt=0)
    # Up to where a run in the sim stays on the lines the clearance check holds clear: an openarm at 90 °/s lags off
    # them into its pedestal.
    joint_speed_dps: float = Field(default=30.0, gt=0, le=60.0)
    max_error_deg: float = Field(default=10.0, gt=0)
    # Past the 7° a gripper sits off under its grip assist in the sim; a gripper that does not open or close at all is
    # off by most of its stroke.
    gripper_max_error_deg: float = Field(default=30.0, gt=0)
    freeze_on_fault: bool = False
    freeze_on_error: bool = False


class BurnInActuator(BaseModel):
    """One actuator of a burn-in's account: its worst tracking error, the range it reached and the range it was asked
    for in degrees (`None` before any, and the gripper's asked one always), and the hottest its drive and winding
    ran."""

    name: str
    peak_error_deg: float
    reached_deg: tuple[float, float] | None
    asked_deg: tuple[float, float] | None
    peak_mos_c: int
    peak_rotor_c: int


class BurnInStatus(BaseModel):
    """`GET /burn-in`: the run under way, or the last one's account. `mounts` are the ones this workcell has a
    sequence for, empty for one with a single sequence; `mode` is running, paused or frozen while one runs; `lines`
    are its last 200 lines, newest last."""

    running: bool
    mode: str | None
    mounts: list[str]
    mount: str | None
    sequence: str | None
    pose: int | None
    poses: int | None
    cycle: int | None
    run_s: float
    poses_done: int
    faults: int
    freezes: int
    first_fault: str | None
    started_at: datetime | None
    error: str | None
    lines: list[str]
    actuators: list[BurnInActuator]


class InspectionActuator(BaseModel):
    """One actuator of a recorded episode: the arm and the motor in it, as the episode's own workcell names them."""

    arm: str
    joint: str
    gripper: bool


class Intervention(BaseModel):
    """A span of an episode teleop drove after taking the arms from the policy, DAgger's correction: from `start_s`
    until it handed them back, or the episode ended, at `end_s`, both counted as `EpisodeInspection.t_s` is."""

    start_s: float
    end_s: float


class EpisodeInspection(BaseModel):
    """`GET /episodes/{session}/{index}/inspect`: what the page's Inspect draws of an episode. `t_s` is each
    `/robot/state` sample's log time from the first, as an annotation's `t_s` counts too, and `q_rad` that sample's
    position per actuator, at most 600 of them, evenly spread. `cameras` are the cameras recorded, each frame fetched
    by its own time from its first with `GET .../inspect/frame`. `interventions` are read from the episode's `driving`
    events, in order."""

    duration_s: float
    actuators: list[InspectionActuator]
    t_s: list[float]
    q_rad: list[list[float]]
    cameras: list[str]
    interventions: list[Intervention]


class EpisodeAnnotation(RequestBody):
    """One thing said about an episode, a `key` and its `value`: on the whole episode where `t_s` is `None`, else pinned
    `t_s` seconds after its first tick, as `EpisodeInspection.t_s` counts. The file holds it as a log time, to the
    nanosecond, which a page's numbers could not carry."""

    key: str = Field(min_length=1)
    value: str
    t_s: float | None = None


class CanCard(BaseModel):
    """The PCIe CAN card the box has, the SUNIX SDC a devbox carries, by its PCI address, and why it is lost where it
    is. A card knocked off the PCIe bus stays enumerated, but its config space reads all ones, or its links' error
    counters pin at 511 while they still report themselves active. A PCIe reset does not bring it back; cutting its
    power does, with `POST /system/can-card/recover` or a reboot."""

    address: str
    lost: str | None


class CanCardRecovery(RequestBody):
    """`POST /system/can-card/recover`: the password of the user the web app runs as, which sudo asks for; never stored,
    and never logged."""

    password: str | None = None


class SystemInfo(BaseModel):
    """`GET /system`: what is running, and where. `page_build` names the build of the page the box serves, `None`
    while it serves none: a page that finds it changed since it loaded is out of date, and reloads. `can_card` is the
    box's PCIe CAN card, `None` on a box without one."""

    anvil_version: str
    backend_version: str
    hostname: str
    page_build: str | None
    can_card: CanCard | None


class SoftwareStatus(BaseModel):
    """`GET /system/software`: the anvil-web and anvil-robotics releases this machine runs; the newest anvil-web on
    PyPI, and the newest anvil-robotics the installed anvil-web runs on, each `None` until PyPI answers; whether this
    machine runs a beta, which makes those and the update take betas in; whether an update is running now; what to run
    instead of the Update button, for a web app installed some other way than `uv tool`; whether the update takes the
    user's password, which it does where the web app is a service on a machine set up before setup let it update without
    one; and the last lines of the last update's output."""

    installed: str
    sdk: str
    latest: str | None
    sdk_latest: str | None
    update_available: bool
    betas: bool
    updating: bool
    command: str | None
    needs_password: bool
    log: list[str]


class SoftwareUpdate(RequestBody):
    """`POST /system/software/update`: the password of the user the web app runs as, which sudo asks for where the web
    app is a service on a machine set up before setup let it update without one, never stored and never logged; and
    whether to install the newest beta, where it is newer than the newest final release, as `anvil-web update --betas`
    does."""

    password: str | None = None
    betas: bool = False


class BetaRelease(BaseModel):
    """`GET /system/software/beta`: the newest anvil-web on PyPI and the newest anvil-robotics the installed anvil-web
    runs on, betas among them, and whether either is newer than what this machine runs."""

    latest: str | None
    sdk_latest: str | None
    update_available: bool


class WebPort(BaseModel):
    """`GET /system/port`: the port the web app serves on now, the one saved for it to serve on, which it takes at its
    next start, and whether the page can restart it, as it can where the web app runs as a service systemd restarts."""

    port: int
    saved: int
    restartable: bool


class PortChange(RequestBody):
    """`PUT /system/port`: the port to restart the web app onto; the one it serves on now just restarts it."""

    port: int = Field(ge=MIN_PORT, le=MAX_PORT)


class HostSetup(BaseModel):
    """`GET /system/setup`: whether this computer has what a Quest needs from it, adb and on Linux the headset's USB
    rule, and what compressing an episode needs, ffmpeg; and whether setting either up takes the user's password, which
    it does on Linux, where it runs as root."""

    quest: bool
    ffmpeg: bool
    needs_password: bool


class HostSetupRequest(RequestBody):
    """`POST /system/setup/<what>`: the password of the user the web app runs as, which sudo asks for on Linux; never
    stored, and never logged."""

    password: str | None = None


class RemoteSupport(BaseModel):
    """`GET /system/remote-support`: whether remote support is installed on this box, starts with it, and runs now. It
    is how Anvil reaches the box to help."""

    installed: bool
    enabled: bool
    active: bool


class RemoteSupportChange(RequestBody):
    """`PUT /system/remote-support`: on or off, now and at every boot, and the password of the user the web app runs
    as, which switching it as root takes; never stored, and never logged."""

    enabled: bool
    password: str | None = None


class PageEvent(RequestBody):
    """`POST /telemetry/events`: something only the page knows happened, named as Amplitude names events, with what it
    carries, in the session the page keeps: the start of this browser's run of events, milliseconds since the Unix
    epoch."""

    event: str = Field(min_length=1)
    properties: dict[str, Any] = {}
    session_id: int = Field(gt=0, le=2**64 - 1)


class PageFrame(RequestBody):
    """One frame of a stack the page's JavaScript was thrown through: the script's URL, the function, its line and
    column, and the debug ID the build stamped the script with, which Sentry finds its source map by."""

    file: str
    function: str
    line: int = Field(ge=1)
    column: int | None = Field(default=None, ge=1)
    debug_id: str | None = None


class PageException(RequestBody):
    """An error the page's JavaScript threw: its type by name, what it says, and its stack, outermost first."""

    type: str
    value: str
    frames: list[PageFrame]


class PageCrash(RequestBody):
    """`POST /telemetry/errors`: an error the page caught in its own code, as `mechanism` caught it, on the page at
    `path` in the browser `user_agent` names; `causes` what it was made from, its cause first, as React wraps an error
    it recovered from; `component_stack` the components it was drawing, where React says."""

    exception: PageException
    causes: list[PageException] = []
    mechanism: Literal["react", "onerror", "onunhandledrejection"]
    path: str
    user_agent: str
    component_stack: str | None = None


class NetworkInterface(BaseModel):
    """One network interface of the box: `kind` one of wifi, ethernet, can, virtual; its addresses bar link-local
    ones; the Wi-Fi network it is on, where it is one and says; whether it carries the default route."""

    name: str
    kind: Literal["wifi", "ethernet", "can", "virtual"]
    up: bool
    addresses: list[str]
    ssid: str | None
    default_route: bool


class NetworkStatus(BaseModel):
    """`GET /system/network`: the box's interfaces, the one carrying the default route, whether the internet answered
    a connection just now, and where another machine on the box's network opens the page."""

    interfaces: list[NetworkInterface]
    default_route: str | None
    internet: bool
    page_urls: list[str]


class ProjectCreate(RequestBody):
    """`POST /projects`: the new project's name, its directory under the `projects_root` preference and its package's
    name, which ends in a letter or digit, as a Python package's does."""

    name: Annotated[str, StringConstraints(pattern=r"^[a-z]([a-z0-9_-]{0,62}[a-z0-9])?$")]


class Project(BaseModel):
    """A project `POST /projects` made: where it is on the box."""

    path: str


class ErrorCode(StrEnum):
    """What a client branches on in an error: one cause each, always answered with the same status."""

    # 400
    BAD_REQUEST = "bad_request"
    # 403
    CAMERAS_PRIVATE = "cameras_private"
    FOREIGN_ORIGIN = "foreign_origin"
    PASSWORD_REQUIRED = "password_required"  # noqa: S105  a code, not a password
    WRONG_PASSWORD = "wrong_password"  # noqa: S105  a code, not a password
    # 404
    NOT_FOUND = "not_found"
    NO_WORKCELL = "no_workcell"
    # 405
    METHOD_NOT_ALLOWED = "method_not_allowed"
    # 409
    ALPHA_OFF = "alpha_off"
    ALREADY_COMPRESSED = "already_compressed"
    ALREADY_RECORDING = "already_recording"
    BURN_IN_FROZEN = "burn_in_frozen"
    BURN_IN_PAUSED = "burn_in_paused"
    BURN_IN_RUNNING = "burn_in_running"
    BUSY = "busy"
    COMPRESSING = "compressing"
    DRIVER_ATTACHED = "driver_attached"
    DRIVES_DOWN = "drives_down"
    ESTOPPED = "estopped"
    EXISTS = "exists"
    EXPORTING = "exporting"
    FAILED = "failed"
    GLOVES_NOT_READY = "gloves_not_ready"
    IN_USE = "in_use"
    LINKS_HELD = "links_held"
    MOTOR_PROTECTION = "motor_protection"
    NO_BURN_IN = "no_burn_in"
    NO_CAMERAS = "no_cameras"
    NO_CAN_CARD = "no_can_card"
    NO_DOCS = "no_docs"
    NO_EPISODE = "no_episode"
    NO_KEYBOARD_DRIVER = "no_keyboard_driver"
    NO_POLICY = "no_policy"
    NO_QUEST_DRIVER = "no_quest_driver"
    NO_ROBOT = "no_robot"
    NO_RUN = "no_run"
    NO_SUDO = "no_sudo"
    NO_UV = "no_uv"
    NOT_A_TOOL = "not_a_tool"
    NOT_DEAD = "not_dead"
    NOT_EXPORTING = "not_exporting"
    NOT_IDLE = "not_idle"
    NOT_INSTALLED = "not_installed"
    NOT_RECORDING = "not_recording"
    NOT_RUNNING = "not_running"
    NOT_SERVING = "not_serving"
    NOT_SIM = "not_sim"
    NOT_STOPPED = "not_stopped"
    NOTHING_DRIVING = "nothing_driving"
    PAUSED = "paused"
    POLICY_DRIVING = "policy_driving"
    ROBOT_UP = "robot_up"
    RUNNING = "running"
    STOPPING = "stopping"
    UPDATING = "updating"
    # 413
    TOO_LARGE = "too_large"
    # 422
    CAN_CARD_LOST = "can_card_lost"
    DRIVER_DOESNT_FIT = "driver_doesnt_fit"
    NO_HARDWARE = "no_hardware"
    NO_MODE = "no_mode"
    NO_SEQUENCE = "no_sequence"
    NOT_AN_EPISODE = "not_an_episode"
    NOT_HOMED = "not_homed"
    NOTHING_PICKED = "nothing_picked"
    NOTHING_TO_COMPRESS = "nothing_to_compress"
    PROFILE_DOESNT_FIT = "profile_doesnt_fit"
    READINESS_FAILED = "readiness_failed"
    REFUSED = "refused"
    UNDECLARED = "undeclared"
    UNFINISHED = "unfinished"
    UNKNOWN_STATE = "unknown_state"
    # 500
    COMMAND_FAILED = "command_failed"
    INTERNAL = "internal"
    UNDECODABLE = "undecodable"
    UV_FAILED = "uv_failed"
    # 502
    PYPI_UNREACHABLE = "pypi_unreachable"
    # 503
    CAMERA_NOT_OPEN = "camera_not_open"
    HW_FAULT = "hw_fault"
    NO_FFMPEG = "no_ffmpeg"
    UNREACHABLE = "unreachable"
    # 504
    NO_FRAME = "no_frame"
    TIMED_OUT = "timed_out"
    # 507
    DISK_FULL = "disk_full"


class ErrorBody(BaseModel):
    """Every error the API replies with. `findings` is the readiness report's, for a robot that would not come up."""

    code: ErrorCode
    message: str
    findings: list[anvil.hw.Finding] | None = None


# A refusal while the robot is not up. A message names the route that would do what it asks, with the page's word for
# it in parentheses, since the page shows the same message.
NOT_UP = "the robot is not up; POST /robot (Activate) first"


class ApiError(Exception):
    """A refusal the backend states itself, with the HTTP status and the code a client branches on, one of
    `ErrorCode`'s."""

    def __init__(
        self, status_code: int, code: str, message: str, findings: list[anvil.hw.Finding] | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.body = ErrorBody(code=ErrorCode(code), message=message, findings=findings)


class Event(BaseModel):
    """What happened: `kind` one of phase, fault, driver, settings, recording, lerobot, refused, collision as the
    collision stop takes hold of the arms and lets them go, camera for a camera restarted because it came up at USB 2
    or a USB controller brought back,
    headset for what a headset button did, to an episode or to how the headset drives, and button for each headset
    button press, its `fields` the `action` it was bound to as the binding table spells it, `held` (`true` or `false`)
    and, when the app refused it, `refused`; `t_ns` on the backend host's CLOCK_MONOTONIC and `at` on its wall clock."""

    kind: str
    message: str
    t_ns: int
    at: datetime
    fields: dict[str, str] = Field(default_factory=dict)


class LogLine(BaseModel):
    """One line the backend logged, at INFO or above."""

    at: datetime
    level: str
    logger: str
    message: str


class StreamTopic(BaseModel):
    """One topic of `WS /api/v1/stream`, as `GET /api/v1/stream/topics` lists it."""

    name: str
    description: str


class CanLink(BaseModel):
    """One CAN link as the kernel counts it since it came up, and its controller's state (`ERROR-ACTIVE`, `BUS-OFF`)
    and error counters; `None` where the host does not say, as in a sim. `up` is whether it is brought up, `bus` what
    its adapter is plugged into (`usb`, `pci`) and `bitrate` its bits per second. `arm` is the arm the robot drives on
    it, while it is up; then `present` says whether its adapter is still plugged in, and `replugged` whether it was
    unplugged and plugged back in since, which leaves the robot's drives on it unreached until it comes up again; each
    `None` where nothing is known of it, as in a sim. `entered_warning`, `entered_passive` and `entered_bus_off` count
    the times its controller went into each error state since it came up."""

    interface: str
    arm: str | None = None
    present: bool | None = None
    replugged: bool | None = None
    up: bool | None
    bus: str | None
    bitrate: int | None
    state: str | None
    rx_packets: int | None
    tx_packets: int | None
    rx_errors: int | None
    tx_errors: int | None
    rx_dropped: int | None
    tx_dropped: int | None
    rx_error_counter: int | None
    tx_error_counter: int | None
    entered_warning: int | None
    entered_passive: int | None
    entered_bus_off: int | None


class SurveyedMotor(BaseModel):
    """A motor that answered at a joint address, and what it says about itself; any read that failed is `None`.
    `record` is its identity record, as text."""

    slave: int
    master: int
    firmware: str | None
    record: str | None
    mode: str | None
    timeout_ms: int | None
    status: str | None
    position_deg: float | None
    temp_mos_c: int | None
    temp_rotor_c: int | None


class Candidate(BaseModel):
    """A shipped arm the motors on one interface could be, and its motors that did not answer."""

    variant: str
    family: str
    missing: list[str]


class Identified(BaseModel):
    """Which shipped arm one interface carries, as the SDK judges it: every candidate, those missing fewest motors
    first, the family those share where it is one, and the side and role the motors' records name."""

    candidates: list[Candidate]
    family: str | None
    side: anvil.workcell.Side | None
    role: anvil.workcell.Role | None


class SurveyedInterface(BaseModel):
    """One CAN link the host has, the motors that answered on it and which arm they are. `named_for` is the bus a
    workcell declares that the link's name stands for, as `follower_l` for `can0`; `error` is why it could not be read,
    or why the read ended early, as on a link that is up but unplugged."""

    interface: str
    named_for: str | None
    error: str | None
    can_state: str | None
    bit_rate_bps: int | None
    rx_errors: int
    tx_errors: int
    motors: list[SurveyedMotor]
    identified: Identified | None


class DetectedArm(BaseModel):
    """One arm of a detected workcell, the link it is on and what put it there: its drives' identity `records`, being
    the `only` link, the link's name (`link_name`), or a `guess` that someone should confirm; and `could_be_on`, every
    link it could be on, those someone chooses between."""

    arm: str
    interface: str
    placed_by: Literal["records", "only", "link_name", "guess"]
    could_be_on: list[str]


class DetectedPreset(BaseModel):
    """A shipped workcell the links could be, by preset name, with its arms placed. `records_ignored` where the
    drives' records made no workcell and the motors alone did; `undriven`, the links with motors none of its arms is
    on, empty where it is what is plugged in."""

    name: str
    records_ignored: bool
    arms: list[DetectedArm]
    undriven: list[str]


class ReachArm(BaseModel):
    """One follower's reach envelope: `joint` is its first chain joint in `GET /workcell/urdf`, below the unit the
    voxels stand in, the link that unit hangs off `world` by; `voxels` are little-endian int16 index triplets, base64,
    each voxel's center `(index + 0.5) * voxel_m` in that unit's frame."""

    joint: str
    voxels: str


class ReachEnvelope(BaseModel):
    """Where each follower of the saved workcell can reach, as committed for its variant: the voxels' side, meters,
    and one envelope per follower."""

    voxel_m: float
    arms: list[ReachArm]


class UrdfJoint(BaseModel):
    """One moving joint of the robot's URDF and the actuator it follows: `scale * q[actuator] + offset`, of the `state`
    topic's `q`; `arm` and `joint` name that actuator's motor, as `GET /hardware`'s joints do, `tau_max_nm` its model's
    torque full scale, what its `tau` is a share of, and `travel_rad` the actuator's `[lower, upper]` travel, of its
    `q`. All five are `None` for a joint nothing drives. A joint of an external gripper follows the customer's code
    instead: `external` numbers it in the `state` topic's `external_q`, and it is `scale * external_q[external] +
    offset`, `None` for any other joint."""

    name: str
    actuator: int | None
    external: int | None
    scale: float
    offset: float
    arm: str | None
    joint: str | None
    tau_max_nm: float | None
    travel_rad: list[float] | None


class ExternalPositions(RequestBody):
    """`PUT /robot/external/commanded` and `PUT /robot/external/reported`: a position for each of some joints of an
    external gripper, by its name in the composed URDF, radians or meters for a prismatic one, as
    `{"right_claw_joint": 0.4}`."""

    q: dict[str, float]


class LiveJoint(BaseModel):
    """One actuator of the running robot, as its drive last reported it."""

    actuator: int
    arm: str
    name: str
    status: str
    fault: bool
    temp_mos_c: int
    temp_rotor_c: int


class HardwareReport(BaseModel):
    """`GET /hardware`. `probe` while the robot is down, whether the sim or the hardware is chosen: every link
    surveyed, every shipped workcell they could be, and the saved workcell's readiness report. `live` or `sim` while it
    is up: its joints off the loop, `None` once a fault stopped the loop reporting, and the link each arm is on with its
    counters."""

    source: Literal["probe", "live", "sim"]
    interfaces: list[SurveyedInterface] | None = None
    presets: list[DetectedPreset] | None = None
    report: anvil.hw.Report | None = None
    joints: list[LiveJoint] | None = None
    links: list[CanLink] | None = None
    aliased: list[str] | None = None
    error: str | None = None


class MotorDetails(BaseModel):
    """`GET /motors/{arm}/{joint}`: what one motor says about itself, `identity` and `registers` as the library reads
    them. `kept` when it was read before the robot came up rather than just now: the robot running has the bus, and
    nothing here changes but by commissioning the motor, which needs the robot down."""

    arm: str
    joint: str
    interface: str
    slave_id: int
    master_id: int
    read_at: datetime
    kept: bool
    identity: Any
    registers: list[dict[str, Any]]
