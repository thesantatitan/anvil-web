"""The robot, its controllers and the workcell over HTTP, in the sim."""

import copy
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path

import anvil
import anvil.camera
import anvil.control
import anvil.hw
import anvil.workcell
import pytest
from conftest import HOMING_TIMEOUT_S, POLL_S, PRESET, ROBOT, off_target, wait_for_phase
from fastapi.testclient import TestClient

from anvil_web import app, config, robot

# How near the last home row a finished homing leaves the arms: the yam's joint_3 rests 0.028 rad short of it, held
# there by its friction against its gains.
AT_HOME_RAD = 0.035
DRIVING = "/api/v1/driving"
COMMAND = "/api/v1/policy/command"
SIM = "/api/v1/robot/sim"
# The openyam's wrist pitch, which folded to its stop from home puts the hand into link 2.
WRIST_ACTUATOR = 3
INTO_ITSELF_DEG = -95.0
# The openyam's base yaw, turned from home this far to swing the hand into a keep-out box stood where it ends up.
BASE_ACTUATOR = 0
SWING_RAD = 0.8
POST_SIZE_M = 0.06
# A box stood on the hand at home, big enough to take the closed fingers in too, so a swing from home starts inside it
# and leaves it, and rehoming swings back into it.
HOME_POST_SIZE_M = 0.1
# How fast the tests' driver turns a joint toward its goal, rad/s: brisk teleop, streamed a step a poll.
DRIVE_RAD_S = 1.0
# How far a joint is driven back the way it came to show it is let go.
BACK_OUT_RAD = 0.1
# How long a driver goes on pushing an arm into itself once the stop holds it.
PUSH_ON_S = 1.0
# How long the stop may take to let an arm go once nothing it slows is left: it holds on 0.3 s past the last.
LET_GO_S = 1.0
# A self-collision margin wider than the 10.9 mm two of openarm/v2's links always stand apart, and the right arm's
# joints swung behind the torso with the elbow bent, its hand inside `body_link0`.
WIDE_MARGIN_M = 0.02
BEHIND_TORSO_RAD = (-1.2, -0.6, 0.0, 1.5, 0.0, -0.5)


def test_without_a_saved_workcell_the_reply_names_the_presets_and_one_saves(client: TestClient) -> None:
    config.WORKCELL_PATH.unlink()
    reply = client.get("/api/v1/workcell")
    assert reply.status_code == 404
    assert reply.json()["code"] == "no_workcell"
    assert PRESET in reply.json()["message"]

    shapes = {shape["name"]: shape for shape in client.get("/api/v1/workcell/presets").json()}
    assert shapes[PRESET] == {"name": PRESET, "variant": "openyam/v1", "arms": "single", "leaders": False}
    preset = client.get(f"/api/v1/workcell/presets/{PRESET}")
    assert client.put("/api/v1/workcell", json=preset.json()).status_code == 200
    assert client.get("/api/v1/workcell").json() == preset.json()


def test_up_home_and_down_in_sim(client: TestClient) -> None:
    """Up moves nothing and holds under joint; home is the first motion and ends at the last home row; down releases
    everything. A second up while up is refused."""
    up = client.post(ROBOT)
    assert up.status_code == 200, up.text
    assert up.json()["phase"] == "up"
    assert not up.json()["homed"]
    assert up.json()["active"] == "joint"
    assert up.json()["up_since"] is not None
    assert client.post(ROBOT).json()["code"] == "robot_up"

    assert client.post(f"{ROBOT}/home").status_code == 202
    assert client.get(ROBOT).json()["phase"] == "homing"
    homed = wait_for_phase(client=client, phase="up")
    assert homed["homed"], homed
    assert homed["active"] == "joint"
    robot_config = anvil.workcell.WorkcellConfig.presets()[PRESET].robot
    q = app.robot.runtime.latest().q[: robot_config.num_actuators]
    last_row = robot_config.home_trajectory(from_q=q).points[-1].q[: robot_config.num_actuators]
    assert not off_target(q=q, target_q=last_row, abs_rad=AT_HOME_RAD, layout=robot_config.layout())

    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    down = wait_for_phase(client=client, phase="down")
    assert (down["active"], down["up_since"]) == (None, None)


def test_a_patched_gain_reads_back_and_a_negative_one_is_refused(client: TestClient) -> None:
    assert client.post(ROBOT).status_code == 200
    settings_url = "/api/v1/controllers/joint/settings"
    at_up = client.get(settings_url).json()
    tuned = copy.deepcopy(at_up)
    tuned["tuning"][0]["joints"][0]["kp"] = at_up["tuning"][0]["joints"][0]["kp"] / 2
    assert client.patch(settings_url, json=tuned).json() == tuned
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while client.get(settings_url).json() != tuned:
        assert time.monotonic() < deadline_s, "the loop never applied the patch"
        time.sleep(POLL_S)

    saved = client.post(f"{settings_url}/save")
    assert saved.status_code == 200, saved.text
    kept = client.get("/api/v1/workcell").json()["robot"]["arms"][0]["description"]["tuning"]["joint"]["joints"][0]
    assert kept["kp"] == tuned["tuning"][0]["joints"][0]["kp"], "the next robot up runs what was live"

    tuned["tuning"][0]["joints"][0]["kp"] = -1.0
    refused = client.patch(settings_url, json=tuned)
    assert refused.status_code == 422
    assert refused.json()["code"] == "refused"
    assert "kp[0]" in refused.json()["message"]
    # A merge-patch replaces an array whole, so one gain on its own is a tuning missing the rest, refused as one.
    partial = client.patch(settings_url, json={"tuning": [{"joints": [{"kp": 41.0}]}]})
    assert (partial.status_code, partial.json()["code"]) == (422, "refused"), partial.text
    assert "missing field" in partial.json()["message"]
    for unshaped_patch in ({"tuning": None}, {"tuning": [{**at_up["tuning"][0], "guards": None}]}):
        unshaped = client.patch(settings_url, json=unshaped_patch)
        assert (unshaped.status_code, unshaped.json()["code"]) == (422, "refused"), unshaped.text

    assert client.post(f"{settings_url}/reset").json() == at_up


def test_every_running_controller_holds_each_joint_to_its_travel_and_nothing_here_lets_one_past(
    client: TestClient,
) -> None:
    def guards(controller: str) -> set[bool]:
        settings = client.get(f"/api/v1/controllers/{controller}/settings").json()
        return {tuning["guards"]["limits"]["position"] for tuning in settings["tuning"] if tuning is not None}

    up = client.post(ROBOT).json()
    settings_url = "/api/v1/controllers/joint/settings"
    unbounded = client.get(settings_url).json()
    unbounded["tuning"][0]["guards"]["limits"]["position"] = False

    refused = client.patch(settings_url, json=unbounded)
    assert (refused.status_code, refused.json()["code"]) == (422, "refused"), refused.text
    assert "holds every joint to the travel" in refused.json()["message"]
    assert client.patch("/api/v1/preferences", json={"position_limits": False}).status_code == 422
    read = client.get("/api/v1/preferences").json()
    assert read["position_limits"] is True
    assert client.patch("/api/v1/preferences", json=read).status_code == 200, "what was read patches back"
    assert client.get(ROBOT).json()["position_limits"] is True
    assert all(guards(controller) == {True} for controller in up["controllers"]), up["controllers"]


def test_the_gain_ramp_preference_holds_every_running_controller_and_the_next_robot_up(client: TestClient) -> None:
    def slews_ns(controller: str) -> set[int]:
        settings = client.get(f"/api/v1/controllers/{controller}/settings").json()
        return {tuning["guards"]["gain_slew_ns"] for tuning in settings["tuning"] if tuning is not None}

    up = client.post(ROBOT).json()
    assert all(slews_ns(controller) == {1_000_000_000} for controller in up["controllers"]), "a second, as it ships"
    settings_url = "/api/v1/controllers/joint/settings"
    stale = client.get(settings_url).json()

    assert client.patch("/api/v1/preferences", json={"gain_slew_s": 0.5}).status_code == 200
    assert all(slews_ns(controller) == {500_000_000} for controller in up["controllers"]), up["controllers"]
    # A tuning read before the change carries the old slew, which the preference alone changes.
    refused = client.patch(settings_url, json=stale)
    assert (refused.status_code, refused.json()["code"]) == (422, "refused"), refused.text
    assert "gain_slew_s preference" in refused.json()["message"]
    assert slews_ns("joint") == {500_000_000}
    assert client.post(f"{settings_url}/reset").status_code == 200
    assert slews_ns("joint") == {500_000_000}
    refused = client.patch("/api/v1/preferences", json={"gain_slew_s": 0.01})
    assert refused.status_code == 422, refused.text
    assert client.get("/api/v1/preferences").json()["gain_slew_s"] == 0.5, "a refused one is not kept"

    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.post(ROBOT).status_code == 200
    assert slews_ns("joint") == {500_000_000}, "the next robot up comes up with it"


def test_a_candidate_workcell_that_is_not_one_is_refused_unchecked(client: TestClient) -> None:
    """Only the refusal: a check that ran would read this machine's real buses."""
    bad = client.post("/api/v1/workcell/check", json={"robot": {}})
    assert bad.status_code == 422, bad.text
    assert "not a workcell's wire JSON" in bad.json()["message"]
    assert client.get("/api/v1/workcell").json()["robot"]["arms"][0]["name"] == "follower", "nothing was saved"


def test_the_sim_is_switched_only_while_down_and_the_hardware_leaves_no_world_behind(client: TestClient) -> None:
    """Up, the robot stays on what it came up on. Down, choosing the hardware takes a camera rendered in the sim to its
    device and closes the world, and choosing the sim again renders it and brings the robot up there, as often as
    asked. Only `PUT /robot/sim` switches."""
    workcell = client.get("/api/v1/workcell").json()
    mode = {"width_px": 160, "height_px": 120, "fps": 30}
    workcell["cameras"] = [{"name": "front", "device": "/dev/v4l/by-id/front", "link": "wrist_cam", "mode": mode}]
    assert client.put("/api/v1/workcell", json=workcell).status_code == 200
    assert client.post(ROBOT).json()["sim"] is True
    refused = client.put(SIM, json={"sim": False})
    assert (refused.status_code, refused.json()["code"]) == (409, "robot_up"), refused.text
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    refused = client.patch("/api/v1/preferences", json={"sim": False})
    assert refused.status_code == 422, refused.text

    # Held open as a page watching them holds them, however long a world takes to start on a busy host.
    app.cameras.hold()
    try:
        for _ in range(2):
            [rendered] = client.post("/api/v1/cameras").json()
            assert rendered["error"] is None, rendered
            assert client.put(SIM, json={"sim": False}).json()["sim"] is False
            [on_device] = client.get("/api/v1/cameras").json()
            assert on_device["error"] is not None, "the camera went to its device, which this machine does not have"
            assert config.SIM_WORLD._world is None, "no world is left standing"  # noqa: SLF001
            assert client.put(SIM, json={"sim": True}).json()["sim"] is True
            [rendered] = client.get("/api/v1/cameras").json()
            assert rendered["error"] is None, rendered
    finally:
        app.cameras.release()
    assert client.get("/api/v1/preferences").json()["sim"] is True
    assert client.post(ROBOT).json()["sim"] is True


def test_a_host_that_cannot_drive_the_hardware_starts_in_the_sim_and_refuses_what_opens_a_bus_camera_or_hand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Off Linux the backend starts in the sim whatever the saved preference says, leaving it as saved, says why in the
    robot's status, and refuses choosing the hardware, every route that would open a CAN bus, every route that would
    list or open a UVC camera, and scanning for the hands, each with its own reason."""
    reason = "CAN needs SocketCAN, which only Linux has"
    camera_reason = "UVC cameras need V4L2, which only Linux has"
    hand_reason = "CAN needs SocketCAN, which only Linux has; drive the hands from a Linux host"
    monkeypatch.setattr(anvil.hw, "host_unsupported", lambda: reason)
    monkeypatch.setattr(anvil.camera, "host_unsupported", lambda: camera_reason)
    monkeypatch.setattr(anvil.hw.RealHand, "host_unsupported", lambda: hand_reason)
    anvil.workcell.WorkcellConfig.presets()[PRESET].save(path=config.WORKCELL_PATH)
    config.update_preferences(
        change=lambda _: config.Preferences(episodes_root=tmp_path / "episodes", sim=False, udcap_gloves=True)
    )
    with TestClient(app=app.app) as client:
        status = client.get(ROBOT).json()
        assert (status["sim"], status["hardware_unsupported"]) == (True, reason), status
        assert (status["cameras_unsupported"], status["hands_unsupported"]) == (camera_reason, hand_reason), status
        refused = client.put(SIM, json={"sim": False})
        assert (refused.status_code, refused.json()["code"]) == (422, "no_hardware"), refused.text
        assert reason in refused.json()["message"]
        assert client.get("/api/v1/preferences").json()["sim"] is False, "the saved preference is left as saved"
        workcell = client.get("/api/v1/workcell").json()
        for method, route, body in [
            ("GET", "/api/v1/hardware", None),
            ("POST", "/api/v1/hardware/probe", None),
            ("POST", "/api/v1/workcell/check", workcell),
            ("PUT", "/api/v1/hardware/enabled", {"interface": "can0", "motors": []}),
            ("GET", "/api/v1/motors/follower/joint_1", None),
            ("POST", "/api/v1/zeroing/zero", {"arm": "follower"}),
            ("POST", "/api/v1/zeroing", {"arm": "follower", "run": "sweep"}),
        ]:
            refused = client.request(method, route, json=body)
            assert (refused.status_code, refused.json()["code"]) == (422, "no_hardware"), f"{method} {route}"
            assert reason in refused.json()["message"], f"{method} {route}"
        device = {"device": "/dev/video0"}
        for method, route, params, body in [
            ("GET", "/api/v1/cameras/devices", None, None),
            ("GET", "/api/v1/cameras/devices/modes", device, None),
            ("GET", "/api/v1/cameras/devices/frame", device, None),
            ("GET", "/api/v1/cameras/devices/controls", device, None),
            ("PUT", "/api/v1/cameras/devices/controls", None, {**device, "key": "brightness", "value": 0}),
        ]:
            refused = client.request(method, route, params=params, json=body)
            assert (refused.status_code, refused.json()["code"]) == (422, "no_hardware"), f"{method} {route}"
            assert camera_reason in refused.json()["message"], f"{method} {route}"
        refused = client.post("/api/v1/gloves/scan")
        assert (refused.status_code, refused.json()["code"]) == (422, "no_hardware"), refused.text
        assert hand_reason in refused.json()["message"]


def test_a_scene_chosen_while_up_is_the_one_the_next_activate_stands_the_robot_in(client: TestClient) -> None:
    """The sim offers its workbench scenes, and a preference names one, refused where the page offers none of the name.
    Chosen while the robot is up, it leaves the world it runs in alone; the next Activate stands it in the new. Chosen
    while it is down, the world is the new one at once."""
    scenes = client.get(f"{SIM}/scenes", params={"stand": "lift"}).json()
    assert "workbench" in scenes, scenes
    assert "lift" not in scenes, scenes
    assert client.get(f"{SIM}/scenes").json() == []
    refused = client.patch("/api/v1/preferences", json={"sim_scene": "moon"})
    assert refused.status_code == 422, refused.text
    assert "workbench" in refused.json()["message"], refused.text
    assert client.post(ROBOT).status_code == 200
    assert client.patch("/api/v1/preferences", json={"sim_scene": "workbench"}).status_code == 200
    on_the_lift = config.SIM_WORLD.world(robot=robot.load_workcell().robot)
    with pytest.raises(anvil.OperationError, match="tray"):
        on_the_lift.place(body="tray", position_m=[0.48, 0.0, 0.5])
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.post(ROBOT).status_code == 200
    config.SIM_WORLD.world(robot=robot.load_workcell().robot).place(body="tray", position_m=[0.48, 0.0, 0.5])
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.patch("/api/v1/preferences", json={"sim_scene": None}).status_code == 200
    with pytest.raises(anvil.OperationError, match="tray"):
        config.SIM_WORLD.world(robot=robot.load_workcell().robot).place(body="tray", position_m=[0.48, 0.0, 0.5])


def test_a_saved_scene_the_page_no_longer_offers_still_stands_the_robot_in_it(client: TestClient) -> None:
    """The fruit bowl, saved before the page stopped offering it, is kept through saving the other preferences and is
    the world the robot stands in, until the operator picks another."""
    config.update_preferences(change=lambda preferences: preferences.model_copy(update={"sim_scene": "fruit_bowl"}))
    assert "fruit_bowl" not in client.get(f"{SIM}/scenes", params={"stand": "lift"}).json()
    assert client.patch("/api/v1/preferences", json={"strict_start": False}).status_code == 200
    # The session's world outlives each test, so one an earlier test left in another scene follows the saved one.
    config.SIM_WORLD.follow(robot=robot.load_workcell().robot)
    config.SIM_WORLD.world(robot=robot.load_workcell().robot).place(body="apple", position_m=[0.48, 0.0, 0.5])
    assert client.patch("/api/v1/preferences", json={"sim_scene": "workbench"}).status_code == 200
    assert client.patch("/api/v1/preferences", json={"sim_scene": "fruit_bowl"}).status_code == 422


def test_the_scenes_offered_are_the_stands_with_no_workcell_saved(client: TestClient) -> None:
    """A fresh install has no workcell yet, and the page choosing one is offered the scenes of the stand it chooses."""
    config.WORKCELL_PATH.unlink()
    scenes = client.get(f"{SIM}/scenes", params={"stand": "lift_bracket"})
    assert scenes.status_code == 200, scenes.text
    assert "workbench" in scenes.json(), scenes.text


@pytest.mark.usefixtures("client")
def test_a_world_whose_server_stopped_is_set_up_again_rather_than_handed_back() -> None:
    """A sim server that stops takes its world with it; the next ask sets up another, so Activate, the cameras and the
    sim view come back without restarting the app."""
    robot_config = robot.load_workcell().robot
    lost = config.SIM_WORLD.world(robot=robot_config)
    server = lost._server._process  # noqa: SLF001
    server.kill()
    server.wait()
    assert config.SIM_WORLD.world(robot=robot_config) is not lost


def test_the_estop_freezes_a_homing_run_where_it_is_and_release_goes_on_from_there(client: TestClient) -> None:
    """Mid-run, the e-stop leaves the arms where the run had them, not where it was going, and nothing moves until
    released; the run's worker gives the robot back at once rather than at its timeout."""
    assert client.post(f"{ROBOT}/estop").status_code == 409
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    time.sleep(0.5)
    frozen = client.post(f"{ROBOT}/estop").json()
    assert frozen["phase"] == "estopped"
    num_actuators = app.robot.layout.num_actuators
    held = [motor_cmd.position for motor_cmd in app.robot.runtime.latest().robot_command.actuators[:num_actuators]]
    time.sleep(0.3)
    # Read as the stream reads it, which goes on reporting the arms while they are frozen.
    snapshot = app.robot.snapshot()
    assert [motor_cmd.position for motor_cmd in snapshot.robot_command.actuators[:num_actuators]] == held, (
        "the command never moves"
    )
    # Within the give of gains still ramping in half a second into the run, nowhere near where the run was going.
    assert snapshot.q[:num_actuators] == pytest.approx(held, abs=0.05), "and the arms stay where they froze"
    assert client.post(f"{ROBOT}/home").status_code == 409
    deadline_s = time.monotonic() + 5.0
    while (released := client.post(f"{ROBOT}/release")).status_code == 409 and released.json()["code"] == "busy":
        assert time.monotonic() < deadline_s, "the homing worker held the robot past the e-stop"
        time.sleep(0.05)
    assert released.status_code == 200, released.text
    assert (released.json()["phase"], released.json()["homed"]) == ("up", False)
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")


def test_an_estop_whose_freeze_fails_says_so_and_fails_the_robot(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop that cannot freeze the arms leaves them unfrozen: the press says so, the robot is failed rather than
    e-stopped, and pressing again says why nothing can stop the arms rather than that they are frozen."""
    assert client.post(ROBOT).status_code == 200

    def stalled(_runtime: anvil.control.Runtime) -> None:
        message = "the loop did not answer within a second"
        raise anvil.OperationError(message)

    monkeypatch.setattr(anvil.control.Runtime, "freeze", stalled)
    pressed = client.post(f"{ROBOT}/estop")
    assert pressed.status_code == 409, pressed.text
    assert "could not freeze the arms" in pressed.json()["message"], pressed.text
    status = client.get(ROBOT).json()
    assert status["phase"] == "failed", status
    assert "frozen" not in status["error"], status
    again = client.post(f"{ROBOT}/estop")
    assert again.status_code == 409, again.text
    assert "switch the motors' power off" in again.json()["message"], again.text


def test_the_estop_freezes_the_dehome_before_going_down_and_keeps_the_robot_up(client: TestClient) -> None:
    """Deactivate is what an operator presses when something looks wrong, and its dehome moves the arms: the e-stop
    stops it there, torque on, rather than going on down and dropping them."""
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    assert client.request("DELETE", ROBOT, json={"dehome": True}).status_code == 202
    time.sleep(0.5)
    frozen = client.post(f"{ROBOT}/estop")
    assert frozen.status_code == 200, frozen.text
    assert (frozen.json()["phase"], frozen.json()["homed"]) == ("estopped", False), "partway to rest is not home"
    time.sleep(0.5)
    assert client.get(ROBOT).json()["phase"] == "estopped", "the stop's worker left the robot up, frozen"
    assert app.robot.runtime.latest().active is None, "and the loop holds the frozen command"
    released = client.post(f"{ROBOT}/release")
    assert released.status_code == 200, released.text


def test_a_stop_cut_short_by_a_lost_interface_stays_failed_until_deactivated_again(client: TestClient) -> None:
    """A stop that never reached the drives is not a clean `down`: it fails, saying why, as it goes, and nothing on the
    way re-enters `failed`, so the second Deactivate goes down."""
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    assert client.request("DELETE", ROBOT, json={"dehome": True}).status_code == 202
    time.sleep(0.3)
    server = config.SIM_WORLD.world(robot=app.robot.robot_config)._server._process  # noqa: SLF001
    server.kill()
    server.wait()
    failed = wait_for_phase(client=client, phase="failed")
    assert failed["error"].startswith("the stop was cut short: "), failed["error"]
    assert client.request("DELETE", ROBOT, json={"dehome": True}).status_code == 202
    assert client.get(ROBOT).json()["phase"] in {"stopping", "down"}, "a status read during the stop fails nothing"
    assert wait_for_phase(client=client, phase="down")["error"] is None


def test_a_transition_finishing_after_its_phase_settled_does_not_refuse_the_next_as_busy(client: TestClient) -> None:
    """Restart brings the robot up as soon as it reads `down`, which a stop sets just before it lets go of the lock."""
    app.robot._lock.acquire()  # noqa: SLF001  a stop that has set `down` and not yet let go
    threading.Timer(interval=0.2, function=app.robot._lock.release).start()  # noqa: SLF001
    up = client.post(ROBOT)
    assert up.status_code == 200, up.text


def test_a_start_that_fails_before_the_loop_takes_the_hw_interface_lets_it_go(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next start, and anything else on those buses, finds them free at once, not once Python collects it."""
    closed: list[bool] = []

    class ClosingSimHw(anvil.hw.SimHw):
        def close(self) -> None:
            closed.append(True)
            super().close()

    def refused(**_: object) -> None:
        message = "no loop today"
        raise anvil.InvalidArgumentError(message)

    monkeypatch.setattr(anvil.hw, "SimHw", ClosingSimHw)
    monkeypatch.setattr(anvil.control, "Runtime", refused)
    reply = client.post(ROBOT)
    assert (reply.status_code, reply.json()["message"]) == (422, "no loop today"), reply.text
    assert closed == [True]
    assert client.get(ROBOT).json()["phase"] == "down"


def test_a_backend_started_after_one_that_stopped_unclean_says_the_episode_it_cut_short() -> None:
    config.RECORDING_MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.RECORDING_MARKER_PATH.write_text("/episodes/picks/0003.mcap")
    with TestClient(app=app.app) as client:
        said = [event["message"] for event in client.get("/api/v1/events").json()]
    assert any("/episodes/picks/0003.mcap, which was cut short" in message for message in said), said
    assert not config.RECORDING_MARKER_PATH.exists()


def test_drives_a_backend_left_enabled_are_taken_back_holding_where_they_stand(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Killed with the robot up, the backend leaves the drives holding with nothing driving them: the next one brings
    the robot up over them, so the e-stop, Hold and Disable reach them again."""

    class LeftEnabled:
        def __init__(self, configure_buses: bool) -> None:
            assert configure_buses

        def links(self) -> list[dict]:
            return [{"interface": "can0", "motors": [{"slave": 1, "status": "Enabled"}, {"slave": 2, "status": None}]}]

    monkeypatch.setattr(anvil.hw, "Survey", LeftEnabled)
    config.UP_MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.UP_MARKER_PATH.write_text("2026-10-08T12:00:00+00:00")
    app.robot.take_back(up_since="2026-10-08T12:00:00+00:00")
    assert client.get(ROBOT).json()["phase"] == "up"
    said = [event["message"] for event in client.get("/api/v1/events").json()]
    assert any("leaving 1 drive(s) enabled: can0 motor 1" in message for message in said), said


def test_a_driver_sending_an_arm_into_itself_is_held_short_and_drives_back_out(client: TestClient) -> None:
    _avoid_collisions(client=client)
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    # Held only once homed: the test is about driving an arm into itself, not homing with the hold on.
    within_arm = {"within_arm_collision": {"action": "hold"}}
    assert client.patch("/api/v1/preferences", json=within_arm).status_code == 200
    assert client.put(DRIVING, json={"by": "policy"}).status_code == 200
    # The event log is the process's, so it holds what tests before this one on the same worker posted.
    since_ns = time.monotonic_ns()
    num_actuators = app.robot.layout.num_actuators
    folding_rad = math.radians(INTO_ITSELF_DEG)
    homed = list(app.robot.snapshot().q[:num_actuators])
    stop = app.robot.collision_stop
    _drive(
        client=client,
        q=homed,
        actuator=WRIST_ACTUATOR,
        goal_rad=folding_rad,
        driving=lambda: not _holding(client=client),
    )
    # The stop slows the targets before they reach the margin; the driver goes on pushing, as a client that has not seen
    # the hold does, and the hold has to keep the arm out, and to read as one hold all along.
    pushing_until_s = time.monotonic() + PUSH_ON_S
    holds: list[bool] = []

    def pushing() -> bool:
        holds.append(_holding(client=client) is not None)
        return time.monotonic() < pushing_until_s

    _drive(
        client=client,
        q=list(app.robot.snapshot().q_commanded[:num_actuators]),
        actuator=WRIST_ACTUATOR,
        goal_rad=folding_rad,
        driving=pushing,
    )
    assert all(holds), f"the hold let go {holds.count(False)} times of {len(holds)} looks while pushed"
    assert client.get("/api/v1/policy").json()["driving"] == "policy", "the policy keeps the arms"
    # The arm coasts on a little past the targets the stop holds it to, and settles back to them, short of touching.
    clearance = anvil.workcell.Clearance(robot=app.robot.robot_config)
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while (held := clearance.nearest(q=app.robot.snapshot().q)).distance_m <= 0.0:
        assert time.monotonic() < deadline_s, f"held short of touching: {held}"
        time.sleep(POLL_S)
    held = _holding(client=client)
    assert held is not None, "the hold let go while the arm stood held"
    assert held["action"] == "hold", held
    assert None not in (held["link"], held["other_link"]), held
    said = [event["message"] for event in client.get("/api/v1/events").json() if event["t_ns"] > since_ns]
    collision = [message for message in said if "collision" in message]
    assert len(collision) == 1, said
    assert collision[0].startswith("the collision stop holds the arms: "), said

    # Driving back the way it came is let through at once.
    held_rad = app.robot.snapshot().q[WRIST_ACTUATOR]
    _drive(
        client=client,
        q=list(app.robot.snapshot().q[:num_actuators]),
        actuator=WRIST_ACTUATOR,
        goal_rad=homed[WRIST_ACTUATOR],
        driving=lambda: app.robot.snapshot().q[WRIST_ACTUATOR] < held_rad + BACK_OUT_RAD,
    )
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while stop.holding():
        assert time.monotonic() < deadline_s, f"the stop never let go of an arm driven back out: {stop.last_stop()}"
        time.sleep(POLL_S)

    # Collision avoidance off, as it ships, the same command takes the arm on past where it was held, into the hand's
    # stop on link 2.
    assert client.patch("/api/v1/preferences", json={"collision_avoidance": False}).status_code == 200
    _drive(
        client=client,
        q=list(app.robot.snapshot().q[:num_actuators]),
        actuator=WRIST_ACTUATOR,
        goal_rad=folding_rad,
        driving=lambda: clearance.nearest(q=app.robot.snapshot().q).distance_m > 0.0,
    )
    assert app.robot.snapshot().q[WRIST_ACTUATOR] < held_rad


def test_a_homing_run_into_a_keep_out_box_stops_short_and_the_robot_stays_up(client: TestClient) -> None:
    _avoid_collisions(client=client)
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    robot_config = app.robot.robot_config
    arm = robot_config.arms[0]
    homed = list(app.robot.snapshot().q[: robot_config.num_actuators])
    tip = robot_config.chains()[0].fk(q=[homed[actuator] for actuator in arm.chain_actuators]).position
    # A post around the hand at home: swung away from it, the hand is let go, and rehoming swings it back in.
    post = {"name": "post", "center_m": list(tip), "size_m": [HOME_POST_SIZE_M] * 3}
    _put_boxes(client=client, boxes=[post])
    [saved] = client.get("/api/v1/workcell").json()["keep_out"]
    assert saved == {**post, "center_m": pytest.approx(post["center_m"])}
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not client.get(ROBOT).json()["keep_out"]:
        assert time.monotonic() < deadline_s, "the page was never told how near the box stands"
        time.sleep(POLL_S)
    assert client.put(DRIVING, json={"by": "policy"}).status_code == 200
    _drive(
        client=client,
        q=homed,
        actuator=BASE_ACTUATOR,
        goal_rad=homed[BASE_ACTUATOR] + SWING_RAD,
        driving=lambda: app.robot.snapshot().q[BASE_ACTUATOR] < homed[BASE_ACTUATOR] + SWING_RAD - BACK_OUT_RAD,
    )
    deadline_s = time.monotonic() + LET_GO_S
    while app.robot.collision_stop.holding():
        assert time.monotonic() < deadline_s, "swinging away from the post is never let go"
        time.sleep(POLL_S)
    assert client.put(DRIVING, json={"by": "teleop"}).status_code == 200

    assert client.post(f"{ROBOT}/rehome").status_code == 202
    wait_for_phase(client=client, phase="up")
    _wait_for_event(client=client, text="the motion stopped short")
    said = [event["message"] for event in client.get("/api/v1/events").json()]
    assert any("keep-out box post" in message for message in said), said
    status = client.get(ROBOT).json()
    assert (status["phase"], status["homed"], status["active"]) == ("up", False, "joint")
    keep_out = anvil.workcell.KeepOutBox(name="post", center_m=tuple(tip), size_m=(HOME_POST_SIZE_M,) * 3)
    held = anvil.workcell.Clearance(robot=robot_config).nearest_to(q=app.robot.snapshot().q, keep_out=keep_out)
    assert held.distance_m > 0.0, f"held short of the post: {held}"


def test_homing_into_a_box_that_holds_is_let_by_and_said_to_be_exempt(client: TestClient) -> None:
    _avoid_collisions(client=client)
    assert client.post(ROBOT).status_code == 200
    robot_config = app.robot.robot_config
    arm = robot_config.arms[0]
    at_rest = list(app.robot.snapshot().q[: robot_config.num_actuators])
    home_q = robot_config.home_trajectory(from_q=at_rest).points[-1].q
    tip = robot_config.chains()[0].fk(q=[home_q[actuator] for actuator in arm.chain_actuators]).position
    _put_boxes(client=client, boxes=[{"name": "post", "center_m": list(tip), "size_m": [HOME_POST_SIZE_M] * 3}])
    assert client.post(f"{ROBOT}/home").status_code == 202
    states: set[str] = set()
    while (status := client.get(ROBOT).json())["phase"] == "homing":
        states |= {near["state"] for near in status["collisions"]}
        time.sleep(POLL_S)
    assert (status["homed"], states) == (True, {"exempt"}), status


def test_a_warning_rule_warns_once_while_the_arms_hover_at_its_margin() -> None:
    def near(distance_m: float) -> dict[str | None, robot.Nearness]:
        nearness = robot.Nearness(
            link="link_6",
            other_link=None,
            keep_out="post",
            distance_m=distance_m,
            points_m=((0.0, 0.0, 0.0), (distance_m, 0.0, 0.0)),
            margin_m=0.05,
        )
        return {"post": nearness}

    warning, entered = robot.still_warning(warning=set(), nearness=near(distance_m=0.049))
    assert (warning, entered) == ({"post"}, ["post"])
    for distance_m in (0.051, 0.049, 0.051 + robot.CLEAR_BAND_M / 2):
        warning, entered = robot.still_warning(warning=warning, nearness=near(distance_m=distance_m))
        assert (warning, entered) == ({"post"}, []), f"warned again at {distance_m} m"
    warning, entered = robot.still_warning(warning=warning, nearness=near(distance_m=0.05 + 2 * robot.CLEAR_BAND_M))
    assert (warning, entered) == (set(), [])
    assert robot.still_warning(warning=warning, nearness=near(distance_m=0.049))[1] == ["post"]


def test_a_pair_that_never_clears_a_wide_warning_margin_hides_no_other() -> None:
    """openarm/v2's `right_link0` and `right_link2` stand 10.9 mm apart however the arm moves: at a 20 mm margin they
    warn from the first look on, and the hand swung into the torso still warns as it comes."""
    robot_config = anvil.workcell.WorkcellConfig.presets()["OPENARM_V2_BIMANUAL"].robot
    clearance = anvil.workcell.Clearance(robot=robot_config)
    at_rest = [0.0] * robot_config.num_actuators
    first = robot.rule_nearness(
        clearance=clearance,
        q=at_rest,
        within_arm_margin_m=WIDE_MARGIN_M,
        between_arms_margin_m=WIDE_MARGIN_M,
        boxes=[],
    )
    warning, _ = robot.still_warning(warning=set(), nearness=first)
    assert (None, "right_link0 ~ right_link2") in warning
    behind = list(at_rest)
    right = robot_config.arms[1].chain_actuators
    for actuator, q_rad in zip(right, BEHIND_TORSO_RAD, strict=False):
        behind[actuator] = q_rad
    swung = robot.rule_nearness(
        clearance=clearance,
        q=behind,
        within_arm_margin_m=WIDE_MARGIN_M,
        between_arms_margin_m=WIDE_MARGIN_M,
        boxes=[],
    )
    _, entered = robot.still_warning(warning=warning, nearness=swung)
    assert any("body_link0" in pair for _, pair in entered), entered


def test_a_box_that_warns_lets_the_arm_through_and_one_that_holds_stops_it(client: TestClient) -> None:
    _avoid_collisions(client=client)
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    robot_config = app.robot.robot_config
    arm = robot_config.arms[0]
    homed = list(app.robot.snapshot().q[: robot_config.num_actuators])
    swung = list(homed)
    swung[BASE_ACTUATOR] += SWING_RAD
    tip = robot_config.chains()[0].fk(q=[swung[actuator] for actuator in arm.chain_actuators]).position
    post = {"name": "post", "center_m": list(tip), "size_m": [POST_SIZE_M] * 3}
    _put_boxes(client=client, boxes=[{**post, "rule": {"action": "warn"}}])
    assert client.put(DRIVING, json={"by": "policy"}).status_code == 200
    _drive(
        client=client,
        q=homed,
        actuator=BASE_ACTUATOR,
        goal_rad=swung[BASE_ACTUATOR],
        driving=lambda: app.robot.snapshot().q[BASE_ACTUATOR] < swung[BASE_ACTUATOR] - BACK_OUT_RAD,
    )
    assert not app.robot.collision_stop.holding(), "a box that warns holds nothing"
    warned = _wait_for_collision(client=client, state="warning")
    assert (warned["state"], warned["keep_out"], warned["action"]) == ("warning", "post", "warn"), warned

    _drive(
        client=client,
        q=list(app.robot.snapshot().q[: robot_config.num_actuators]),
        actuator=BASE_ACTUATOR,
        goal_rad=homed[BASE_ACTUATOR],
        driving=lambda: app.robot.snapshot().q[BASE_ACTUATOR] > homed[BASE_ACTUATOR] + BACK_OUT_RAD,
    )
    _put_boxes(client=client, boxes=[{**post, "rule": {"action": "hold"}}])
    _drive(
        client=client,
        q=list(app.robot.snapshot().q[: robot_config.num_actuators]),
        actuator=BASE_ACTUATOR,
        goal_rad=swung[BASE_ACTUATOR],
        driving=lambda: not app.robot.collision_stop.holding(),
    )
    held = _wait_for_collision(client=client, state="holding")
    assert (held["keep_out"], held["action"]) == ("post", "hold"), held
    assert client.get(ROBOT).json()["phase"] == "up"
    _wait_for_event(client=client, text="the collision stop holds the arms: ")
    _drive(
        client=client,
        q=list(app.robot.snapshot().q[: robot_config.num_actuators]),
        actuator=BASE_ACTUATOR,
        goal_rad=homed[BASE_ACTUATOR],
        driving=lambda: app.robot.snapshot().q[BASE_ACTUATOR] > homed[BASE_ACTUATOR] + BACK_OUT_RAD,
    )
    _wait_for_event(client=client, text="the collision stop no longer holds the arms")


def test_boxes_saved_with_the_workcell_reach_the_robot_up_and_a_box_gone_takes_its_rule(client: TestClient) -> None:
    _avoid_collisions(client=client)
    assert client.post(ROBOT).status_code == 200
    table = {"name": "table", "center_m": [0.0, 0.0, -0.5], "size_m": [1.0, 1.0, 0.1]}
    _put_boxes(client=client, boxes=[{**table, "rule": {"action": "warn"}}])
    wire = client.get("/api/v1/workcell").json()
    for keep_out in ([], [{**table, "name": "shelf"}]):
        assert client.put("/api/v1/workcell", json={**wire, "keep_out": keep_out}).status_code == 200
    assert "table" not in client.get("/api/v1/preferences").json()["keep_out_rules"]
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while [gap["name"] for gap in client.get(ROBOT).json()["keep_out"]] != ["shelf"]:
        assert time.monotonic() < deadline_s, "the robot never took the box the workcell saved"
        time.sleep(POLL_S)


def _avoid_collisions(client: TestClient) -> None:
    """Turns collision avoidance on, which ships off while it is in alpha."""
    assert client.patch("/api/v1/preferences", json={"collision_avoidance": True}).status_code == 200


def _put_boxes(client: TestClient, boxes: list[dict]) -> None:
    """Saves `boxes` as the workcell's keep-out boxes, the robot itself held at the defaults."""
    collisions = {"self_collision": {}, "within_arm_collision": {}, "boxes": boxes}
    reply = client.put("/api/v1/collisions", json=collisions)
    assert reply.status_code == 200, reply.text


def _holding(client: TestClient) -> dict | None:
    """What the robot's status says the collision stop holds the arms for, `None` while it holds nothing."""
    return next((near for near in client.get(ROBOT).json()["collisions"] if near["state"] == "holding"), None)


def _wait_for_collision(client: TestClient, state: str) -> dict:
    """The first thing the robot's status says a collision rule is in `state` for, waiting for one."""
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not (near := [near for near in client.get(ROBOT).json()["collisions"] if near["state"] == state]):
        assert time.monotonic() < deadline_s, f"no collision {state}"
        time.sleep(POLL_S)
    return near[0]


def _wait_for_event(client: TestClient, text: str) -> None:
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not any(text in event["message"] for event in client.get("/api/v1/events").json()):
        assert time.monotonic() < deadline_s, f"no event saying {text!r}"
        time.sleep(POLL_S)


def _drive(client: TestClient, q: list[float], actuator: int, goal_rad: float, driving: Callable[[], bool]) -> None:
    """Streams joint targets from `q` turning `actuator` toward `goal_rad` at DRIVE_RAD_S, a step a poll, while
    `driving()` holds; failing once a homing's time has gone by."""
    target = list(q)
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while driving():
        assert time.monotonic() < deadline_s, f"still driving at {app.robot.snapshot().q[: len(q)]}"
        left_rad = goal_rad - target[actuator]
        target[actuator] += math.copysign(min(DRIVE_RAD_S * POLL_S, abs(left_rad)), left_rad)
        client.post(COMMAND, json={"controller": "joint", "q_rad": target, "grips": [{"opening_m": 0.0}]})
        time.sleep(POLL_S)


def test_a_start_says_what_did_not_answer_and_what_it_warned_of_a_whole_interface_but_no_joints_own_warning() -> None:
    def finding(severity: str, subject: str, joint: str | None) -> anvil.hw.Finding:
        return anvil.hw.Finding(
            severity=severity,
            holds_up=False,
            subject=subject,
            detail="said so",
            arm="right",
            joint=joint,
            interface="can1",
            camera=None,
        )

    findings = [
        finding(severity="warn", subject="right (can1)", joint=None),
        finding(severity="warn", subject="right joint_3", joint="joint_3"),
        finding(severity="missing", subject="right joint_4", joint="joint_4"),
        finding(severity="pass", subject="right (can1)", joint=None),
    ]
    report = anvil.hw.Report(ok=True, summary="", findings=findings, hardware=[])
    assert robot._said_once_up(report=report) == (["right joint_4: said so"], ["right (can1): said so"])  # noqa: SLF001
