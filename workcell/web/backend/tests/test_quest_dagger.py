"""Quest grip ownership, including the real SDK clutch in a simulated workcell."""

import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import anvil.apps
import anvil.control
import pytest
from conftest import POLL_S, ROBOT
from fastapi.testclient import TestClient
from test_drivers import _who_drove
from test_headset_buttons import SECOND, Headset

from anvil_web import app
from anvil_web.drivers.quest import Quest
from anvil_web.models import Driving, MotorProtection, Phase

pytest_plugins = ["test_headset_buttons"]

# The unit tests exercise private driver state without starting a headset thread.
# ruff: noqa: SLF001

DRIVING = "/api/v1/driving"
POLICY = "/api/v1/policy"
RECORDING = "/api/v1/recording"


def _wait[T](read: Callable[[], T], check: Callable[[T], bool]) -> T:
    deadline = time.monotonic() + 5
    while True:
        value = read()
        if check(value):
            return value
        assert time.monotonic() < deadline, value
        time.sleep(POLL_S)


def _robot(client: TestClient, by: str, controller: str) -> dict[str, Any]:
    return _wait(
        lambda: client.get(ROBOT).json(),
        lambda status: status["policy"]["driving"] == by and status["active"] == controller,
    )


@pytest.mark.parametrize("pressed", [(0.9, 0), (0, 0.9)])
def test_grip_clutches_on_the_first_squeeze_and_records_both_switches(
    client: TestClient, headset: Headset, pressed: tuple[float, float], monkeypatch: pytest.MonkeyPatch
) -> None:
    driver = app.robot.driver
    runtime = app.robot.runtime
    reseeds = []
    send = anvil.control.Runtime.send_command

    def capture(self: anvil.control.Runtime, command: object) -> None:
        if self is runtime and isinstance(command, anvil.control.EePoseCommand) and command.arms[0].reseed_ik:
            reseeds.append((command.arms[0].pose, driver._last.measured[0]))
        send(self, command=command)

    monkeypatch.setattr(anvil.control.Runtime, "send_command", capture)
    assert client.put(DRIVING, json={"by": "policy"}).status_code == 200
    assert client.post(RECORDING).status_code == 202
    recording = _wait(lambda: client.get(RECORDING).json(), lambda status: status["recording"])
    # Move the simulated arm under policy after attaching Quest, so a stale attach-time anchor would fail.
    initial = client.get(ROBOT).json()
    q = initial["q_rad"]
    q[0] += 0.15
    command = {"controller": "joint", "q_rad": q, "grips": [{"opening_m": initial["tcp"][0]["grip_m"]}]}
    sent = client.post(f"{POLICY}/command", json=command)
    assert sent.status_code == 204, sent.text
    moved = _wait(lambda: client.get(ROBOT).json(), lambda status: abs(status["q_rad"][0] - q[0]) < 0.02)
    assert moved["tcp"][0]["position_m"] != pytest.approx(initial["tcp"][0]["position_m"], abs=0.005)
    # The native SDK needs stable tracking before its normal grip clutch engages.
    time.sleep(0.7)
    headset.grips = pressed
    taken = _robot(client, "teleop", "ee_pose")
    target, measured = _wait(lambda: reseeds, bool)[0]
    assert target.position == pytest.approx(measured.position, abs=1e-9)
    assert target.orientation == pytest.approx(measured.orientation, abs=1e-9)
    headset.grips = (0, 0)
    returned = _robot(client, "policy", "joint")
    assert returned["tcp"][0]["position_m"] == pytest.approx(taken["tcp"][0]["position_m"], abs=0.002)
    assert client.request("DELETE", RECORDING, json={"discard": False}).status_code == 200
    assert [by for kind, by in _who_drove(episode=Path(recording["path"])) if kind == "driving"] == [
        "policy",
        "teleop",
        "policy",
    ]


@pytest.mark.parametrize("manual", ["ui", "button"])
def test_manual_takeover_stays_manual_and_manual_handback_works_while_held(
    client: TestClient, headset: Headset, manual: str
) -> None:
    # In standalone Quest teleop, a grip cycle leaves Quest attached and running.
    time.sleep(0.7)
    headset.grips = (0.9, 0)
    time.sleep(0.1)
    headset.grips = (0, 0)
    time.sleep(0.1)
    assert client.get(ROBOT).json()["policy"] is None
    assert client.get(ROBOT).json()["active"] == "ee_pose"

    assert client.put(DRIVING, json={"by": "policy"}).status_code == 200
    if manual == "ui":
        assert client.put(DRIVING, json={"by": "teleop"}).status_code == 200
    else:
        patched = client.patch("/api/v1/quest/config", json={"bindings": {"right_b": "take_arms"}})
        assert patched.status_code == 200
        headset.press(right=SECOND)
    time.sleep(0.1)
    assert client.get(POLICY).json()["driving"] == "teleop"
    headset.grips = (0.9, 0)
    time.sleep(0.1)
    assert client.put(DRIVING, json={"by": "policy"}).status_code == 200
    time.sleep(0.1)
    assert client.get(POLICY).json()["driving"] == "policy"
    headset.grips = (0, 0)
    # A manual handback resets the SDK's native tracking-settle timer.
    time.sleep(0.6)
    headset.grips = (0.9, 0)
    _robot(client, "teleop", "ee_pose")


def _grip_driver(*, enabled: set[anvil.apps.QuestHand], paused: bool = False) -> Quest:
    driver = Quest.__new__(Quest)
    driver._paused = paused
    driver._grip_takeover_active = not paused
    driver._grip_session = Mock()
    driver._grip_frame = None
    driver._last = None
    driver._app = Mock()
    driver._app.enabled.side_effect = lambda hand: hand in enabled
    driver._app.config.engage_above = 0.75
    driver._app.config.disengage_below = 0.25
    return driver


def _frame(  # noqa: PLR0913  one value per SDK frame property exercised
    stamp: int, left: float, right: float, *, tracked: bool = True, connected: bool = True, reseed: bool = False
) -> SimpleNamespace:
    return SimpleNamespace(
        connected=connected,
        headset_us=stamp,
        left_tracked=tracked,
        right_tracked=True,
        left_grip=left,
        right_grip=right,
        drivers=[anvil.apps.QuestHand.LEFT],
        command=SimpleNamespace(arms=[SimpleNamespace(reseed_ik=reseed)]),
    )


def test_bimanual_release_requires_a_fresh_observed_release_from_both_hands() -> None:
    driver = _grip_driver(enabled=set(anvil.apps.QuestHand))
    change, state = Mock(return_value=True), Mock()
    for frame in (
        _frame(1, 0.9, 0.9),
        _frame(2, 0, 0.9),
        _frame(3, 0, 0.25),
        _frame(3, 0, 0),
        _frame(4, 0, 0, connected=False),
        _frame(5, 0, 0, tracked=False),
    ):
        driver._grip_change(output=frame, snapshot=state, change=change)
    change.assert_not_called()
    driver._grip_change(output=_frame(6, 0.24, 0), snapshot=state, change=change)
    change.assert_called_once_with(Driving.POLICY, state)
    assert driver._paused


def test_disabled_hand_neither_takes_over_nor_blocks_release() -> None:
    driver = _grip_driver(enabled={anvil.apps.QuestHand.RIGHT}, paused=True)
    change, state = Mock(return_value=True), Mock()
    driver._grip_change(output=_frame(1, 0.9, 0, reseed=True), snapshot=state, change=change)
    change.assert_not_called()
    driver._paused, driver._grip_takeover_active = False, True
    driver._grip_change(output=_frame(2, 0.9, 0), snapshot=state, change=change)
    change.assert_called_once_with(Driving.POLICY, state)


@pytest.mark.parametrize(
    "frame", [_frame(1, 0.75, 0, reseed=True), _frame(1, 0.9, 0), _frame(1, 0.9, 0, tracked=False, reseed=True)]
)
def test_takeover_requires_tracked_native_clutch_above_threshold(frame: SimpleNamespace) -> None:
    driver = _grip_driver(enabled=set(anvil.apps.QuestHand), paused=True)
    change = Mock()
    driver._grip_change(output=frame, snapshot=Mock(), change=change)
    change.assert_not_called()


@pytest.mark.parametrize("failure", ["fault", "phase", "protection", "collision", "pending_protection"])
def test_robot_refuses_grip_handback_when_unsafe(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    robot = app.robot
    policy = Mock()
    monkeypatch.setattr(robot, "policy", policy)
    monkeypatch.setattr(robot, "driving", Driving.TELEOP)
    monkeypatch.setattr(robot, "phase", Phase.ESTOPPED if failure == "phase" else Phase.UP)
    monkeypatch.setattr(robot, "homed", True)
    hold = anvil.control.ProtectionAction.HOLD
    monkeypatch.setattr(robot, "protection", MotorProtection(action=hold if failure == "protection" else None))
    monkeypatch.setattr(robot, "_protection_owed", hold if failure == "pending_protection" else None)
    monkeypatch.setattr(
        robot, "collision_stop", Mock(holding=Mock(return_value=True)) if failure == "collision" else None
    )
    snapshot = SimpleNamespace(status_faults=[failure == "fault"])
    assert not robot._quest_grip_change(by=Driving.POLICY, snapshot=snapshot)
    assert robot.driving == Driving.TELEOP
    policy.drive.assert_not_called()
