"""Where the saved workcell's units stand and which fingers its grippers carry, changed from the page, and the robot as
it stands exported as a URDF with its meshes, for a program off the box."""

import io
import zipfile

import anvil.recorder
import anvil.workcell

from .models import ApiError, ArmFingers, MountChange, NearestPair, PlacedMount, Placement, PlacementChange

# What the exported zip's top directory and the URDF in it are called.
EXPORT_DIR = "anvil-workcell"
EXPORT_URDF = "robot.urdf"


def placement(workcell: anvil.workcell.WorkcellConfig) -> Placement:
    """Each mount of `workcell` with the joint the page drags it by, each arm's fingers and the sets it could carry,
    and the nearest two links that may not touch with every joint at zero, the pose the URDF draws."""
    robot_config = workcell.robot
    joints = robot_config.mount_joints()
    nearest = anvil.workcell.Clearance(robot=robot_config).nearest(q=[0.0] * robot_config.num_actuators)
    return Placement(
        mounts=[
            PlacedMount(
                prefix=mount.prefix,
                xyz_m=mount.xyz_m,
                yaw_rad=mount.yaw_rad,
                roll_rad=mount.roll_rad,
                pitch_rad=mount.pitch_rad,
                joint=joint,
            )
            for mount, joint in zip(robot_config.mounts, joints, strict=True)
        ],
        fingers=[
            _fingers(arm=arm)
            for arm in robot_config.arms
            if isinstance(arm.description.gripper, anvil.workcell.Gripper)
        ],
        nearest_pair=None
        if nearest is None
        else NearestPair(link_a=nearest.link_a, link_b=nearest.link_b, distance_m=nearest.distance_m),
    )


def _moved(mount: anvil.workcell.Mount, change: MountChange) -> anvil.workcell.Mount:
    """`mount` with what `change` states of it, the rest as it was."""
    return anvil.workcell.Mount(
        prefix=mount.prefix,
        xyz_m=mount.xyz_m if change.xyz_m is None else change.xyz_m,
        yaw_rad=mount.yaw_rad if change.yaw_rad is None else change.yaw_rad,
        roll_rad=mount.roll_rad if change.roll_rad is None else change.roll_rad,
        pitch_rad=mount.pitch_rad if change.pitch_rad is None else change.pitch_rad,
    )


def placed(workcell: anvil.workcell.WorkcellConfig, change: PlacementChange) -> anvil.workcell.WorkcellConfig:
    """`workcell` with each mount `change` names moved and each arm it names carrying the finger set it names; a 422
    naming what it has for a mount or an arm it has none of, or a set the arm's gripper does not take."""
    robot_config = workcell.robot
    moved = {mount.prefix: mount for mount in change.mounts}
    unknown = moved.keys() - {mount.prefix for mount in robot_config.mounts}
    if unknown:
        prefixes = ", ".join(repr(mount.prefix) for mount in robot_config.mounts) or "none"
        message = f"the workcell has no mount {', '.join(map(repr, sorted(unknown)))}; its mounts are {prefixes}"
        raise ApiError(status_code=422, code="refused", message=message)
    robot_config.mounts = [
        mount if mount.prefix not in moved else _moved(mount=mount, change=moved[mount.prefix])
        for mount in robot_config.mounts
    ]
    for arm_name, set_name in change.fingers.items():
        arm = robot_config.arm(name=arm_name)
        if arm is None:
            names = ", ".join(arm.name for arm in robot_config.arms)
            raise ApiError(status_code=422, code="refused", message=f"no arm {arm_name}; the arms are {names}")
        gripper = arm.description.gripper
        if isinstance(gripper, anvil.workcell.ExternalGripper):
            message = f"{arm_name} carries an external gripper, which takes no finger set"
            raise ApiError(status_code=422, code="refused", message=message)
        name = _gripper_name(gripper=gripper)
        sets = {finger_set.name: finger_set for finger_set in anvil.workcell.shipped_finger_sets(gripper=name)}
        if set_name not in sets:
            offered = ", ".join(sets) or "none, its fingers are its own"
            message = f"{arm_name}'s {name} takes no finger set {set_name}; its sets are {offered}"
            raise ApiError(status_code=422, code="refused", message=message)
        gripper.fingers = sets[set_name]
    return workcell


def exported(workcell: anvil.workcell.WorkcellConfig) -> bytes:
    """The robot as it stands as a zip: its composed URDF, and beside it every mesh it names at the path it names it
    by, one a gripper names by its absolute path at that path made relative, so the directory loads as it is in another
    program."""
    robot_config = workcell.robot
    urdf = robot_config.composed_urdf()
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, mode="w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for filename in robot_config.mesh_files():
            relative = filename.lstrip("/")
            urdf = urdf.replace(f'filename="{filename}"', f'filename="{relative}"')
            zipped.writestr(f"{EXPORT_DIR}/{relative}", anvil.recorder.mesh(filename=filename))
        zipped.writestr(f"{EXPORT_DIR}/{EXPORT_URDF}", urdf)
    return archive.getvalue()


def _fingers(arm: anvil.workcell.ArmConfig) -> ArmFingers:
    gripper = arm.description.gripper
    name = _gripper_name(gripper=gripper)
    return ArmFingers(
        arm=arm.name,
        gripper=name,
        fingers=gripper.fingers.name if gripper.fingers else None,
        sets=[finger_set.name for finger_set in anvil.workcell.shipped_finger_sets(gripper=name)],
    )


def _gripper_name(gripper: anvil.workcell.Gripper) -> str:
    """The name a shipped gripper is known by, `family/vN`, e.g. `anvil-gripper/v1`."""
    return f"{gripper.family}/v{gripper.version}"
