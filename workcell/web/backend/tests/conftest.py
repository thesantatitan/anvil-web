import functools
import os
import shutil
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

# A test run records no telemetry: what it does is nobody's use of the product, and its panics are its own to report.
# Set before `anvil` is imported, since each library installs telemetry as it loads.
os.environ["ANVIL_TELEMETRY"] = "0"

import anvil.camera
import anvil.hw
import anvil.recorder
import anvil.sim
import anvil.workcell
import pytest
from fastapi.testclient import TestClient

# The workcell the tests save: the smallest the sim runs, one arm.
PRESET = "OPENYAM_V1_SINGLE"
ROBOT = "/api/v1/robot"
# A homing run is seconds of real time at the loop's rate; a ceiling, polled.
HOMING_TIMEOUT_S = 30.0
POLL_S = 0.05
# How far from a commanded angle the anvil gripper's motor may rest: its drive friction stalls the jaws within 3.1 mm of
# the width asked, 0.18 rad of motor through the linkage's 17.49 mm per radian.
GRIPPER_STALL_RAD = 0.2


def pytest_configure(config: pytest.Config) -> None:
    """A home of the run's own, set before anything reads it, so nothing here touches the machine's saved workcell; and
    the sim's world closed as the run ends, kept across the tests until then so each does not start one."""
    home = tempfile.mkdtemp(prefix="anvil-web-home-")
    # Where Python and Rust read the home from: HOME, and on Windows USERPROFILE.
    os.environ["HOME"] = os.environ["USERPROFILE"] = home
    config.add_cleanup(lambda: shutil.rmtree(home, ignore_errors=True))
    from anvil_web import config as settings  # noqa: PLC0415  imported once the home above is in place

    config.add_cleanup(settings.SIM_WORLD.close)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """The app with `PRESET` saved as the workcell and fresh preferences recording and exporting under the test's own
    directory, the sim chosen. Leaving the block runs the app's shutdown, bringing the robot down whatever a test left
    it as."""
    from anvil_web import app, config  # noqa: PLC0415  imported once the home above is in place

    anvil.workcell.WorkcellConfig.presets()[PRESET].save(path=config.WORKCELL_PATH)
    config.update_preferences(
        change=lambda _: config.Preferences(
            episodes_root=tmp_path / "episodes", lerobot_exports_root=tmp_path / "lerobot-exports", sim=True
        )
    )
    with TestClient(app=app.app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _a_host_that_drives_the_hardware(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every host taken for one that drives the arms, cameras and hands, as Linux is, so the routes that reach them run
    against the tests' stand-ins anywhere; a test of a host that cannot says so itself."""
    monkeypatch.setattr(anvil.hw, "host_unsupported", lambda: None)
    monkeypatch.setattr(anvil.camera, "host_unsupported", lambda: None)
    monkeypatch.setattr(anvil.hw.RealHand, "host_unsupported", lambda: None)


class HeldCompression:
    """Stands in for `anvil.recorder.Compression` as one of many minutes: it runs until canceled, and each made is kept
    in `made`, with the settings it was made with."""

    def __init__(
        self, path: Path, made: list["HeldCompression"], crf: int, preset: str, keyframe_interval_s: float
    ) -> None:
        self.path = path
        self.settings = (crf, preset, keyframe_interval_s)
        self.canceled = threading.Event()
        made.append(self)

    def run(self) -> None:
        self.canceled.wait()

    def cancel(self) -> None:
        self.canceled.set()


@pytest.fixture
def held_compressions(monkeypatch: pytest.MonkeyPatch) -> list[HeldCompression]:
    """Every compression the backend starts from here held open, in the order it made them."""
    made: list[HeldCompression] = []
    monkeypatch.setattr(anvil.recorder, "Compression", functools.partial(HeldCompression, made=made))
    return made


def wait_for_phase(client: TestClient, phase: str) -> dict:
    """The robot's status once it is in `phase`, failing the test if it is not within a homing's ceiling."""
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while (status := client.get(ROBOT).json())["phase"] != phase:
        assert time.monotonic() < deadline_s, f"the robot is still {status['phase']}, not {phase}: {status}"
        time.sleep(POLL_S)
    return status


def off_target(q: list[float], target_q: list[float], abs_rad: float, layout: anvil.workcell.RobotLayout) -> list[str]:
    """Each actuator of `layout` whose `q` is further from `target_q` than `abs_rad`, or than its friction stall where
    the actuator is a gripper's, as a line a failed assert shows; empty when every actuator is there."""
    gripper_actuators = {arm.gripper_actuator for arm in layout.arms}
    return [
        f"actuator {actuator} at {q[actuator]}, not within {near_rad} of {target_q[actuator]}"
        for actuator in range(layout.num_actuators)
        if abs(q[actuator] - target_q[actuator])
        > (near_rad := GRIPPER_STALL_RAD if actuator in gripper_actuators else abs_rad)
    ]
