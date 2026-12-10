"""Where the backend keeps what it saves, and its own preferences: what the operator last chose, not the SDK's."""

import functools
import importlib.metadata
import json
import logging
import os
import threading
from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple

import anvil.apps
import anvil.control
import anvil.hw
import anvil.recorder
from pydantic import (
    BaseModel,
    Field,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
)

from .port import DEFAULT_PORT, MAX_PORT, MIN_PORT, PREFERENCES
from .sim import Sim

logger = logging.getLogger(__name__)
# Held by every change to the preferences, from its read to its write, and by every read: Windows refuses to rename the
# new file over one another thread has open. Reentrant, for a change that reads them too.
_saving = threading.RLock()

# What the backend keeps for itself is hidden, and shown through the page; what it records is the operator's, in a
# folder of the home a terminal finds at once, named for anvil so it is never a folder of their own.
WORKCELL_PATH = Path.home() / ".anvil" / "workcell.json"
# The grippers of the customer's own uploaded from the page, a folder each; a workcell carrying one reads its meshes.
END_EFFECTORS_DIR = Path.home() / ".anvil" / "end-effectors"
# The preferences, in a home's `.anvil`: this user's, or, read by `anvil-web setup` as root, the service's user's.
PREFERENCES_PATH = Path.home() / PREFERENCES
# Where preferences that are not JSON are moved before a save replaces them, kept for whoever wants to see what they
# said.
UNREADABLE_PREFERENCES_PATH = PREFERENCES_PATH.with_suffix(".json.unreadable")
# Where a preference this release could not read is kept, by its name, once a change replaces it in the file.
REPLACED_PREFERENCES_PATH = PREFERENCES_PATH.with_suffix(".json.replaced")
# The key the file holds its version under, `PREFERENCES_VERSION`; a file saved before versions is 1.
VERSION_KEY = "version"
# The key the file names the release that saved it under, e.g. `anvil-web 2.0.0`: said for whoever reads the file,
# read by nothing.
SAVED_BY_KEY = "saved_by"
SAVED_BY = f"anvil-web {importlib.metadata.version('anvil-web')}"
# What the operator records, exports and writes on the box, each a folder of one in the home, unless the preferences
# point it elsewhere.
ANVIL_ROOT = Path.home() / "anvil"
DEFAULT_EPISODES_ROOT = ANVIL_ROOT / "data"
# Where the LeRobot datasets exported on the box go, a directory each; apart from the episodes, which are sessions.
DEFAULT_LEROBOT_EXPORTS_ROOT = ANVIL_ROOT / "lerobot-exports"
# Where the uv projects made from the page go, a directory each.
DEFAULT_PROJECTS_ROOT = ANVIL_ROOT / "projects"
# How long a retuned gain takes to get where it was sent, bounded: below the floor a retune is as good as a step, which
# the ramp exists to prevent, and above the ceiling an Activate leaves the arms limp for longer than anyone waits.
DEFAULT_GAIN_SLEW_S = 1.0
MIN_GAIN_SLEW_S = 0.1
MAX_GAIN_SLEW_S = 10.0
# How far from the controller a kept Quest pivot may sit, either way, in meters: quest-teleop's `PIVOT_MAX_M` as it was
# when version 3 began, which `_pivot_near_the_wrist` brings an older file's into.
PIVOT_MAX_M = 0.5
# The port the live view serves on until Settings saves another: the one Foxglove's Open connection offers first, so a
# viewer gives only the box's address.
DEFAULT_FOXGLOVE_LIVE_PORT = 8765
# The slowest a teleop driver sends its command: a controller holds a command older than 100 ms stale, so a slower one
# would go stale between every two and the arms stutter.
MIN_COMMAND_HZ = 10.0
# The share of frames lost, percent, past which the header's health and an episode's data are called lossy.
DEFAULT_LOST_PCT = 5.0
# How near two of the robot's links may come while closing before the collision stop holds the arms: the library's own,
# and up to a hand's width.
DEFAULT_COLLISION_MARGIN_M = anvil.control.CollisionStop.DEFAULT_MARGIN_M
MAX_COLLISION_MARGIN_M = 0.1
# How near the arms may close before a rule that only warns warns: far enough out to steer away in time, where a hold's
# can sit at the stop's own.
DEFAULT_WARN_MARGIN_M = 0.02
# What a keep-out box is drawn in until the operator picks a color of its own.
DEFAULT_BOX_COLOR = "#4f7cac"
# Kept while the robot is up, and while an episode is recorded, holding the episode's path: found at startup, they say
# the backend before this one stopped without bringing the robot down, or without finishing the episode.
UP_MARKER_PATH = Path.home() / ".anvil" / "up"
RECORDING_MARKER_PATH = Path.home() / ".anvil" / "recording"
# Kept from an update's start, holding the releases it updated from: found at startup, it says whether the update took.
UPDATE_MARKER_PATH = Path.home() / ".anvil" / "updating"
# Where faulthandler dumps every thread's stack as a signal kills the backend, for `anvil-web report-exit` to report, or
# the next start where nothing did; emptied at every start.
CRASH_TRACE_PATH = Path.home() / ".anvil" / "crash-trace"
# The world a robot brought up in the sim stands in, its cameras rendered there, set up as it is first wanted in the
# preferences' `sim_scene`. Whether the robot comes up in it is the preferences' `sim`; `anvil-web serve --sim-server`
# only says where a server already runs.
SIM_WORLD = Sim(address=None, scene=lambda: load_preferences().sim_scene)
# Where the page is served, which the address it is opened at carries; `anvil-web serve --host` and `--port` set them.
# Every interface, so the page is reachable from a laptop on the LAN as well as from the box.
EVERY_INTERFACE = "0.0.0.0"  # noqa: S104  binding every interface is the point
HOST = EVERY_INTERFACE
# The port this process serves on, which `anvil-web serve` sets from `--port`, else the one Settings saved.
PORT = DEFAULT_PORT
# Whether `anvil-web serve` runs its own command again once it stops: the restart Settings asks of a web app run by
# hand, which nothing else would start again.
SERVE_AGAIN = False


class Drives(StrEnum):
    """Who drives the arms once the robot is up: teleop alone, the policy alone, or both, teleop first and the arms
    handed between them."""

    TELEOP = "teleop"
    POLICY = "policy"
    BOTH = "both"


class CollisionAction(StrEnum):
    """What happens as the arms close on a keep-out box, or on themselves, nearer than the margin: `hold` holds them
    short, a driver kept attached and driving away let through; `warn` holds nothing, and buzzes the Quest; `off`
    watches nothing. The robot's status says what each holds the arms for, or warns of, while it does."""

    HOLD = "hold"
    WARN = "warn"
    OFF = "off"


class HealthWindow(StrEnum):
    """What the header's CAN and camera health count the frames lost over: the episode being recorded, and nothing
    between episodes, or the last 10 or 60 seconds, recording or not."""

    EPISODE = "episode"
    LAST_10_S = "10s"
    LAST_60_S = "60s"


class Tint(StrEnum):
    """What the 3D view tints each link by, as a share of its motor's limit: `torque` against the motor's full scale,
    `temperature` its windings' against the cutoff its drive reads, `limits` how near the joint stands to either end of
    its travel; `off` tints none."""

    OFF = "off"
    TORQUE = "torque"
    TEMPERATURE = "temperature"
    LIMITS = "limits"


def default_margin_m(action: CollisionAction) -> float:
    """The margin a rule doing `action` holds unless the operator gives it another."""
    return DEFAULT_WARN_MARGIN_M if action == CollisionAction.WARN else DEFAULT_COLLISION_MARGIN_M


# The margin is stated in every reply, and the page states it in every request, so its schema has it required where
# a default that hangs on the action would leave it optional.
class CollisionRule(BaseModel, extra="forbid", json_schema_extra={"required": ["margin_m"]}):
    """What happens as the arms close on one keep-out box, or on themselves: `action`, once nearer than `margin_m`,
    which is the action's default unless stated. A box is drawn in `color` and listed under `group`, none for the empty
    string; the robot's own rule uses neither."""

    action: CollisionAction = CollisionAction.HOLD
    margin_m: float = Field(
        default_factory=lambda stated: default_margin_m(action=stated.get("action", CollisionAction.HOLD)),
        ge=0.0,
        le=MAX_COLLISION_MARGIN_M,
    )
    color: str = Field(default=DEFAULT_BOX_COLOR, pattern=r"^#[0-9a-fA-F]{6}$")
    group: str = ""

    @model_serializer(mode="wrap")
    def _margin_left_out_at_its_default(self, handler: SerializerFunctionWrapHandler, info: SerializationInfo):  # noqa: ANN202  pydantic takes a return type as the rule's JSON schema
        """Leaves the margin out with the other defaults where it is its action's, which pydantic cannot see of a
        default that hangs on the action, so a later release's default reaches it; and always states the action, whose
        default differs between the rules that hold one, so a rule never reads back as another's."""
        dumped = handler(self)
        if info.exclude_defaults:
            dumped["action"] = self.action.value if info.mode == "json" else self.action
            if self.margin_m == default_margin_m(action=self.action):
                dumped.pop("margin_m", None)
        return dumped


class ActivationGuardSetting(BaseModel, extra="forbid"):
    """Whether Activate watches for a joint moving on its own as the drives take the arms up, letting every arm go limp
    should one move further than the SDK's `anvil.control.ActivationGuard` allows, and the fields of that guard an
    operator set, each `None` being the SDK's own."""

    on: bool = True
    max_deg: float | None = None
    window_s: float | None = None

    def guard(self) -> anvil.control.ActivationGuard | None:
        """The guard each Activate is watched with, the SDK's with the fields set laid over it; `None` while off."""
        if not self.on:
            return None
        return anvil.control.ActivationGuard(max_deg=self.max_deg, window_s=self.window_s)


class SetupGuide(BaseModel, extra="forbid"):
    """How far the setup guide got: the steps the operator finished, by the page's name for each, and whether the
    operator asked not to be shown it again."""

    completed: list[str] = []
    hidden: bool = False


class FramePreset(StrEnum):
    """A set of coordinate frames the 3D views draw, found on whatever robot they show: `main` the world's and each
    hand's tool frame, `hands` the tool frames alone, `bases` the world's and each unit's and arm's base, `all` every
    link's, `none` no frame, and `custom` the links picked by name."""

    MAIN = "main"
    HANDS = "hands"
    BASES = "bases"
    ALL = "all"
    NONE = "none"
    CUSTOM = "custom"


class ViewFrames(BaseModel, extra="forbid"):
    """Which coordinate frames the 3D views draw: a `preset`, or the URDF links picked by name under `custom`; whether
    each drawn is named, in names `name_size_px` tall. Without a preset, as a file saved before there were any, the
    switches say it, each its own: the world's, each unit's base, each arm's base and every link's."""

    world: bool = False
    units: bool = False
    arms: bool = False
    links: bool = False
    names: bool = False
    preset: FramePreset | None = None
    custom: list[str] = []
    name_size_px: float = Field(default=11.0, ge=8.0, le=20.0)


class Gains(BaseModel, extra="forbid"):
    """One joint's position and velocity gains."""

    kp: float
    kd: float
    # The joint's speed limit, as a file another release saved may state it: kept as read and never applied, since the
    # workcell holds the speed limits.
    max_dps: float | None = None


class ArmKindGains(BaseModel, extra="forbid"):
    """One controller's tuning of every arm of one kind, a variant (`family/vN`) in a role, or of the one arm of that
    kind named `arm`, which it holds over the kind's: its joints' gains, chain order."""

    variant: str
    role: str
    arm: str | None = None
    joints: list[Gains]
    # The tool frame's speed limit, kept and never applied as `Gains.max_dps` is.
    tcp_max_mps: float | None = None


class ArmPreset(BaseModel, extra="forbid"):
    """A named setting of one controller's arm gains, for each kind of arm the robot had when it was saved and for each
    arm tuned apart from the first of its kind, shared by every profile that names it. Gravity corrections are
    calibration, not tuning, so a preset carries none."""

    id: int
    name: str
    controller: str
    arms: list[ArmKindGains]


class TuningProfile(BaseModel, extra="forbid"):
    """A named tuning of one controller, switched to as one: the arm preset it runs the arms on, and the gripper preset
    it runs the grippers on, `None` leaving the grippers as they run."""

    id: int
    name: str
    controller: str
    arm_preset: int
    gripper_preset: int | None = None


class GripperSettings(BaseModel, extra="forbid"):
    """One gripper's gains and grip assist, as a preset holds them."""

    kp: float
    kd: float
    assist: dict[str, float]


class GripperPreset(GripperSettings, extra="forbid"):
    """A named setting of one gripper's gains and grip assist, shared by every profile that names it and applied to
    every arm carrying that gripper, `family/vN`, but those in `arms`: each arm tuned apart from the first carrying it,
    by name, with its own."""

    id: int
    name: str
    gripper: str
    arms: dict[str, GripperSettings] = {}


class AnnotationPreset(BaseModel, extra="forbid"):
    """An annotation defined ahead of recording, `key` and `value`, e.g. `contact` and `cup`, which a Quest button bound
    to `annotate:<id>`, or the page, pins to the moment it is pressed in the episode being recorded."""

    id: int
    key: str = Field(min_length=1)
    value: str = ""


class AnnotationPresets(BaseModel, extra="forbid"):
    """Every annotation defined ahead of recording, numbered from `next_id` so a number a button is bound to never means
    two things."""

    presets: list[AnnotationPreset] = []
    next_id: int = 1


class TuningStore(BaseModel, extra="forbid"):
    """Every tuning profile and the arm and gripper presets they are made of, numbered from `next_id` so a number never
    means two things, and the profile each controller was last switched to, by controller, which the next robot up
    starts on. Of the profiles and presets every robot ships with, `anvil_web.tuning` adds them as it reads this, and
    the file holds only those someone changed, under the shipped one's number, and in `shipped_deleted` the numbers of
    those someone deleted."""

    profiles: list[TuningProfile] = []
    arm_presets: list[ArmPreset] = []
    gripper_presets: list[GripperPreset] = []
    next_id: int = 1
    active: dict[str, int] = {}
    shipped_deleted: list[int] = []


class GloveCalibration(BaseModel, extra="forbid"):
    """One UDCap glove's calibration, as `anvil.apps.GloveCalibration` holds it: each of its twelve bend sensors flat,
    and bent."""

    flat: list[float]
    bent: list[float]


class JointsSource(BaseModel, extra="forbid"):
    """A source of a `VectorFeature`, as `anvil.recorder.Joints` states one: every actuator's position as the tick
    measured it, or as the same tick commanded it."""

    kind: Literal[anvil.recorder.Joints.MEASURED, anvil.recorder.Joints.COMMANDED]


class FieldsSource(BaseModel, extra="forbid"):
    """A source of a `VectorFeature`, as `anvil.recorder.Fields` states one: the numbers at `paths` of the latest
    message on `topic`, a channel recorded as JSON or protobuf, a frame left out as stale once that message is older
    than `max_age_ns`, `None` for the SDK's own measure of it."""

    kind: Literal["fields"]
    topic: str
    paths: list[str]
    max_age_ns: int | None = Field(default=None, ge=0, lt=2**64)


class VectorFeature(BaseModel, extra="forbid"):
    """A feature of a LeRobot dataset holding numbers, as `anvil.recorder.VectorFeature` states one: its name in the
    dataset, e.g. `observation.state`, and what fills a row, one source after another."""

    kind: Literal["vector"]
    key: str
    sources: list[Annotated[JointsSource | FieldsSource, Field(discriminator="kind")]]


class VideoFeature(BaseModel, extra="forbid"):
    """A feature of a LeRobot dataset holding one camera's frames as video, as `anvil.recorder.VideoFeature` states
    one: its name in the dataset, e.g. `observation.images.wrist`, and the camera."""

    kind: Literal["video"]
    key: str
    camera: str


type ExportFeature = Annotated[VectorFeature | VideoFeature, Field(discriminator="kind")]


class Preferences(BaseModel, extra="forbid"):
    """What the operator last chose: the teleop driver the command center offers first, with its options, and who drives
    once the robot is up, teleop, the policy or both, and whether a policy deployed runs with DAgger, where episodes are
    recorded, LeRobot datasets exported and projects made, the pinned session, which a recording that names none goes
    into, the setup guide's progress, the Quest's configuration and the keyboard's, their bindings among them, the
    leaders' force feedback, the temperatures short of a drive's cutoff and the shares of a motor's torque at which the
    robot is warned of, held, parked or disabled, whether the robot comes up only when every check passes and every
    camera opens, or with as much of it as answers, how far a joint may move on its own as Activate takes the arms up
    before they are let go limp, whether every controller holds the arms to their joint limits, what
    happens as the arms close on themselves and on each keep-out box, and how near the arms are let come to themselves
    before they are held, how long a retuned gain takes to get where it was sent, the tuning profiles, the annotations
    an operator pins, whether every finished episode is compressed while the robot is idle and the settings each
    compression runs at, whether the robot is served live to Foxglove while it is up, and the port it is served on,
    whether Activate brings the robot up in the sim rather than on the drives, which only `PUT /robot/sim` changes, and
    the scene the sim stands it in, the port the web app serves on, which only `PUT /system/port` changes, which
    experimental features the page shows, each on its own: collision avoidance, and driving RealHands from UDCap gloves,
    with each glove's calibration by its name, and whether the 3D view draws where each gripper can reach, what it tints
    each link by, whether it draws the pose the arms are told to go to, a flash on each joint a guard or a limit clamps,
    each gripper's trail and which cameras' views with their live images, which coordinate frames the 3D views draw, and
    whether Inspect draws an episode's arms in 3D; whether the cameras' images are shown only on the box's own screen,
    which only that screen changes; what the header's health counts the frames lost over and the share lost past which
    it warns; the share of an episode's data lost past which the episode is marked lossy; and the features the last
    export to LeRobot was given."""

    driver: str | None = None
    options: dict[str, Any] = {}
    drives: Drives = Drives.TELEOP
    # Whether a deployed policy runs with DAgger, teleop stepping in to correct it: kept while another control drives,
    # so choosing Deploy a policy picks it up, and `drives` is `both` for it then.
    dagger: bool = False
    sim: bool = False
    # The scene the sim stands the robot in, one of `sim.offered_scenes()`, from the next Activate; none is its stand's.
    sim_scene: str | None = None
    # Where `anvil-web serve` listens without a `--port`, which only `PUT /system/port` changes, restarting onto it.
    port: int = Field(default=DEFAULT_PORT, ge=MIN_PORT, le=MAX_PORT)
    # Factories, so the OpenAPI schema does not carry the home of whoever generated it.
    episodes_root: Path = Field(default_factory=lambda: DEFAULT_EPISODES_ROOT)
    lerobot_exports_root: Path = Field(default_factory=lambda: DEFAULT_LEROBOT_EXPORTS_ROOT)
    projects_root: Path = Field(default_factory=lambda: DEFAULT_PROJECTS_ROOT)
    # The features the Export to LeRobot dialog was last told to export, which it opens on; none is the SDK's own for
    # whichever episodes are picked: the joints, and every camera they recorded.
    lerobot_features: list[ExportFeature] | None = None
    pinned_session: str | None = None
    setup_guide: SetupGuide = SetupGuide()
    # The Quest's configuration as last edited, by arm family, each the fields of its wire that differ from the one
    # shipped for that family, which the Quest driver attaches with laid over the shipped one.
    quest_configs: dict[str, dict[str, Any]] = {}
    # The keyboard's configuration as last edited, the fields of its wire that differ from the shipped one, which its
    # driver attaches with laid over the shipped one; none is the shipped one.
    keyboard_config: dict[str, Any] | None = None
    # The fields of the leader_follower controller's force feedback an operator set, laid over the library's as a robot
    # with leaders comes up; none is the library's.
    force_feedback: dict[str, Any] | None = None
    # The fields of the SDK's motor protection limits an operator set, laid over the shipped ones as a robot comes up,
    # and at once for one that is up; none is the shipped ones.
    motor_protection: dict[str, Any] | None = None
    # Whether Activate waits for every drive but the grippers', every CAN interface and every camera to answer, rather
    # than bringing the robot up without what did not.
    strict_start: bool = True
    activation_guard: ActivationGuardSetting = ActivationGuardSetting()
    # A link of one arm and one of another arm, or of the torso the arms stand on.
    self_collision: CollisionRule = CollisionRule()
    # Two links of one arm, which are not watched unless asked: an arm's own links come near as it moves.
    within_arm_collision: CollisionRule = CollisionRule(action=CollisionAction.OFF)
    # By the box's name in the workcell; a box with none of its own is held at the defaults.
    keep_out_rules: dict[str, CollisionRule] = {}
    # Every controller's gains slew to a retune over this, and from limp to their tuning at Activate.
    gain_slew_s: float = Field(default=DEFAULT_GAIN_SLEW_S, ge=MIN_GAIN_SLEW_S, le=MAX_GAIN_SLEW_S)
    tuning: TuningStore = TuningStore()
    annotation_presets: AnnotationPresets = AnnotationPresets()
    auto_compress: bool = False
    # The fields of the SDK's compression settings an operator set, laid over its defaults for every compression; none
    # is the defaults.
    compression: dict[str, Any] | None = None
    # Off as it ships: it serves every interface the page does, with nothing encrypted or authenticated.
    foxglove_live: bool = False
    # Where the live view listens, which a viewer's address ends in.
    foxglove_live_port: int = Field(default=DEFAULT_FOXGLOVE_LIVE_PORT, ge=MIN_PORT, le=MAX_PORT)
    collision_avoidance: bool = False
    udcap_gloves: bool = False
    glove_calibrations: dict[str, GloveCalibration] = {}
    view_reach_envelope: bool = False
    view_tint: Tint = Tint.TORQUE
    view_target_ghost: bool = True
    view_clamp_flash: bool = False
    view_gripper_trails: bool = False
    view_episode_replay_3d: bool = True
    # Whether the 3D view draws each camera's view, by its name, so a merge-patch turns one alone; one not named is.
    view_frustums: dict[str, bool] = {}
    view_frames: ViewFrames = ViewFrames()
    cameras_on_box_only: bool = False
    # Whether a camera found at USB 2 though it links at USB 3, a RealSense D405, is restarted once before the cameras
    # open, which most often brings it to USB 3; Restart it on Settings > Cameras does so either way.
    restart_usb2_cameras: bool = True
    # Whether a USB controller the kernel gave up as dead is bound again before the cameras open, which brings the
    # camera on it back without a reboot; Bring it back on the camera's card does so either way.
    recover_usb_controllers: bool = True
    health_window: HealthWindow = HealthWindow.EPISODE
    # The share of frames lost over the health window past which the header's CAN tile turns red and its camera tile
    # yellow, percent.
    health_lost_pct: float = Field(default=DEFAULT_LOST_PCT, ge=0, le=100)
    # The share of an episode's joint or image data lost past which its dot turns from amber to red, percent.
    episode_lost_pct: float = Field(default=DEFAULT_LOST_PCT, ge=0, le=100)


class LinkRules(NamedTuple):
    """What happens as two of the robot's links close on one another: two of one arm, `within_arm`, and one of an arm
    and one of another arm or the torso, `between_arms`."""

    within_arm: CollisionRule
    between_arms: CollisionRule


def link_rules(preferences: Preferences) -> LinkRules:
    """What happens as the robot's links close on one another: nothing while collision avoidance, still experimental, is
    off."""
    if not preferences.collision_avoidance:
        off = CollisionRule(action=CollisionAction.OFF)
        return LinkRules(within_arm=off, between_arms=off)
    return LinkRules(within_arm=preferences.within_arm_collision, between_arms=preferences.self_collision)


def box_rule(preferences: Preferences, keep_out: str) -> CollisionRule:
    """What happens as the arms close on the keep-out box named `keep_out`: nothing while collision avoidance, still
    experimental, is off."""
    if not preferences.collision_avoidance:
        return CollisionRule(action=CollisionAction.OFF)
    return preferences.keep_out_rules.get(keep_out, CollisionRule())


class _Saved(NamedTuple):
    """The preferences file as this release reads it."""

    preferences: Preferences
    # Each top-level field this release does not know, or cannot read, as the file has it, which a save writes back
    # untouched unless it changed that field: what a newer release saved is still there when it runs again.
    kept: dict[str, Any]
    # Where a save moves the file before it writes, when this release reads none of it: a newer release's, or one that
    # is not JSON. Left in place until then, so a rollback that changes nothing loses nothing.
    aside: Path | None


# What was said of the file as it was read, which a read on every request says once.
_said: set[str] = set()


def load_preferences() -> Preferences:
    """The saved preferences: the defaults for each field the file does not state, and for each it states that this
    release cannot read; the defaults throughout while none have been saved, or when the file is not JSON or a newer
    release saved it, since this one may misread what it says."""
    with _saving:
        return _read().preferences


def _read() -> _Saved:
    if not PREFERENCES_PATH.exists():
        return _Saved(preferences=Preferences(), kept={}, aside=None)
    try:
        saved = json.loads(PREFERENCES_PATH.read_text())
        version = saved.pop(VERSION_KEY, 1)
        saved.pop(SAVED_BY_KEY, None)
        if version > PREFERENCES_VERSION:
            why = f"a newer release saved them, as version {version}, and this one reads up to {PREFERENCES_VERSION}"
            return _unread(aside=PREFERENCES_PATH.with_suffix(f".json.v{version}"), why=why)
        for step in STEPS[version - 1 :]:
            saved = step(saved)
    except (ValueError, TypeError, AttributeError) as error:  # not UTF-8, not JSON, or not an object with a version
        return _unread(aside=UNREADABLE_PREFERENCES_PATH, why=f"they do not read: {error}")
    known = {name: value for name, value in saved.items() if name in Preferences.model_fields}
    kept = {name: value for name, value in saved.items() if name not in known}
    try:
        return _Saved(preferences=Preferences.model_validate(known, extra="ignore"), kept=kept, aside=None)
    except ValidationError as error:
        unreadable = {str(problem["loc"][0]) for problem in error.errors() if problem["loc"]}
        _say(
            f"the preferences at {PREFERENCES_PATH} state {', '.join(sorted(unreadable))} as this release cannot read, "
            f"so their defaults hold and the file keeps what it says: {error}"
        )
    readable = {name: value for name, value in known.items() if name not in unreadable}
    kept |= {name: known[name] for name in unreadable}
    return _Saved(preferences=Preferences.model_validate(readable, extra="ignore"), kept=kept, aside=None)


def _unread(aside: Path, why: str) -> _Saved:
    _say(f"the preferences at {PREFERENCES_PATH} are passed over, so the defaults hold, since {why}")
    return _Saved(preferences=Preferences(), kept={}, aside=aside)


def _say(message: str) -> None:
    if message not in _said:
        _said.add(message)
        logger.warning(message)


def differences(shipped: dict[str, Any], kept: dict[str, Any]) -> dict[str, Any]:
    """Each field of `kept`, a configuration's wire, that differs from `shipped`'s, whole: what the preferences keep of
    a configuration, so a later release's shipped one reaches every field nobody changed. Laid back over the shipped
    one, `{**shipped, **kept}`, it is the configuration."""
    return {name: value for name, value in kept.items() if shipped.get(name) != value}


# Each step reads a file of one version as the next, `STEPS[n - 1]` the one from version n, and a file is read through
# every step from its version on. A step is added, and the version goes up with it, only when a file the last release
# saved would no longer read as it meant: a field added with a default is not that, nor one removed, which a newer
# release's file keeps for it, and since only what differs from the defaults is saved, a default changed is not either.
def _axis_locks_as_a_setting(saved: dict[str, Any]) -> dict[str, Any]:
    """Version 1 to 2: a Quest button bound to an axis lock carried the lock, `toggle_axis_lock:left:gripper:z`, and
    each arm's `axis_lock` holds it now, the button naming only the arms. An arm takes the lock of the first button
    naming it, presses before holds, and one no button named the shipped lock."""
    for kept in saved.get("quest_configs", {}).values():
        locks: list[str | None] = [None, None]
        for table in ("bindings", "holds"):
            names = kept.get(table, {})
            for button in anvil.apps.QUEST_BUTTONS:
                verb, _, argument = names.get(button, "").partition(":")
                arms, _, lock = argument.partition(":")
                if verb != "toggle_axis_lock" or not lock:
                    continue
                names[button] = f"{verb}:{arms}"
                for index in {"left": (0,), "right": (1,)}.get(arms, (0, 1)):
                    locks[index] = locks[index] or lock
        if any(locks):
            shipped = anvil.apps.QuestConfig().axis_lock or [None, None]
            kept["axis_lock"] = [lock or shipped[index] for index, lock in enumerate(locks)]
    return saved


def _pivot_near_the_wrist(saved: dict[str, Any]) -> dict[str, Any]:
    """A Quest configuration's `pivot_m` is held to within 0.5 m of the controller, and one kept further out, which
    swung the target past every arm and failed the robot on the first turn of the hand, reads as that bound on its side,
    so the rest of the configuration still reads."""
    for kept in saved.get("quest_configs", {}).values():
        if isinstance(pivot_m := kept.get("pivot_m"), int | float):
            kept["pivot_m"] = max(-PIVOT_MAX_M, min(pivot_m, PIVOT_MAX_M))
    return saved


def _refused_values_dropped(saved: dict[str, Any]) -> dict[str, Any]:
    """The Quest configurations and the motor protection limits are checked closer, so of each one kept, a field whose
    value a check now refuses is dropped, its shipped value holding: a protection level a motor at room temperature
    would trip, say, or a Quest haptic burst that buzzes on for minutes. A teleop driver's chosen `command_hz` under
    `MIN_COMMAND_HZ` is dropped the same way, its driver's default holding."""
    quest_configs = saved.get("quest_configs", {})
    for family, kept in quest_configs.items():
        try:
            shipped = json.loads(anvil.apps.QuestConfig.shipped(family=family).to_json())
        except anvil.Error:
            continue
        quest_configs[family] = _readable(kept=kept, check=functools.partial(_quest_config_checked, shipped=shipped))
    options = saved.get("options", {})
    if isinstance(options.get("command_hz"), int | float) and options["command_hz"] < MIN_COMMAND_HZ:
        del options["command_hz"]
    if saved.get("motor_protection"):
        saved["motor_protection"] = (
            _readable(
                kept=saved["motor_protection"],
                check=lambda fields: anvil.control.ProtectionLimits.from_json(wire=json.dumps(fields)),
            )
            or None
        )
    return saved


def _quest_config_checked(fields: dict[str, Any], shipped: dict[str, Any]) -> None:
    anvil.apps.QuestConfig.from_saved(wire=json.dumps(shipped | fields)).validate()


def _readable(kept: dict[str, Any], check: Callable[[dict[str, Any]], object]) -> dict[str, Any]:
    """`kept` less the fields `check` refuses, dropped one at a time, each the first whose absence lets the rest read,
    then, where no one field is to blame, each that does not read alone; none of it when that leaves nothing to drop."""

    def reads(fields: dict[str, Any]) -> bool:
        try:
            check(fields)
        except (anvil.Error, ValueError, TypeError):
            return False
        return True

    fields = dict(kept)
    while fields and not reads(fields=fields):
        without = ({name: value for name, value in fields.items() if name != dropped} for dropped in fields)
        if (rest := next((rest for rest in without if reads(fields=rest)), None)) is not None:
            fields = rest
            continue
        alone = {name: value for name, value in fields.items() if reads(fields={name: value})}
        fields = alone if len(alone) < len(fields) else {}
    return fields


def _checked_closer(saved: dict[str, Any]) -> dict[str, Any]:
    """Version 2 to 3: a Quest pivot kept too far out reads as the bound, then whatever a closer check refuses is
    dropped."""
    return _refused_values_dropped(saved=_pivot_near_the_wrist(saved=saved))


STEPS: tuple[Callable[[dict[str, Any]], dict[str, Any]], ...] = (_axis_locks_as_a_setting, _checked_closer)
# The version of the preferences' format, saved beside them.
PREFERENCES_VERSION = len(STEPS) + 1


def update_preferences(change: Callable[[Preferences], Preferences]) -> Preferences:
    """Saves what `change` makes of the saved preferences, one change at a time, so of two at once each keeps the
    other's rather than the last overwriting the first. A file this release reads none of is moved aside first, and
    said."""
    with _saving:
        saved = _read()
        preferences = change(saved.preferences)
        before, after = saved.preferences.model_dump(), preferences.model_dump()
        kept = {name: value for name, value in saved.kept.items() if before.get(name) == after.get(name)}
        if replaced := {name: value for name, value in saved.kept.items() if name not in kept}:
            _keep_replaced(replaced=replaced)
        if saved.aside is not None:
            PREFERENCES_PATH.replace(saved.aside)
            logger.warning(
                "the preferences at %s are kept at %s, and this save replaces them", PREFERENCES_PATH, saved.aside
            )
        _save(preferences=preferences, kept=kept)
    return preferences


def _keep_replaced(replaced: dict[str, Any]) -> None:
    """Keeps each preference in `replaced`, by its name, as the file stated it before a change replaced it, since this
    release could not read it; one replaced before under the same name gives way."""
    try:
        earlier = json.loads(REPLACED_PREFERENCES_PATH.read_text())
    except (OSError, ValueError):
        earlier = {}
    REPLACED_PREFERENCES_PATH.write_text(json.dumps(earlier | replaced, indent=2))
    names = ", ".join(sorted(replaced))
    logger.warning(
        "%s, which this release could not read, were changed; what they said is kept in %s",
        names,
        REPLACED_PREFERENCES_PATH,
    )


def _save(preferences: Preferences, kept: dict[str, Any]) -> None:
    """Writes only what differs from the defaults, beside the file and renamed over it, so a default a later release
    changes reaches every field nobody set, and a power cut leaves the old preferences or the new, never a torn file."""
    PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    partial = PREFERENCES_PATH.with_suffix(".json.partial")
    with partial.open("w") as file:
        stated = preferences.model_dump(mode="json", exclude_defaults=True)
        json.dump({VERSION_KEY: PREFERENCES_VERSION, SAVED_BY_KEY: SAVED_BY, **kept, **stated}, file, indent=2)
        file.flush()
        os.fsync(file.fileno())
    partial.replace(PREFERENCES_PATH)
