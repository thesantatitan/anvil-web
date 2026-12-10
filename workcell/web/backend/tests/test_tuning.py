"""Tuning profiles and the arm and gripper presets they are made of, over HTTP, in the sim: the presets saved from what
a controller runs or from a tuning given, combined into profiles, switched to by a click and by a headset button, kept
for the next robot up, and judged against the robot's arms; and the profiles every robot ships with."""

import copy
import time

import anvil.workcell
from conftest import HOMING_TIMEOUT_S, POLL_S, ROBOT, wait_for_phase
from fastapi.testclient import TestClient

from anvil_web import app, config, tuning
from anvil_web.robot import held_controllers

PROFILES = "/api/v1/tuning/profiles"
ARM_PRESETS = "/api/v1/tuning/arm-presets"
PRESETS = "/api/v1/tuning/gripper-presets"
SETTINGS = "/api/v1/controllers/joint/settings"


def _restart(client: TestClient) -> None:
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.post(ROBOT).status_code == 200


def _softened(at_up: dict) -> dict:
    """`at_up` with the first joint's kp halved and the grip assist eased: what an arm preset and a gripper preset
    hold."""
    soft = copy.deepcopy(at_up)
    soft["tuning"][0]["joints"][0]["kp"] = at_up["tuning"][0]["joints"][0]["kp"] / 2
    soft["tuning"][0]["gripper"]["assist"]["max_torque_nm"] = 0.5
    return soft


def _soft_profile(client: TestClient) -> tuple[dict, dict, dict]:
    """The `soft` profile, made of a `soft` arm preset and a `gentle` gripper preset saved from what runs now."""
    arms = client.post(ARM_PRESETS, json={"name": " soft ", "controller": "joint"})
    assert arms.status_code == 200, arms.text
    grip = client.post(PRESETS, json={"name": "gentle", "controller": "joint"})
    assert grip.status_code == 200, grip.text
    arm_preset, gripper_preset = arms.json(), grip.json()
    parts = {"arm_preset": arm_preset["id"], "gripper_preset": gripper_preset["id"]}
    made = client.post(PROFILES, json={"name": "soft", "controller": "joint", **parts})
    assert made.status_code == 200, made.text
    return made.json(), arm_preset, gripper_preset


def _own(client: TestClient) -> dict:
    """Every profile and preset but the ones every robot ships with."""
    listed = client.get(PROFILES).json()
    return {
        kind: [one for one in listed[kind] if not one["shipped"]]
        for kind in ("profiles", "arm_presets", "gripper_presets")
    }


def _wait_for_event(client: TestClient, text: str) -> None:
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while not any(text in event["message"] for event in client.get("/api/v1/events").json()):
        assert time.monotonic() < deadline_s, f"no event saying {text!r}"
        time.sleep(POLL_S)


def test_a_profile_is_made_of_presets_switched_to_and_kept_for_the_next_robot_up(client: TestClient) -> None:
    assert client.post(ROBOT).status_code == 200
    at_up = client.get(SETTINGS).json()
    soft = _softened(at_up)
    assert client.patch(SETTINGS, json=soft).status_code == 200

    profile, arm_preset, gripper_preset = _soft_profile(client=client)
    assert (profile["name"], profile["controller"], profile["active"], profile["unfit"]) == (
        "soft",
        "joint",
        False,
        None,
    )
    assert arm_preset["name"] == "soft"
    assert arm_preset["arms"] == [
        {
            "variant": "openyam/v1",
            "role": "follower",
            "arm": None,
            "joints": [
                {"kp": joint["kp"], "kd": joint["kd"], "max_dps": None} for joint in soft["tuning"][0]["joints"]
            ],
            "tcp_max_mps": None,
        }
    ]
    assert (gripper_preset["name"], gripper_preset["gripper"], gripper_preset["fits"]) == (
        "gentle",
        "anvil-gripper/v1",
        True,
    )
    assert gripper_preset["assist"] == soft["tuning"][0]["gripper"]["assist"]
    listed = _own(client=client)
    assert (listed["arm_presets"][0]["profiles"], listed["gripper_presets"][0]["profiles"]) == (
        [profile["id"]],
        [profile["id"]],
    )
    body = {"name": "soft", "controller": "joint", "arm_preset": arm_preset["id"]}
    refused = client.post(PROFILES, json=body)
    assert refused.status_code == 422, refused.text
    assert "soft is taken" in refused.json()["message"]

    # A reset leaves the controller on no profile; a switch brings the profile's gains back.
    assert client.post(f"{SETTINGS}/reset").json() == at_up
    applied = client.post(f"{PROFILES}/{profile['id']}/apply")
    assert applied.status_code == 200, applied.text
    assert applied.json() == {**profile, "active": True}
    assert client.get(SETTINGS).json() == soft

    # The next robot up starts the controller on the profile; a reset goes back to the workcell's own tuning.
    _restart(client=client)
    assert client.get(SETTINGS).json() == soft
    assert _own(client=client)["profiles"][0]["active"] is True
    assert client.post(f"{SETTINGS}/reset").json() == at_up
    assert _own(client=client)["profiles"][0]["active"] is False

    # Switched to with the robot down, the profile is kept for the next robot up to start on.
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.post(f"{PROFILES}/{profile['id']}/apply").json() == {**profile, "active": True}
    assert client.post(ROBOT).status_code == 200
    assert client.get(SETTINGS).json() == soft
    assert client.post(f"{SETTINGS}/reset").json() == at_up

    # A preset a profile is made of stays until the profile goes, which leaves its presets.
    refused = client.delete(f"{PRESETS}/{gripper_preset['id']}")
    assert refused.status_code == 422, refused.text
    assert "in the soft profile" in refused.json()["message"]
    assert client.delete(f"{PROFILES}/{profile['id']}").status_code == 204
    kept = _own(client=client)
    assert (kept["profiles"], len(kept["arm_presets"]), len(kept["gripper_presets"])) == ([], 1, 1)
    assert client.delete(f"{ARM_PRESETS}/{arm_preset['id']}").status_code == 204
    assert _own(client=client)["arm_presets"] == []
    assert client.post(f"{PROFILES}/{profile['id']}/apply").json()["code"] == "not_found"


def test_a_profile_is_judged_against_the_robots_arms(client: TestClient) -> None:
    assert client.post(ROBOT).status_code == 200
    profile, _, _ = _soft_profile(client=client)
    assert client.post(f"{PROFILES}/{profile['id']}/apply").status_code == 200
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")

    anvil.workcell.WorkcellConfig.presets()["OPENARM_V2_BIMANUAL"].save(path=config.WORKCELL_PATH)
    [judged] = _own(client=client)["profiles"]
    assert "follower openarm/v2" in judged["unfit"], judged
    assert client.post(ROBOT).status_code == 200
    _wait_for_event(client=client, text="its soft profile no longer fits")
    assert _own(client=client)["profiles"][0]["active"] is False, "forgotten, so it is not applied again"
    refused = client.post(f"{PROFILES}/{profile['id']}/apply")
    assert refused.status_code == 422, refused.text
    assert refused.json()["code"] == "profile_doesnt_fit"

    # Two arms tuned apart are presets holding the second's own, and each is switched back to its own.
    at_up = client.get(SETTINGS).json()
    apart = copy.deepcopy(at_up)
    apart["tuning"][1]["joints"][0]["kp"] = apart["tuning"][1]["joints"][0]["kp"] / 2
    apart["tuning"][1]["gripper"]["assist"]["max_torque_nm"] = 0.5
    assert client.patch(SETTINGS, json=apart).status_code == 200
    lopsided = client.post(ARM_PRESETS, json={"name": "lopsided", "controller": "joint"}).json()
    assert [(gains["role"], gains["arm"]) for gains in lopsided["arms"]] == [("follower", None), ("follower", "right")]
    lopsided_grip = client.post(PRESETS, json={"name": "lopsided", "controller": "joint"}).json()
    assert list(lopsided_grip["arms"]) == ["right"]
    parts = {"arm_preset": lopsided["id"], "gripper_preset": lopsided_grip["id"]}
    made = client.post(PROFILES, json={"name": "lopsided", "controller": "joint", **parts})
    assert made.status_code == 200, made.text
    lopsided_profile = made.json()
    assert client.post(f"{SETTINGS}/reset").json() == at_up
    assert client.post(f"{PROFILES}/{lopsided_profile['id']}/apply").status_code == 200
    assert client.get(SETTINGS).json() == apart

    # The profile a controller is on keeps its preset when changed to one that does not fit.
    refused = client.patch(f"{PROFILES}/{lopsided_profile['id']}", json={"arm_preset": profile["arm_preset"]})
    assert (refused.status_code, refused.json()["code"]) == (422, "profile_doesnt_fit"), refused.text
    [kept] = [one for one in client.get(PROFILES).json()["profiles"] if one["id"] == lopsided_profile["id"]]
    assert (kept["arm_preset"], kept["active"]) == (lopsided["id"], True)


def _shipped(client: TestClient, controller: str) -> dict[str, dict]:
    """The profiles every robot ships with for `controller`, by name."""
    profiles = client.get(PROFILES).json()["profiles"]
    return {one["name"]: one for one in profiles if one["shipped"] and one["controller"] == controller}


def test_every_robot_ships_three_profiles_that_change_and_go_like_any_other(client: TestClient) -> None:
    assert client.post(ROBOT).status_code == 200
    at_up = client.get(SETTINGS).json()
    shipped = _shipped(client=client, controller="joint")
    assert list(shipped) == ["Low", "Medium", "High"]
    assert all(one["unfit"] is None and one["gripper_preset"] is not None for one in shipped.values())

    # Medium is the shipped tuning as it is, Low the same arms softer with a gentler grip.
    assert client.post(f"{PROFILES}/{shipped['Medium']['id']}/apply").status_code == 200
    assert client.get(SETTINGS).json() == at_up
    assert client.post(f"{PROFILES}/{shipped['Low']['id']}/apply").status_code == 200
    low = client.get(SETTINGS).json()
    kp, squeeze = (
        at_up["tuning"][0]["joints"][0]["kp"],
        at_up["tuning"][0]["gripper"]["assist"]["max_torque_nm"],
    )
    assert low["tuning"][0]["joints"][0]["kp"] == float(f"{kp * 0.5:.3g}")
    assert low["tuning"][0]["joints"][0]["kd"] == at_up["tuning"][0]["joints"][0]["kd"]
    assert low["tuning"][0]["gripper"]["assist"]["max_torque_nm"] == float(f"{squeeze * 0.5:.3g}")
    listed = client.get(PROFILES).json()
    [low_arms] = [one for one in listed["arm_presets"] if one["id"] == shipped["Low"]["arm_preset"]]
    assert low_arms["on_arms"][0]["joints"][0]["kp"] == low["tuning"][0]["joints"][0]["kp"]
    [low_grip] = [one for one in listed["gripper_presets"] if one["id"] == shipped["Low"]["gripper_preset"]]
    assert low_grip["on_arms"][0]["assist"] == low["tuning"][0]["gripper"]["assist"]

    # A retune by hand is a change to the profile nothing keeps: the controller stays on it.
    tweaked = copy.deepcopy(low)
    tweaked["tuning"][0]["joints"][0]["kp"] = kp
    assert client.patch(SETTINGS, json=tweaked).status_code == 200
    assert _shipped(client=client, controller="joint")["Low"]["active"] is True

    # Nothing of a shipped profile is saved until someone changes it, and then only what they changed.
    assert config.load_preferences().tuning.profiles == []
    assert client.patch(f"{PROFILES}/{shipped['Low']['id']}", json={"name": "Soft"}).status_code == 200
    assert client.delete(f"{PROFILES}/{shipped['High']['id']}").status_code == 204
    assert list(_shipped(client=client, controller="joint")) == ["Soft", "Medium"]
    saved = config.load_preferences().tuning
    assert [(one.id, one.name) for one in saved.profiles] == [(shipped["Low"]["id"], "Soft")]
    assert (saved.arm_presets, saved.shipped_deleted) == ([], [shipped["High"]["id"]])

    assert client.post("/api/v1/tuning/shipped/restore").status_code == 200
    assert list(_shipped(client=client, controller="joint")) == ["Low", "Medium", "High"]
    assert (config.load_preferences().tuning.profiles, config.load_preferences().tuning.shipped_deleted) == ([], [])


def test_a_preset_takes_a_tuning_given_and_calibration_is_saved_apart(client: TestClient) -> None:
    assert client.post(ROBOT).status_code == 200
    at_up = client.get(SETTINGS).json()
    retuned = copy.deepcopy(at_up)
    retuned["tuning"][0]["joints"][0]["kp"] = at_up["tuning"][0]["joints"][0]["kp"] / 2
    retuned["tuning"][0]["joints"][0]["gravity"]["scale"] = 0.9
    assert client.patch(SETTINGS, json=retuned).status_code == 200

    # The gravity correction is the robot's own, and goes into the workcell without the gains beside it.
    before = client.get("/api/v1/workcell").json()["robot"]["arms"][0]["description"]
    assert client.get(f"{SETTINGS}/calibration").json() == {"saved": False}
    assert client.post(f"{SETTINGS}/save-calibration").status_code == 200
    assert client.get(f"{SETTINGS}/calibration").json() == {"saved": True}
    after = client.get("/api/v1/workcell").json()["robot"]["arms"][0]["description"]
    assert after["joints"][0]["gravity"]["scale"] == 0.9
    assert after["tuning"]["joint"] == before["tuning"]["joint"]

    # With the robot down there is nothing running to save, and a preset holds the tuning it is given.
    assert client.request("DELETE", ROBOT, json={"dehome": False}).status_code == 202
    wait_for_phase(client=client, phase="down")
    assert client.post(ARM_PRESETS, json={"name": "none", "controller": "joint"}).status_code == 409
    arm = retuned["tuning"][0]
    given = {
        "joints": [{"kp": joint["kp"], "kd": joint["kd"]} for joint in arm["joints"]],
        "gripper": {field: arm["gripper"][field] for field in ("kp", "kd", "assist")},
    }
    made = client.post(ARM_PRESETS, json={"name": "given", "controller": "joint", "tuning": [given]})
    assert made.status_code == 200, made.text
    assert made.json()["on_arms"][0]["joints"][0]["kp"] == arm["joints"][0]["kp"]
    given["gripper"]["assist"]["max_torque_nm"] = 0.25
    changed = client.post(PRESETS, json={"name": "given", "controller": "joint", "tuning": [given]})
    assert changed.status_code == 200, changed.text
    assert changed.json()["on_arms"][0]["assist"]["max_torque_nm"] == 0.25
    refused = client.post(ARM_PRESETS, json={"name": "short", "controller": "joint", "tuning": []})
    assert (refused.status_code, "one per arm" in refused.json()["message"]) == (422, True)


def test_a_headset_button_switches_profiles_on_the_requests_path(client: TestClient) -> None:
    assert client.post(ROBOT).status_code == 200
    at_up = client.get(SETTINGS).json()
    soft = _softened(at_up)
    assert client.patch(SETTINGS, json=soft).status_code == 200
    profile, _, _ = _soft_profile(client=client)
    assert client.post(f"{SETTINGS}/reset").json() == at_up

    app.robot.requests.put(f"switch_profile:{profile['id']}")
    deadline_s = time.monotonic() + HOMING_TIMEOUT_S
    while client.get(SETTINGS).json() != soft:
        assert time.monotonic() < deadline_s, "the button never switched the profile"
        time.sleep(POLL_S)
    app.robot.requests.put("switch_profile:999")
    _wait_for_event(client=client, text="no tuning profile 999")


def test_a_preset_for_a_controller_the_robot_does_not_hold_does_not_fit_it() -> None:
    workcell = anvil.workcell.WorkcellConfig.presets()["OPENARM_V2_BIMANUAL"]
    preset = config.ArmPreset(id=1, name="lf", controller="leader_follower", arms=[])
    reason = tuning.unfit(preset=preset, workcell=workcell, controllers=held_controllers(robot_config=workcell.robot))
    assert reason is not None
    assert "no leader_follower controller" in reason
