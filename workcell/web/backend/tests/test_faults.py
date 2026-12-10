"""A drive reporting a fault, as the robot's status says it: the robot stays up and names the joint. The sim's drives
never fault, so the snapshot here is a stand-in carrying what a real one reads."""

from types import SimpleNamespace

import anvil.control
import pytest

from anvil_web import robot as robot_module
from anvil_web.models import ApiError, Phase

SNAPSHOT = SimpleNamespace(
    active="joint",
    rate_hz=500,
    achieved_hz=500.0,
    guards_fired_since_activation=0,
    guards_fired_since_activation_actuators=[],
    t_ns=0,
    timing=SimpleNamespace(late_us=0, total_us=0),
    most_late=SimpleNamespace(late_us=0),
    status_names=["Enabled", "CommunicationLoss", "Overcurrent"],
    status_faults=[False, True, True],
    q=[0.1, 0.2, 0.3],
    measured=[True, False, True],
    driven=[True, True, True],
    trace=None,
    arms=[],
)


def _loop(runtime: object) -> robot_module.Loop:
    """A loop of one arm, two joints and a gripper, with no chains to put its tool anywhere."""
    joints = [("left", "joint_1"), ("left", "joint_2"), ("left", "gripper")]
    return robot_module.Loop(runtime=runtime, layout=SimpleNamespace(arms=[]), joints=joints, chains=[])


def test_each_faulted_drive_is_named_by_its_arm_and_joint(monkeypatch: pytest.MonkeyPatch) -> None:
    robot = robot_module.Robot(recording=None, live=None, hub=None, headset=None)
    robot.phase = Phase.UP
    robot.loop = _loop(runtime=None)
    monkeypatch.setattr(robot, "snapshot", lambda: SNAPSHOT)
    status = robot.status()
    assert status.phase == Phase.UP
    assert [(fault.actuator, fault.arm, fault.joint, fault.status) for fault in status.faults] == [
        (1, "left", "joint_2", "CommunicationLoss"),
        (2, "left", "gripper", "Overcurrent"),
    ]
    # A silent drive's position is not one; the page and a script read nothing rather than a zero.
    assert status.q_rad == [0.1, None, 0.3]


def test_no_motion_starts_while_a_drive_is_not_answering() -> None:
    """The run would be planned from a position the silent drive never reported, the zero it started with."""
    robot = robot_module.Robot(recording=None, live=None, hub=None, headset=None)
    robot.phase = Phase.UP
    robot.loop = _loop(runtime=SimpleNamespace(latest=lambda: SNAPSHOT))
    with pytest.raises(ApiError) as refused:
        robot.home()
    assert refused.value.body.code == "drives_down"
    assert refused.value.body.message.startswith("left joint_2 not answering")
    assert robot.phase == Phase.UP
    # One a lenient start came up without is never driven: the rest move without it.
    undriven = SimpleNamespace(**vars(SNAPSHOT) | {"driven": [True, False, True]})
    robot.loop = _loop(runtime=SimpleNamespace(latest=lambda: undriven))
    assert robot._silence_refusal() is None  # noqa: SLF001


def test_a_drive_that_stops_answering_is_named_by_the_failed_robot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The loop faults on the tick a drive drops out and reads nothing true after, so that tick is what a failed robot
    shows: without it the page never learns which drive to draw red."""
    said = SimpleNamespace(event=lambda **_: None)
    robot = robot_module.Robot(recording=said, live=None, hub=said, headset=None)
    robot.phase = Phase.UP

    def latest() -> None:
        message = "follower_l gripper reads CommunicationLoss"
        raise robot_module.anvil.control.HwFaultError(message)

    robot.loop = _loop(runtime=SimpleNamespace(latest=latest, fault_snapshot=lambda: SNAPSHOT))
    monkeypatch.setattr(robot_module, "track", lambda **_: None)
    assert robot.snapshot() is SNAPSHOT
    assert robot.phase == Phase.FAILED
    assert [fault.joint for fault in robot.status().faults] == ["joint_2", "gripper"]


def test_a_joint_the_activation_guard_caught_fails_the_robot_naming_it() -> None:
    """The loop has already let the arms go limp; the robot leaves `up` for `failed`, saying which joint and how far."""
    told = SimpleNamespace(event=lambda **_: None)
    robot = robot_module.Robot(recording=told, live=None, hub=told, headset=None)
    robot.phase = Phase.UP
    trip = anvil.control.ActivationTrip(
        actuator=1, moved_deg=25.0, commanded_deg=2.0, max_deg=10.0, after_s=0.25, t_ns=0
    )
    robot.loop = _loop(runtime=SimpleNamespace(latest=lambda: SNAPSHOT, activation_trip=lambda: trip))
    robot.snapshot()
    assert robot.phase == Phase.FAILED
    assert robot.error is not None
    assert robot.error.startswith("left joint_2 moved 23° on its own 0.25 s after Activate, past the 10°")
