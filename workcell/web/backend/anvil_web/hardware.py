"""`GET /hardware`: what is plugged in. While the robot is down, one survey of every CAN link, which shipped workcell
it is, and the saved workcell's readiness check of that survey; while it is up, its joints off the loop, which has
them. `GET /hardware/can`: every CAN interface as the kernel has it, up or down. `POST /workcell/check`: the readiness
check of a workcell not saved, as the Change-mode modal asks. `PUT /hardware/enabled`: one link's motors enabled limp,
so someone can see which arm it is."""

import logging
import threading
from contextlib import ExitStack

import anvil.hw
import anvil.workcell
from anvil.hw import DamiaoBus, DamiaoMotor, Survey

from . import config, network
from .models import ApiError, CanLink, DetectedPreset, HardwareReport, Identified, LiveJoint, SurveyedInterface
from .robot import Robot

logger = logging.getLogger(__name__)


def report(robot: Robot, configure_buses: bool) -> HardwareReport:
    """Live while the robot is up; a probe while it is down, holding it down until the probe is done."""
    if robot.runtime is None:
        with robot.held_down(doing="the CAN interfaces are being read"):
            return _probe(configure_buses=configure_buses)
    links = {link.interface: link for link in can_links(robot=robot)}
    return HardwareReport(
        source="sim" if robot.sim else "live",
        joints=_joints(robot=robot),
        links=[links[interface] for _, interface in robot.links],
        aliased=None if robot.sim else robot.aliased,
        error=robot.error,
    )


def can_links(robot: Robot) -> list[CanLink]:
    """Every CAN interface the box has as the kernel has it, by name, nothing probed or configured, and each the robot
    came up on with its arm, listed whether or not the box still has it: in the sim, where the arms are on none, the
    interface each arm's bus names."""
    arms = {interface: arm for arm, interface in robot.links}
    links = network.can_links(at_up={interface: robot.ifindexes.get(interface) for interface in arms})
    return [link.model_copy(update={"arm": arms.get(link.interface)}) for link in links]


def check(robot: Robot, workcell: anvil.workcell.WorkcellConfig) -> anvil.hw.Report:
    """Whether the machine is `workcell`, and fit to run, without saving it: the check bringing the robot up runs."""
    with robot.held_down(doing="a workcell is being checked against the CAN interfaces"):
        preferences = config.load_preferences()
        return anvil.hw.check_readiness(
            workcell=workcell,
            configure_buses=True,
            strict=preferences.strict_start,
        )


def _probe(configure_buses: bool) -> HardwareReport:
    """Every link read once, then matched to the shipped workcells and checked against the saved one."""
    survey = Survey(configure_buses=configure_buses)
    detection = survey.detect()
    identified = {link["interface"]: Identified.model_validate(link) for link in detection["links"]}
    readiness = None
    if config.WORKCELL_PATH.exists():
        try:
            workcell = anvil.workcell.WorkcellConfig.load(path=config.WORKCELL_PATH)
        except anvil.Error:
            # The survey stands without it: what is plugged in is what saving a workcell over it is chosen from.
            logger.warning("the saved workcell does not read, so the survey is not checked against it", exc_info=True)
        else:
            preferences = config.load_preferences()
            readiness = survey.check(
                workcell=workcell,
                strict=preferences.strict_start,
            )
            _log_warnings(report=readiness)
    return HardwareReport(
        source="probe",
        interfaces=[
            SurveyedInterface.model_validate({**link, "identified": identified.get(link["interface"])})
            for link in survey.links()
        ],
        presets=[DetectedPreset.model_validate(preset) for preset in detection["presets"]],
        report=readiness,
    )


def _log_warnings(report: anvil.hw.Report) -> None:
    """The check's warnings, which hold no run up and so leave the operator nothing to do: the setup guide shows only
    what does, and these go to the log, and the cloud's, for whoever looks after the machine."""
    warned = [f"{finding.subject}: {finding.detail}" for finding in report.findings if finding.severity == "warn"]
    if warned:
        logger.info("the saved workcell's readiness check warns, %d time(s): %s", len(warned), "; ".join(warned))


class Enabled:
    """The one link whose motors are enabled limp, lights green and holding nothing, for someone to see which arm it
    carries. The robot is held down meanwhile, so nothing else drives them; enabling another link lets this one go."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: tuple[ExitStack, DamiaoBus, list[DamiaoMotor]] | None = None

    def enable(self, robot: Robot, interface: str, motors: list[DamiaoMotor]) -> None:
        if not motors:
            message = f"no motors of {interface} to light up; read the CAN interfaces again once its arm is powered"
            raise ApiError(status_code=422, code="refused", message=message)
        with self._lock:
            self._release()
            held = ExitStack()
            held.enter_context(
                robot.held_down(doing=f"the motors on {interface} are lit up to tell its arm; turn them off first")
            )
            try:
                bus = DamiaoBus(interface=interface)
                held.callback(bus.close)
                bus.enable_limp(motors=motors)
            except BaseException:
                held.close()
                raise
            self._held = (held, bus, motors)

    def release(self) -> None:
        """Disables the motors enabled, if any, and lets the robot come up again."""
        with self._lock:
            self._release()

    def _release(self) -> None:
        if self._held is None:
            return
        held, bus, motors = self._held
        self._held = None
        try:
            bus.disable(motors=motors)
        finally:
            held.close()


def _joints(robot: Robot) -> list[LiveJoint] | None:
    """Every actuator as its drive last reported it, after a fault as of the tick the loop faulted on; `None` with no
    loop."""
    snapshot = robot.snapshot()
    if snapshot is None:
        return None
    status_names, status_faults = snapshot.status_names, snapshot.status_faults
    return [
        LiveJoint(
            actuator=actuator,
            arm=arm,
            name=name,
            status=status_names[actuator],
            fault=status_faults[actuator],
            temp_mos_c=snapshot.temp_mos_c[actuator],
            temp_rotor_c=snapshot.temp_rotor_c[actuator],
        )
        for actuator, (arm, name) in enumerate(robot.joints)
    ]
