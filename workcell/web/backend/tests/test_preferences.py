"""The backend's preferences over HTTP, the Quest's configuration it keeps, and what it sees of the box's network."""

import json
import tempfile
import threading
from pathlib import Path

import anvil.apps
import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from anvil_web import app, config, network
from anvil_web.models import NetworkInterface

QUEST_CONFIG = "/api/v1/quest/config"
# A preferences file of each shape the format has saved, oldest first by name, `01-v5.json` and on: what
# `changed_preferences` makes, as a release saved it.
SAVED = Path(__file__).parent / "saved"
# Changes made at once, each to a key of its own.
CONCURRENT_CHANGES = 20
# A change from the box's own screen, for a route called with no HTTP around it.
BOX_REQUEST = Request(scope={"type": "http", "client": ("127.0.0.1", 50000), "headers": [(b"host", b"localhost:8000")]})


def test_a_preferences_patch_leaves_what_it_does_not_name(client: TestClient) -> None:
    client.post("/api/v1/sessions", json={"name": "folds"})
    assert client.put("/api/v1/annotation-presets", json=[{"key": "phase"}]).status_code == 200
    patched = client.patch("/api/v1/preferences", json={"setup_guide": {"hidden": True}})
    assert patched.status_code == 200, patched.text
    assert patched.json()["setup_guide"] == {"completed": [], "hidden": True}
    assert patched.json()["pinned_session"] == "folds"
    for wrong in (
        {"driver": "nope"},
        {"no_such_field": True},
        {"setup_guide": {"hiden": True}},
        {"annotation_presets": None},
        {"motor_protection": {"warn_torque_share": 5}},
        {"episodes_root": ""},
        {"pinned_session": "../folds"},
        {"foxglove_live_port": 80},
    ):
        refused = client.patch("/api/v1/preferences", json=wrong)
        assert refused.status_code in {404, 422}, (wrong, refused.text)
    refused = client.patch("/api/v1/preferences", json={"foxglove_live_port": config.PORT})
    assert (refused.status_code, refused.json()["message"]) == (
        422,
        f"port {config.PORT} is where the web app itself serves; pick another for the live view",
    )
    assert client.get("/api/v1/preferences").json() == patched.json()


def test_an_annotation_defined_twice_is_refused_and_nothing_saved(client: TestClient) -> None:
    twice = [{"key": "phase", "value": "grasp"}, {"key": "phase", "value": "lift"}, {"key": "phase", "value": "grasp"}]
    refused = client.put("/api/v1/annotation-presets", json=twice)
    assert refused.status_code == 422, refused.text
    assert refused.json()["message"] == "phase = grasp is already an annotation; give it another key or value"
    assert client.get("/api/v1/annotation-presets").json() == []


def test_the_quest_bindings_are_edited_with_no_robot_up_and_kept_by_family(client: TestClient) -> None:
    view = client.get(QUEST_CONFIG).json()
    assert (view["family"], view["attached"]) == ("openyam", False)
    assert set(view["config"]["bindings"]) <= set(view["buttons"])
    assert {"record_start", "record_stop", "rehome", "switch_profile"} <= set(view["actions"])

    patched = client.patch(QUEST_CONFIG, json={"bindings": {"right_a": "toggle_velocity", "right_b": "toggle_rigid"}})
    assert patched.status_code == 200, patched.text
    bindings = client.get(QUEST_CONFIG).json()["config"]["bindings"]
    assert (bindings["right_a"], bindings["right_b"]) == ("toggle_velocity", "toggle_rigid")
    assert bindings["left_y"] == "rehome", "a merge-patch leaves the other buttons"
    refused = client.patch(QUEST_CONFIG, json={"bindings": {"left_trigger": "rehome"}})
    assert refused.status_code == 422, refused.text
    assert "no button on a Quest controller" in refused.json()["message"]
    refused = client.patch(QUEST_CONFIG, json={"position_scale": 50.0})
    assert refused.status_code == 422, refused.text
    assert client.get(QUEST_CONFIG).json()["config"]["position_scale"] == 1.0, "a refused one is not kept"


def test_a_quest_binding_this_release_cannot_read_is_refused_but_kept_for_the_release_that_saved_it(
    client: TestClient,
) -> None:
    """Patched, it is refused; kept by a newer release, it leaves only its button unbound here and stays in the
    preferences through an edit of another setting, until its button is bound again."""
    family = client.get(QUEST_CONFIG).json()["family"]
    refused = client.patch(QUEST_CONFIG, json={"bindings": {"left_x": "teleport"}})
    assert refused.status_code == 422, refused.text
    assert "`teleport` is no Quest action" in refused.json()["message"]

    shipped = json.loads(anvil.apps.QuestConfig.shipped(family=family).to_json())
    kept = {"bindings": shipped["bindings"] | {"left_x": "teleport"}}
    config.update_preferences(
        change=lambda preferences: preferences.model_copy(update={"quest_configs": {family: kept}})
    )
    bindings = client.get(QUEST_CONFIG).json()["config"]["bindings"]
    assert bindings == {button: name for button, name in shipped["bindings"].items() if button != "left_x"}
    assert client.patch(QUEST_CONFIG, json={"position_scale": 2.0}).status_code == 200
    assert config.load_preferences().quest_configs[family]["bindings"]["left_x"] == "teleport"
    assert client.patch(QUEST_CONFIG, json={"bindings": {"left_x": "rehome"}}).status_code == 200
    assert config.load_preferences().quest_configs[family]["bindings"]["left_x"] == "rehome"


def test_the_network_the_box_sees_is_reported(client: TestClient) -> None:
    reply = client.get("/api/v1/system/network")
    assert reply.status_code == 200, reply.text
    network = reply.json()
    assert isinstance(network["internet"], bool)
    assert all(interface["kind"] in {"wifi", "ethernet", "can", "virtual"} for interface in network["interfaces"])
    assert [one["name"] for one in network["interfaces"] if one["default_route"]] == (
        [network["default_route"]] if network["default_route"] else []
    )


def test_the_page_is_opened_at_the_wifi_address_before_a_cable_and_never_a_tunnels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def link(name: str, kind: str, addresses: list[str], up: bool = True) -> NetworkInterface:
        return NetworkInterface(name=name, kind=kind, up=up, addresses=addresses, ssid=None, default_route=False)

    monkeypatch.setattr(
        network,
        "_interfaces",
        lambda: [
            link(name="enp1", kind="ethernet", addresses=["10.0.0.5"]),
            link(name="tailscale0", kind="virtual", addresses=["100.67.153.36"]),
            link(name="wlp1", kind="wifi", addresses=["192.168.0.31", "fd00::31"]),
            link(name="enp2", kind="ethernet", addresses=["10.0.1.5"], up=False),
        ],
    )
    assert network.page_urls(port=8000) == ["http://192.168.0.31:8000", "http://10.0.0.5:8000"]


def test_preferences_that_are_not_json_are_set_aside_by_the_next_save_and_the_defaults_hold(client: TestClient) -> None:
    config.PREFERENCES_PATH.write_text('{"driver": "quest", "strict_')
    defaults = config.Preferences().model_dump(mode="json") | {"position_limits": True}
    assert client.get("/api/v1/preferences").json() == defaults
    assert config.PREFERENCES_PATH.read_text() == '{"driver": "quest", "strict_', "a read leaves the file"
    patched = client.patch("/api/v1/preferences", json={"strict_start": False})
    assert patched.status_code == 200, patched.text
    assert config.UNREADABLE_PREFERENCES_PATH.read_text() == '{"driver": "quest", "strict_'
    assert not config.load_preferences().strict_start


@pytest.mark.usefixtures("client")
def test_preferences_changed_at_once_each_keep_the_others() -> None:
    threads = [
        threading.Thread(
            target=app.patch_preferences, kwargs={"patch": {"options": {f"key{index}": index}}, "request": BOX_REQUEST}
        )
        for index in range(CONCURRENT_CHANGES)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert config.load_preferences().options == {f"key{index}": index for index in range(CONCURRENT_CHANGES)}


def test_preferences_save_only_what_differs_from_the_defaults_and_ones_a_newer_release_saved_are_kept() -> None:
    """What a rollback finds: preferences of a release it does not know are neither misread nor lost; a save keeps
    them aside, where that release finds them."""
    config.PREFERENCES_PATH.unlink(missing_ok=True)
    config.update_preferences(change=lambda preferences: preferences.model_copy(update={"auto_compress": True}))
    saved = json.loads(config.PREFERENCES_PATH.read_text())
    assert saved == {"version": config.PREFERENCES_VERSION, "saved_by": config.SAVED_BY, "auto_compress": True}

    newer = config.PREFERENCES_VERSION + 1
    config.PREFERENCES_PATH.write_text(json.dumps(saved | {"version": newer}))
    assert not config.load_preferences().auto_compress, "the defaults hold"
    config.update_preferences(change=lambda preferences: preferences.model_copy(update={"strict_start": False}))
    assert json.loads(config.PREFERENCES_PATH.with_suffix(f".json.v{newer}").read_text())["auto_compress"]
    assert not config.load_preferences().strict_start


def test_a_field_this_release_cannot_read_or_does_not_know_is_kept_through_a_save_until_it_is_changed() -> None:
    """A newer release's choice for a field, or a field of its own: the default holds here, and the file still says it
    when that release runs again."""
    config.PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    newer = {"version": config.PREFERENCES_VERSION, "health_window": "5m", "auto_compress": True, "fleet_name": "lab"}
    config.PREFERENCES_PATH.write_text(json.dumps(newer))
    preferences = config.load_preferences()
    assert (preferences.health_window, preferences.auto_compress) == (config.HealthWindow.EPISODE, True)

    config.update_preferences(change=lambda preferences: preferences.model_copy(update={"strict_start": False}))
    assert json.loads(config.PREFERENCES_PATH.read_text()) == newer | {
        "saved_by": config.SAVED_BY,
        "strict_start": False,
    }
    config.update_preferences(
        change=lambda preferences: preferences.model_copy(update={"health_window": config.HealthWindow.LAST_60_S})
    )
    assert json.loads(config.PREFERENCES_PATH.read_text())["health_window"] == "60s"
    assert json.loads(config.REPLACED_PREFERENCES_PATH.read_text()) == {"health_window": "5m"}, "never just lost"


def changed_preferences() -> config.Preferences:
    """Preferences with each thing an operator chooses chosen, every value one a default is unlikely ever to become: a
    driver and its options, who drives and DAgger with a policy, where episodes go, the features an export to LeRobot
    was last given and the session pinned, the setup guide's progress, the Quest's configuration, its axis locks, an arm
    floating once let go, and a button that stops an episode as a failure among it, and the keyboard's each edited, the
    force feedback turned on, the motor protection's levels changed, the robot's start, the activation guard turned off
    with its limits changed, a collision rule and
    a keep-out box's, a slower gain slew, a tuning profile, its presets each holding an arm tuned apart, a shipped
    profile deleted, an annotation, the compression settings, the live view and its port, the alpha features, a glove's
    calibration, the 3D view's overlays, coordinate frames and camera views, the cameras kept to the box, the restart of
    a camera at USB 2 before it opens and the rebind of a dead USB controller turned off, the health window, the shares
    of frames lost the header and an episode are held to, and the sim's scene. A version 5 file holds the first of
    those, up to the annotation, but for the arms tuned apart."""
    quest_config = anvil.apps.QuestConfig.shipped(family="openyam")
    quest_config.position_scale = 1.7
    quest_config.axis_lock = ["world:z", "gripper:z"]
    quest_config.float_released = True
    quest_config.bind(button="right_a", action=anvil.apps.QuestAction.toggle_axis_lock(arms="left"))
    quest_config.bind(button="right_b", action=anvil.apps.QuestAction.record_stop(outcome="failure"))
    keyboard_config = anvil.apps.KeyboardConfig()
    keyboard_config.speed_mps = 0.17
    shipped_quest = json.loads(anvil.apps.QuestConfig.shipped(family="openyam").to_json())
    shipped_keyboard = json.loads(anvil.apps.KeyboardConfig().to_json())
    return config.Preferences(
        driver="quest",
        options={"arm": "left"},
        drives=config.Drives.BOTH,
        dagger=True,
        episodes_root=Path("/data/anvil-episodes"),
        lerobot_features=[
            config.VectorFeature(
                kind="vector",
                key="observation.state",
                sources=[
                    config.JointsSource(kind="measured_joints"),
                    config.FieldsSource(kind="fields", topic="/wrist/ft", paths=["force.x"], max_age_ns=50_000_000),
                ],
            ),
            config.VideoFeature(kind="video", key="observation.images.hand", camera="wrist"),
        ],
        pinned_session="picks",
        setup_guide=config.SetupGuide(completed=["arms", "cameras"]),
        quest_configs={
            "openyam": config.differences(shipped=shipped_quest, kept=json.loads(quest_config.to_json())),
        },
        keyboard_config=config.differences(shipped=shipped_keyboard, kept=json.loads(keyboard_config.to_json())),
        force_feedback={"enabled": True},
        motor_protection={
            "temperature": {"levels": [{"below_cutoff_c": 12.5, "action": "disable"}], "clear_c": 7.5},
            "torque": {"levels": [{"share": 0.45, "for_s": 1.5, "action": "park"}], "clear_share": 0.1},
        },
        strict_start=False,
        activation_guard=config.ActivationGuardSetting(on=False, max_deg=12.5, window_s=4.5),
        self_collision=config.CollisionRule(action=config.CollisionAction.WARN, margin_m=0.03),
        keep_out_rules={
            "table": config.CollisionRule(
                action=config.CollisionAction.WARN, margin_m=0.025, color="#aa3300", group="bench"
            )
        },
        gain_slew_s=2.5,
        tuning=config.TuningStore(
            profiles=[config.TuningProfile(id=2, name="soft", controller="joint", arm_preset=1, gripper_preset=3)],
            arm_presets=[
                config.ArmPreset(
                    id=1,
                    name="soft",
                    controller="joint",
                    arms=[
                        config.ArmKindGains(
                            variant="openyam/v2", role="follower", joints=[config.Gains(kp=20.0, kd=1.0)] * 6
                        ),
                        config.ArmKindGains(
                            variant="openyam/v2",
                            role="follower",
                            arm="right",
                            joints=[config.Gains(kp=10.0, kd=1.0)] * 6,
                        ),
                    ],
                )
            ],
            gripper_presets=[
                config.GripperPreset(
                    id=3,
                    name="gentle",
                    gripper="anvil-gripper/v1",
                    kp=0.1,
                    kd=0.05,
                    assist={"max_torque_nm": 0.5},
                    arms={"right": config.GripperSettings(kp=0.1, kd=0.05, assist={"max_torque_nm": 0.8})},
                )
            ],
            next_id=4,
            active={"joint": 2},
            shipped_deleted=[4143919538],
        ),
        annotation_presets=config.AnnotationPresets(
            presets=[config.AnnotationPreset(id=1, key="phase", value="grasp")], next_id=2
        ),
        auto_compress=True,
        compression={"crf": 18, "preset": "slow", "keyframe_interval_s": 0.5},
        foxglove_live=True,
        foxglove_live_port=9123,
        collision_avoidance=True,
        udcap_gloves=True,
        glove_calibrations={"left": config.GloveCalibration(flat=[0.1] * 12, bent=[0.9] * 12)},
        view_reach_envelope=True,
        view_tint=config.Tint.TEMPERATURE,
        view_frustums={"head": False},
        view_frames=config.ViewFrames(
            preset=config.FramePreset.CUSTOM, custom=["left_tcp", "world"], names=True, name_size_px=14
        ),
        cameras_on_box_only=True,
        restart_usb2_cameras=False,
        recover_usb_controllers=False,
        health_window=config.HealthWindow.LAST_10_S,
        health_lost_pct=12.5,
        episode_lost_pct=7.5,
        sim_scene="fruit_bowl",
    )


def _saved_files() -> list[Path]:
    return sorted(SAVED.iterdir())


def test_every_preferences_file_a_release_saved_reads_as_it_was_saved() -> None:
    """Version 5 saved every field, defaults included, which read as not set, so a default changed since reaches
    them."""
    config.PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    for saved in _saved_files():
        config.PREFERENCES_PATH.write_text(saved.read_text())
        preferences = config.load_preferences()
        assert (preferences.driver, preferences.auto_compress, preferences.health_window) == (
            "quest",
            True,
            config.HealthWindow.LAST_10_S,
        ), saved.name
        assert preferences.setup_guide.completed == ["arms", "cameras"]
        assert preferences.keep_out_rules["table"].action == config.CollisionAction.WARN
        assert preferences.annotation_presets.presets[0].value == "grasp"
        assert preferences.tuning.profiles[0].name == "soft"
        assert preferences.tuning.arm_presets[0].arms[0].joints[0].kp == pytest.approx(20.0)
        config.update_preferences(change=lambda preferences: preferences)
        resaved = json.loads(config.PREFERENCES_PATH.read_text())
        assert {"view_target_ghost", "port", "sim"}.isdisjoint(resaved), f"{saved.name}'s defaults stayed"


def test_a_warning_rule_holds_the_warning_margin_unless_it_states_its_own() -> None:
    """A rule's margin defaults by its action, which pydantic cannot leave out on a save: a warning rule saved at the
    stop's margin would come back at the warning one."""
    config.PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    stated = {"self_collision": {"action": "warn"}, "keep_out_rules": {"table": {"action": "warn", "margin_m": 0.002}}}
    config.PREFERENCES_PATH.write_text(json.dumps({"version": config.PREFERENCES_VERSION, **stated}))
    preferences = config.load_preferences()
    assert preferences.self_collision.margin_m == config.DEFAULT_WARN_MARGIN_M
    assert preferences.keep_out_rules["table"].margin_m == pytest.approx(0.002)
    config.update_preferences(change=lambda preferences: preferences)
    assert _shape(text=config.PREFERENCES_PATH.read_text()) == {"version": config.PREFERENCES_VERSION, **stated}


def test_a_quest_button_that_carried_its_axis_lock_reads_as_the_arms_lock() -> None:
    """Version 1 kept the lock on the button; version 2 keeps it as the arm's, so it survives the button rebound."""
    config.PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    bindings = {"right_a": "toggle_axis_lock:right:world:x"}
    config.PREFERENCES_PATH.write_text(json.dumps({"version": 1, "quest_configs": {"openyam": {"bindings": bindings}}}))
    kept = config.load_preferences().quest_configs["openyam"]
    assert (kept["bindings"]["right_a"], kept["axis_lock"]) == ("toggle_axis_lock:right", ["gripper:z", "world:x"])


def test_a_quest_pivot_kept_past_the_wrist_reads_as_the_bound_on_its_side() -> None:
    """Version 3 refuses a pivot further than `PIVOT_MAX_M` out, which would cost one kept before its configuration."""
    config.PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    kept = {"openarm": {"pivot_m": 1e200, "position_scale": 1.7}, "openyam": {"pivot_m": -0.11}}
    config.PREFERENCES_PATH.write_text(json.dumps({"version": 2, "quest_configs": kept}))
    read = config.load_preferences().quest_configs
    assert read == {"openarm": {"pivot_m": config.PIVOT_MAX_M, "position_scale": 1.7}, "openyam": {"pivot_m": -0.11}}


def test_a_quest_protection_or_driver_value_a_check_now_refuses_reads_as_the_shipped_one() -> None:
    """Version 3 checks both closer: each refused field is dropped, and the others kept beside them still read."""
    config.PREFERENCES_PATH.parent.mkdir(parents=True, exist_ok=True)
    haptics = json.loads(anvil.apps.QuestConfig.shipped(family="openyam").to_json())["haptics"]
    haptics["recording_start"]["left"] |= {"duration_ns": 10**12, "count": 10**6}
    quest = {"position_scale": 1.7, "haptics": haptics, "grip_open_m": -1.0}
    never_cool = {"levels": [{"below_cutoff_c": 1e9, "action": "park"}]}
    protection = {"temperature": never_cool, "torque": {"clear_share": 0.1}}
    options = {"command_hz": 1.0, "motion_frame": "world"}
    saved = {"version": 2, "quest_configs": {"openyam": quest}, "motor_protection": protection, "options": options}
    config.PREFERENCES_PATH.write_text(json.dumps(saved))
    preferences = config.load_preferences()
    assert preferences.quest_configs == {"openyam": {"position_scale": 1.7}}
    assert preferences.motor_protection == {"torque": {"clear_share": 0.1}}
    assert preferences.options == {"motion_frame": "world"}


def _shape(text: str) -> dict[str, object]:
    """A preferences file's fields but the release that saved it, which is no part of its shape, and with its paths'
    separators as Linux saves them: the only backslashes Windows saves there are its separators."""
    fields = json.loads(text.replace("\\\\", "/"))
    return {name: value for name, value in fields.items() if name != config.SAVED_BY_KEY}


def test_the_newest_preferences_file_is_what_this_release_saves() -> None:
    newest = _saved_files()[-1]
    config.PREFERENCES_PATH.unlink(missing_ok=True)
    config.update_preferences(change=lambda _: changed_preferences())
    saved = config.PREFERENCES_PATH.read_text()
    if _shape(text=saved) != _shape(text=newest.read_text()):
        follows = Path(tempfile.gettempdir()) / "anvil-saved-preferences.json"
        follows.write_text(saved)
        message = (
            f"what the preferences save is no longer tests/saved/{newest.name}. If that is meant, keep {newest.name} "
            f"and add {follows} to tests/saved as the next file; and if a file a release saved would no longer read as "
            "it meant, add the step that reads it"
        )
        raise AssertionError(message)
    assert config.load_preferences() == changed_preferences(), "it changed through the file"
