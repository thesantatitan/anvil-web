"""Auto-compress over HTTP, in the sim: off until ticked, then every finished episode compressed while the robot is
idle at the settings kept, a compression stepping aside for a recording and coming back once it ends, and one that fails
tried once."""

import threading
import time
from collections.abc import Callable
from pathlib import Path

import anvil.recorder
import anvil.workcell
import pytest
from anvil.camera import Mode
from conftest import HOMING_TIMEOUT_S, POLL_S, ROBOT, HeldCompression
from fastapi.testclient import TestClient

from anvil_web import compression, config

# The library's own, kept before the fixtures stand a held one in for it.
REAL_COMPRESSION = anvil.recorder.Compression

# A lone openyam's camera link, rendered small.
CAMERA = "wrist_cam"
MODE = Mode(width_px=160, height_px=120, fps=30)
RECORD_S = 0.5
EPISODES = "/api/v1/episodes"
COMPRESSION = "/api/v1/compression"
# How long the worker is watched for doing nothing: many of its looks for an episode to compress.
WATCHED_S = 20 * POLL_S


@pytest.fixture
def recorded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The robot up in the sim with its camera open, and one episode of it finished: the robot idle again."""
    monkeypatch.setattr(compression, "QUEUE_POLL_S", POLL_S)
    workcell = anvil.workcell.WorkcellConfig.presets()["OPENYAM_V1_SINGLE"]
    workcell.cameras = [
        anvil.workcell.CameraConfig(name=CAMERA, device=f"/dev/v4l/by-id/{CAMERA}", mode=MODE, link=CAMERA)
    ]
    workcell.save(path=config.WORKCELL_PATH)
    assert client.post(ROBOT).status_code == 200
    assert client.post("/api/v1/cameras").status_code == 200
    path = _record(client=client)
    time.sleep(RECORD_S)
    assert client.request("DELETE", "/api/v1/recording", json={"discard": False}).status_code == 200
    return path


def _record(client: TestClient) -> Path:
    """Starts a recording, and the file it records into once it has started."""
    assert client.post("/api/v1/recording").status_code == 202
    status = _until(lambda: (status := client.get("/api/v1/recording").json())["recording"] and status, "recording")
    return Path(status["path"])


def _listed(client: TestClient, path: Path) -> dict:
    [listed] = [one for one in client.get(EPISODES).json() if int(path.stem) == one["index"]]
    return listed


def _until[T](condition: Callable[[], T], what: str) -> T:
    """What `condition` returns once it is truthy, failing the test if it is not within a homing's ceiling."""
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not (met := condition()):
        assert time.monotonic() < deadline_s, f"never {what}"
        time.sleep(POLL_S)
    return met


def _said(client: TestClient, text: str) -> list[str]:
    return [event["message"] for event in client.get("/api/v1/events").json() if text in event["message"]]


def test_auto_compress_is_off_until_ticked_then_steps_aside_for_a_recording_and_compresses_once_idle(
    client: TestClient, recorded: Path, held_compressions: list[HeldCompression], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not client.get("/api/v1/preferences").json()["auto_compress"]
    time.sleep(WATCHED_S)
    assert (_listed(client=client, path=recorded)["queued"], held_compressions) == (False, [])

    refused = client.patch(COMPRESSION, json={"keyframe_interval_s": 0})
    assert (refused.status_code, "keyframe_interval_s" in refused.json()["message"]) == (422, True), refused.text
    patched = client.patch(COMPRESSION, json={"crf": 18, "preset": "slow"})
    assert patched.status_code == 200, patched.text
    assert config.load_preferences().compression == {"crf": 18, "preset": "slow"}, "only what differs is kept"

    assert client.patch("/api/v1/preferences", json={"auto_compress": True}).status_code == 200
    _until(lambda: _listed(client=client, path=recorded)["compressing"], "compressing")
    # A recording asked for while a compression runs starts, and the compression stops for it.
    second = _record(client=client)
    [held] = held_compressions
    defaults = patched.json()["defaults"]
    assert held.settings == (18, anvil.recorder.X264Preset.SLOW, defaults["keyframe_interval_s"])
    _until(held.canceled.is_set, "canceled")
    listed = _until(lambda: (one := _listed(client=client, path=recorded))["queued"] and one, "queued again")
    assert not listed["compressing"]
    assert _said(client=client, text=f"compressing {recorded} stopped")
    assert not _listed(client=client, path=second)["queued"], "the episode being recorded is not finished"

    monkeypatch.setattr(anvil.recorder, "Compression", REAL_COMPRESSION)
    assert client.request("DELETE", "/api/v1/recording", json={"discard": True}).status_code == 200
    assert not list(second.parent.glob(f"{second.stem}.*")), "a discarded episode leaves no file"
    # The file reads compressed as it is renamed over the episode, a moment before the worker lets it go.
    listed = _until(
        lambda: (one := _listed(client=client, path=recorded))["compressed"] and not one["compressing"] and one,
        "compressed and let go",
    )
    assert not listed["queued"]


def test_an_episode_whose_compression_fails_is_said_once_and_not_tried_again(
    client: TestClient, recorded: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tried: list[Path] = []

    class Failing:
        def __init__(self, path: Path, **_settings: object) -> None:
            tried.append(path)

        def run(self) -> None:
            message = "ffmpeg is not on PATH"
            raise RuntimeError(message)

    monkeypatch.setattr(anvil.recorder, "Compression", Failing)
    assert client.patch("/api/v1/preferences", json={"auto_compress": True}).status_code == 200
    _until(lambda: _said(client=client, text=f"{recorded} was not compressed"), "said to have failed")
    time.sleep(WATCHED_S)

    assert tried == [recorded]
    assert len(_said(client=client, text=f"{recorded} was not compressed")) == 1
    listed = _listed(client=client, path=recorded)
    assert (listed["queued"], listed["compressing"], listed["compressed"]) == (False, False, False)


def test_a_look_for_an_episode_that_fails_leaves_the_worker_compressing(
    client: TestClient, recorded: Path, held_compressions: list[HeldCompression], monkeypatch: pytest.MonkeyPatch
) -> None:
    looked = 0
    uncompressed = compression.recorder.uncompressed

    def failing_once(root: Path) -> list[Path]:
        nonlocal looked
        if threading.current_thread().name != "compressor":
            return uncompressed(root=root)
        looked += 1
        if looked == 1:
            message = "an episode went while it was listed"
            raise FileNotFoundError(message)
        return uncompressed(root=root)

    monkeypatch.setattr(compression.recorder, "uncompressed", failing_once)
    assert client.patch("/api/v1/preferences", json={"auto_compress": True}).status_code == 200
    _until(lambda: _listed(client=client, path=recorded)["compressing"], "compressing")
    assert looked > 1
    assert [held.path for held in held_compressions] == [recorded]
