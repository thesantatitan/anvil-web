"""The float driver: every arm floats under the hand on gravity compensation alone, so it can be moved by hand to a pose
being taught, or let go of to check the workcell's mounts or a fit of its inertials: an arm whose mount and fit are
right stays where it is left, and one whose either is wrong drifts.

It is a `JointCommand` with every position and velocity gain overridden to zero, grippers' too, sent again and again so
the controller never takes the stream for stale and eases the gains back. Each joint and gripper motor is sent where it
measures, so the gains easing back once the driver detaches hold the arms where they were left. A gripper's assist is
off, so its jaws float too. Nothing the arms do is more than gravity compensation; the collision stop still holds. No
damping: measured on an OpenYAM's base joint, the gearbox's friction stops a joint let go at 1 rad/s within a quarter
turn less than its tuning's damping does, so damping bought little but drag under the hand.
"""

import logging
import queue
import threading
from typing import Any

import anvil.control
import anvil.workcell

from anvil_web.headset import Headset
from anvil_web.models import RequestBody, RobotStatus
from anvil_web.recorder import Recording
from anvil_web.stream import Hub

NAME = "float"
TITLE = "Float"
CONTROLLER = anvil.control.JointController

# How often the floating command goes out: well inside the controller's staleness, which would ease the gains back.
COMMAND_HZ = 50.0

logger = logging.getLogger(__name__)


class Options(RequestBody):
    """Nothing to choose: every arm floats."""


def fits(workcell: anvil.workcell.WorkcellConfig) -> list[str]:  # noqa: ARG001  every workcell's arms can float
    return []


def preconditions(robot_status: RobotStatus) -> list[str]:  # noqa: ARG001  floating starts wherever the arms are
    """None: an arm floats from wherever it stands, parked or homed, which is the point of teaching a park pose."""
    return []


class Float:
    """Every arm floating, the command sent from a thread of its own. One lock is taken by every send and by `pause`,
    so `pause` returns with no command in flight."""

    def __init__(self, runtime: anvil.control.Runtime, robot_config: anvil.workcell.RobotConfig) -> None:
        self._runtime = runtime
        self._overrides = anvil.control.TuningOverride(robot=robot_config)
        for arm_override in self._overrides.arms:
            for joint_override in arm_override.joints:
                joint_override.kp = 0.0
                joint_override.kd = 0.0
            arm_override.gripper.kp = 0.0
            arm_override.gripper.kd = 0.0
            arm_override.gripper.assist.scale = 0.0
        self._gripper_actuators = [arm.gripper_actuator for arm in robot_config.arms]
        self.kind = CONTROLLER
        runtime.activate(controller=runtime.controller(kind=CONTROLLER))
        self._lock = threading.Lock()
        self._paused = False
        self._error: str | None = None
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._run, name=NAME, daemon=True)
        self._thread.start()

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
        """Nothing to take in: every command floats the arms where they stand."""

    def status(self) -> dict[str, Any]:
        """Whether the arms float now, rather than paused under a motion, and why the driver stopped, if it did."""
        with self._lock:
            return {"floating": not self._paused and self._error is None, "error": self._error}

    def _run(self) -> None:
        try:
            while not self._stopped.wait(timeout=1.0 / COMMAND_HZ):
                with self._lock:
                    if self._paused:
                        continue
                    q = self._runtime.latest().q
                    joint_cmd = anvil.control.JointCommand(
                        q=q, qd=[0.0] * len(q), grips=self._grips(q=q), overrides=self._overrides
                    )
                    self._runtime.send_command(command=joint_cmd)
        except anvil.control.HwFaultError as error:
            # A hw fault surfaces here first; the robot's status reports it, and this says why the arms stopped.
            logger.warning("the %s driver stopped: the hw interface failed: %s", NAME, error)
            self._error = str(error)
        except Exception as error:
            logger.exception("the %s driver stopped", NAME)
            self._error = str(error)

    def _grips(self, q: list[float]) -> list[anvil.control.GripperCommand]:
        """Each gripper's motor where it measures, which the controller holds it at once detaching eases the gains
        back; an arm with no gripper motor is asked for nothing it reads."""
        return [
            anvil.control.GripperCommand()
            if actuator is None
            else anvil.control.GripperCommand(motor=anvil.control.GripperTarget(position_rad=q[actuator]))
            for actuator in self._gripper_actuators
        ]


def attach(  # noqa: PLR0913, PLR0917  every driver is attached with the same parts
    runtime: anvil.control.Runtime,
    robot_config: anvil.workcell.RobotConfig,
    options: Options,  # noqa: ARG001  every driver is attached with its options
    requests: queue.SimpleQueue,  # noqa: ARG001  nothing here asks the backend for anything
    headset: Headset,  # noqa: ARG001  nothing here drives the headset
    recording: Recording,  # noqa: ARG001  nothing here sees more than the loop does
    hub: Hub,  # noqa: ARG001  nothing here has more to say than the loop does
) -> Float:
    return Float(runtime=runtime, robot_config=robot_config)
