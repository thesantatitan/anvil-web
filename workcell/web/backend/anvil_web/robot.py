"""The robot resource: the hw interface, the controllers and the runtime ticking them, built when asked and released
when brought down, so an idle backend holds no hardware.

Every transition takes one lock and a request that finds it held is refused as busy rather than queued: two operators
clicking at once get one motion. Motions run on a worker thread that releases the lock when it is done, so a route
returns at once and the phase says where the motion is.
"""

import json
import logging
import queue
import threading
import time
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from types import ModuleType  # noqa: TC003  no TYPE_CHECKING blocks here
from typing import Any

import anvil
import anvil.apps
import anvil.camera
import anvil.control
import anvil.hw
import anvil.kinematics
import anvil.workcell
from anvil._telemetry import track

from . import config, network, protection, tuning
from .drivers import DRIVERS, Driver, episode_replay, leader_follower, quest
from .headset import Headset
from .live import Live
from .models import (
    NOT_UP,
    ActuatorJoint,
    ApiError,
    CollisionState,
    Driving,
    HotMotor,
    JointFault,
    KeepOutGap,
    MotorProtection,
    NearCollision,
    OverloadedMotor,
    Phase,
    PolicyState,
    RobotStatus,
    TcpPose,
    UnwatchedMotor,
)
from .policy import Policy
from .recorder import Recording
from .stream import Hub

# The loop
RATE_HZ = 500
# How long a homing, rehoming or dehoming run may take before it is called stuck. Its legs are timed from the arms'
# tip speed, so this is a ceiling.
MOTION_TIMEOUT_S = 30.0
# A drive's status while it has not answered for a few ticks, and while it is enabled.
SILENT = "CommunicationLoss"
ENABLED = "Enabled"
# How often a wait on the loop looks again.
POLL_S = 0.005
# How long a controller just made active may take to slew its gains to its tuning before a burn-in sends to it: the
# longest slew the preferences allow, and a margin.
RAMP_TIMEOUT_S = config.MAX_GAIN_SLEW_S + 5.0
# How often the page's view of the arms against the keep-out boxes, and of whether the collision stop holds them, is
# brought up to date.
CLEARANCE_PERIOD_S = 0.05
# How often the motor watch is shown the loop: often enough to time a torque held for a second or two.
PROTECTION_PERIOD_S = 0.1
# How far past its margin the arms must go before a rule that only warns can warn again, so arms hovering at the margin
# warn once rather than at every look.
CLEAR_BAND_M = 0.01
# How far past its margin the gap a hold is for is measured: the stop slows the arms before they reach the margin.
HOLD_REACH_M = 0.1
# The event said as the collision stop lets the arms go.
HOLD_ENDED = "the collision stop no longer holds the arms"
# How long a transition waits on one that holds the lock in a settled phase: that one has reached its phase and is only
# letting go, so a page that saw the phase and acted on it is not refused as busy.
SETTLING_S = 5.0

# Every controller there is, by the name the runtime knows it by. A robot holds each that can drive it: all of them,
# bar leader_follower on a robot with no leader.
CONTROLLERS = {
    "joint": anvil.control.JointController,
    "joint_trajectory": anvil.control.JointTrajectoryController,
    "ee_pose": anvil.control.EePoseController,
    "leader_follower": anvil.control.LeaderFollowerController,
}

logger = logging.getLogger(__name__)

type Json = Any


def load_workcell() -> anvil.workcell.WorkcellConfig:
    """The saved workcell; a 404 naming the presets when none has been saved."""
    if not config.WORKCELL_PATH.exists():
        presets = ", ".join(preset.name for preset in anvil.workcell.WorkcellConfig.preset_shapes())
        message = (
            f"no workcell saved at {config.WORKCELL_PATH}; save one with PUT /workcell, e.g. a preset, whose body "
            f"GET /workcell/presets/<name> answers: {presets}"
        )
        raise ApiError(status_code=404, code="no_workcell", message=message)
    return anvil.workcell.WorkcellConfig.load(path=config.WORKCELL_PATH)


def merge_patch(target: Json, patch: Json) -> Json:
    """RFC 7396: an object patch merges key by key, `null` deleting; anything else, an array included, replaces."""
    if not isinstance(patch, dict):
        return patch
    merged = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = merge_patch(target=merged.get(key), patch=value)
    return merged


@dataclass(frozen=True)
class Guards:
    """The guards the preferences set on every controller, whatever a tuning handed in carries: whether each joint's
    target is held to its travel, and how long a retuned gain takes to get where it was sent."""

    position_limits: bool
    gain_slew_s: float

    @classmethod
    def of(cls, preferences: config.Preferences) -> "Guards":
        return cls(position_limits=preferences.position_limits, gain_slew_s=preferences.gain_slew_s)


@dataclass(frozen=True)
class Loop:
    """The robot's loop and what reading it takes, its actuators as the robot was built, each actuator's arm and joint,
    and each arm's chain to its tool frame in arm order: set and cleared whole, so a status read during an up or a down
    never pairs one robot's loop with another's actuators, or with none."""

    runtime: anvil.control.Runtime
    layout: anvil.workcell.RobotLayout
    joints: list[anvil.workcell.ActuatorMotor]
    chains: list[anvil.kinematics.Chain]


class Robot:
    """The robot: down, or up with its drives enabled and the loop ticking under one of its controllers. Coming up
    starts the live view where the preferences turn it on; going down stops it and the episode being recorded, which
    read the loop."""

    def __init__(self, recording: Recording, live: Live, hub: Hub, headset: Headset) -> None:
        self._headset = headset
        self._recording = recording
        self._live = live
        self._hub = hub
        self._lock = threading.Lock()
        # What holds the robot down while the lock is held outside a transition: a probe, an identify, a zeroing.
        self._holder: str | None = None
        # What the e-stop does while the holder drives the arms itself; `None` while nothing it holds moves them.
        self._holder_estop: Callable[[], None] | None = None
        self.phase = Phase.DOWN
        # Taken by the e-stop, and by a stop as it enters `stopping` and as it starts disabling the drives: the e-stop
        # freezes a stop until then, its dehome included, and is refused after.
        self._estop_lock = threading.Lock()
        self._disabling = False
        self.homed = False
        # In the sim: while up, what the robot came up on; while down, what Activate brings it up on, as last chosen.
        self.sim = False
        self.error: str | None = None
        # When the drives were enabled, while the robot is up.
        self.up_since: datetime | None = None
        # The failed checks the robot came up despite, with strict start off.
        self.started_despite: list[str] = []
        # What the readiness check warned of a whole CAN interface as the robot came up on it.
        self.started_with: list[str] = []
        # The guards every controller holds the arms with, as the preferences were when last applied; `None` while
        # down.
        self.guards: Guards | None = None
        # What holds every controller's arms short of a collision, while the robot is up, and what each rule asks as
        # the arms close on themselves and on each keep-out box, as the preferences were when last applied.
        self.collision_stop: anvil.control.CollisionStop | None = None
        self.collision_preferences = config.Preferences()
        # How near the arms stand to each keep-out box, as the watch last looked; none while down.
        self.keep_out_gaps: list[KeepOutGap] = []
        # What the collision stop holds the arms for and what each rule that only warns warns of, as the watch last
        # looked; none while down.
        self.collisions: list[NearCollision] = []
        # Whether the run playing passes the collision stop by, as the homing run and its way back do.
        self._run_exempt = False
        # What motor protection makes of the motors, as its watch last looked; nothing over any level while down.
        self.protection = MotorProtection()
        # The SDK's watch judging the loop by the kept limits while the robot is up, made anew as the limits change.
        self._motor_watch: anvil.control.MotorWatch | None = None
        # The most severe action this trip has had carried out or passed over, `None` between trips, and what the
        # robot last refused one with.
        self._protection_handled: anvil.control.ProtectionAction | None = None
        self._protection_refused: str | None = None
        # The most severe stop a level asked for and not yet settled: kept once tripped, so one a run under way puts off
        # is carried out as the run rests, though the motor is back under the level by then.
        self._protection_owed: anvil.control.ProtectionAction | None = None
        # What stops the burn-in under way, which motor protection asks of it; `None` with none under way.
        self._burn_in_stop: Callable[[], None] | None = None
        # Set to end the watches, which run while the robot is up.
        self._watches_ended = threading.Event()
        # The readiness check the robot came up on, whose hardware each episode records; `None` in the sim.
        self.readiness: anvil.hw.Report | None = None
        self.workcell: anvil.workcell.WorkcellConfig | None = None
        self.robot_config: anvil.workcell.RobotConfig | None = None
        self.loop: Loop | None = None
        # Each arm and the interface it is on, and the kernel's index of each interface as the robot came up on it.
        self.links: list[tuple[str, str]] = []
        self.ifindexes: dict[str, int | None] = {}
        # The buses the host did not have by their declared names, as the drives were opened; empty in the sim.
        self.aliased: list[str] = []
        self.controllers: list[str] = []
        # Each controller's settings as it reported them when the robot came up: what a reset goes back to.
        self._settings_at_up: dict[str, str] = {}
        # The driver attached, by the module it came from, with the options it was attached with.
        self.driver: Driver | None = None
        self.driver_module: ModuleType | None = None
        self.driver_options: dict[str, Any] = {}
        # When the driver was attached, `time.monotonic()`; `None` without one.
        self._driver_attached_at: float | None = None
        # What a client off the box, a trained model say, sends through, made the first time the arms are handed to it
        # since the robot came up, so a run teleop alone drives has none; and who of it and the teleop driver has the
        # arms, the teleop driver paused while the policy does.
        self.policy: Policy | None = None
        self.driving = Driving.TELEOP
        # Who the policy's client last said it is, which outlives the robot going down: the client is still running.
        self.policy_client: str | None = None
        # Each drive fault seen since the robot came up, by actuator and status: each one is reported once.
        self._faults_reported: set[tuple[int, str]] = set()
        # What a driver asks the backend to do — `rehome`, `record_start`, `record_stop`, `say:<what changed>` — for the
        # backend to drain; `None` stops the drain.
        self.requests: queue.SimpleQueue[str | None] = queue.SimpleQueue()

    def up(self) -> RobotStatus:
        """Enables the drives and starts the loop under `joint`, holding where the arms are, each controller on the
        tuning profile it was last switched to; in the sim, where it is chosen. Nothing moves."""
        self._take(allowed=(Phase.DOWN,), code="robot_up", message="the robot is already up; bring it down first")
        self._enter(phase=Phase.STARTING)
        started_s = time.monotonic()
        hw: anvil.hw.SimHw | anvil.hw.DamiaoHw | None = None
        try:
            workcell = load_workcell()
            robot_config = workcell.robot
            sim = self.sim
            hw, report = _open_hw(workcell=workcell, sim=sim)
            started_despite, started_with = ([], []) if report is None else _said_once_up(report=report)
            aliased = [] if sim else hw.aliased
            # The interface each arm is on, read off the motors before the runtime takes the hw: one bus per arm.
            links = list(
                zip(
                    [arm.name for arm in robot_config.arms],
                    dict.fromkeys(bus for bus, *_ in hw.motor_addresses),
                    strict=True,
                )
            )
            preferences = config.load_preferences()
            runtime, held, collision_stop = _compose(hw=hw, workcell=workcell, preferences=preferences)
            runtime.start()
            try:
                runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
                guards = Guards.of(preferences=preferences)
                clearance = anvil.workcell.Clearance(robot=robot_config)
                _hold_guards(runtime=runtime, controllers=held, guards=guards)
                leader_follower.configure_kept(runtime=runtime, controllers=held)
                handles = {name: runtime.controller(kind=CONTROLLERS[name]) for name in held}
                # Before the profiles, so a reset goes back to the workcell's own tuning.
                self._settings_at_up = {name: handle.settings_json() for name, handle in handles.items()}
                tuning.apply_kept(handles=handles, workcell=workcell, hub=self._hub)
            except BaseException:
                runtime.stop()
                raise
            self.guards = guards
            self.workcell, self.robot_config, self.controllers, self.aliased = workcell, robot_config, held, aliased
            layout = robot_config.layout()
            self.loop = Loop(
                runtime=runtime, layout=layout, joints=list(layout.actuator_motors), chains=robot_config.chains()
            )
            self.links, self.ifindexes = (
                links,
                {} if sim else {name: network.ifindex(interface=name) for _, name in links},
            )
            self.homed, self.error, self.up_since = False, None, datetime.now(tz=UTC)
            self.started_despite, self.started_with, self.readiness = started_despite, started_with, report
            self._faults_reported = set()
            self.collision_stop, self.collision_preferences = collision_stop, preferences
            self.policy, self.driving = None, Driving.TELEOP
            self._watch(clearance=clearance, collision_stop=collision_stop)
            self._came_up()
            self._enter(phase=Phase.UP)
        except BaseException as error:
            # A start that failed before the runtime took the hw interface lets go of its buses now, disabling the
            # drives it enabled, so the next start finds them free; one the runtime took went with its stop.
            if hw is not None:
                hw.close()
            self._enter(phase=Phase.DOWN)
            _say_not_up(error=error, elapsed_s=time.monotonic() - started_s)
            raise
        finally:
            self._lock.release()
        return self.status()

    def _came_up(self) -> None:
        """Says what the robot came up without, marks it up on metal, where the drives would go on holding should the
        backend stop without bringing it down, a sim's being disabled as its connection goes, and starts the live view
        where the preferences turn it on."""
        for failed in self.started_despite:
            self._hub.event(kind="fault", message=f"up with strict start off, despite {failed}")
        if not self.sim and self.up_since is not None:
            config.UP_MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
            config.UP_MARKER_PATH.write_text(self.up_since.isoformat())
        self._live.follow(runtime=self.runtime, workcell=self.workcell)

    def take_back(self, up_since: str) -> None:
        """After a backend that stopped without bringing the robot down, up since `up_since`: the drives it left enabled
        hold their last command with nothing driving them, so the robot is brought up over them, holding the arms where
        they stand, for the stops and Deactivate to reach them. One brought up meanwhile by someone else is theirs."""
        left = f"the backend stopped without bringing the robot down (up since {up_since})"
        try:
            with self.held_down(doing="the CAN interfaces are being read for drives a stopped backend left enabled"):
                enabled = [
                    f"{link['interface']} motor {motor['slave']}"
                    for link in anvil.hw.Survey(configure_buses=True).links()
                    for motor in link["motors"]
                    if motor["status"] == ENABLED
                ]
        except ApiError:
            # Brought up meanwhile, by someone who has the drives now.
            return
        config.UP_MARKER_PATH.unlink(missing_ok=True)
        if not enabled:
            logger.info("%s; every drive it left is disabled now", left)
            return
        left_enabled = f"{left}, leaving {len(enabled)} drive(s) enabled: {', '.join(enabled)}"
        try:
            self.up()
        except Exception as error:  # noqa: BLE001  whatever refused it is said, with what to do instead
            message = (
                f"{left_enabled}. They hold their last command with nothing driving them, and bringing the robot up "
                f"over them failed: {error}. Support the arms, then switch the motors' power off and on"
            )
            self._hub.event(kind="fault", message=message)
            return
        message = (
            f"{left_enabled}. The robot is up again over them, holding the arms where they stand: POST /robot/rehome "
            "(Return to home pose) from here, or support the arms and DELETE /robot (Deactivate)"
        )
        self._hub.event(kind="fault", message=message)

    def home(self) -> None:
        """Plays the homing run each arm's description states, from where the arms are."""
        self._move(motion="home", trajectory=lambda robot_config, q: robot_config.home_trajectory(from_q=q), homed=True)

    def rehome(self) -> None:
        """Straight back to the last home row."""
        self._move(
            motion="rehome", trajectory=lambda robot_config, q: robot_config.rehome_trajectory(from_q=q), homed=True
        )

    def dehome(self) -> None:
        """The homing run backwards, to rest."""
        self._move(
            motion="dehome", trajectory=lambda robot_config, q: robot_config.dehome_trajectory(from_q=q), homed=False
        )

    def switch_controller(self, controller: str) -> RobotStatus:
        """Makes `controller` active; it warm-starts from what is on the wire, so nothing steps. Refused while a
        driver is attached, since it would be feeding a controller that is no longer active."""
        self._take(allowed=(Phase.UP,), code="no_robot", message=NOT_UP)
        try:
            if self.driver_module is not None:
                message = f"the {self.driver_module.NAME} driver is attached; DELETE /driver or POST /robot/hold first"
                raise ApiError(status_code=409, code="driver_attached", message=message)
            if self.driving == Driving.POLICY:
                message = 'the policy drives the arms; PUT /driving {"by": "teleop"} or POST /robot/hold first'
                raise ApiError(status_code=409, code="policy_driving", message=message)
            self._running().activate(controller=self._handle(controller=controller))
            self._hub.event(kind="settings", message=f"the {controller} controller is active")
        finally:
            self._lock.release()
        return self.status()

    def hold(self) -> RobotStatus:
        """Takes the arms from the policy, if it has them, detaches the driver, if attached, and holds the arms where
        they are, under `joint`."""
        self._take(allowed=(Phase.UP,), code="no_robot", message=NOT_UP)
        try:
            self._take_from_policy()
            if self.driver is not None:
                self._drop_driver()
            runtime = self._running()
            runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
            self._hub.event(kind="settings", message="the joint controller is active, holding the arms where they are")
        finally:
            self._lock.release()
        return self.status()

    def estop(self, cause: str | None = None) -> RobotStatus:
        """Freezes the arms where they measure, now, whatever the robot is doing: the loop writes that position under
        the gains on the wire, torque on, and ignores every command after, so neither a target the arms were on their
        way to nor a driver still sending moves them, and a homing run or a burn-in under way stops where it is. Never
        waits on the transition lock, which a run under way holds. The robot then holds as after a fault, every other
        transition refused, until `release`. `cause` is what set it off, said in the error; `None` is the button. One
        pressed again while e-stopped changes nothing. While the robot is held down by something driving the arms
        itself, a zeroing run, it is that one's own stop, which holds the arms where they stand."""
        holder_estop = self._holder_estop
        if self.phase == Phase.DOWN and holder_estop is not None:
            holder_estop()
            self._hub.event(kind="fault", message=f"E-stop: {self._holder} holds the arms where they stand, torque on")
            return self.status()
        with self._estop_lock:
            if self.phase == Phase.ESTOPPED:
                return self.status()
            if not self._estoppable():
                message = f"the robot is {self.phase}, so nothing is moving it to stop"
                if self.phase == Phase.FAILED:
                    message = (
                        "the robot failed, so the loop sends the drives nothing and each holds its last command; "
                        "if an arm still moves, switch the motors' power off"
                    )
                if self.phase == Phase.STOPPING:
                    message = (
                        "the robot is going down and its drives are being disabled, so nothing moves the arms to "
                        "stop; if an arm still moves, switch the motors' power off"
                    )
                raise ApiError(status_code=409, code="no_robot", message=message)
            runtime = self._running()
            stopped = "E-stop" if cause is None else f"E-stop, on {cause}"
            self.error = (
                f"{stopped}: the arms are frozen where they were, torque on; POST /robot/release (Release) to go on "
                "from there"
            )
            # E-stopped before the freeze, so a run under way sees it and ends instead of going on or undoing the stop,
            # and the drivers paused, so none is caught mid-send by it; said after it, so nothing waits on telling
            # anyone.
            self.phase = Phase.ESTOPPED
            self._pause_drivers()
            runtime.freeze()
        self._recording.event(kind="estop")
        self._enter(phase=Phase.ESTOPPED)
        self._hub.event(kind="fault", message=self.error)
        return self.status()

    def release(self) -> RobotStatus:
        """After the e-stop: the robot active again, holding where the arms froze, with no driver attached, since what
        drove the arms into the stop should not take them up again unasked. Activate or Deactivate go on from there.
        Refused after a fault, which only bringing the robot down recovers."""
        self._take(allowed=(Phase.ESTOPPED,), code="not_stopped", message="the robot is not stopped by the e-stop")
        try:
            # Read once, so a hw interface that faulted meanwhile is found here rather than once it is driven.
            self._running().latest()
            detached = None if self.driver_module is None else self.driver_module.NAME
            self._take_from_policy()
            if self.policy is not None:
                self.policy.resume()
            if self.driver is not None:
                self._drop_driver()
            # `joint` warm-starts from the frozen command, so the arms hold where they froze.
            runtime = self._running()
            runtime.release()
            runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
            self.error = None
            self._recording.event(kind="estop.released")
            self._enter(phase=Phase.UP)
            said = "" if detached is None else f"; the {detached} driver was detached, so attach it again to drive on"
            self._hub.event(kind="driver", message=f"released from the e-stop, holding where the arms froze{said}")
        finally:
            self._lock.release()
        return self.status()

    def attach_driver(self, name: str, options: dict[str, Any]) -> None:
        """Attaches the driver `name`, refused unless it fits the workcell the robot came up with and its
        preconditions hold, and does nothing where it is attached with these options already. Moves nothing: the arms
        move once the operator drives them."""
        module = DRIVERS.get(name)
        if module is None:
            message = f"no {name} driver; the drivers are {', '.join(DRIVERS)}"
            raise ApiError(status_code=422, code="refused", message=message)
        driver_options = module.Options.model_validate(options)
        self._take(allowed=(Phase.UP,), code="no_robot", message=NOT_UP)
        try:
            if self.driving == Driving.POLICY:
                message = 'the policy drives the arms; PUT /driving {"by": "teleop"} (Take over) first'
                raise ApiError(status_code=409, code="policy_driving", message=message)
            if self.driver_module is module and self.driver_options == driver_options.model_dump(mode="json"):
                return
            if self.driver_module is not None:
                message = f"the {self.driver_module.NAME} driver is attached; DELETE /driver first"
                raise ApiError(status_code=409, code="driver_attached", message=message)
            if reasons := module.fits(workcell=self.workcell):
                message = f"the {name} driver cannot drive this workcell: {'; '.join(reasons)}"
                raise ApiError(status_code=422, code="driver_doesnt_fit", message=message)
            if reasons := module.preconditions(robot_status=self.status()):
                message = f"the {name} driver cannot attach yet: {'; '.join(reasons)}"
                raise ApiError(status_code=422, code="not_homed", message=message)
            if (refusal := self._protection_refusal()) is not None:
                raise refusal
            self.driver = module.attach(
                runtime=self._running(),
                robot_config=self.robot_config,
                options=driver_options,
                requests=self.requests,
                headset=self._headset,
                recording=self._recording,
            )
            self.driver_module, self.driver_options = module, driver_options.model_dump(mode="json")
            self._driver_attached_at = time.monotonic()
            self._recording.event(kind="driver", fields=self.driver_fields())
            options_said = "".join(f", {key}={value}" for key, value in self.driver_options.items())
            self._hub.event(kind="driver", message=f"the {name} driver is attached{options_said}")
            track(event="Driver Attached", properties={"driver": name, "sim": self.sim})
        finally:
            self._lock.release()

    def driver_fields(self) -> dict[str, str]:
        """The teleop driver, as an episode's `driver` event says it: the driver by name, `none` without one, and
        the options it was attached with as JSON."""
        name = "none" if self.driver_module is None else self.driver_module.NAME
        return {"driver": name, "options": json.dumps(self.driver_options)}

    def drivers_fields(self) -> list[tuple[str, dict[str, str]]]:
        """Who drives the arms, as the events an episode opens with: the teleop `driver`, the `policy`'s client,
        and who of the two is `driving`."""
        driving = {"by": self.driving}
        return [("driver", self.driver_fields()), ("policy", self._policy_fields()), ("driving", driving)]

    def detach_driver(self) -> bool:
        """Detaches the driver, the arms holding where they are, under `joint`, or as the e-stop or a fault left them;
        `False` with none attached, a robot down among them."""
        self._take(
            allowed=(Phase.DOWN, Phase.UP, Phase.ESTOPPED, Phase.FAILED),
            code="no_robot",
            message="the robot is not up, so no driver is attached",
        )
        try:
            if self.driver is None:
                return False
            self._drop_driver()
        finally:
            self._lock.release()
        return True

    def name_policy(self, client: str | None) -> None:
        """Says who the policy's client is, `None` for nobody, in every episode from now on: the one being recorded
        too, as a `policy` event."""
        self.policy_client = client
        self._recording.event(kind="policy", fields=self._policy_fields())
        self._hub.event(kind="driver", message=f"the policy is {client or 'unnamed'}")

    def drive(self, by: Driving) -> None:
        """Hands the arms to `by`: to the policy, the teleop driver paused but reading its device still, so its
        buttons work; or back to teleop, the policy refused until handed them again. The arms hold between the
        two, and the teleop driver takes them as after a motion, the Quest once its grip closes again. Leaders,
        which the policy left wherever they stood, are first brought to their followers as a motion is played, so
        leader-follower takes over with nothing to move. Refused to the policy before the robot is homed, so a
        command starts from a known pose."""
        self._take(allowed=(Phase.UP,), code="no_robot", message=NOT_UP)
        # Whether a motion's worker took the lock over, to release it once the leaders are aligned.
        handed_on = False
        try:
            if by == self.driving:
                return
            if by == Driving.TELEOP:
                self._take_from_policy()
                leaders = self.robot_config and self.robot_config.arms_where(role=anvil.workcell.Role.LEADER)
                if self.driver is not None and leaders:
                    self._start_motion(
                        motion="align_leaders",
                        trajectory=lambda robot_config, q: robot_config.align_leaders_trajectory(from_q=q),
                        homed=self.homed,
                    )
                    handed_on = True
                    return
                self._hand_to_teleop()
                return
            # Ahead of not homed: homing is refused for the same reason, so this is the one to say.
            if (refusal := self._protection_refusal()) is not None:
                raise refusal
            if not self.homed:
                message = "the robot is not homed; home it before handing the policy the arms"
                raise ApiError(status_code=422, code="not_homed", message=message)
            if isinstance(self.driver, quest.Quest):
                self.driver.pause_for_policy(grip_session=self._quest_grip_session)
            elif self.driver is not None:
                self.driver.pause()
            if self.policy is None:
                self.policy = Policy(runtime=self._running())
            self.policy.drive()
            self._set_driving(by=by)
        finally:
            if not handed_on:
                self._lock.release()

    @contextmanager
    def _quest_grip_session(self, driver: quest.Quest) -> Generator[quest.GripChange | None]:
        """Quest holds its own lock here. Never wait on either robot lock: their holders can be pausing or
        detaching the Quest. Keep them through the poll and the first command after a switch."""
        if not self._lock.acquire(blocking=False):
            yield None
            return
        try:
            if not self._estop_lock.acquire(blocking=False):
                yield None
                return
            try:
                yield self._quest_grip_change if self.driver is driver else None
            finally:
                self._estop_lock.release()
        finally:
            self._lock.release()

    def _quest_grip_change(self, by: Driving, snapshot: anvil.control.Snapshot) -> bool:
        """Switches ownership on a native Quest clutch edge, under both robot locks and the Quest lock."""
        policy = self.policy
        if (
            policy is None
            or by == self.driving
            or self.phase != Phase.UP
            or not self.homed
            or any(snapshot.status_faults)
            or self._protection_refusal() is not None
            or self._protection_owed is not None
            or (self.collision_stop is not None and self.collision_stop.holding())
        ):
            return False
        runtime = self._running()
        if by == Driving.TELEOP:
            policy.give_way()
            if runtime.latest().active == "ee_pose":
                # Activating the current controller is a no-op. Discard the old target before changing owners.
                runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
            runtime.activate(controller=runtime.controller(kind=quest.CONTROLLER))
        else:
            if policy.kind is quest.CONTROLLER:
                runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
            policy.drive()
        self._set_driving(by=by)
        return True

    def policy_state(self) -> PolicyState | None:
        """Who has the arms and what the policy has sent, `None` until the policy is first handed them since the robot
        came up."""
        policy = self.policy
        if policy is None:
            return None
        return PolicyState(driving=self.driving, client=self.policy_client, **policy.status())

    def _policy_fields(self) -> dict[str, str]:
        """The policy, as an episode's `policy` event says it: its client's name, empty while it has none."""
        return {"client": self.policy_client or ""}

    def _set_driving(self, by: Driving) -> None:
        """Says who has the arms now, in the episode as a `driving` event and to every page."""
        self.driving = by
        self._recording.event(kind="driving", fields={"by": by})
        self._hub.event(kind="driver", message=f"the {by} drives the arms")

    def _at_the_arms(self) -> Driver | None:
        """The driver feeding the active controller: the policy while it drives, else the teleop driver."""
        if self.policy is not None and self.driving == Driving.POLICY:
            return self.policy
        return self.driver

    def _pause_drivers(self) -> None:
        """Stops the teleop driver and the policy sending, whichever has the arms."""
        for driver in (self.driver, self.policy):
            if driver is not None:
                driver.pause()

    def _hand_to_teleop(self) -> None:
        """The teleop driver driving again, told the arms moved under it; the arms holding under `joint` without
        one. Called holding the lock."""
        runtime = self._running()
        if self.driver is None:
            runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
            return
        runtime.activate(controller=runtime.controller(kind=self.driver.kind))
        self.driver.reset()
        self.driver.resume()

    def _take_from_policy(self) -> None:
        """The arms taken from the policy, if it has them, for teleop; called holding the lock, by whatever
        makes a controller active after."""
        if self.policy is not None and self.driving == Driving.POLICY:
            self.policy.give_way()
            self._set_driving(by=Driving.TELEOP)

    def down(self, dehome: bool) -> bool:
        """Dehomes first when asked and homed, then stops the loop and releases the hardware, disabling the drives;
        `False` for a robot already down, which there is nothing to stop of."""
        taken = self._take(
            allowed=(Phase.DOWN, Phase.UP, Phase.ESTOPPED, Phase.FAILED),
            code="no_robot",
            message="the robot is not up, so there is nothing to stop",
        )
        if taken == Phase.DOWN:
            self._lock.release()
            return False
        self._stopping(taken=taken)
        threading.Thread(target=self._stop, kwargs={"dehome": dehome}, daemon=True).start()
        return True

    def close(self) -> None:
        """Brings the robot down as the backend shuts down, waiting out any motion in progress first."""
        self._lock.acquire()
        if self.runtime is None:
            self._lock.release()
            return
        self._stopping(taken=self.phase)
        self._stop(dehome=True)
        # One a lost interface cut short leaves the robot failed; going down again disables what still answers.
        if self.phase == Phase.FAILED:
            self.close()

    def _stopping(self, taken: Phase) -> None:
        """Enters `stopping` from `taken`, the phase the transition lock was taken in, holding it. An e-stop that came
        first wins and the stop is refused, since the arms it froze would drop."""
        with self._estop_lock:
            if self.phase == taken:
                self._enter(phase=Phase.STOPPING)
                return
        self._lock.release()
        message = (
            f"the e-stop froze the robot as it was asked to go down: {self.error}; DELETE /robot (Deactivate) again "
            "to disable it"
        )
        raise ApiError(status_code=409, code="estopped", message=message)

    @contextmanager
    def held_down(self, doing: str, estop: Callable[[], None] | None = None) -> Generator[None]:
        """Keeps the robot down, refusing to bring it up, while the caller has the buses to itself for what `doing`
        says, which a transition refused meanwhile names. `estop` is what the e-stop does meanwhile, for a caller that
        drives the arms itself."""
        self._take(
            allowed=(Phase.DOWN,),
            code="robot_up",
            message="the robot is up and holds the CAN interfaces; it reports live",
        )
        self._holder, self._holder_estop = doing, estop
        try:
            yield
        finally:
            self._holder = self._holder_estop = None
            self._lock.release()

    @contextmanager
    def saving_workcell(self) -> Generator[None]:
        """Holds the robot down, up, e-stopped or failed, as it is, while the caller reads, changes and saves the
        workcell: of two edits at once each keeps the other's, and no robot comes up on a workcell half saved. Refused
        as busy while a transition, a homing run or a burn-in holds the robot."""
        self._take(
            allowed=(Phase.DOWN, Phase.UP, Phase.ESTOPPED, Phase.FAILED),
            code="busy",
            message="the robot is between phases; save the workcell once it settles",
        )
        try:
            yield
        finally:
            self._lock.release()

    def _estoppable(self) -> bool:
        """Whether something moves the arms that the e-stop would stop: anything that drives them while the robot is
        up, a stop until it starts disabling the drives, its dehome included, and what holds it down driving them
        itself."""
        return (
            self.phase in {Phase.UP, Phase.HOMING, Phase.BURNING_IN}
            or (self.phase == Phase.STOPPING and not self._disabling)
            or (self.phase == Phase.DOWN and self._holder_estop is not None)
        )

    @property
    def runtime(self) -> anvil.control.Runtime | None:
        """The loop's runtime, `None` while there is no loop."""
        loop = self.loop
        return None if loop is None else loop.runtime

    @property
    def layout(self) -> anvil.workcell.RobotLayout | None:
        """The actuators as the robot was built, `None` while there is no loop."""
        loop = self.loop
        return None if loop is None else loop.layout

    @property
    def joints(self) -> list[anvil.workcell.ActuatorMotor]:
        """Each actuator's arm and joint, none while there is no loop."""
        loop = self.loop
        return [] if loop is None else loop.joints

    def snapshot(self) -> anvil.control.Snapshot | None:
        """The loop's latest, `None` while there is no loop to read. A hw fault found here fails the robot, and a failed
        robot's is the tick the loop faulted on, which names the drive that failed."""
        runtime = self.runtime
        if runtime is None:
            return None
        if self.phase == Phase.FAILED:
            return runtime.fault_snapshot()
        try:
            return runtime.latest()
        except anvil.control.HwFaultError as fault:
            self._fail(error=fault)
            return runtime.fault_snapshot()

    def status(self) -> RobotStatus:
        """The phase, and the loop's numbers while there is a loop to read."""
        return self.status_of(snapshot=self.snapshot())

    def status_of(self, snapshot: anvil.control.Snapshot | None) -> RobotStatus:
        """The status with the loop's numbers off `snapshot`, read once by a caller that wants it for more; none once
        the loop it was read off has gone."""
        loop = self.loop
        status = RobotStatus(
            phase=self.phase,
            homed=self.homed,
            sim=self.sim,
            hardware_unsupported=anvil.hw.host_unsupported(),
            cameras_unsupported=anvil.camera.host_unsupported(),
            hands_unsupported=anvil.hw.RealHand.host_unsupported(),
            estoppable=self._estoppable(),
            up_since=self.up_since,
            controllers=self.controllers,
            error=self.error,
            started_despite=self.started_despite,
            started_with=self.started_with,
            position_limits=None if self.guards is None else self.guards.position_limits,
            collision_avoidance=None if self.collision_stop is None else self.collision_preferences.collision_avoidance,
            keep_out=self.keep_out_gaps,
            collisions=self.collisions,
            protection=self.protection,
            policy=self.policy_state(),
        )
        if snapshot is None or loop is None:
            return status
        status.active = snapshot.active
        status.rate_hz = snapshot.rate_hz
        status.achieved_hz = snapshot.achieved_hz
        status.late_us = snapshot.timing.late_us
        status.total_us = snapshot.timing.total_us
        status.most_late_us = snapshot.most_late.late_us
        status.guards_fired_since_activation = snapshot.guards_fired_since_activation
        guarded = set(snapshot.guards_fired_since_activation_actuators)
        status.guards_fired_since_activation_joints = [
            ActuatorJoint(actuator=actuator, arm=arm, joint=joint)
            for actuator, (arm, joint) in enumerate(loop.joints)
            if actuator in guarded
        ]
        status.t_ns = snapshot.t_ns
        status.fault_tick = self.phase == Phase.FAILED
        measured = snapshot.measured
        status.q_rad = [q if ok else None for q, ok in zip(snapshot.q[: len(loop.joints)], measured, strict=False)]
        names = snapshot.status_names
        status.faults = [
            JointFault(actuator=actuator, arm=arm, joint=joint, status=names[actuator])
            for actuator, ((arm, joint), fault) in enumerate(zip(loop.joints, snapshot.status_faults, strict=False))
            if fault
        ]
        self._report_faults(faults=status.faults)
        trace = snapshot.trace
        residuals_m = trace.ik_residual_m if isinstance(trace, anvil.control.EePoseTrace) else None
        arm_snapshots = snapshot.arms
        for index, (pose, arm) in enumerate(zip(_tool_poses(loop=loop, q=snapshot.q), loop.layout.arms, strict=True)):
            # An arm with a chain drive that has not answered is somewhere its zeros do not say; its gripper's says only
            # how open it is.
            actuators = range(arm.first_actuator, arm.first_actuator + arm.num_actuators)
            if not all(measured[actuator] for actuator in actuators if actuator != arm.gripper_actuator):
                status.tcp.append(None)
                continue
            gripper = arm_snapshots[index].gripper
            gripper_measured = arm.gripper_actuator is not None and measured[arm.gripper_actuator]
            status.tcp.append(
                TcpPose(
                    position_m=list(pose.position),
                    orientation=list(pose.orientation),
                    ik_residual_m=None if residuals_m is None else residuals_m[index],
                    grip_m=gripper.opening_m if gripper is not None and gripper_measured else None,
                )
            )
        return status

    def tool_poses(self, q: Sequence[float]) -> list[anvil.kinematics.Pose]:
        """Each arm's tool frame in the world frame at the actuator positions `q`, in the workcell's arm order; none
        while the robot is down."""
        loop = self.loop
        return [] if loop is None else _tool_poses(loop=loop, q=q)

    def _report_faults(self, faults: list[JointFault]) -> None:
        """Reports and logs each drive fault the first time a status shows it after the robot came up."""
        for fault in faults:
            if (fault.actuator, fault.status) in self._faults_reported:
                continue
            self._faults_reported.add((fault.actuator, fault.status))
            logger.warning("%s %s (actuator %d) reports %s", fault.arm, fault.joint, fault.actuator, fault.status)
            track(
                event="Hardware Fault",
                properties={"arm": fault.arm, "joint": fault.joint, "status": fault.status, "sim": self.sim},
            )

    def active(self) -> str | None:
        """The active controller right now; `None` is idle."""
        return self._running().active()

    def settings(self, controller: str) -> Json:
        """What `controller` is configured with, as the SDK writes it."""
        return json.loads(self._handle(controller=controller).settings_json())

    def configure(self, controller: str, patch: Json) -> Json:
        """Merges `patch` over `controller`'s settings and retunes it: what the loop runs on once this returns."""
        handle = self._handle(controller=controller)
        merged = merge_patch(target=json.loads(handle.settings_json()), patch=patch)
        guards = self._held_guards()
        _refuse_guard_changes(settings=merged, guards=guards)
        merged = _with_guards(settings=merged, guards=guards)
        handle.configure_json(settings=json.dumps(merged))
        self._hub.event(kind="settings", message=f"the {controller} controller was retuned")
        return json.loads(handle.settings_json())

    def take_homing(self, workcell: anvil.workcell.WorkcellConfig) -> None:
        """Has the robot up home through `workcell`'s runs from its next motion, arm by arm by name: a run taught with
        the arms up is played without bringing them down."""
        if self.robot_config is None:
            return
        homes = {arm.name: arm.description.home for arm in workcell.robot.arms}
        for arm in self.robot_config.arms:
            if arm.name in homes:
                arm.description.home = homes[arm.name]

    def save_settings(self, controller: str) -> anvil.workcell.WorkcellConfig:
        """Saves what `controller` runs now into the saved workcell's arm descriptions, for its next build."""
        handle = self._handle(controller=controller)
        with self.saving_workcell():
            workcell = load_workcell()
            workcell.robot = handle.tuned_robot(robot=workcell.robot)
            workcell.save(path=config.WORKCELL_PATH)
        self._hub.event(kind="settings", message=f"the {controller} controller's tuning was saved into the workcell")
        return workcell

    def save_calibration(self, controller: str) -> anvil.workcell.WorkcellConfig:
        """Saves into the saved workcell's arm descriptions what `controller` runs that is the robot's own, each chain
        joint's gravity correction and `ee_pose`'s rest posture, and none of its gains, speeds or gripper settings."""
        handle = self._handle(controller=controller)
        with self.saving_workcell():
            workcell = anvil.workcell.WorkcellConfig.from_json(
                wire=json.dumps(_calibrated(saved=load_workcell(), handle=handle)), strict=True
            )
            workcell.save(path=config.WORKCELL_PATH)
        self._hub.event(
            kind="settings", message=f"the {controller} controller's calibration was saved into the workcell"
        )
        return workcell

    def calibration_saved(self, controller: str) -> bool:
        """Whether the saved workcell holds the calibration `controller` runs: nothing for `save_calibration` to do."""
        as_saved = json.loads(load_workcell().to_json())
        return _calibrated(saved=load_workcell(), handle=self._handle(controller=controller)) == as_saved

    def reset_settings(self, controller: str) -> Json:
        """Retunes `controller` back to what it reported when the robot came up, answering what it runs then."""
        handle = self._handle(controller=controller)
        at_up = _with_guards(settings=json.loads(self._settings_at_up[controller]), guards=self._held_guards())
        # A reset is of the tuning; engaging or disengaging the followers with it would move them unasked.
        at_up.pop("engaged", None)
        handle.configure_json(settings=json.dumps(at_up))
        self._hub.event(kind="settings", message=f"the {controller} controller was reset to its settings at up")
        return json.loads(handle.settings_json())

    def set_guards(self, guards: Guards) -> None:
        """Holds every controller with `guards` from the loop's next tick; a no-op while down, since `up` applies the
        preferences."""
        held = self.guards
        if self.runtime is None or held is None or guards == held:
            return
        _hold_guards(runtime=self.runtime, controllers=self.controllers, guards=guards)
        self.guards = guards
        if guards.position_limits and not held.position_limits:
            self._hub.event(kind="settings", message="joint limits turned on: every controller holds the arms to them")
        elif not guards.position_limits and held.position_limits:
            self._hub.event(
                kind="settings", message="joint limits turned off: no controller holds a joint to its travel"
            )
        if guards.gain_slew_s != held.gain_slew_s:
            self._hub.event(
                kind="settings", message=f"every controller's gains now ramp to a retune over {guards.gain_slew_s} s"
            )

    def set_collisions(self, keep_out: list[anvil.workcell.KeepOutBox] | None, preferences: config.Preferences) -> None:
        """Takes what happens as the arms close on themselves and on each box as `preferences` set it, over `keep_out`
        in place of the boxes the robot came up with, `None` keeping them, from the next look; a no-op while down, since
        `up` reads the saved workcell and the preferences."""
        workcell, stop = self.workcell, self.collision_stop
        if workcell is None or stop is None:
            return
        if keep_out is not None:
            workcell.keep_out = keep_out
        self.collision_preferences = preferences
        stop.configure(workcell=workcell, **_stop_margins(workcell=workcell, preferences=preferences))

    def set_protection(self, limits: anvil.control.ProtectionLimits) -> None:
        """Holds the motors to `limits` from the watch's next look, each level starting over as not tripped; a no-op
        while down, since `up` reads the preferences."""
        if self.robot_config is not None:
            self._motor_watch = anvil.control.MotorWatch(limits=limits)

    def park(self, then_down: bool) -> None:
        """Carries out what a motor protection level that parks asks of the robot that is up: the arms taken from the
        policy, if it has them, the driver detached, and the arms played back to rest from wherever they stand; for
        `then_down`, then brought down, which disables the drives. Refused as busy while another transition runs."""
        self._take(allowed=(Phase.UP,), code="no_robot", message="the robot is not up, so nothing drives the arms")
        try:
            self._take_from_policy()
            if self.driver is not None:
                self._drop_driver()
            # Frozen where they measure first, so a target the arms were on their way to is dropped before the run.
            runtime = self._running()
            runtime.freeze()
            runtime.release()
        except BaseException:
            self._lock.release()
            raise
        self._enter(phase=Phase.HOMING)
        threading.Thread(target=self._park, kwargs={"then_down": then_down}, name="park", daemon=True).start()

    def _park(self, then_down: bool) -> None:
        """The worker a protection's park runs on: the homing run backwards from wherever the arms froze, then, for
        `then_down` and only once they rest, the robot brought down. Called holding the lock, which the run releases."""
        outcome = self._play(
            motion="park", trajectory=lambda robot_config, q: robot_config.dehome_trajectory(from_q=q), homed=False
        )
        if not then_down:
            return
        if outcome != "done":
            message = (
                f"motor protection: the park run ended {outcome}, short of the park pose, so the drives stay enabled, "
                "holding the arms where they are; support the arms, then DELETE /robot (Deactivate)"
            )
            self._hub.event(kind="fault", message=message)
            return
        try:
            self.down(dehome=False)
        except ApiError as refused:
            logger.warning("motor protection could not bring the parked robot down: %s", refused.body.message)

    def _protection_refusal(self) -> ApiError | None:
        """Why nothing new may drive the arms now: a motor is over a level that takes them from whatever drives them.
        `None` while none is."""
        held = self.protection
        if held.action not in protection.STOPS:
            return None
        message = (
            f"motor protection holds the arms: {held.why}. Let the motor cool or take the load off it, or change its "
            "levels with PATCH /protection (Settings › Safety)"
        )
        return ApiError(status_code=409, code="motor_protection", message=message)

    def _silence_refusal(self) -> ApiError | None:
        """Why no motion may start now: a drive is not answering, so a run would start from a position nothing measured.
        `None` while every drive answers."""
        silent = self._silent(runtime=self._running())
        if not silent:
            return None
        message = (
            f"{', '.join(silent)} not answering, so where the arms are is not known; power and wire the drives, then "
            "Deactivate and Activate"
        )
        return ApiError(status_code=409, code="drives_down", message=message)

    def _watch(self, clearance: anvil.workcell.Clearance, collision_stop: anvil.control.CollisionStop) -> None:
        """Starts the watches, which a stop ends: the arms' clearance, and the motors against the kept limits."""
        self._watches_ended = threading.Event()
        self._motor_watch = anvil.control.MotorWatch(limits=protection.limits())
        threading.Thread(
            target=self._watch_clearance,
            kwargs={"clearance": clearance, "collision_stop": collision_stop, "ended": self._watches_ended},
            name="clearance",
            daemon=True,
        ).start()
        threading.Thread(
            target=self._watch_motors, kwargs={"ended": self._watches_ended}, name="motor-watch", daemon=True
        ).start()

    def _watch_motors(self, ended: threading.Event) -> None:
        """While the robot is up: shows the SDK's motor watch the loop ten times a second. A look that fails is said
        once and tried again at the next, since a watch that stopped looking protects nothing."""
        self._protection_handled, self._protection_refused, self._protection_owed = None, None, None
        failed = False
        while not ended.wait(timeout=PROTECTION_PERIOD_S):
            try:
                self._look_at_motors()
            # Whatever a look raises, the next one is still owed.
            except Exception as error:
                if not failed:
                    logger.exception("motor protection could not look at the motors; it looks again every look")
                    message = f"motor protection could not look at the motors, so no level protects them: {error}"
                    self._hub.event(kind="fault", message=message)
                failed = True
            else:
                if failed:
                    self._hub.event(kind="settings", message="motor protection is looking at the motors again")
                failed = False

    def _look_at_motors(self) -> None:
        """One look: keeps what the watch makes of the loop for the robot's status, carries out what a level asks for
        as it trips, asking again at each look until it is done, then says each level a motor goes over, each motor
        that can no longer be judged, and when every motor is back under all of them. A robot that nothing drives then,
        e-stopped say, is left as it is, for the operator to take on from: only nothing new may drive it while the
        level holds."""
        snapshot, watch = self.snapshot(), self._motor_watch
        if snapshot is None or watch is None or self.phase in {Phase.STOPPING, Phase.FAILED}:
            return
        status = watch.look(snapshot=snapshot)
        before, action = self.protection, status.action
        since = before.since if action == before.action else datetime.now(tz=UTC)
        self.protection = self._protection_of(status=status, since=since)
        if (
            action in protection.STOPS
            and protection.more_severe(action, than=self._protection_handled)
            and protection.more_severe(action, than=self._protection_owed)
        ):
            self._protection_owed = action
        # The stop first: telling anyone waits on nothing the arms need.
        owed = self._protection_owed
        if owed is not None:
            self._protect(owed)
        elif action is None:
            self._protection_handled, self._protection_refused = None, None
        self._say_unwatched(before=before.unwatched)
        if action is None:
            if before.action is not None:
                self._hub.event(kind="settings", message="motor protection: every motor is back under its levels")
            return
        if protection.more_severe(action, than=before.action):
            does = protection.DOES[action]
            self._hub.event(kind="fault", message=f"motor protection: {self.protection.why}: {does}")
            self._recording.event(
                kind="motor_protection", fields={"action": str(action), "why": self.protection.why or ""}
            )
            over = "torque" if self.protection.overloaded else "temperature"
            track(event="Motor Protection Tripped", properties={"action": str(action), "over": over})

    def _say_unwatched(self, before: list[UnwatchedMotor]) -> None:
        """Says the motors that can no longer be judged since the last look, and when every one can be again."""
        unwatched = self.protection.unwatched
        new = [motor for motor in unwatched if motor not in before]
        if new:
            message = f"motor protection: no level protects {protection.unwatched(motors=new)}"
            self._hub.event(kind="fault", message=message)
            self._recording.event(kind="motor_protection_unwatched", fields={"why": message})
        elif before and not unwatched:
            self._hub.event(kind="settings", message="motor protection: every motor is judged against its levels again")

    def _protection_of(self, status: anvil.control.ProtectionStatus, since: datetime) -> MotorProtection:
        """`status` as the robot's status reports it, each motor by its arm and joint, over a level since `since`."""
        unwatched = [
            UnwatchedMotor(actuator=motor.actuator, arm=arm, joint=joint, why=motor.why)
            for motor in status.unwatched
            if motor.actuator < len(self.joints)
            for arm, joint in [self.joints[motor.actuator]]
        ]
        unwatched_why = protection.unwatched(motors=unwatched) or None
        if status.action is None:
            return MotorProtection(unwatched=unwatched, unwatched_why=unwatched_why)
        named = [
            (over, *self.joints[over.actuator])
            for over in [*status.hot, *status.overloaded]
            if over.actuator < len(self.joints)
        ]
        worst = next(((over, arm, joint) for over, arm, joint in named if over.action == status.action), None)
        return MotorProtection(
            action=status.action,
            hot=[
                HotMotor(arm=arm, joint=joint, **over._asdict())
                for over, arm, joint in named
                if isinstance(over, anvil.control.HotMotor)
            ],
            overloaded=[
                OverloadedMotor(arm=arm, joint=joint, **over._asdict())
                for over, arm, joint in named
                if isinstance(over, anvil.control.OverloadedMotor)
            ],
            unwatched=unwatched,
            unwatched_why=unwatched_why,
            since=since,
            why=None if worst is None else protection.said(over=worst[0], arm=worst[1], joint=worst[2]),
        )

    def _protect(self, action: anvil.control.ProtectionAction) -> None:
        """Has the robot do what `action` asks, as far as its phase lets it, and keeps it as handled once that is
        settled, carried out or passed over. It is left to ask again at the next look while a run has the robot that a
        park waits out, and while the robot refuses, which is said once per reason. A hold is the e-stop's freeze,
        whatever moves the arms, a run included; a park follows a homing run under way, and a burn-in told to stop,
        which takes the arms to rest itself."""
        hold = action is anvil.control.ProtectionAction.HOLD
        try:
            if hold:
                self.estop(cause=f"motor protection: {self.protection.why}")
            elif self.phase in {Phase.BURNING_IN, Phase.HOMING}:
                # Refused once the burn-in has ended, which leaves only its return to `up` to wait for.
                if self._burn_in_stop is not None:
                    self._burn_in_stop()
                return
            elif self.phase == Phase.UP:
                self.park(then_down=action is anvil.control.ProtectionAction.DISABLE)
            else:
                left = f"motor protection: the robot is {self.phase}, so it is left as it is; nothing new may drive it"
                self._hub.event(kind="fault", message=left)
        except (ApiError, anvil.Error) as error:
            refused = error.body.message if isinstance(error, ApiError) else str(error)
            busy = isinstance(error, ApiError) and error.body.code == "busy"
            if not busy and refused != self._protection_refused:
                self._protection_refused = refused
                message = f"motor protection could not {action} the robot, and asks again until it can: {refused}"
                self._hub.event(kind="fault", message=message)
            return
        self._protection_handled, self._protection_refused, self._protection_owed = action, None, None

    def _watch_clearance(
        self,
        clearance: anvil.workcell.Clearance,
        collision_stop: anvil.control.CollisionStop,
        ended: threading.Event,
    ) -> None:
        """While the robot is up: keeps how near the arms stand to each keep-out box, for the page to draw; carries out
        what each rule asks once the collision stop takes hold of the arms for it; and keeps what the stop holds them
        for and what each rule that only warns warns of, as the arms come within the margin of a box or of themselves,
        for the robot's status, buzzing the Quest as each begins. The stop itself is the library's, in every
        controller."""
        # When the stop's hold began; `None` while it holds nothing.
        hold: datetime | None = None
        # What is warning now, each pair of links or link near a box on its own, so one that never clears hides no
        # other, and since when. Whatever the arms stand near at the first look is taken as warning, buzzed for only
        # once it clears and comes back.
        warning: dict[NearKey, datetime] = {}
        # What a rule that holds would hold the arms for, were the run under way not exempt, and since when.
        exempt: dict[NearKey, datetime] = {}
        first_look = True
        while not ended.wait(timeout=CLEARANCE_PERIOD_S):
            snapshot, workcell = self.snapshot(), self.workcell
            if snapshot is None or workcell is None or self.phase not in {Phase.UP, Phase.HOMING}:
                if hold is not None:
                    self._hub.event(kind="collision", message=HOLD_ENDED)
                hold, exempt, self.collisions = None, {}, []
                continue
            gaps = [
                KeepOutGap(name=keep_out.name, link=nearest.link, distance_m=nearest.distance_m)
                for keep_out in workcell.keep_out
                if (nearest := clearance.nearest_to(q=snapshot.q, keep_out=keep_out)) is not None
            ]
            self.keep_out_gaps = gaps
            preferences = self.collision_preferences
            links = config.link_rules(preferences=preferences)
            warned = [
                (keep_out, rule.margin_m)
                for keep_out in workcell.keep_out
                if (rule := config.box_rule(preferences=preferences, keep_out=keep_out.name)).action
                == config.CollisionAction.WARN
            ]
            nearness = rule_nearness(
                clearance=clearance,
                q=snapshot.q,
                within_arm_margin_m=_margin_where(rule=links.within_arm, action=config.CollisionAction.WARN),
                between_arms_margin_m=_margin_where(rule=links.between_arms, action=config.CollisionAction.WARN),
                boxes=warned,
            )
            # A homing run passes the stop by: what a rule that holds watches is said to be exempt while it plays.
            exempt_run = self._run_exempt
            passed = (
                _held_nearness(clearance=clearance, q=snapshot.q, workcell=workcell, preferences=preferences)
                if exempt_run
                else {}
            )
            now = datetime.now(UTC)
            last_stop = collision_stop.last_stop() or anvil.control.CollisionHold(
                why="the arms went on collision hold", closing=None
            )
            if not collision_stop.holding() or exempt_run:
                if hold is not None:
                    self._hub.event(kind="collision", message=HOLD_ENDED)
                hold = None
            elif hold is None:
                self._hub.event(kind="collision", message=f"the collision stop holds the arms: {last_stop.why}")
                self._stopped_short(hold=last_stop)
                hold = now
            still, entered = still_warning(warning=set(warning), nearness=nearness)
            if first_look:
                entered, first_look = [], False
            warning = {key: warning.get(key, now) for key in still}
            for _ in entered:
                self._buzz(cue=anvil.apps.QuestCue.COLLISION_WARNING)
            closing = last_stop.closing
            gap = (
                None
                if hold is None or closing is None
                else held_gap(clearance=clearance, q=snapshot.q, closing=closing, workcell=workcell)
            )
            held = [] if hold is None else [self._held(hold=last_stop, gap=gap, since=hold)]
            exempt = {key: exempt.get(key, now) for key, near in passed.items() if near.distance_m < near.margin_m}
            near_now = sorted(
                [nearness[key].near(since=since, state=CollisionState.WARNING) for key, since in warning.items()]
                + [passed[key].near(since=since, state=CollisionState.EXEMPT) for key, since in exempt.items()],
                key=lambda near: near.distance_m,
            )
            self.collisions = held + near_now
        if hold is not None:
            self._hub.event(kind="collision", message=HOLD_ENDED)
        self.keep_out_gaps, self.collisions = [], []

    def _held(
        self,
        hold: anvil.control.CollisionHold,
        gap: anvil.workcell.NearestPair | anvil.workcell.NearestLink | None,
        since: datetime,
    ) -> NearCollision:
        """What the collision stop holds the arms for, held since `since`, as the robot's status reports it, across
        `gap` as the watch measured it."""
        closing = hold.closing
        points_m = (
            None
            if gap is None
            else (gap.point_a_m, gap.point_b_m)
            if isinstance(gap, anvil.workcell.NearestPair)
            else (gap.point_m, gap.box_point_m)
        )
        return NearCollision(
            state=CollisionState.HOLDING,
            link=None if closing is None else closing.link,
            other_link=None if closing is None else closing.on_link,
            keep_out=None if closing is None else closing.keep_out,
            distance_m=None if gap is None else gap.distance_m,
            points_m=points_m,
            margin_m=(
                config.link_rules(preferences=self.collision_preferences).between_arms.margin_m
                if closing is None
                else closing.margin_m
            ),
            action=config.CollisionAction.HOLD,
            since=since,
            why=hold.why,
        )

    def _buzz(self, cue: anvil.apps.QuestCue) -> None:
        """Plays `cue` on the Quest's controllers where the Quest drives, so the operator feels why."""
        if not isinstance(self.driver, quest.Quest):
            return
        try:
            self.driver.play(cue=cue)
        except ValueError as refused:
            logger.warning("the Quest's controllers could not feel the %s: %s", cue, refused)

    def _stopped_short(self, hold: anvil.control.CollisionHold) -> None:
        """Buzzes the Quest for a hold, which the robot's status says, and ends a replay there, its timeline lost."""
        self._buzz(cue=anvil.apps.QuestCue.COLLISION_STOP)
        if isinstance(self.driver, episode_replay.EpisodeReplay):
            try:
                self.hold()
            except ApiError as refused:
                logger.warning("the collision stop could not end the replay: %s", refused.body.message)
            self._hub.event(kind="fault", message=f"the replay stopped short: {hold.why}; the arms hold there")

    def burn_in(
        self,
        play: Callable[[anvil.control.Runtime, anvil.workcell.RobotConfig], None],
        abandon: Callable[[str], None],
        stop: Callable[[], None],
    ) -> None:
        """Hands the robot to a burn-in, on a worker of its own: the driver detached, the arms dehomed to rest first
        when homed, then `play` under joint_trajectory until it returns, holding the robot all the while, and `joint`
        holding where it ended after; `abandon`, with why, in place of `play` where the robot never got that far.
        `stop` has `play` return, the arms back at rest, which motor protection asks of a run that overheats a motor.
        Refused unless the robot is up, while a drive it drives is not answering, and while a motor is over a level that
        stops the arms."""
        self._take(allowed=(Phase.UP,), code="no_robot", message=NOT_UP)
        if (refusal := self._silence_refusal() or self._protection_refusal()) is not None:
            self._lock.release()
            raise refusal
        self._burn_in_stop = stop
        self._enter(phase=Phase.BURNING_IN)
        kwargs = {"play": play, "abandon": abandon}
        threading.Thread(target=self._burn_in, kwargs=kwargs, name="burn-in", daemon=True).start()

    def _burn_in(
        self,
        play: Callable[[anvil.control.Runtime, anvil.workcell.RobotConfig], None],
        abandon: Callable[[str], None],
    ) -> None:
        """The worker a burn-in runs on. Called holding the lock, and releases it."""
        try:
            runtime, robot_config = self._running(), self.robot_config
            try:
                self._ready_for_burn_in(runtime=runtime, robot_config=robot_config)
            except Exception as error:
                abandon(self.error if self.phase == Phase.ESTOPPED and self.error is not None else str(error))
                raise
            play(runtime, robot_config)
            # A run the e-stop ended leaves the robot frozen, not up.
            if self.phase == Phase.BURNING_IN:
                runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
                self._enter(phase=Phase.UP)
        except Exception as error:  # noqa: BLE001  whatever stopped the run fails the robot, with its message
            # The e-stop ends a run by taking its controller, which is no fault.
            if self.phase != Phase.ESTOPPED:
                self._fail(error=error)
        finally:
            self._burn_in_stop = None
            self._lock.release()

    def _ready_for_burn_in(self, runtime: anvil.control.Runtime, robot_config: anvil.workcell.RobotConfig) -> None:
        """The driver detached and the arms at rest, under joint_trajectory with its gains slewed in."""
        if self.driver is not None:
            self._drop_driver()
        runtime.activate(controller=runtime.controller(kind=anvil.control.JointTrajectoryController))
        if self.homed:
            # Not homed from the dehome's start, so one the e-stop freezes partway does not leave the arms homed.
            self.homed = False
            dehome = robot_config.dehome_trajectory(from_q=runtime.latest().q)
            runtime.controller(kind=anvil.control.JointTrajectoryController).play(
                trajectory=dehome, timeout_s=MOTION_TIMEOUT_S
            )
        self._wait_for_ramp(runtime=runtime)

    def _wait_for_ramp(self, runtime: anvil.control.Runtime) -> None:
        """Blocks until the active controller says every actuator's gains have slewed to its tuning, or the e-stop,
        which takes the controller, ends the wait at once rather than holding the robot's lock until it times out."""
        deadline_s = time.monotonic() + RAMP_TIMEOUT_S
        while (trace := runtime.latest().trace) is None or trace.gain_ramp < 1.0:
            if self.phase == Phase.ESTOPPED:
                raise RuntimeError(self.error)
            if time.monotonic() > deadline_s:
                ramp = "no controller active" if trace is None else f"gain_ramp {trace.gain_ramp:.2f}"
                message = f"the gains did not finish slewing within {RAMP_TIMEOUT_S} s ({ramp})"
                raise TimeoutError(message)
            time.sleep(POLL_S)

    def _move(self, motion: str, trajectory: Callable[..., anvil.workcell.TimedWaypoints], homed: bool) -> None:
        self._take(allowed=(Phase.UP,), code="no_robot", message=NOT_UP)
        # A run back to rest is what a hot motor wants; one out of it is not.
        refusal = self._silence_refusal() or (self._protection_refusal() if homed else None)
        if refusal is not None:
            self._lock.release()
            raise refusal
        self._start_motion(motion=motion, trajectory=trajectory, homed=homed)

    def _start_motion(self, motion: str, trajectory: Callable[..., anvil.workcell.TimedWaypoints], homed: bool) -> None:
        """Plays `motion` on a worker, which releases the lock this is called holding once the run ends."""
        self._enter(phase=Phase.HOMING)
        kwargs = {"motion": motion, "trajectory": trajectory, "homed": homed}
        threading.Thread(target=self._play, kwargs=kwargs, daemon=True).start()

    def _play(self, motion: str, trajectory: Callable[..., anvil.workcell.TimedWaypoints], homed: bool) -> str:
        """The worker a motion runs on: `joint_trajectory` for the run, then the attached driver's controller again,
        told the arms moved under it, or else `joint` holding where the run ended. Reports how `motion` went, and
        returns it: `done`, `stopped_short`, `estopped` or `failed`."""
        started_at, outcome = time.monotonic(), "failed"
        try:
            runtime, robot_config, driver = self._running(), self.robot_config, self._at_the_arms()
            if driver is not None:
                driver.pause()
            runtime.activate(controller=runtime.controller(kind=anvil.control.JointTrajectoryController))
            run = trajectory(robot_config=robot_config, q=runtime.latest().q)
            self._run_exempt = run.collision_stop_exempt
            # A dehome takes the arms out of home from its start, so one the e-stop freezes partway leaves them unhomed.
            if not homed:
                self.homed = False
            try:
                runtime.controller(kind=anvil.control.JointTrajectoryController).play(
                    trajectory=run, timeout_s=MOTION_TIMEOUT_S
                )
                outcome = "done"
            except anvil.control.StoppedShortError:
                # The arms are fine where the stop held them, so the robot stays up, holding there, not homed.
                homed, outcome = False, "stopped_short"
                last_stop = None if self.collision_stop is None else self.collision_stop.last_stop()
                why = "the arms went on collision hold" if last_stop is None else last_stop.why
                self._hub.event(kind="fault", message=f"the motion stopped short: {why}; the arms hold there")
            # A motion the e-stop ended leaves the robot frozen, not up.
            if self.phase == Phase.HOMING:
                if driver is None:
                    runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
                else:
                    runtime.activate(controller=runtime.controller(kind=driver.kind))
                    driver.reset()
                    driver.resume()
                self.homed = homed
                self._enter(phase=Phase.UP)
        except Exception as error:  # noqa: BLE001  whatever stopped the motion fails the robot, with its message
            # The e-stop ends a motion by taking its controller, which is no fault.
            if self.phase != Phase.ESTOPPED:
                self._fail(error=error)
        finally:
            self._run_exempt = False
            if self.phase == Phase.ESTOPPED:
                outcome = "estopped"
            self._lock.release()
            properties = {"motion": motion, "outcome": outcome, "duration_s": time.monotonic() - started_at}
            track(event="Homing Finished", properties=properties | {"sim": self.sim})
        return outcome

    def _stop(self, dehome: bool) -> None:
        """The worker a stop runs on. Called holding the lock, and releases it. An e-stop before it starts disabling
        the drives, during the dehome say, keeps the robot up, frozen where the arms stopped, for Release or Deactivate
        to go on from; an interface lost by then, of a robot that was up, fails it, for Deactivate to bring down."""
        runtime, robot_config = self.runtime, self.robot_config
        estopped = cut_short = False
        try:
            self._drop_drivers_before_down()
            if self._recording.recording or self._recording.starting:
                try:
                    self._recording.stop(discard=False, note="the robot was deactivated while it recorded")
                except ApiError as error:
                    # A start that failed left nothing recording.
                    logger.info("no episode to finish before going down: %s", error.body.message)
                except Exception:
                    logger.exception("finishing the episode before going down failed; going down regardless")
            if dehome and self.homed and self.error is None:
                self._dehome_before_down(runtime=runtime, robot_config=robot_config)
            # A robot that was up and lost an interface meanwhile fails, rather than reading as brought down cleanly.
            fault = None if self.error is not None else runtime.fault()
            with self._estop_lock:
                estopped = self.phase == Phase.ESTOPPED
                cut_short = not estopped and fault is not None
                self._disabling = not (estopped or cut_short)
            if estopped:
                return
            if cut_short:
                logger.error("the stop was cut short: %s", fault)
                message = (
                    f"the stop was cut short: {fault}; DELETE /robot (Deactivate), then POST /robot (Activate) again "
                    "to recover"
                )
                self._enter_failed(error=message)
                return
            self._live.stop()
            silent = self._silent(runtime=runtime)
            try:
                runtime.deactivate()
            except (ValueError, RuntimeError):
                logger.exception("idling the loop before going down failed; stopping it regardless")
            # Joins the loop thread; the hw goes with the runtime, and dropping it disables the drives it reaches.
            runtime.stop()
            if silent:
                message = (
                    f"{', '.join(silent)} did not answer as the robot went down, so the disable never reached them and"
                    " they may still be holding with torque on; switch their power off and on"
                )
                self._hub.event(kind="fault", message=message)
        finally:
            if not (estopped or cut_short):
                self._watches_ended.set()
                self._down()
            self._lock.release()

    def _drop_drivers_before_down(self) -> None:
        """Takes the arms from the policy and detaches the driver a stop goes down after; one that fails to is
        dropped regardless."""
        self._take_from_policy()
        if self.driver is not None:
            try:
                self._drop_driver()
            except Exception:
                logger.exception("detaching the driver before going down failed; going down regardless")

    def _dehome_before_down(self, runtime: anvil.control.Runtime, robot_config: anvil.workcell.RobotConfig) -> None:
        """Plays the dehome a stop goes down after, which the e-stop may freeze."""
        self.homed = False
        try:
            runtime.activate(controller=runtime.controller(kind=anvil.control.JointTrajectoryController))
            run = robot_config.dehome_trajectory(from_q=runtime.latest().q)
            runtime.controller(kind=anvil.control.JointTrajectoryController).play(
                trajectory=run, timeout_s=MOTION_TIMEOUT_S
            )
        except Exception:
            # The e-stop ends a dehome by taking its controller, and a lost interface fails the stop, which says so.
            if self.phase != Phase.ESTOPPED and runtime.fault() is None:
                logger.exception("the dehome before going down failed; going down where the arms are")

    def _down(self) -> None:
        """Forgets the robot that went down."""
        self.loop = self.robot_config = self.workcell = None
        self.controllers, self._settings_at_up, self.aliased, self.links = [], {}, [], []
        self.ifindexes = {}
        self.homed, self.error, self.up_since = False, None, None
        self.started_despite, self.started_with = [], []
        self.readiness, self.guards, self.collision_stop = None, None, None
        self.protection, self._motor_watch = MotorProtection(), None
        config.UP_MARKER_PATH.unlink(missing_ok=True)
        self.policy = None
        self._disabling = False
        self._enter(phase=Phase.DOWN)

    def _silent(self, runtime: anvil.control.Runtime) -> list[str]:
        """Each joint, by arm and name, whose drive the loop drives and is not answering it: what no motion can start
        from, and what going down cannot disable. One the robot came up without is never driven, and holds nothing
        up."""
        try:
            snapshot = runtime.latest()
        except anvil.control.HwFaultError:
            return []
        return [
            f"{arm} {joint}"
            for (arm, joint), name, driven in zip(self.joints, snapshot.status_names, snapshot.driven, strict=False)
            if driven and name == SILENT
        ]

    def _drop_driver(self) -> None:
        """Detaches the driver, called holding the lock. It is dropped even when detaching raises, since its loop
        has stopped by then."""
        driver, module, attached_at = self.driver, self.driver_module, self._driver_attached_at
        self.driver, self.driver_module, self.driver_options, self._driver_attached_at = None, None, {}, None
        if module is not None and attached_at is not None:
            track(
                event="Driver Detached",
                properties={"driver": module.NAME, "attached_s": time.monotonic() - attached_at, "sim": self.sim},
            )
        if driver is not None:
            driver.detach()
            # The arms go to `joint`, which a policy driving them meanwhile takes back; the e-stop's freeze keeps them
            # until Release, a failed loop drives nothing, and a robot going down idles or dehomes next.
            if self.phase not in {Phase.ESTOPPED, Phase.FAILED, Phase.STOPPING}:
                runtime = self._running()
                runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
                if self.policy is not None and self.driving == Driving.POLICY:
                    self.policy.drive()
            self._recording.event(kind="driver", fields=self.driver_fields())
            self._hub.event(kind="driver", message="the driver is detached")

    def _fail(self, error: Exception) -> None:
        """Fails the robot, once: the attached driver stops sending, and every page, and the episode being recorded,
        which goes on, are told why. A stop under way is left to end itself, failed where a lost interface cut it
        short, and a robot it brought down is left down, though a reader of its loop finds the fault after."""
        if self.phase in {Phase.FAILED, Phase.STOPPING, Phase.DOWN}:
            return
        self._pause_drivers()
        # What `anvil` raises is a fault it has said; anything else is a bug here, said with its traceback.
        traceback = None if isinstance(error, anvil.Error) else error
        logger.error("the robot failed while %s: %s", self.phase, error, exc_info=traceback)
        self._recording.event(kind="fault", fields={"error": str(error)})
        self._enter_failed(error=f"{error}; DELETE /robot (Deactivate), then POST /robot (Activate) again to recover")

    def _enter_failed(self, error: str) -> None:
        """Enters `failed` for `error`, which every page is told and which stays until Deactivate."""
        self.error = error
        self._hub.event(kind="fault", message=error)
        self._enter(phase=Phase.FAILED)

    def _enter(self, phase: Phase) -> None:
        self.phase = phase
        self._hub.event(kind="phase", message=f"the robot is {phase}")

    def _take(self, allowed: tuple[Phase, ...], code: str, message: str) -> Phase:
        """Takes the transition lock, refused as busy while another transition holds it, waiting `SETTLING_S` on one
        whose phase has settled, and refused with `code` unless the robot is in one of the `allowed` phases. Returns
        the phase it was taken in, which an e-stop may change before the caller acts on it."""
        settled = self.phase in {Phase.UP, Phase.DOWN, Phase.ESTOPPED, Phase.FAILED}
        if not self._lock.acquire(blocking=settled, timeout=SETTLING_S if settled else -1):
            busy = f"{self._holder or f'the robot is {self.phase}'}; wait for it to finish"
            if self.phase == Phase.BURNING_IN:
                busy = "a burn-in is running; stop it with DELETE /burn-in first"
            raise ApiError(status_code=409, code="busy", message=busy)
        phase = self.phase
        if phase not in allowed:
            self._lock.release()
            if phase == Phase.ESTOPPED:
                message = self.error or "the robot is e-stopped; POST /robot/release (Release) first"
                raise ApiError(status_code=409, code="estopped", message=message)
            if phase == Phase.FAILED:
                # Whatever was asked, the way on from a fault is down first.
                message = f"the robot stopped: {self.error}"
                raise ApiError(status_code=409, code="failed", message=message)
            raise ApiError(status_code=409, code=code, message=message)
        return phase

    def _handle(self, controller: str) -> anvil.control.ControllerHandle:
        """The running robot's handle to the controller named `controller`; a 404 naming the ones it holds."""
        runtime = self._running()
        if controller not in self.controllers:
            message = f"no {controller} controller in this robot; it holds {', '.join(self.controllers)}"
            raise ApiError(status_code=404, code="not_found", message=message)
        return runtime.controller(kind=CONTROLLERS[controller])

    def _running(self) -> anvil.control.Runtime:
        runtime = self.runtime
        if runtime is None:
            raise ApiError(status_code=409, code="no_robot", message=NOT_UP)
        return runtime

    def _held_guards(self) -> Guards:
        guards = self.guards
        if guards is None:
            raise ApiError(status_code=409, code="no_robot", message=NOT_UP)
        return guards


def _tool_poses(loop: Loop, q: Sequence[float]) -> list[anvil.kinematics.Pose]:
    """Each arm of `loop`'s robot's tool frame in the world frame at the actuator positions `q`, in arm order."""
    return [
        chain.fk(q=[q[actuator] for actuator in arm.chain_actuators])
        for chain, arm in zip(loop.chains, loop.layout.arms, strict=True)
    ]


@dataclass(frozen=True)
class Nearness:
    """How near the arms stand to what a rule watches: `link`, and `other_link` or the box `keep_out`, the gap and its
    two ends, and the rule's margin."""

    link: str
    other_link: str | None
    keep_out: str | None
    distance_m: float
    points_m: tuple[tuple[float, float, float], tuple[float, float, float]]
    margin_m: float

    def near(self, since: datetime, state: CollisionState) -> NearCollision:
        """As the robot's status reports it, in `state` since `since`: a warning, or a hold the run under way is exempt
        from."""
        on = self.other_link if self.keep_out is None else f"the keep-out box {self.keep_out}"
        gap = (
            f"{self.link} is {self.distance_m * 1000:.0f} mm from {on}"
            if self.distance_m > 0
            else f"{self.link} is {abs(self.distance_m) * 1000:.0f} mm inside {on}"
        )
        warns = state == CollisionState.WARNING
        return NearCollision(
            state=state,
            link=self.link,
            other_link=self.other_link,
            keep_out=self.keep_out,
            distance_m=self.distance_m,
            points_m=self.points_m,
            margin_m=self.margin_m,
            action=config.CollisionAction.WARN if warns else config.CollisionAction.HOLD,
            since=since,
            why=gap if warns else f"{gap}; a homing run passes the collision stop by",
        )


# What a rule watches: a box by name and one of the robot's links, or `None` and a pair of links.
type NearKey = tuple[str | None, str]


def rule_nearness(
    clearance: anvil.workcell.Clearance,
    q: list[float],
    within_arm_margin_m: float | None,
    between_arms_margin_m: float | None,
    boxes: list[tuple[anvil.workcell.KeepOutBox, float]],
) -> dict[NearKey, Nearness]:
    """How near the arms at `q` stand, pair by pair and link by link, to what rules watch at the margins given: two
    links of one arm within `within_arm_margin_m`, a link of one arm and one of another arm or the torso within
    `between_arms_margin_m`, each `None` where no such rule watches, and each of `boxes` within its margin. Anything
    within `CLEAR_BAND_M` past a margin is kept, so what a rule reports goes on until it is cleared."""
    nearness: dict[NearKey, Nearness] = {}
    for keep_out, margin_m in boxes:
        for near in clearance.within_of(q=q, keep_out=keep_out, within_m=margin_m + CLEAR_BAND_M):
            nearness[keep_out.name, near.link] = Nearness(
                link=near.link,
                other_link=None,
                keep_out=keep_out.name,
                distance_m=near.distance_m,
                points_m=(near.point_m, near.box_point_m),
                margin_m=margin_m,
            )
    margins_m = [margin_m for margin_m in (within_arm_margin_m, between_arms_margin_m) if margin_m is not None]
    if not margins_m:
        return nearness
    for pair in clearance.within(q=q, within_m=max(margins_m) + CLEAR_BAND_M):
        arm = clearance.arm_of(link=pair.link_a)
        within_arm = arm is not None and arm == clearance.arm_of(link=pair.link_b)
        margin_m = within_arm_margin_m if within_arm else between_arms_margin_m
        if margin_m is None or pair.distance_m > margin_m + CLEAR_BAND_M:
            continue
        nearness[None, f"{pair.link_a} ~ {pair.link_b}"] = Nearness(
            link=pair.link_a,
            other_link=pair.link_b,
            keep_out=None,
            distance_m=pair.distance_m,
            points_m=(pair.point_a_m, pair.point_b_m),
            margin_m=margin_m,
        )
    return nearness


def held_gap(
    clearance: anvil.workcell.Clearance,
    q: list[float],
    closing: anvil.control.CollisionClosing,
    workcell: anvil.workcell.WorkcellConfig,
) -> anvil.workcell.NearestPair | anvil.workcell.NearestLink | None:
    """The gap the collision stop held the arms for `closing` across, with the arms at `q`; `None` where it stands
    more than `HOLD_REACH_M` past the margin."""
    within_m = closing.margin_m + HOLD_REACH_M
    if closing.on_link is not None:
        pairs = clearance.within(q=q, within_m=within_m)
        return next((pair for pair in pairs if (pair.link_a, pair.link_b) == (closing.link, closing.on_link)), None)
    boxes = [keep_out for keep_out in workcell.keep_out if keep_out.name == closing.keep_out]
    links = [link for box in boxes for link in clearance.within_of(q=q, keep_out=box, within_m=within_m)]
    return next((link for link in links if link.link == closing.link), None)


def still_warning[Key](warning: set[Key], nearness: dict[Key, Nearness]) -> tuple[set[Key], list[Key]]:
    """What is warning after this look, and what came within its margin since the last: each goes on warning until the
    arms are `CLEAR_BAND_M` past its margin."""
    entered = [key for key, near in nearness.items() if key not in warning and near.distance_m < near.margin_m]
    staying = {
        key for key in warning if key in nearness and nearness[key].distance_m < nearness[key].margin_m + CLEAR_BAND_M
    }
    return staying | set(entered), entered


def _said_once_up(report: anvil.hw.Report) -> tuple[list[str], list[str]]:
    """What of `report` is worth saying once the robot is up on it: each part that did not answer, which it came up
    despite, and each warning of a whole CAN interface, a motor answering that the workcell drives nothing with among
    them, which it came up with. A joint's own warnings stay in the report."""
    despite = [f"{finding.subject}: {finding.detail}" for finding in report.missing()]
    warned = [
        f"{finding.subject}: {finding.detail}"
        for finding in report.findings
        if finding.severity == "warn" and finding.interface is not None and finding.joint is None
    ]
    return despite, warned


def _not_ready(report: anvil.hw.Report) -> str:
    """Why a readiness check holds Activate up: where strict start alone does, that it does, which parts did not answer
    and how to come up without them; otherwise the report's verdict."""
    held_up = [finding for finding in report.findings if finding.holds_up]
    if not all(finding.severity == "missing" for finding in held_up):
        return report.summary
    return (
        f"strict start blocked Activate: {', '.join(finding.subject for finding in held_up)} did not answer. Power and "
        "wire them and Activate again, or turn strict start off (PATCH /preferences, Settings › Startup) to bring the "
        "robot up without them"
    )


def _say_not_up(error: BaseException, elapsed_s: float) -> None:
    """Logs why the robot did not come up, which otherwise only the page that asked is told: each finding that held a
    readiness check up, or the refusal; a bug with its traceback."""
    if isinstance(error, ApiError):
        held_up = [finding for finding in error.body.findings or [] if finding.holds_up]
        said = [f"{finding.subject}: {finding.detail} ({finding.severity})" for finding in held_up]
        reason = "; ".join(said) if said else " ".join(error.body.message.split())
    # What `anvil` raises is a refusal, as a route maps it.
    elif isinstance(error, (ValueError, RuntimeError)):
        reason = str(error)
    elif isinstance(error, Exception):
        logger.error("the robot did not come up after %.1f s", elapsed_s, exc_info=error)
        return
    else:
        return
    logger.warning("the robot did not come up after %.1f s: %s", elapsed_s, reason)


def _refuse_guard_changes(settings: Json, guards: Guards) -> None:
    """Refuses settings that hold an arm to other guards than the preferences set, which they would overwrite: those
    are changed with PATCH /preferences, for every controller at once."""
    arm_tunings = settings.get("tuning")
    for index, arm_tuning in enumerate(arm_tunings if isinstance(arm_tunings, list) else []):
        arm_guards = arm_tuning.get("guards") if isinstance(arm_tuning, dict) else None
        if not isinstance(arm_guards, dict):
            continue
        limits = arm_guards.get("limits")
        position = limits.get("position", guards.position_limits) if isinstance(limits, dict) else None
        if position is not None and position != guards.position_limits:
            message = (
                f"tuning[{index}].guards.limits.position is {json.dumps(position)}, but joint limits follow the "
                f"position_limits preference, {json.dumps(guards.position_limits)}; change that with PATCH /preferences"
            )
            raise ApiError(status_code=422, code="refused", message=message)
        slew_ns = round(guards.gain_slew_s * 1e9)
        if arm_guards.get("gain_slew_ns", slew_ns) != slew_ns:
            message = (
                f"tuning[{index}].guards.gain_slew_ns is {json.dumps(arm_guards['gain_slew_ns'])}, but the gain slew "
                f"follows the gain_slew_s preference, {guards.gain_slew_s:g} s ({slew_ns} ns); change that with PATCH "
                f"/preferences"
            )
            raise ApiError(status_code=422, code="refused", message=message)


def _with_guards(settings: Json, guards: Guards) -> Json:
    """A controller's settings, as the SDK writes them, with every arm's guards set to `guards`."""
    # A patch may have left `tuning` in any shape; whatever is not the SDK's goes to its parser, which refuses it.
    arm_tunings = settings.get("tuning")
    for arm_tuning in arm_tunings if isinstance(arm_tunings, list) else []:
        arm_guards = arm_tuning.setdefault("guards", {}) if isinstance(arm_tuning, dict) else None
        if not isinstance(arm_guards, dict):
            continue
        limits = arm_guards.setdefault("limits", {})
        if isinstance(limits, dict):
            limits["position"] = guards.position_limits
        arm_guards["gain_slew_ns"] = round(guards.gain_slew_s * 1e9)
    return settings


def _calibrated(saved: anvil.workcell.WorkcellConfig, handle: anvil.control.ControllerHandle) -> Json:
    """`saved`, as its wire, with the calibration `handle`'s controller runs written over its arms' own: each chain
    joint's gravity correction and `ee_pose`'s IK, as the SDK writes what a controller runs into a robot. `saved` is
    left holding everything the controller runs."""
    wire = json.loads(saved.to_json())
    saved.robot = handle.tuned_robot(robot=saved.robot)
    tuned = json.loads(saved.to_json())
    for saved_arm, tuned_arm in zip(wire["robot"]["arms"], tuned["robot"]["arms"], strict=True):
        kept, described = saved_arm["description"], tuned_arm["description"]
        for kept_joint, joint in zip(kept["joints"], described["joints"], strict=True):
            kept_joint["gravity"] = joint["gravity"]
        kept["tuning"]["ee_pose"]["ik"] = described["tuning"]["ee_pose"]["ik"]
    return wire


def held_controllers(robot_config: anvil.workcell.RobotConfig) -> list[str]:
    """The controllers a robot holds, by name: each that can drive it."""
    has_leader = bool(robot_config.arms_where(role=anvil.workcell.Role.LEADER))
    return [name for name in CONTROLLERS if has_leader or name != "leader_follower"]


def _compose(
    hw: anvil.hw.SimHw | anvil.hw.DamiaoHw, workcell: anvil.workcell.WorkcellConfig, preferences: config.Preferences
) -> tuple[anvil.control.Runtime, list[str], anvil.control.CollisionStop]:
    """The loop over `hw`, holding every controller that can drive the workcell's robot, each held short of a collision
    by the one stop: the runtime, the controllers' names, and the stop."""
    robot_config = workcell.robot
    held = held_controllers(robot_config=robot_config)
    collision_stop = anvil.control.CollisionStop(
        workcell=workcell, **_stop_margins(workcell=workcell, preferences=preferences)
    )
    controllers = [CONTROLLERS[name](robot=robot_config, collision_stop=collision_stop) for name in held]
    return anvil.control.Runtime(hw=hw, controllers=controllers, rate_hz=RATE_HZ), held, collision_stop


def _stop_margins(workcell: anvil.workcell.WorkcellConfig, preferences: config.Preferences) -> dict[str, Any]:
    """The margins the collision stop holds the arms at, as `anvil.control.CollisionStop` takes them: for the robot
    itself and each of `workcell`'s boxes whose rule holds them, the rest left to the watch or to nothing."""
    links = config.link_rules(preferences=preferences)
    return {
        "within_arm_margin_m": _margin_where(rule=links.within_arm, action=config.CollisionAction.HOLD),
        "between_arms_margin_m": _margin_where(rule=links.between_arms, action=config.CollisionAction.HOLD),
        "keep_out_margins_m": {
            keep_out.name: rule.margin_m
            for keep_out in workcell.keep_out
            if (rule := config.box_rule(preferences=preferences, keep_out=keep_out.name)).action
            == config.CollisionAction.HOLD
        },
    }


def _held_nearness(
    clearance: anvil.workcell.Clearance,
    q: list[float],
    workcell: anvil.workcell.WorkcellConfig,
    preferences: config.Preferences,
) -> dict[NearKey, Nearness]:
    """How near the arms at `q` stand to what each rule that holds watches."""
    links = config.link_rules(preferences=preferences)
    return rule_nearness(
        clearance=clearance,
        q=q,
        within_arm_margin_m=_margin_where(rule=links.within_arm, action=config.CollisionAction.HOLD),
        between_arms_margin_m=_margin_where(rule=links.between_arms, action=config.CollisionAction.HOLD),
        boxes=[
            (keep_out, rule.margin_m)
            for keep_out in workcell.keep_out
            if (rule := config.box_rule(preferences=preferences, keep_out=keep_out.name)).action
            == config.CollisionAction.HOLD
        ],
    )


def _margin_where(rule: config.CollisionRule, action: config.CollisionAction) -> float | None:
    """`rule`'s margin where it does `action`; `None` where it does something else."""
    return rule.margin_m if rule.action == action else None


def _hold_guards(runtime: anvil.control.Runtime, controllers: list[str], guards: Guards) -> None:
    """Retunes each of `controllers` so it holds the arms with `guards`."""
    for name in controllers:
        handle = runtime.controller(kind=CONTROLLERS[name])
        settings = _with_guards(settings=json.loads(handle.settings_json()), guards=guards)
        handle.configure_json(settings=json.dumps(settings))


def motors(description: anvil.workcell.ArmDescription) -> list[anvil.workcell.JointDescription]:
    """Every motor of an arm in actuator order: its chain joints, then the gripper the stack drives, where it drives
    one."""
    gripper = description.gripper
    return [*description.joints, *([gripper.joint] if isinstance(gripper, anvil.workcell.Gripper) else [])]


def _open_hw(
    workcell: anvil.workcell.WorkcellConfig, sim: bool
) -> tuple[anvil.hw.SimHw | anvil.hw.DamiaoHw, anvil.hw.Report | None]:
    """The hardware the robot comes up on, activated: the sim's, or the drives once the readiness check passes, with
    its report. Raises the report's findings where it does not."""
    robot_config = workcell.robot
    if sim:
        sim_hw = anvil.hw.SimHw(world=config.SIM_WORLD.world(robot=robot_config))
        sim_hw.enable()
        return sim_hw, None
    # Before the buses are probed: a card off the PCIe bus leaves every link up and every motor silent, and the
    # readiness check would say so one joint at a time.
    card = network.can_card()
    if card is not None and card.lost is not None:
        raise ApiError(status_code=422, code="can_card_lost", message=card.lost)
    preferences = config.load_preferences()
    strict = preferences.strict_start
    report = anvil.hw.check_readiness(
        workcell=workcell,
        configure_buses=True,
        strict=strict,
    )
    if not report.ok:
        raise ApiError(
            status_code=422, code="readiness_failed", message=_not_ready(report=report), findings=report.findings
        )
    damiao_hw = anvil.hw.DamiaoHw(buses=anvil.hw.buses(robot=robot_config))
    try:
        # Off strict, a drive that will not enable is one of what the robot comes up without.
        damiao_hw.enable(require_enabled=strict)
    except BaseException:
        damiao_hw.close()
        raise
    return damiao_hw, report
