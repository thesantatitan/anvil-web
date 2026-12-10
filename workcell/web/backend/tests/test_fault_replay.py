"""The seconds before a fault, kept for the page to play back. The sim's drives never fault, so the robot here is a
stand-in whose loop reads what a real one does as a drive faults."""

from types import SimpleNamespace

import pytest

from anvil_web import fault_replay
from anvil_web.fault_replay import FaultReplays
from anvil_web.models import Phase


def _state(snapshot: SimpleNamespace, layout: SimpleNamespace) -> dict[str, object]:
    return {
        "status_names": snapshot.status_names[: layout.num_actuators],
        "status_faults": snapshot.status_faults[: layout.num_actuators],
    }


def test_the_frames_before_a_fault_are_kept_once_until_the_next_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fault_replay.stream, "state", _state)
    robot = SimpleNamespace(
        up_since="10:00", layout=SimpleNamespace(num_actuators=1), joints=[("left", "joint_1")], phase=Phase.UP
    )
    replays = FaultReplays(robot=robot)

    def look(t_ns: int, status: str) -> None:
        robot.snapshot = lambda: SimpleNamespace(t_ns=t_ns, status_names=[status], status_faults=[status != "Enabled"])
        replays.look()

    for t_ns in range(3):
        look(t_ns=t_ns, status="Enabled")
    assert replays.latest is None
    look(t_ns=3, status="Overcurrent")
    look(t_ns=4, status="Overcurrent")
    kept = replays.latest
    assert kept is not None
    assert [frame.t_ns for frame in kept.frames] == [0, 1, 2, 3]
    assert kept.why == "left joint_1 reports Overcurrent"

    # Brought up again, the next fault's clip starts from the new run.
    robot.up_since = "10:05"
    look(t_ns=10, status="Enabled")
    look(t_ns=11, status="CommunicationLoss")
    assert replays.latest is not kept
    assert [frame.t_ns for frame in replays.latest.frames] == [10, 11]


def test_a_failed_robot_keeps_the_tick_it_faulted_on_once_and_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fault_replay.stream, "state", _state)
    robot = SimpleNamespace(
        up_since="10:00",
        layout=SimpleNamespace(num_actuators=1),
        joints=[("left", "joint_1")],
        phase=Phase.UP,
        error=None,
    )
    replays = FaultReplays(robot=robot)
    robot.snapshot = lambda: SimpleNamespace(t_ns=0, status_names=["Enabled"], status_faults=[False])
    replays.look()
    # A loop that faulted on its read, with no drive reporting a fault: the failed robot's snapshot is that tick.
    robot.phase, robot.error = Phase.FAILED, "the hw interface's read returned Failed"
    robot.snapshot = lambda: SimpleNamespace(t_ns=1, status_names=["Enabled"], status_faults=[False])
    replays.look()
    replays.look()
    assert replays.latest is not None
    assert replays.latest.why == robot.error
    assert [frame.t_ns for frame in replays.latest.frames] == [0, 1]
