"""End effectors of the customer's own, from the page: a folder holding any URDF of one and its meshes, uploaded as it
is or zipped, kept where a workcell carrying it reads its meshes from and named for what was uploaded; what a URDF
cannot say settled afterwards from a form; and the ones uploaded listed, downloaded and removed."""

import io
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

import anvil
import anvil.workcell

from . import config
from .models import ApiError, UploadedEndEffector

# What the Anvil gripper's folder, and the zip holding it, are called as a starting point.
TEMPLATE_DIR = "my-gripper"
# What an upload states of its end effector beyond the URDF, if it carries one.
SETTINGS = "gripper.yaml"
# The folder a zip made on a Mac carries beside the one zipped, holding nothing of it.
MAC_METADATA = "__MACOSX"
# What of an uploaded file's name may not name its folder, and the name for one with nothing left.
UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
FALLBACK_NAME = "end-effector"
# The meshes a URDF here draws, which are all of an uploaded folder a page is served.
MESH_SUFFIXES = (".stl", ".obj")


def template() -> bytes:
    """A zip of `anvil.workcell.Gripper.write_template`'s folder, the Anvil gripper's, under `TEMPLATE_DIR`."""
    archive = io.BytesIO()
    with (
        tempfile.TemporaryDirectory() as scratch,
        zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as zipped,
    ):
        root = Path(scratch)
        anvil.workcell.Gripper.write_template(path=root)
        for path in sorted(root.rglob("*")):
            if path.is_file():
                zipped.write(path, arcname=f"{TEMPLATE_DIR}/{path.relative_to(root).as_posix()}")
    return archive.getvalue()


def install(files: list[tuple[str, bytes]], on_our_motor: bool) -> UploadedEndEffector:
    """Keeps the end effector `files` hold, each by its path in the upload, or one zip of them, in a folder of its own
    under `config.END_EFFECTORS_DIR`, named for the zip or the folder uploaded, `-2`, `-3` and on after a name already
    taken; the end effector as read from there. An upload stating nothing of who drives it is taken as `on_our_motor`
    says: on our gripper motor, or driven by the customer's code. One that cannot be read on our motor yet, its opening
    or the joint the motor turns not to be told from the URDF, is kept as the customer's code would drive it, `wants`
    saying what to settle. A 422 says what is wrong with the upload."""
    zipped = _is_zip(files=files)
    entries = [(_inside(name=name), data) for name, data in _unzipped(files=files)]
    entries = [(path, data) for path, data in entries if _kept(path=path)]
    if not entries:
        message = (
            "the upload holds no files; upload the folder holding the end effector's URDF and meshes, or a zip of it"
        )
        raise ApiError(status_code=422, code="refused", message=message)
    top = _shared_folder(paths=[path for path, _ in entries])
    label = top.name or "the upload"
    config.END_EFFECTORS_DIR.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=config.END_EFFECTORS_DIR, prefix=".upload-"))
    try:
        for path, data in entries:
            written = staging / path.relative_to(top)
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_bytes(data)
        wants = None
        try:
            if (staging / SETTINGS).is_file() or not on_our_motor:
                anvil.workcell.import_gripper(path=staging)
            else:
                wants = _settle_on_our_motor(folder=staging)
        except anvil.InvalidArgumentError as error:
            raise _refused(error=error, folder=staging, label=label) from error
        name = _free_name(wanted=PurePosixPath(files[0][0]).stem if zipped else top.name)
        staging.rename(config.END_EFFECTORS_DIR / name)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    uploaded = _uploaded(folder=config.END_EFFECTORS_DIR / name, meshes=set())
    return uploaded.model_copy(update={"wants": wants})


def configure(name: str, settings: dict[str, Any]) -> UploadedEndEffector:
    """Saves `settings`, what its URDF cannot say, for the end effector uploaded as `name`, and gives it as it then
    reads; a 404 for no such end effector, a 422 for settings its URDF cannot be read with, which change nothing."""
    folder = _folder(name=name)
    try:
        anvil.workcell.configure_gripper(path=folder, settings=json.dumps(settings))
    except anvil.InvalidArgumentError as error:
        raise _refused(error=error, folder=folder, label=name) from error
    return _uploaded(folder=folder, meshes=set())


def uploaded(workcell: anvil.workcell.WorkcellConfig | None) -> list[UploadedEndEffector]:
    """Every end effector uploaded, by name, each in use where `workcell`, the saved one, carries it."""
    meshes = set() if workcell is None else set(workcell.robot.mesh_files())
    return [_uploaded(folder=folder, meshes=meshes) for folder in _folders()]


def archive(name: str) -> bytes:
    """A zip of the folder of the end effector uploaded as `name`, under that name, as uploading it again takes it; a
    404 for no such end effector."""
    folder = _folder(name=name)
    archived = io.BytesIO()
    with zipfile.ZipFile(archived, mode="w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for path in sorted(folder.rglob("*")):
            if path.is_file():
                zipped.write(path, arcname=f"{name}/{path.relative_to(folder).as_posix()}")
    return archived.getvalue()


def remove(name: str, workcell: anvil.workcell.WorkcellConfig | None) -> None:
    """Removes the end effector uploaded as `name`; a 404 for no such end effector, a 409 for the one `workcell`, the
    saved one, carries, whose meshes it would take away."""
    folder = _folder(name=name)
    if workcell is not None and _carries(folder=folder, meshes=set(workcell.robot.mesh_files())):
        message = f"{name} is the end effector the saved workcell carries; choose another and save first"
        raise ApiError(status_code=409, code="in_use", message=message)
    shutil.rmtree(folder)


def holds_mesh(filename: str) -> bool:
    """Whether `filename`, an absolute path, is a mesh in an uploaded end effector's folder: what a page drawing one
    not saved yet may be served."""
    path = Path(filename).resolve()
    return path.suffix.lower() in MESH_SUFFIXES and any(path.is_relative_to(folder) for folder in _folders())


def _settle_on_our_motor(folder: Path) -> str | None:
    """Settles the end effector in `folder`, which states nothing of who drives it, as one on our gripper motor. Where
    its URDF does not say enough for that, it is left as the customer's code would drive it, and why is given, for a
    form to ask."""
    try:
        anvil.workcell.configure_gripper(path=folder, settings=json.dumps({"external": False}))
    except anvil.InvalidArgumentError as error:
        anvil.workcell.import_gripper(path=folder)
        return _said(error=error, folder=folder, label="")
    return None


def _said(error: anvil.InvalidArgumentError, folder: Path, label: str) -> str:
    """What `error` says of the end effector in `folder`, naming the folder as `label` rather than by where the box
    keeps it."""
    said = str(error).replace(str(folder.resolve()), label)
    return said.removeprefix(": ")


def _refused(error: anvil.InvalidArgumentError, folder: Path, label: str) -> ApiError:
    return ApiError(status_code=422, code="refused", message=_said(error=error, folder=folder, label=label))


def _folder(name: str) -> Path:
    """The folder of the end effector uploaded as `name`; a 404 for a name that is none, `..` and the like included."""
    folders = (path for path in _folders() if path.name == name)
    found = next(folders, None)
    if found is None:
        message = f"no end effector was uploaded as {name!r}"
        raise ApiError(status_code=404, code="not_found", message=message)
    return found


def _folders() -> list[Path]:
    """Each uploaded end effector's folder, by name; none before the first upload."""
    if not config.END_EFFECTORS_DIR.is_dir():
        return []
    folders = config.END_EFFECTORS_DIR.iterdir()
    return sorted(path.resolve() for path in folders if path.is_dir() and not path.name.startswith("."))


def _uploaded(folder: Path, meshes: set[str]) -> UploadedEndEffector:
    """The end effector in `folder`, or why it does not read, and whether any of `meshes` is in it."""
    in_use = _carries(folder=folder, meshes=meshes)
    try:
        imported = anvil.workcell.import_gripper(path=folder)
    except anvil.InvalidArgumentError as error:
        message = _said(error=error, folder=folder, label=folder.name)
        return UploadedEndEffector(
            name=folder.name, imported=None, camera_links=[], error=message, wants=None, in_use=in_use
        )
    return UploadedEndEffector(
        name=folder.name,
        imported=json.loads(imported.to_json()),
        camera_links=imported.gripper.camera_links,
        error=None,
        wants=None,
        in_use=in_use,
    )


def _carries(folder: Path, meshes: set[str]) -> bool:
    """Whether any of `meshes`, a robot's, is in `folder`, which removing it would take away."""
    inside = str(folder.resolve()) + "/"
    return any(mesh.startswith(inside) for mesh in meshes)


def _free_name(wanted: str) -> str:
    """`wanted` as a folder name, its other characters made `-`, or with `-2`, `-3` and on where one is taken."""
    base = UNSAFE.sub("-", wanted).strip("-.") or FALLBACK_NAME
    name, number = base, 1
    while (config.END_EFFECTORS_DIR / name).exists():
        number += 1
        name = f"{base}-{number}"
    return name


def _kept(path: PurePosixPath) -> bool:
    """Whether a file of an upload is the end effector's: not a Mac's metadata, nor anything hidden."""
    return MAC_METADATA not in path.parts and not any(part.startswith(".") for part in path.parts)


def _shared_folder(paths: list[PurePosixPath]) -> PurePosixPath:
    """The one folder every one of `paths` is in, which a browser's folder upload and most zips put theirs under; the
    upload's root where they share none."""
    firsts = {path.parts[0] for path in paths if len(path.parts) > 1}
    alone = any(len(path.parts) == 1 for path in paths)
    return PurePosixPath(firsts.pop()) if len(firsts) == 1 and not alone else PurePosixPath()


def _is_zip(files: list[tuple[str, bytes]]) -> bool:
    """Whether `files` is one zip, rather than a folder's files."""
    return len(files) == 1 and files[0][0].lower().endswith(".zip")


def _unzipped(files: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """`files`, or the files in it where it is one zip."""
    if not _is_zip(files=files):
        return files
    name, data = files[0]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zipped:
            return [(info.filename, zipped.read(info)) for info in zipped.infolist() if not info.is_dir()]
    except zipfile.BadZipFile as error:
        message = f"{name} is not a zip file this can open: {error}"
        raise ApiError(status_code=422, code="refused", message=message) from error


def _inside(name: str) -> PurePosixPath:
    """The path `name` gives a file of the upload; a 422 for one that would land outside the folder."""
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or not path.parts:
        message = f"{name!r} is not a path inside the uploaded folder"
        raise ApiError(status_code=422, code="refused", message=message)
    return path
