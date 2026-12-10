"""Moving the saved workcell's unit and swapping its fingers from the page, the robot exported as it then stands, and an
end effector of the customer's own uploaded from the page."""

import io
import itertools
import re
import struct
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

PLACEMENT = "/api/v1/workcell/placement"
MESHES = "/api/v1/workcell/urdf/files/"
END_EFFECTORS = "/api/v1/workcell/end-effectors"


def test_moving_and_tilting_a_unit_and_swapping_fingers_is_saved_into_the_urdf_and_the_export_carries_every_mesh(
    client: TestClient,
) -> None:
    before = client.get(PLACEMENT).json()
    [mount] = before["mounts"]
    [arm] = before["fingers"]
    assert arm["fingers"] in arm["sets"], arm
    other = next(name for name in arm["sets"] if name != arm["fingers"])
    moved = {"prefix": mount["prefix"], "xyz_m": [0.1, -0.2, 1.0], "yaw_rad": 1.5, "roll_rad": 3.0, "pitch_rad": 0.0}
    after = client.patch(PLACEMENT, json={"mounts": [moved], "fingers": {arm["arm"]: other}}).json()
    assert after["mounts"][0] == {**moved, "joint": mount["joint"]}
    assert after["fingers"][0]["fingers"] == other
    turned = client.patch(PLACEMENT, json={"mounts": [{"prefix": mount["prefix"], "yaw_rad": 1.5}]}).json()
    assert turned["mounts"][0] == after["mounts"][0], "what a mount change leaves out stays"

    urdf = client.get("/api/v1/workcell/urdf").text
    assert re.search(rf'<joint name="{mount["joint"]}" type="fixed">\s*<origin xyz="0.1 -0.2 1" rpy="3 0 1.5"', urdf)
    assert f"/fingers/{other}/" in urdf

    refused = client.patch(PLACEMENT, json={"fingers": {arm["arm"]: "nothing"}})
    assert refused.status_code == 422
    assert other in refused.json()["message"]

    exported = client.get("/api/v1/workcell/export")
    assert exported.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(exported.content)) as zipped:
        names = set(zipped.namelist())
        assert zipped.read("anvil-workcell/robot.urdf").decode() == urdf
    named = {f"anvil-workcell/{filename}" for filename in re.findall(r'filename="([^"]+)"', urdf)}
    assert named == names - {"anvil-workcell/robot.urdf"}


def test_end_effectors_uploaded_are_named_for_their_file_and_the_one_saved_has_its_meshes_served_and_stays(
    client: TestClient,
) -> None:
    template = client.get(END_EFFECTORS + "/template")
    with zipfile.ZipFile(io.BytesIO(template.content)) as zipped:
        folder = [(name, zipped.read(name)) for name in zipped.namelist()]
    # As a browser uploads a folder: each file by its path in it.
    uploaded = client.post(END_EFFECTORS, files=[("files", (name, data)) for name, data in folder])
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["name"] == "my-gripper"
    assert uploaded.json()["camera_links"] == ["wrist_cam"]
    gripper = uploaded.json()["imported"]["gripper"]
    assert gripper["family"] == "my-gripper"
    again = client.post(END_EFFECTORS, files=[("files", ("my-gripper.zip", template.content))]).json()
    assert again["name"] == "my-gripper-2", "a name taken is numbered, not replaced"
    unfit = client.post(
        END_EFFECTORS, files=[("files", (name, data)) for name, data in folder if "meshes/" not in name]
    )
    assert unfit.status_code == 422
    assert unfit.json()["message"].startswith("my-gripper: the URDF names the mesh"), (
        "by its folder, not the box's path"
    )

    workcell = client.get("/api/v1/workcell").json()
    [arm] = workcell["robot"]["arms"]
    arm["description"]["gripper"] = gripper
    client.put("/api/v1/workcell", json=workcell).raise_for_status()
    listed = {one["name"]: one["in_use"] for one in client.get(END_EFFECTORS).json()}
    assert listed == {"my-gripper": True, "my-gripper-2": False}
    assert client.delete(END_EFFECTORS + "/my-gripper").status_code == 409, "the saved robot's meshes are in it"
    downloaded = client.get(END_EFFECTORS + "/my-gripper-2/download")
    with zipfile.ZipFile(io.BytesIO(downloaded.content)) as zipped:
        assert sorted(zipped.namelist()) == sorted(name.replace("my-gripper/", "my-gripper-2/") for name, _ in folder)
    assert client.delete(END_EFFECTORS + "/my-gripper-2").status_code == 204
    assert [one["name"] for one in client.get(END_EFFECTORS).json()] == ["my-gripper"]

    urdf = client.get("/api/v1/workcell/urdf").text
    mesh = next(name for name in re.findall(r'filename="([^"]+)"', urdf) if name.startswith("/"))
    served = client.get(MESHES + mesh)
    assert served.status_code == 200
    assert served.content == Path(mesh).read_bytes()
    assert client.get(MESHES + str(Path(mesh).parents[1] / "gripper.urdf")).status_code == 404


def test_a_generic_urdf_is_taken_as_uploaded_and_a_form_settles_what_it_cannot_say(client: TestClient) -> None:
    # What a customer has is a URDF written for no Anvil arm; the upload is theirs to settle from a form, not to edit.
    jaw = struct.pack("<80xI", 4) + b"".join(
        struct.pack("<12x9fH", *(value for corner in corners for value in corner), 0)
        for corners in itertools.combinations([(0, 0, 0), (0.01, 0, 0), (0, 0.01, 0), (0, 0, 0.05)], 3)
    )
    claw = b"""<robot name="claw">
      <link name="base"><visual><geometry><box size="0.04 0.06 0.05"/></geometry></visual></link>
      <link name="jaw"><visual><geometry><mesh filename="package://claw_description/meshes/jaw.stl"/></geometry></visual></link>
      <joint name="jaw_hinge" type="revolute">
        <parent link="base"/><child link="jaw"/><axis xyz="1 0 0"/><limit lower="0" upper="0.8"/>
      </joint>
    </robot>"""
    # Past what a JSON body may hold: an end effector's meshes are files, and often big ones.
    files = [("claw/claw.urdf", claw), ("claw/meshes/jaw.stl", jaw), ("claw/notes.bin", bytes(5 * 2**20))]
    uploaded = client.post(
        END_EFFECTORS, params={"on_our_motor": True}, files=[("files", (name, data)) for name, data in files]
    )
    assert uploaded.status_code == 200, uploaded.text
    assert "state the opening" in uploaded.json()["wants"], "a hinge does not say how wide the jaws open"
    assert "external" in uploaded.json()["imported"]["gripper"], "kept as their code would drive it until settled"

    settings = {"external": False, "opening_m": 0.06, "mount": {"xyz_m": [0, 0, 0.01], "rpy_deg": [0, 0, 90]}}
    settled = client.put(END_EFFECTORS + "/claw/settings", json=settings)
    assert settled.status_code == 200, settled.text
    imported = settled.json()["imported"]
    assert (imported["gripper"]["family"], imported["gripper"]["urdf_joint"]) == ("claw", "jaw_hinge")
    assert imported["stated"]["mount"] == settings["mount"]
    assert "mass_estimated" in [assumption["kind"] for assumption in imported["assumptions"]]
    refused = client.put(END_EFFECTORS + "/claw/settings", json={**settings, "urdf_joint": "thumb"})
    assert refused.status_code == 422
    assert "thumb" in refused.json()["message"]

    # Drawn on the robot before anything is saved, its mesh served from the upload's folder.
    workcell = client.get("/api/v1/workcell").json()
    [arm] = workcell["robot"]["arms"]
    arm["description"]["gripper"] = imported["gripper"]
    drawn = client.post("/api/v1/workcell/drawn", json=workcell["robot"])
    assert drawn.status_code == 200, drawn.text
    assert "jaw_hinge" in [joint["name"] for joint in drawn.json()["joints"]]
    mesh = next(name for name in re.findall(r'filename="([^"]+)"', drawn.json()["urdf"]) if name.endswith("jaw.stl"))
    assert client.get(MESHES + mesh).content == jaw


def test_an_external_gripper_uploaded_is_drawn_by_the_joints_its_code_reports(client: TestClient) -> None:
    template = client.get(END_EFFECTORS + "/template")
    with zipfile.ZipFile(io.BytesIO(template.content)) as zipped:
        folder = [(name, zipped.read(name)) for name in zipped.namelist()]
    external = b"schema_version: 1\nexternal: true\nexcluded_pairs:\n  - [left_finger, right_finger]\n"
    files = [(name, external if name.endswith("gripper.yaml") else data) for name, data in folder]
    uploaded = client.post(END_EFFECTORS, files=[("files", (name, data)) for name, data in files])
    assert uploaded.status_code == 200, uploaded.text
    gripper = uploaded.json()["imported"]["gripper"]
    assert gripper["external"]["can_ids"] == []

    workcell = client.get("/api/v1/workcell").json()
    [arm] = workcell["robot"]["arms"]
    arm["description"]["gripper"] = {"external": {**gripper["external"], "can_ids": [0x30]}}
    client.put("/api/v1/workcell", json=workcell).raise_for_status()
    external = {joint["name"]: joint["external"] for joint in client.get("/api/v1/workcell/urdf/joints").json()}
    assert (external["finger_joint1"], external["finger_joint2"]) == (0, 0), "a mimic follows the joint it mimics"
    assert client.put("/api/v1/robot/external/commanded", json={"q": {"finger_joint1": 0.02}}).status_code == 409
