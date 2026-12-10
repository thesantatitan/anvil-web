"""The limits Settings > Safety shows and sets: each chain joint's travel and top speed, which its arm's description
fixes, and the arm's speed limits, which the workcell saves and every controller holds the arm to, whatever its own
tuning says."""

import anvil
import anvil.workcell

from .models import ApiError, ArmMotionLimits, JointMotionLimits, MotionLimits, SpeedLimitsChange


def limits(workcell: anvil.workcell.WorkcellConfig) -> MotionLimits:
    """Each arm of `workcell`'s limits, in its order."""
    return MotionLimits(arms=[_arm_limits(arm=arm) for arm in workcell.robot.arms])


def _arm_limits(arm: anvil.workcell.ArmConfig) -> ArmMotionLimits:
    description = arm.description
    held = description.speed_limits
    shipped = _shipped_limits(description=description)
    joints = [
        JointMotionLimits(
            name=joint.name,
            min_deg=joint.limits_deg[0],
            max_deg=joint.limits_deg[1],
            max_dps=held.max_dps[index],
            default_max_dps=None if shipped is None else shipped.max_dps[index],
            top_dps=joint.max_dps,
        )
        for index, joint in enumerate(description.joints)
    ]
    return ArmMotionLimits(
        arm=arm.name,
        variant=description.variant,
        role=arm.role,
        joints=joints,
        tcp_max_mps=held.tcp_max_mps,
        default_tcp_max_mps=None if shipped is None else shipped.tcp_max_mps,
    )


def _shipped_limits(description: anvil.workcell.ArmDescription) -> anvil.workcell.ArmSpeedLimits | None:
    """The speed limits `description`'s variant ships with; none for an arm Anvil ships no description of, or one of
    another number of joints, which has no defaults to show."""
    try:
        shipped = anvil.workcell.ArmDescription.shipped(variant=description.variant)
    except anvil.InvalidArgumentError:
        return None
    if len(shipped.joints) != len(description.joints):
        return None
    return shipped.speed_limits


def limited(workcell: anvil.workcell.WorkcellConfig, change: SpeedLimitsChange) -> anvil.workcell.WorkcellConfig:
    """`workcell` moving its arms no faster than `change` says. Refused for a change that is not one entry per arm and
    one speed per chain joint, or that the SDK refuses, such as a speed past a joint's top speed."""
    arms = workcell.robot.arms
    if len(change.arms) != len(arms):
        message = f"the limits have {len(change.arms)} entries and the robot {len(arms)} arms; give one per arm"
        raise ApiError(status_code=422, code="refused", message=message)
    for arm, speeds in zip(arms, change.arms, strict=True):
        joints = arm.description.joints
        if len(speeds.max_dps) != len(joints):
            message = (
                f"{arm.name} has {len(joints)} chain joints and {len(speeds.max_dps)} speed limits were given; give "
                f"one per joint, in chain order"
            )
            raise ApiError(status_code=422, code="refused", message=message)
        arm.description.speed_limits = anvil.workcell.ArmSpeedLimits(
            max_dps=list(speeds.max_dps), tcp_max_mps=speeds.tcp_max_mps
        )
    return anvil.workcell.WorkcellConfig.from_json(wire=workcell.to_json(), strict=True)
