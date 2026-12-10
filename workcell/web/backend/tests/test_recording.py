"""The cameras and a recording over HTTP, in the sim, with the robot's own camera links rendered."""

import base64
import json
import threading
import time
from datetime import datetime
from pathlib import Path

import anvil
import anvil.apps
import anvil.recorder
import anvil.workcell
import pytest
from anvil.camera import Mode
from conftest import HOMING_TIMEOUT_S, POLL_S, ROBOT, wait_for_phase
from fastapi.testclient import TestClient
from mcap.reader import make_reader
from mcap_protobuf.decoder import DecoderFactory
from starlette.testclient import WebSocketTestSession

from anvil_web import app, camera_stream, cameras, config, recorder

WORKCELL = "OPENARM_V2_BIMANUAL"
CAMERA_LINKS = ("chest_cam", "waist_cam", "left_wrist_cam", "right_wrist_cam")
MODE = Mode(width_px=320, height_px=240, fps=30)
RECORD_S = 1.0
JPEG_START = b"\xff\xd8"
# The camera socket at a third of the camera's rate: this many frames take at least this long from the subscription, a
# period short of what the rate asks for; sent at the camera's rate instead, they take a third of it. Waited on, so a
# loaded host only makes them take longer.
SOCKET_RATE_HZ = 10
SOCKET_FRAMES = 10
SOCKET_PACED_S = (SOCKET_FRAMES - 2) / SOCKET_RATE_HZ
# How long a sim camera gets to deliver a frame: its render process runs at the lowest priority, so a saturated host
# starves it for as long as the load lasts.
CATCH_UP_S = 30.0
# How long the cameras get to close once no page watches them.
CLOSE_S = 1.0
# A remote client that names itself, as a policy would.
CLIENT = "act-checkpoint-7"
# Why the operator says the episode failed.
NOTE = "dropped the cube"
# A sensor of the customer's own, and the JSON Schema its readings follow.
FORCE_TOPIC = "/wrist/force"
FORCE_SCHEMA = {"type": "object", "properties": {"f_n": {"type": "number"}}}


def test_a_recording_needs_the_robot_up(client: TestClient) -> None:
    assert client.post("/api/v1/recording").json()["code"] == "no_robot"


def test_a_recording_on_a_nearly_full_disk_is_refused_and_one_filling_it_stopped_saying_what_to_do(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder, "MIN_FREE_BYTES", 10**18)
    assert client.post(ROBOT).status_code == 200
    refused = client.post("/api/v1/recording")
    assert (refused.status_code, refused.json()["code"]) == (507, "disk_full"), refused.text
    assert "delete or compress episodes in Data" in refused.json()["message"]
    assert client.get("/api/v1/episodes/disk").json()["low"]

    # Room to start, and the disk filling as it records.
    monkeypatch.setattr(recorder, "MIN_FREE_BYTES", 0)
    monkeypatch.setattr(recorder, "STOP_FREE_BYTES", 10**18)
    monkeypatch.setattr(recorder, "DISK_CHECK_S", POLL_S)
    assert client.post("/api/v1/recording").status_code == 202
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not (status := client.get("/api/v1/recording").json())["error"]:
        assert time.monotonic() < deadline_s, f"never stopped: {status}"
        time.sleep(POLL_S)
    assert not status["recording"], status
    assert "stopped with only" in status["error"], status
    [stopped] = client.get("/api/v1/episodes").json()
    assert (stopped["outcome"], stopped["note"]) == ("unlabeled", status["error"]), stopped


def test_a_camera_that_will_not_open_is_left_out(client: TestClient) -> None:
    workcell = anvil.workcell.WorkcellConfig.presets()[WORKCELL]
    workcell.cameras = [
        anvil.workcell.CameraConfig(
            name=name, device=f"/dev/v4l/by-id/{name}", mode=MODE, role=anvil.workcell.CameraRole.SCENE, link=name
        )
        for name in (CAMERA_LINKS[0], CAMERA_LINKS[1])
    ]
    workcell.save(path=config.WORKCELL_PATH)
    # A save refuses a link the robot lacks, so it is one a hand edited in, as an older release saved it.
    saved = json.loads(config.WORKCELL_PATH.read_text())
    saved["cameras"][1] |= {"name": "no_such_cam", "device": "/dev/v4l/by-id/no_such_cam", "link": "no_such_cam"}
    config.WORKCELL_PATH.write_text(json.dumps(saved))
    errors = {camera["name"]: camera["error"] for camera in _opened(client=client, names=CAMERA_LINKS[:1])}
    assert errors["no_such_cam"].startswith("the workcell's no_such_cam camera did not open: "), errors
    assert client.post(ROBOT).status_code == 200

    # The robot the sim stood for its cameras is the one that came up and went down, so they watched it throughout.
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    [delivering] = client.post("/api/v1/cameras").json()[:1]
    assert (delivering["name"], delivering["error"]) == (CAMERA_LINKS[0], None), delivering
    deadline_s = time.monotonic() + CATCH_UP_S
    while not client.get("/api/v1/cameras").json()[0]["achieved_fps"]:
        assert time.monotonic() < deadline_s, f"{CAMERA_LINKS[0]} delivered no frame in {CATCH_UP_S} s"
        time.sleep(POLL_S)

    # Up again on a workcell edited meanwhile, its cameras open as it now states them.
    smaller = Mode(width_px=160, height_px=120, fps=30)
    workcell.cameras = [
        anvil.workcell.CameraConfig(
            name=CAMERA_LINKS[0], device="/dev/v4l/by-id/chest", mode=smaller, link=CAMERA_LINKS[0]
        )
    ]
    workcell.save(path=config.WORKCELL_PATH)
    assert client.post(ROBOT).status_code == 200
    [reopened] = client.post("/api/v1/cameras").json()
    assert (reopened["width_px"], reopened["error"]) == (smaller.width_px, None), reopened


def test_the_cameras_stream_and_an_episode_records_them(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cameras up in the robot's sim, homed, one second recorded: the file is where the episodes say and counts its
    messages; each camera streams JPEGs, goes on streaming the robot gone down, and closes once no page watches it."""
    workcell = anvil.workcell.WorkcellConfig.presets()[WORKCELL]
    workcell.cameras = [
        anvil.workcell.CameraConfig(
            name=name,
            device=f"/dev/v4l/by-id/{name}",
            mode=MODE,
            role=anvil.workcell.CameraRole.WRIST if "wrist" in name else anvil.workcell.CameraRole.SCENE,
            link=name,
        )
        for name in CAMERA_LINKS
    ]
    workcell.save(path=config.WORKCELL_PATH)
    assert client.post(ROBOT).status_code == 200
    assert {camera["name"]: camera["role"] for camera in _opened(client=client, names=CAMERA_LINKS)} == {
        name: "wrist" if "wrist" in name else "scene" for name in CAMERA_LINKS
    }
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")

    _declare_own_channel(client=client)
    assert client.post("/api/v1/recording", json={"task": "a test"}).status_code == 202
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not (status := client.get("/api/v1/recording").json())["recording"]:
        assert status["error"] is None, status
        assert time.monotonic() < deadline_s, "the recording never started"
        time.sleep(POLL_S)
    episode = Path(status["path"])
    episode_url = f"/api/v1/episodes/{status['session']}/{int(episode.stem)}"
    _check_refused_while_recording(client=client, episode_url=episode_url)
    _drive_then_estop(client=client)
    logged_ns = _log_on_own_channel(client=client)
    stopped = client.request("DELETE", "/api/v1/recording", json={"discard": False, "outcome": "failure", "note": NOTE})
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["messages_written"] > 0
    assert episode.is_file()
    _check_said(episode=episode)
    _check_own_channel(episode=episode, logged_ns=logged_ns)
    assert [
        (one["name"], one["episodes"], one["pinned"], one["task"]) for one in client.get("/api/v1/sessions").json()
    ] == [(status["session"], 1, True, "a test")], "a recording naming no session goes into a new one, pinned"
    _check_listed(client=client, episode=episode, messages_written=stopped.json()["messages_written"])
    assert client.get(f"{episode_url}.mcap").content == episode.read_bytes()
    _check_inspect(client=client, episode_url=episode_url)
    said = _check_annotated(client=client, episode_url=episode_url)
    _check_compressed(client=client, episode=episode, episode_url=episode_url, said=said)

    assert client.get(f"/api/v1/cameras/{CAMERA_LINKS[0]}/frame").content.startswith(JPEG_START)
    with client.websocket_connect("/api/v1/cameras/stream") as camera_socket:
        headers = _subscribed_headers(camera_socket=camera_socket)
        assert {header["camera"] for header in headers} == {CAMERA_LINKS[0]}
        assert [header["width_px"] for header in headers[:1]] == [MODE.width_px]
        rates = {camera["name"]: camera["achieved_fps"] for camera in client.get("/api/v1/cameras").json()}
        assert set(rates) == set(CAMERA_LINKS), rates
        assert all(fps is not None and fps > 0 for fps in rates.values()), rates

        assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
        wait_for_phase(client=client, phase="down")
        _frame_header(camera_socket=camera_socket)
        monkeypatch.setattr(cameras, "LINGER_S", 0.0)
    _check_closed_unwatched(client=client)


def test_the_arms_handed_over_while_an_episode_opens_are_who_it_says_drives(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The arms go to the policy while the episode's cameras are opening, seconds on a box: the episode says the
    policy drives them, not who did as the recording was asked for."""
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    opening, opened = threading.Event(), threading.Event()
    hold_for_episode = app.cameras.hold_for_episode

    def held() -> tuple[dict[str, anvil.camera.Camera] | None, dict[str, str]]:
        opening.set()
        assert opened.wait(timeout=HOMING_TIMEOUT_S)
        return hold_for_episode()

    monkeypatch.setattr(app.cameras, "hold_for_episode", held)
    assert client.post("/api/v1/recording").status_code == 202
    assert opening.wait(timeout=HOMING_TIMEOUT_S)
    handed = client.put("/api/v1/driving", json={"by": "policy"})
    assert handed.status_code == 200, handed.text
    opened.set()
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not (status := client.get("/api/v1/recording").json())["recording"]:
        assert status["error"] is None, status
        assert time.monotonic() < deadline_s, "the recording never started"
        time.sleep(POLL_S)
    stopped = client.request("DELETE", "/api/v1/recording", json={"discard": False})
    assert stopped.status_code == 200, stopped.text
    with Path(status["path"]).open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        driving = [
            {field.key: field.value for field in event.fields}["by"]
            for _schema, _channel, _message, event in reader.iter_decoded_messages(topics=["/events"])
            if event.source == recorder.SOURCE and event.kind == "driving"
        ]
    assert driving == ["policy"]


def _check_refused_while_recording(client: TestClient, episode_url: str) -> None:
    """The episode being recorded is neither compressed nor deleted under the recorder."""
    refused = client.post(f"{episode_url}/compress")
    assert (refused.status_code, refused.json()["code"]) == (409, "already_recording"), refused.text
    kept = client.delete(episode_url)
    assert (kept.status_code, kept.json()["code"]) == (409, "already_recording"), kept.text


def _check_closed_unwatched(client: TestClient) -> None:
    """With the last page gone, nothing holds the cameras: they close, and the devices with them."""
    deadline_s = time.monotonic() + CLOSE_S
    while client.get("/api/v1/cameras").json():
        assert time.monotonic() < deadline_s, "the cameras stayed open with no page watching them"
        time.sleep(POLL_S)


def _drive_then_estop(client: TestClient) -> None:
    """A policy naming itself is handed the arms in the episode being recorded, which counts as it goes, then the
    e-stop and the release."""
    assert client.put("/api/v1/policy", json={"client": CLIENT}).status_code == 204
    handed = client.put("/api/v1/driving", json={"by": "policy"})
    assert handed.status_code == 200, handed.text
    time.sleep(RECORD_S)
    live = client.get("/api/v1/recording").json()
    assert live["can_good_pct"] is not None, live
    assert live["frames_good_pct"] is not None, live
    assert client.post(f"{ROBOT}/estop").status_code == 200
    assert client.post(f"{ROBOT}/release").status_code == 200


def _check_said(episode: Path) -> None:
    """The web app's own events, in order: no driver and an unnamed policy as the episode opened, the operator
    driving, the policy by name and handed the arms, the e-stop, and the release, which hands them back; and how the
    operator said it went."""
    with episode.open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        said = [
            (event.kind, {field.key: field.value for field in event.fields})
            for _schema, _channel, _message, event in reader.iter_decoded_messages(topics=["/events"])
            if event.source == recorder.SOURCE
        ]
        outcome = {record.name: record.metadata for record in reader.iter_metadata()}["anvil.outcome"]
    assert outcome == {"outcome": "failure", "note": NOTE}
    named = {"driver": "driver", "policy": "client", "driving": "by"}
    drivers = [(kind, fields.get(named.get(kind, ""))) for kind, fields in said]
    assert drivers == [
        ("driver", "none"),
        ("policy", ""),
        ("driving", "teleop"),
        ("policy", CLIENT),
        ("driving", "policy"),
        ("estop", None),
        ("driving", "teleop"),
        ("estop.released", None),
    ], said


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _declare_own_channel(client: TestClient) -> None:
    """A sensor's channel, declared before any episode: one the SDK would refuse is refused, and nothing is posted on a
    topic never declared."""
    refused = client.put("/api/v1/recording/channels", json={"topic": FORCE_TOPIC, "message_encoding": "protobuf"})
    assert (refused.status_code, refused.json()["code"]) == (422, "refused"), refused.text
    unknown = client.post("/api/v1/recording/messages", json={"messages": [{"topic": "/nowhere", "data": _b64(b"{}")}]})
    assert (unknown.status_code, unknown.json()["code"]) == (422, "undeclared"), unknown.text
    schema = {"name": "WristForce", "encoding": "jsonschema", "data": _b64(json.dumps(FORCE_SCHEMA).encode())}
    channel = {"topic": FORCE_TOPIC, "message_encoding": "json", "schema": schema}
    declared = client.put("/api/v1/recording/channels", json=channel)
    assert declared.status_code == 204, declared.text
    assert channel | {"exported": True} in client.get("/api/v1/recording/channels").json()


def _log_on_own_channel(client: TestClient) -> int:
    """Two readings on the sensor's channel, one at the stamp it was taken, one at the web app's; and the channel, which
    the episode now has, refused redeclared otherwise. Returns the first's stamp."""
    taken_ns = time.monotonic_ns()
    readings = [
        {"topic": FORCE_TOPIC, "data": _b64(b'{"f_n": 1.5}'), "t_ns": taken_ns},
        {"topic": FORCE_TOPIC, "data": _b64(b'{"f_n": 2.5}')},
    ]
    posted = client.post("/api/v1/recording/messages", json={"messages": readings})
    assert posted.status_code == 204, posted.text
    otherwise = client.put("/api/v1/recording/channels", json={"topic": FORCE_TOPIC, "message_encoding": "msgpack"})
    assert (otherwise.status_code, otherwise.json()["code"]) == (422, "refused"), otherwise.text
    assert "declared in this episode already" in otherwise.json()["message"]
    return taken_ns


def _check_own_channel(episode: Path, logged_ns: int) -> None:
    """The sensor's channel is in the episode with its schema, its readings in order, the first at its own stamp."""
    with episode.open("rb") as stream:
        reader = make_reader(stream)
        offset_ns = int(
            {record.name: record.metadata for record in reader.iter_metadata()}["anvil.episode"][
                "wall_minus_monotonic_ns"
            ]
        )
        logged = list(reader.iter_messages(topics=[FORCE_TOPIC]))
    assert [json.loads(message.data) for _schema, _channel, message in logged] == [{"f_n": 1.5}, {"f_n": 2.5}]
    schema, channel, first = logged[0]
    assert (channel.message_encoding, schema.name, schema.encoding) == ("json", "WristForce", "jsonschema")
    assert json.loads(schema.data) == FORCE_SCHEMA
    assert first.log_time - offset_ns == logged_ns


def _check_listed(client: TestClient, episode: Path, messages_written: int) -> None:
    """The episode is the only one listed, with its length, how much of the sim's link and camera frames it got, what
    its file holds and how the operator said it went."""
    listed = client.get("/api/v1/episodes").json()
    assert [(one["session"], one["index"]) for one in listed] == [(episode.parent.name, int(episode.stem))]
    assert listed[0]["size_bytes"] == episode.stat().st_size
    assert listed[0]["message_count"] == messages_written, "the file's own count is what the recorder said it wrote"
    assert listed[0]["cameras"] == sorted(CAMERA_LINKS)
    assert listed[0]["topic_count"] > len(CAMERA_LINKS), listed
    assert (listed[0]["outcome"], listed[0]["note"], listed[0]["relabeled"]) == ("failure", NOTE, False)
    assert listed[0]["duration_s"] > RECORD_S / 2, listed
    recorded_s = datetime.fromisoformat(listed[0]["recorded_at"]).timestamp()
    assert 0 < time.time() - recorded_s < HOMING_TIMEOUT_S, "recorded at, by the wall clock, a moment ago"
    # Counted, not how much: 96 to 100 alone, and a free-running sim on a host busy with other tests falls behind on
    # answering and rendering, to under half on CI's shared runners.
    assert 0 < listed[0]["can_good_pct"] <= 100, listed
    assert 0 < listed[0]["frames_good_pct"] <= 100, listed


def _check_inspect(client: TestClient, episode_url: str) -> None:
    """Inspecting the episode shows every camera and a sample per actuator, and a camera's frame past the end is its
    last."""
    inspected = client.get(f"{episode_url}/inspect").json()
    assert inspected["cameras"] == sorted(CAMERA_LINKS)
    assert inspected["duration_s"] > RECORD_S / 2, inspected["duration_s"]
    assert {len(sample) for sample in inspected["q_rad"]} == {len(inspected["actuators"])}
    assert [actuator["arm"] for actuator in inspected["actuators"] if actuator["gripper"]] == ["left", "right"], (
        inspected["actuators"]
    )
    past_end = client.get(f"{episode_url}/inspect/frame", params={"camera": CAMERA_LINKS[0], "t_s": 99})
    assert past_end.content.startswith(JPEG_START), past_end.text
    assert client.get(f"{episode_url}/inspect/frame", params={"camera": "no_such_cam"}).json()["code"] == "not_found"


def _check_annotated(client: TestClient, episode_url: str) -> list[dict]:
    """Annotations put on the episode, one pinned to its first tick, read back as they were put; one with no key is
    refused. A wrong outcome is put right after the fact, listed with its note gone. What was annotated, for the caller
    to check again."""
    said = [
        {"key": "task", "value": "pick_cube", "t_s": None},
        {"key": "grasp", "value": "slipped", "t_s": 0.0},
    ]
    put = client.put(f"{episode_url}/annotations", json=said)
    assert put.status_code == 200, put.text
    assert put.json() == said
    assert client.get(f"{episode_url}/annotations").json() == said
    keyless = client.put(f"{episode_url}/annotations", json=[{"key": "", "value": "x", "t_s": None}])
    assert keyless.status_code == 422, keyless.text

    relabeled = client.put(f"{episode_url}/outcome", json={"outcome": "success"})
    assert relabeled.status_code == 200, relabeled.text
    assert (relabeled.json()["outcome"], relabeled.json()["note"]) == ("success", None)
    [listed] = client.get("/api/v1/episodes").json()
    assert (listed["outcome"], listed["note"], listed["relabeled"]) == ("success", None, True)
    return said


def _camera_bytes(episode: Path) -> int:
    """What the episode's cameras take: their messages' bytes, the rest of the file, its state and indexes, aside."""
    with episode.open("rb") as stream:
        messages = make_reader(stream).iter_messages()
        return sum(len(message.data) for _schema, channel, message in messages if channel.topic.startswith("/camera/"))


def _check_compressed(client: TestClient, episode: Path, episode_url: str, said: list[dict]) -> None:
    """Compressing the episode replaces its cameras' frames with smaller video the list says is compressed, whose frames
    still come back as JPEGs and which still says what was `said` about it. The cameras alone are weighed: a second of
    them is a few kilobytes of a file of megabytes, so the whole file's size is the container's as much as theirs."""
    [recorded] = client.get("/api/v1/episodes").json()
    assert not recorded["compressed"], recorded
    frames_bytes = _camera_bytes(episode=episode)
    assert client.post(f"{episode_url}/compress").status_code == 202
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    # Done once the worker has let go of it too: the file is renamed into place a moment before the worker says so.
    while not (listed := client.get("/api/v1/episodes").json()[0])["compressed"] or listed["compressing"]:
        assert time.monotonic() < deadline_s, f"never compressed: {client.get('/api/v1/events').json()[-3:]}"
        time.sleep(POLL_S)
    video_bytes = _camera_bytes(episode=episode)
    assert 0 < video_bytes < frames_bytes, (video_bytes, frames_bytes)
    assert listed["recorded_at"] == recorded["recorded_at"], "compressing moves when the file was written, not this"
    for t_s in (0.5, 99):
        compressed_frame = client.get(f"{episode_url}/inspect/frame", params={"camera": CAMERA_LINKS[0], "t_s": t_s})
        assert compressed_frame.content.startswith(JPEG_START), compressed_frame.text
    assert client.get(f"{episode_url}/annotations").json() == said


def _opened(client: TestClient, names: tuple[str, ...]) -> list[dict]:
    """Every camera's status once each of `names` has opened, asking again as a page would: a host too loaded to render
    a camera's first frame by the camera's deadline leaves it unopened until the next ask."""
    deadline_s = time.monotonic() + CATCH_UP_S
    while True:
        opened = client.post("/api/v1/cameras")
        assert opened.status_code == 200, opened.text
        errors = {camera["name"]: camera["error"] for camera in opened.json()}
        assert set(names) <= errors.keys(), f"a camera the workcell states is missing from the list: {opened.text}"
        if all(errors[name] is None for name in names):
            return opened.json()
        assert time.monotonic() < deadline_s, f"{names} did not all open in {CATCH_UP_S} s: {opened.text}"
        time.sleep(POLL_S)


def _subscribed_headers(camera_socket: WebSocketTestSession) -> list[dict]:
    """The headers of the first `SOCKET_FRAMES` frames the socket sends once subscribed to the first camera and to one
    there is not, which it refuses naming the one there is, checked to come no faster than the rate asked for."""
    subscribed_s = time.monotonic()
    camera_socket.send_json({"subscribe": {CAMERA_LINKS[0]: SOCKET_RATE_HZ, "no_such_cam": SOCKET_RATE_HZ}})
    refused = camera_socket.receive_json()
    assert refused["camera"] == "no_such_cam", refused
    assert CAMERA_LINKS[0] in refused["error"], refused
    headers = [_frame_header(camera_socket=camera_socket) for _ in range(SOCKET_FRAMES)]
    paced_s = time.monotonic() - subscribed_s
    assert paced_s >= SOCKET_PACED_S, f"{SOCKET_FRAMES} frames in {paced_s:.2f} s at {SOCKET_RATE_HZ} Hz"
    return headers


def _frame_header(camera_socket: WebSocketTestSession) -> dict:
    """The header of the next frame the camera socket sends, the frame checked to carry a JPEG."""
    packed = camera_socket.receive_bytes()
    length = int.from_bytes(packed[: camera_stream.HEADER_LENGTH_BYTES], "big")
    assert packed[camera_stream.HEADER_LENGTH_BYTES + length :].startswith(JPEG_START)
    return json.loads(packed[camera_stream.HEADER_LENGTH_BYTES : camera_stream.HEADER_LENGTH_BYTES + length])


# The client, for the app's lifespan, which serves the requests.
@pytest.mark.usefixtures("client")
def test_a_driver_request_that_raises_leaves_the_requests_served(monkeypatch: pytest.MonkeyPatch) -> None:
    """A headset's record_stop that `anvil` refuses, or that fails some other way, is said, and the next request is
    still served, each stopping the episode with the outcome its button carries."""
    asked: list[anvil.recorder.Outcome] = []

    def refuse(discard: bool, outcome: anvil.recorder.Outcome) -> None:
        assert not discard
        asked.append(outcome)
        if len(asked) == 1:
            message = "the disk is full"
            raise OSError(message)
        message = "the recorder's writer stopped"
        raise anvil.OperationError(message)

    monkeypatch.setattr(app.recording, "stop", refuse)
    app.robot.requests.put("record_stop")
    app.robot.requests.put("record_stop:success")
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while len(asked) < 2:
        assert time.monotonic() < deadline_s, f"{len(asked)} of the 2 requests were served"
        time.sleep(POLL_S)
    assert asked == [anvil.recorder.Outcome.UNLABELED, anvil.recorder.Outcome.SUCCESS]


def test_an_episodes_frames_good_is_its_worst_cameras_and_a_link_never_sent_is_unknown() -> None:
    counted = {"link_sent": 0, "frames_received": {"head": 99, "wrist": 50}, "frames_missed": {"head": 1, "wrist": 50}}
    assert recorder.good_pct(stats=counted) == (None, 50.0)


@pytest.mark.usefixtures("client")
def test_a_headset_button_switches_its_controller_and_says_so() -> None:
    """`toggle_controller:left` switches the left controller off and on again; `controller_on` leaves an on one on."""
    said = len(app.hub.recent())
    try:
        assert app.quest.enabled()[anvil.apps.QuestHand.LEFT]
        for request, expected in [("toggle_controller:left", False), ("toggle_controller:left", True)]:
            app.robot.requests.put(request)
            deadline_s = time.monotonic() + HOMING_TIMEOUT_S
            while app.quest.enabled()[anvil.apps.QuestHand.LEFT] != expected:
                assert time.monotonic() < deadline_s, f"{request} left the left controller at {not expected}"
                time.sleep(POLL_S)
        app.robot.requests.put("controller_on:left")
        app.robot.requests.put("controller_off:right")
        deadline_s = time.monotonic() + HOMING_TIMEOUT_S
        while app.quest.enabled()[anvil.apps.QuestHand.RIGHT]:
            assert time.monotonic() < deadline_s, "controller_off:right left the right controller on"
            time.sleep(POLL_S)
        assert app.quest.enabled()[anvil.apps.QuestHand.LEFT]
        switched = [event for event in app.hub.recent()[said:] if "by its headset button" in event.message]
        assert len(switched) == 3
    finally:
        app.quest.set_enabled(hand=anvil.apps.QuestHand.RIGHT, enabled=True, driver=None)
