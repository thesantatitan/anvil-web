"""The drivers over HTTP, in the sim, with no headset plugged in."""

import json
import math
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anvil.apps
import anvil.control
import anvil.kinematics
import anvil.workcell
import pytest
from conftest import HOMING_TIMEOUT_S, POLL_S, PRESET, ROBOT, off_target, wait_for_phase
from fastapi.testclient import TestClient
from mcap.reader import make_reader
from mcap_protobuf.decoder import DecoderFactory

from anvil_web import app, config, policy, recorder
from anvil_web.drivers import leader_follower, quest

DRIVER = "/api/v1/driver"
POLICY = "/api/v1/policy"
COMMAND = f"{POLICY}/command"
QUEST = "/api/v1/quest"
# How near the last home row the arms stay while nothing drives them: the yam's joint_3 rests 0.028 rad short of it,
# held there by its friction against its gains.
AT_HOME_RAD = 0.035
# How far a policy moves the first joint: enough to see, small enough to be safe anywhere near home.
POLICY_STEP_RAD = 0.2
# How far the keyboard flies the gripper up and a click sends it aside, and how near the tip has to come.
KEYBOARD_RISE_M = 0.03
CLICK_ASIDE_M = 0.04
# How far from its solve a policy's ee_pose target 3 m off is, at least: what tells the client it is out of reach.
OUT_OF_REACH_M = 1.0
# How near its goal the tip comes: the yam's joints rest short of their targets, held there by their friction against
# their gains, 14 mm at the tip.
ARRIVED_M = 0.02
# How long the arms are watched floating: longer than the controller holds a stream it has stopped hearing.
FLOAT_S = 1.0
# How far a policy moves and turns the tool frame by a delta, and how near its goal the measured tool comes.
DELTA_M = 0.03
DELTA_RAD = 0.3
ARRIVED_RAD = 0.05


def _save(preset: str) -> None:
    anvil.workcell.WorkcellConfig.presets()[preset].save(path=config.WORKCELL_PATH)


# One cue felt as the Settings page asks for it.
FEEL = {"cue": "limit", "hand": "left"}


def _haptic_is_a_setting_and_a_pulse_needs_a_headset(client: TestClient) -> None:
    """With the Quest driver attached: the haptics are more of its settings, merged a field at a time, and a cue asked
    to be felt is refused with no headset connected that takes commands."""
    patch = {"haptics": {"contact": {"right": {"enabled": True}}}}
    haptics = client.patch("/api/v1/quest/config", json=patch).json()["config"]["haptics"]
    assert haptics["contact"]["right"]["enabled"]
    assert not haptics["contact"]["left"]["enabled"], "the rest as they were"
    unrepeated = {"haptics": {"contact": {"right": {"repeat_ns": None}}}}
    haptics = client.patch("/api/v1/quest/config", json=unrepeated).json()["config"]["haptics"]
    assert haptics["contact"]["right"]["repeat_ns"] is None, "a repeat is turned off as the Settings page turns it off"
    refused = client.post("/api/v1/quest/feel", json=FEEL)
    assert refused.status_code == 422, refused.text
    assert "1.3.0" in refused.json()["message"]


def test_a_page_watching_the_headset_takes_it_over_only_while_it_asks_for_it_prepared(client: TestClient) -> None:
    # A page left open would otherwise keep the headset awake, the teleop app in front, for as long as it is plugged in.
    assert not client.post(QUEST).json()["prepared"]
    assert client.get(QUEST, params={"prepare": True}).json()["prepared"]
    assert client.delete(QUEST).status_code == 200


def test_the_quest_drives_through_ee_pose_and_hands_back_to_joint(client: TestClient) -> None:
    """Attaching waits on no headset and moves nothing; a rehome the headset asks for runs on the robot's own path and
    hands back to ee_pose; detaching hands the arms to joint. The headset's checks run once a page watches it, with
    the manager the driver then drives with, and it goes once neither holds it. One test, since the driver binds the
    headset's port."""
    assert client.get(QUEST).json() == {
        "watched": False,
        "driving": False,
        "prepared": False,
        "ready": False,
        "checks": [],
        "batteries": None,
        "about": None,
    }
    watched = client.post(QUEST).json()
    assert (watched["watched"], watched["driving"], watched["ready"]) == (True, False, False)
    assert {"name", "stage", "outcome", "message"} <= set(watched["checks"][0]), "every check is listed, run or not"
    assert watched["batteries"] == {"headset_pct": None, "left_pct": None, "right_pct": None}
    assert client.post(ROBOT).status_code == 200
    assert client.put(DRIVER, json={"name": "quest"}).json()["code"] == "not_homed"
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")

    # Any free port, not the headset's: CI's runners share one host, and another job's driver may hold that one.
    assert client.patch("/api/v1/quest/config", json={"address": "127.0.0.1:0"}).status_code == 200
    assert client.post("/api/v1/quest/feel", json=FEEL).json()["code"] == "no_quest_driver"
    attached = client.put(DRIVER, json={"name": "quest", "options": {"command_hz": 50}})
    assert attached.status_code == 200, attached.text
    assert not attached.json()["status"]["ready"]
    assert attached.json()["status"]["left_tracked"] is None, "no frame yet, so tracking is unknown, not false"
    assert attached.json()["status"]["operator"] is None, "no frame yet, so nobody to draw"
    assert attached.json()["options"]["command_hz"] == 50
    assert client.get(ROBOT).json()["active"] == "ee_pose"
    shared = client.get(QUEST).json()
    assert (shared["watched"], shared["driving"]) == (True, True), "the driver drives with the manager the page watches"
    client.delete(QUEST)
    assert client.get(QUEST).json()["prepared"], "the driver still holds it, taken over to drive with"
    assert client.post(f"{ROBOT}/controller", json={"controller": "joint"}).json()["code"] == "driver_attached"
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while client.get(DRIVER).json()["status"]["arms"][0]["state"] is None:
        assert time.monotonic() < deadline_s, "the driver never polled"
        time.sleep(POLL_S)
    robot_config = anvil.workcell.WorkcellConfig.presets()[PRESET].robot
    q = app.robot.runtime.latest().q[: robot_config.num_actuators]
    last_row = robot_config.home_trajectory(from_q=q).points[-1].q[: robot_config.num_actuators]
    assert not off_target(q=q, target_q=last_row, abs_rad=AT_HOME_RAD, layout=robot_config.layout())

    # The attached driver takes a configuration edit at once, and reads it back.
    patched = client.patch("/api/v1/quest/config", json={"motion_frame": "world"}).json()
    assert patched["attached"], patched
    assert patched["config"]["motion_frame"] == "world"
    assert client.get("/api/v1/quest/config").json()["config"]["motion_frame"] == "world"
    # Reset to shipped, it keeps the socket the attached driver is bound to, which it refuses to change.
    reset = client.delete("/api/v1/quest/config").json()
    assert (reset["config"]["motion_frame"], reset["config"]["address"]) == ("gripper", patched["config"]["address"])
    _haptic_is_a_setting_and_a_pulse_needs_a_headset(client=client)

    # The headset's rehome button puts this on the queue the backend serves: the driver pauses, rehomes, resumes.
    app.robot.requests.put("rehome")
    wait_for_phase(client=client, phase="homing")
    rehomed = wait_for_phase(client=client, phase="up")
    assert rehomed["active"] == "ee_pose"
    assert client.get(DRIVER).json()["name"] == "quest"

    assert client.delete(DRIVER).status_code == 200
    assert client.get(ROBOT).json()["active"] == "joint"
    assert client.get(DRIVER).json() == {"name": None, "options": {}, "status": {}}
    assert client.get(QUEST).json()["checks"] == [], "neither holds the manager, so it is gone"
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def test_leader_follower_does_not_fit_a_workcell_without_leaders(client: TestClient) -> None:
    _save(preset="OPENYAM_V1_BIMANUAL")
    drivers = {driver["name"]: driver for driver in client.get("/api/v1/drivers").json()}
    assert drivers["quest"]["fits"]
    assert not drivers["leader_follower"]["fits"]
    assert drivers["leader_follower"]["reasons"]

    assert client.post(ROBOT).status_code == 200
    refused = client.put(DRIVER, json={"name": "leader_follower"})
    assert refused.status_code == 422
    assert refused.json()["code"] == "driver_doesnt_fit"


def test_leader_follower_follows_on_a_workcell_with_leaders(client: TestClient) -> None:
    _save(preset="OPENYAM_V1_LEADER_FOLLOWER")
    assert not {driver["name"]: driver for driver in client.get("/api/v1/drivers").json()}["quest"]["fits"]
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")

    attached = client.put(DRIVER, json={"name": "leader_follower"})
    assert attached.status_code == 200, attached.text
    assert client.get(ROBOT).json()["active"] == "leader_follower"
    followers = client.get(DRIVER).json()["status"]["followers"]
    assert [follower["name"] for follower in followers] == ["left", "right"]
    assert all(follower["lag_rad"] is not None for follower in followers)

    # Disengaged stays so through a reset of the tuning, which would otherwise move the followers unasked.
    engagement = "/api/v1/engagement"
    assert client.get(engagement).json() == {"engaged": True}
    assert client.put(engagement, json={"engaged": False}).json() == {"engaged": False}
    reset = client.post("/api/v1/controllers/leader_follower/settings/reset")
    assert reset.status_code == 200
    assert reset.json()["engaged"] is False, "the answer is what the controller runs, every field of its settings"
    assert client.get(engagement).json() == {"engaged": False}
    assert client.put(engagement, json={"engaged": True}).json() == {"engaged": True}
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def test_taking_over_from_a_policy_brings_the_leader_to_the_follower_first(client: TestClient) -> None:
    """A policy moved the follower away from its leader; taking over plays the leader to it, the follower held, and only
    then does leader-follower drive, with nothing left for the follower to move to."""
    _save(preset="OPENYAM_V1_SINGLE_LEADER_FOLLOWER")
    layout = anvil.workcell.WorkcellConfig.presets()["OPENYAM_V1_SINGLE_LEADER_FOLLOWER"].robot.layout()
    follower, leader = (list(arm.chain_actuators) for arm in layout.arms)
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    assert client.put(DRIVER, json={"name": "leader_follower"}).status_code == 200
    assert client.put("/api/v1/driving", json={"by": "policy"}).json()["driving"] == "policy"

    q_rad = list(app.robot.snapshot().q[: layout.num_actuators])
    q_rad[follower[0]] += POLICY_STEP_RAD
    trajectory = {"controller": "joint_trajectory", "points": [{"time_from_start_ns": 1_000_000_000, "q_rad": q_rad}]}
    assert client.post(COMMAND, json=trajectory).status_code == 204
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while abs(app.robot.snapshot().q[follower[0]] - q_rad[follower[0]]) > AT_HOME_RAD:
        assert time.monotonic() < deadline_s, "the policy's trajectory never arrived"
        time.sleep(POLL_S)
    time.sleep(0.5)
    held = list(app.robot.snapshot().q)

    assert client.put("/api/v1/driving", json={"by": "teleop"}).json()["driving"] == "teleop"
    drift_rad = 0.0
    while client.get(ROBOT).json()["phase"] != "up" or client.get(ROBOT).json()["active"] != "leader_follower":
        assert time.monotonic() < deadline_s, "the leader was never brought to the follower"
        drift_rad = max(drift_rad, *(abs(app.robot.snapshot().q[i] - held[i]) for i in follower))
        time.sleep(POLL_S)
    for _ in range(int(FLOAT_S / POLL_S)):
        drift_rad = max(drift_rad, *(abs(app.robot.snapshot().q[i] - held[i]) for i in follower))
        time.sleep(POLL_S)
    assert drift_rad < AT_HOME_RAD, f"the follower moved {drift_rad} rad through the takeover"
    q = app.robot.snapshot().q
    assert all(abs(q[lead] - q[follow]) < AT_HOME_RAD for follow, lead in zip(follower, leader, strict=True)), (
        f"follower {[q[i] for i in follower]}, leader {[q[i] for i in leader]}"
    )
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def test_float_floats_every_joint_from_wherever_the_arms_stand(client: TestClient) -> None:
    """Attached unhomed, the loop sends every actuator with no position or velocity gain, gravity compensation alone,
    and keeps sending it so for longer than the controller takes a stream to be stale; detaching hands the arms back to
    their tunings."""
    assert client.post(ROBOT).status_code == 200
    attached = client.put(DRIVER, json={"name": "float"})
    assert attached.status_code == 200, attached.text
    assert client.get(ROBOT).json()["active"] == "joint"
    deadline_s = time.monotonic() + FLOAT_S
    while any(motor_cmd.kp or motor_cmd.kd for motor_cmd in app.robot.snapshot().robot_command.actuators):
        assert time.monotonic() < deadline_s, "the arms never floated"
        time.sleep(POLL_S)
    floated_until_s = time.monotonic() + FLOAT_S
    while time.monotonic() < floated_until_s:
        motor_cmds = app.robot.snapshot().robot_command.actuators
        assert not any(motor_cmd.kp or motor_cmd.kd for motor_cmd in motor_cmds), "a gain came back"
        time.sleep(POLL_S)
    assert client.delete(DRIVER).status_code == 200
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not all(motor_cmd.kp for motor_cmd in app.robot.snapshot().robot_command.actuators):
        assert time.monotonic() < deadline_s, "the tunings never came back"
        time.sleep(POLL_S)
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def test_force_feedback_is_set_live_and_kept_for_the_next_robot_up(client: TestClient) -> None:
    """Set with the robot down, even on a workcell without leaders yet, it is kept; a patch reaches the leaders' gains
    at once, a share past the follower's stiffness is refused and kept nowhere, and the robot brought up next comes up
    with what was set."""
    _save(preset="OPENYAM_V1_SINGLE")
    feedback = "/api/v1/force-feedback"
    shipped = anvil.control.ForceFeedback()
    assert client.get(feedback).json() == {"enabled": shipped.enabled, "stiffness_share": shipped.stiffness_share}
    assert client.patch(feedback, json={"stiffness_share": 0.1}).json() == {"enabled": False, "stiffness_share": 0.1}
    assert client.patch(feedback, json={"stiffness_share": 1.5}).status_code == 422
    assert config.load_preferences().force_feedback == {"stiffness_share": 0.1}
    newer = {"stiffness_share": 0.1, "added_since": True}
    config.update_preferences(change=lambda preferences: preferences.model_copy(update={"force_feedback": newer}))
    assert client.get(feedback).json() == {"enabled": False, "stiffness_share": 0.1}, "a newer release's field is read"
    config.update_preferences(
        change=lambda preferences: preferences.model_copy(update={"force_feedback": {"stiffness_share": 0.1}})
    )
    _save(preset="OPENYAM_V1_SINGLE_LEADER_FOLLOWER")
    assert client.post(ROBOT).status_code == 200
    assert client.get(feedback).json() == {"enabled": False, "stiffness_share": 0.1}

    assert client.patch(feedback, json={"enabled": True, "stiffness_share": 0.3}).json() == {
        "enabled": True,
        "stiffness_share": 0.3,
    }
    follower, leader = client.get("/api/v1/controllers/leader_follower/settings").json()["tuning"][:2]
    assert [joint["kp"] for joint in leader["joints"]] == pytest.approx(
        [0.3 * joint["kp"] for joint in follower["joints"]]
    )
    refused = client.patch(feedback, json={"stiffness_share": 1.5})
    assert refused.status_code == 422, refused.text
    assert config.load_preferences().force_feedback == {"enabled": True, "stiffness_share": 0.3}

    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.post(ROBOT).status_code == 200
    assert client.get(feedback).json() == {"enabled": True, "stiffness_share": 0.3}
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def test_a_driver_detaching_under_a_read_is_none(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A detach clears the driver's fields one by one; a read between them is no driver, not a 500."""
    monkeypatch.setattr(app.robot, "driver", object())
    monkeypatch.setattr(app.robot, "driver_module", None)
    assert client.get(DRIVER).json()["name"] is None


def test_a_policy_drives_each_controller_only_once_handed_the_arms(client: TestClient) -> None:
    """Beside the keyboard driver, the policy's commands are refused until it is first handed the arms. Then each
    command makes its own controller active: joint targets stream and the arm follows, a trajectory sent once plays
    through, and a pose goes through the SDK's constructor, which refuses one it could not drive. A headset's toggle
    hands the arms back, the keyboard's controller active again and the policy refused, though seen to run. The episode
    recorded meanwhile says who drove when, and as whom, and Inspect reads the takeover as an intervention. Held, with
    nothing driving, it is refused as such."""
    assert client.post(ROBOT).status_code == 200
    assert client.put("/api/v1/driving", json={"by": "policy"}).json()["code"] == "not_homed"
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    assert client.put(DRIVER, json={"name": "keyboard"}).status_code == 200
    assert client.put(DRIVER, json={"name": "keyboard"}).status_code == 200, "the same attach again is no change"
    assert client.put(POLICY, json={"client": "policy@1"}).status_code == 204
    assert client.post("/api/v1/recording").status_code == 202
    while not (recording := client.get("/api/v1/recording").json())["recording"]:
        time.sleep(POLL_S)

    q_rad = list(app.robot.snapshot().q[: app.robot.layout.num_actuators])
    q_rad[0] += POLICY_STEP_RAD
    target = {"controller": "joint", "q_rad": q_rad, "grips": [{"opening_m": 0.0}]}
    assert client.post(COMMAND, json=target).json()["code"] == "no_policy"
    assert client.put("/api/v1/driving", json={"by": "policy"}).json()["driving"] == "policy"
    assert client.put(DRIVER, json={"name": "keyboard"}).json()["code"] == "policy_driving"
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while abs(app.robot.snapshot().q[0] - q_rad[0]) > AT_HOME_RAD:
        assert time.monotonic() < deadline_s, f"joint 1 at {app.robot.snapshot().q[0]}, sent {q_rad[0]}"
        assert client.post(COMMAND, json=target).status_code == 204
        time.sleep(POLL_S)
    assert client.get(POLICY).json()["controller"] == "joint"

    q_rad[0] -= POLICY_STEP_RAD
    trajectory = {"controller": "joint_trajectory", "points": [{"time_from_start_ns": 1_000_000_000, "q_rad": q_rad}]}
    assert client.post(COMMAND, json=trajectory).status_code == 204, "sent once, played through"
    assert client.get(ROBOT).json()["active"] == "joint_trajectory"
    while abs(app.robot.snapshot().q[0] - q_rad[0]) > AT_HOME_RAD:
        assert time.monotonic() < deadline_s, f"joint 1 at {app.robot.snapshot().q[0]}, played to {q_rad[0]}"
        time.sleep(POLL_S)
    trajectory["points"][0]["time_from_start_ns"] = 0
    assert client.post(COMMAND, json=trajectory).json()["code"] == "refused", "a step is joint's job"
    short = {"controller": "joint", "q_rad": q_rad[:3], "grips": [{"opening_m": 0.0}]}
    assert (client.post(COMMAND, json=short).json()["code"], client.get(ROBOT).json()["active"]) == (
        "refused",
        "joint_trajectory",
    ), "refused before its controller is made active"

    _policy_poses_go_through_the_sdk(client=client, deadline_s=deadline_s)

    _the_headset_takes_the_arms_back(client=client, deadline_s=deadline_s, target=target, recording=recording)
    assert client.post(f"{ROBOT}/hold").status_code == 200
    assert client.post(COMMAND, json=target).json()["code"] == "nothing_driving", "no teleop to say drives"
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def _the_headset_takes_the_arms_back(
    client: TestClient, deadline_s: float, target: dict[str, Any], recording: dict[str, Any]
) -> None:
    """The headset's toggle hands the arms back, the policy's command taken and not applied though seen to run, and the
    episode recorded meanwhile says who drove when, its takeover read as an intervention."""
    app.robot.requests.put("take_over")
    while client.get(POLICY).json()["driving"] != "teleop":
        assert time.monotonic() < deadline_s, "the headset's toggle never handed the arms back"
        time.sleep(POLL_S)
    assert client.get(ROBOT).json()["active"] == "ee_pose"
    taken = client.post(COMMAND, json=target)
    assert (taken.status_code, taken.json()["driving"]) == (202, "teleop"), taken.text
    assert client.get(ROBOT).json()["active"] == "ee_pose", "the teleop driver's controller still drives"
    assert client.get(POLICY).json()["blocked"] == 1, "a policy observing while teleop drives is seen to run"
    assert client.request("DELETE", "/api/v1/recording", json={"discard": False}).status_code == 200
    assert _who_drove(episode=Path(recording["path"])) == [
        ("driver", "keyboard"),
        ("policy", "policy@1"),
        ("driving", "teleop"),
        ("driving", "policy"),
        ("driving", "teleop"),
    ]
    inspected = client.get(f"/api/v1/episodes/{recording['session']}/{int(Path(recording['path']).stem)}/inspect")
    interventions = inspected.json()["interventions"]
    assert [span["end_s"] for span in interventions] == [inspected.json()["duration_s"]], "taken over once, to the end"


def _policy_poses_go_through_the_sdk(client: TestClient, deadline_s: float) -> None:
    """A policy's pose that holds is taken, one out of reach goes as near as it can, and one the SDK's constructor
    could not drive is refused."""
    pose = {"controller": "ee_pose", "arms": [{"position_m": [0.3, 0, 0.3], "orientation": [0, 0, 0, 1], "grip_m": 0}]}
    pose["arms"][0]["hold"] = True
    assert client.post(COMMAND, json=pose).status_code == 204
    pose["arms"][0] |= {"hold": False, "position_m": [0.0, 3.0, 0.5]}
    assert client.post(COMMAND, json=pose).status_code == 204, "out of reach, it goes as near as it can"
    while (residual_m := client.get(ROBOT).json()["tcp"][0]["ik_residual_m"]) < OUT_OF_REACH_M:
        assert time.monotonic() < deadline_s, f"a target 3 m off is reported {residual_m} m from its solve"
        assert client.post(COMMAND, json=pose).status_code == 204
        time.sleep(POLL_S)
    pose["arms"][0] |= {"hand_speed_mps": -1.0}
    refused = client.post(COMMAND, json=pose).json()
    assert refused["code"] == "refused", refused


def _who_drove(episode: Path) -> list[tuple[str, str]]:
    """The episode's `driver`, `policy` and `driving` events, each as its kind and what it names, in order."""
    with episode.open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        said = [
            (event.kind, {field.key: field.value for field in event.fields})
            for _schema, _channel, _message, event in reader.iter_decoded_messages(topics=["/events"])
            if event.source == recorder.SOURCE
        ]
    named = {"driver": "driver", "policy": "client", "driving": "by"}
    return [(kind, fields[named[kind]]) for kind, fields in said if kind in named]


def test_a_pose_delta_moves_along_and_turns_about_the_frame_it_names() -> None:
    """Seen from a tool frame turned a quarter about the world's z, the gripper's x is the world's y: a move along it
    goes along y, and a quarter turn about it leaves the gripper's x where it was, where the same turn about the world's
    x carries it up to z."""
    half = math.sqrt(0.5)
    observed = [anvil.kinematics.Pose(position=[1.0, 0.0, 0.0], orientation=[0.0, 0.0, half, half])]

    def moved(frame: str, position_m: list[float], rotation_rad: list[float]) -> list[float]:
        """Where the delta puts the tool frame, then where it turns the gripper's x."""
        delta = {"position_m": position_m, "rotation_rad": rotation_rad, "grip_m": 0.0}
        target = policy.EePoseTarget(controller="ee_pose", arms=[delta], relative_to_t_ns=1, frame=frame)
        arm = policy.absolute_pose(target=target, observed=observed).arms[0]
        return [*arm.position_m, *_x_axis(orientation=arm.orientation)]

    still, quarter = [0.0, 0.0, 0.0], [math.pi / 2, 0.0, 0.0]
    assert moved(frame="world", position_m=[0.0, 0.1, 0.0], rotation_rad=still) == pytest.approx([1, 0.1, 0, 0, 1, 0])
    assert moved(frame="gripper", position_m=[0.1, 0.0, 0.0], rotation_rad=still) == pytest.approx([1, 0.1, 0, 0, 1, 0])
    assert moved(frame="world", position_m=still, rotation_rad=quarter) == pytest.approx([1, 0, 0, 0, 0, 1])
    assert moved(frame="gripper", position_m=still, rotation_rad=quarter) == pytest.approx([1, 0, 0, 0, 1, 0])


def _x_axis(orientation: list[float]) -> list[float]:
    """Where the unit quaternion `orientation` turns the x axis: its rotation matrix's first column."""
    x, y, z, w = orientation
    return [1 - 2 * (y * y + z * z), 2 * (x * y + z * w), 2 * (x * z - y * w)]


def test_a_policy_moves_by_deltas_from_a_state_it_observed(client: TestClient) -> None:
    """A delta names a state the stream sent and goes there plus it, sent again and again as each step of a chunk is:
    joints by their positions, a trajectory's every waypoint, and the tool frame along and about the world's axes or
    the gripper's own. A state the stream never sent is refused, as is a pose delta that does not say its frame."""
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    num_actuators = app.robot.layout.num_actuators
    delta_q_rad = [POLICY_STEP_RAD] + [0.0] * (num_actuators - 1)

    assert client.put("/api/v1/driving", json={"by": "policy"}).json()["driving"] == "policy"
    observed = _observed(client=client)
    relative = {
        "controller": "joint",
        "q_rad": delta_q_rad,
        "grips": [{"opening_m": 0.0}],
        "relative_to_t_ns": observed["t_ns"],
    }
    goal_rad = observed["data"]["q"][0] + POLICY_STEP_RAD
    _settles(client=client, command=relative, off=lambda: _joint_off(goal_rad=goal_rad), deadline_s=deadline_s)
    relative["relative_to_t_ns"] = 1
    assert client.post(COMMAND, json=relative).json()["code"] == "unknown_state"

    observed = _observed(client=client)
    trajectory = {
        "controller": "joint_trajectory",
        "points": [{"time_from_start_ns": 1_000_000_000, "q_rad": delta_q_rad}],
        "relative_to_t_ns": observed["t_ns"],
    }
    assert client.post(COMMAND, json=trajectory).status_code == 204, "sent once, played through"
    goal_rad = observed["data"]["q"][0] + POLICY_STEP_RAD
    while (miss := _joint_off(goal_rad=goal_rad)) is not None:
        assert time.monotonic() < deadline_s, miss
        time.sleep(POLL_S)

    observed = _observed(client=client)
    tool = app.robot.tool_poses(q=observed["data"]["q"])[0]
    up = {"position_m": [0.0, 0.0, DELTA_M], "grip_m": 0.0}
    relative = {"controller": "ee_pose", "arms": [up], "relative_to_t_ns": observed["t_ns"]}
    assert client.post(COMMAND, json=relative).json()["code"] == "refused", "no frame"
    relative["frame"] = "world"
    goal = anvil.kinematics.Pose(
        position=[tool.position[0], tool.position[1], tool.position[2] + DELTA_M], orientation=tool.orientation
    )
    _settles(client=client, command=relative, off=lambda: _tool_off(client=client, goal=goal), deadline_s=deadline_s)

    observed = _observed(client=client)
    turned = {"position_m": [0.0, 0.0, DELTA_M], "rotation_rad": [0.0, 0.0, DELTA_RAD], "grip_m": 0.0}
    relative = {"controller": "ee_pose", "arms": [turned], "relative_to_t_ns": observed["t_ns"], "frame": "gripper"}
    tool = app.robot.tool_poses(q=observed["data"]["q"])[0]
    arm = policy.absolute_pose(target=policy.EePoseTarget.model_validate(relative), observed=[tool]).arms[0]
    goal = anvil.kinematics.Pose(position=arm.position_m, orientation=arm.orientation)
    _settles(client=client, command=relative, off=lambda: _tool_off(client=client, goal=goal), deadline_s=deadline_s)
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def _observed(client: TestClient) -> dict:
    """The next `state` the stream sends: what a policy observes, and the stamp its deltas name."""
    with client.websocket_connect("/api/v1/stream") as socket:
        socket.send_text(json.dumps({"subscribe": {"state": 30}}))
        while (envelope := socket.receive_json())["topic"] != "state":
            pass
    return envelope


def _settles(client: TestClient, command: dict, off: Callable[[], str | None], deadline_s: float) -> None:
    """Sends `command` again and again until `off` finds the arm at its goal, then for `FLOAT_S` more, and finds it
    there still: a delta goes no further than the state it names plus it, however often it is sent."""
    while (miss := off()) is not None:
        assert time.monotonic() < deadline_s, f"never reached its goal: {miss}"
        assert client.post(COMMAND, json=command).status_code == 204
        time.sleep(POLL_S)
    settled_s = time.monotonic()
    while time.monotonic() - settled_s < FLOAT_S:
        assert client.post(COMMAND, json=command).status_code == 204
        time.sleep(POLL_S)
    assert (miss := off()) is None, f"left its goal: {miss}"


def _joint_off(goal_rad: float) -> str | None:
    """How far the first joint is from `goal_rad`, `None` when it is there."""
    q_rad = app.robot.snapshot().q[0]
    return None if abs(q_rad - goal_rad) <= AT_HOME_RAD else f"joint 1 at {q_rad}, not {goal_rad}"


def _tool_off(client: TestClient, goal: anvil.kinematics.Pose) -> str | None:
    """How far the one arm's measured tool frame is from `goal`, `None` when it is there."""
    tcp = client.get(ROBOT).json()["tcp"][0]
    off_m = math.dist(tcp["position_m"], goal.position)
    dot = abs(sum(a * b for a, b in zip(tcp["orientation"], goal.orientation, strict=True)))
    off_rad = 2 * math.acos(min(1.0, dot))
    if off_m <= ARRIVED_M and off_rad <= ARRIVED_RAD:
        return None
    return f"tool frame {off_m:.4f} m and {off_rad:.3f} rad from its goal"


def _tip_m(client: TestClient) -> list[float]:
    """The one arm's tip where the sim measures it, as the robot's status reports it."""
    return client.get(ROBOT).json()["tcp"][0]["position_m"]


def test_the_keyboard_flies_the_arm_and_a_click_sends_it_to_a_spot(client: TestClient) -> None:
    """A key rebound with no robot up is kept and attached with. Held keys said again and again move the measured tip;
    once nobody says them the arm stops. A goal clicked aside is where the tip ends up. Keys for a driver that is not
    attached have nowhere to go. Detached while e-stopped, it leaves the arms frozen."""
    robot_config = anvil.workcell.WorkcellConfig.presets()[PRESET].robot
    rebound = client.patch("/api/v1/keyboard/config", json={"bindings": {"e": None, "i": "move_up"}})
    assert rebound.status_code == 200, rebound.text
    assert "e" not in rebound.json()["config"]["bindings"]
    assert client.get("/api/v1/keyboard/config").json()["config"]["bindings"]["i"] == "move_up", "kept"
    refused = client.patch("/api/v1/keyboard/config", json={"lead_m": 1.0})
    assert (refused.status_code, refused.json()["code"]) == (422, "refused"), refused.text
    assert client.post(ROBOT).status_code == 200
    assert client.post(f"{ROBOT}/home").status_code == 202
    wait_for_phase(client=client, phase="up")
    assert client.post(f"{DRIVER}/keyboard", json={"held": ["e"]}).json()["code"] == "no_keyboard_driver"
    attached = client.put(DRIVER, json={"name": "keyboard"})
    assert attached.status_code == 200, attached.text
    assert client.get(ROBOT).json()["active"] == "ee_pose"

    start_m = _tip_m(client=client)
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while _tip_m(client=client)[2] < start_m[2] + KEYBOARD_RISE_M:
        assert time.monotonic() < deadline_s, f"the tip is at {_tip_m(client=client)}, from {start_m}"
        assert client.post(f"{DRIVER}/keyboard", json={"held": ["i"]}).status_code == 204
        time.sleep(POLL_S)
    while client.get(DRIVER).json()["status"]["arms"][0]["speed_mps"] > 0.0:
        assert time.monotonic() < deadline_s, "the target never stopped once the keys were no longer said"
        time.sleep(POLL_S)

    goal_m = _tip_m(client=client)
    goal_m[1] += CLICK_ASIDE_M
    arm = robot_config.arms[0].name
    clicked = client.post(f"{DRIVER}/keyboard", json={"goal": {"arm": arm, "position_m": goal_m}})
    assert clicked.status_code == 204, clicked.text
    assert client.post(f"{DRIVER}/keyboard", json={"drive": "nobody"}).json()["code"] == "refused"
    past = client.post(f"{DRIVER}/keyboard", json={"move_view": [0.0, 0.0, 2.0]})
    assert past.json()["message"].startswith("move_view is"), "a stick reaches the app, which holds it to -1 to 1"
    while math.dist(_tip_m(client=client), goal_m) > ARRIVED_M:
        assert time.monotonic() < deadline_s, f"the tip is at {_tip_m(client=client)}, sent to {goal_m}"
        time.sleep(POLL_S)
    status = client.get(DRIVER).json()["status"]
    assert status["driven"] == arm
    assert client.post(f"{ROBOT}/estop").status_code == 200
    detached = client.delete(DRIVER)
    assert detached.status_code == 200, detached.text
    assert (client.get(ROBOT).json()["phase"], client.get(ROBOT).json()["active"]) == ("estopped", None)
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")


def test_a_kept_quest_config_whose_haptics_no_longer_read_keeps_the_rest(client: TestClient) -> None:  # noqa: ARG001  the client points the preferences at the test's own
    """A build that reshapes the haptics reads a configuration kept by an older one with the shipped haptics, rather
    than losing its bindings too."""
    kept = json.loads(anvil.apps.QuestConfig.shipped(family="openarm").to_json())
    kept["position_scale"] = 2.0
    kept["haptics"] = {"intensity": 0.5}
    config.update_preferences(
        change=lambda preferences: preferences.model_copy(update={"quest_configs": {"openarm": kept}})
    )
    read = quest.configured(family="openarm")
    assert read.position_scale == 2.0
    assert read.haptics == anvil.apps.QuestConfig.shipped(family="openarm").haptics


def test_leader_follower_status_says_which_follower_holds_for_which_of_its_leaders_actuators() -> None:
    trace = SimpleNamespace(q_leader=[0.0] * 8, leaders_unmeasured_actuators=[4], leaders_undriven_actuators=[5])
    snapshot = SimpleNamespace(active="leader_follower", trace=trace, q=[0.0] * 8)
    driver = object.__new__(leader_follower.LeaderFollower)
    driver._runtime = SimpleNamespace(latest=lambda: snapshot)  # noqa: SLF001  a runtime that holds a leader out
    driver._controller = SimpleNamespace(name="leader_follower")  # noqa: SLF001
    driver._followers = [("left", [0, 1], [4, 5]), ("right", [2, 3], [6, 7])]  # noqa: SLF001
    holding = [follower["holding"] for follower in driver.status()["followers"]]
    assert holding == [{"unmeasured": [4], "undriven": [5]}, {"unmeasured": [], "undriven": []}]
