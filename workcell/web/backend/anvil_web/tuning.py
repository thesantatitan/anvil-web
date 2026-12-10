"""Tuning profiles: named tunings of a controller, switched to with a click or a headset button, each the pair of an
arm preset and a gripper preset, shared by every profile that names them. Kept in the preferences and judged against
the workcell's arms: an arm preset holds gains per kind of arm, a variant in a role, and a gripper preset one gripper's
settings, so either fits a robot made of the arms it was saved on, however many and whichever way round. Where arms of
a kind, or arms carrying a gripper, are tuned apart, each arm past the first holds its own, by name, over the preset's.

Every robot ships with three profiles of each controller, Low, Medium and High: its arms' shipped tuning, softer, as it
is and stiffer. They are profiles like any other, renamed, changed and deleted the same way, and the preferences keep
only what someone did to them, so one nobody touched follows the shipped tuning from release to release."""

import functools
import json
import zlib
from collections.abc import Callable
from typing import Any, NamedTuple

import anvil.control
import anvil.workcell

from . import config
from .config import ArmKindGains, ArmPreset, Gains, GripperPreset, GripperSettings, TuningProfile, TuningStore
from .models import ApiError, ArmPresetView, GripperPresetView, TuningProfiles, TuningProfileView
from .stream import Hub

type Json = Any


def arm_kind(arm: anvil.workcell.ArmConfig) -> tuple[str, str]:
    """What kind of arm it is to a profile: its variant, `family/vN`, in its role."""
    return arm.description.variant, str(arm.role)


def gripper_of(arm: anvil.workcell.ArmConfig) -> str:
    """The gripper the arm carries, `family/vN`, which a preset is for; `external` for one its own code drives, which
    no controller tunes."""
    gripper = arm.description.gripper
    if isinstance(gripper, anvil.workcell.ExternalGripper):
        return "external"
    return f"{gripper.family}/v{gripper.version}"


def _kind_label(kind: tuple[str, str]) -> str:
    variant, role = kind
    return f"{role} {variant}"


# The numbers of the shipped profiles and presets start here, far above any `next_id` reaches, and within a headset
# binding's 32 bits.
SHIPPED_ID = 4_000_000_000
SHIPPED_ID_SPAN = 290_000_000


class Level(NamedTuple):
    """One shipped profile: its name, and what it scales of the shipped tuning: every chain joint's kp by `gain`, its kd
    left as it is; the grip assist's max torque by `squeeze` and its stiffness by `stiffness`, its opening scale and
    shut torque left as they are."""

    name: str
    gain: float
    squeeze: float
    stiffness: float


SHIPPED_LEVELS = (
    Level(name="Low", gain=0.5, squeeze=0.5, stiffness=0.5),
    Level(name="Medium", gain=1.0, squeeze=1.0, stiffness=1.0),
    Level(name="High", gain=1.5, squeeze=1.5, stiffness=2.0),
)
ROLES = (str(anvil.workcell.Role.FOLLOWER), str(anvil.workcell.Role.LEADER))


def is_shipped(item_id: int) -> bool:
    """Whether `item_id` numbers one of the profiles or presets every robot ships with, changed since or not."""
    return item_id >= SHIPPED_ID


def _shipped_id(kind: str, of: str, level: str) -> int:
    """The number of the shipped `kind` for `of`, a controller or a gripper, at `level`: the same in every release."""
    return SHIPPED_ID + zlib.crc32(f"{kind}:{of}:{level}".encode()) % SHIPPED_ID_SPAN


def _sections(description: anvil.workcell.ArmDescription) -> dict[str, anvil.workcell.ControllerTuning]:
    """Each controller's section of an arm's tuning, by the controller's name."""
    tuned = description.tuning
    return {
        "joint": tuned.joint,
        "joint_trajectory": tuned.joint_trajectory,
        "ee_pose": tuned.ee_pose,
        "leader_follower": tuned.leader_follower,
    }


def _scaled(value: float, scale: float) -> float:
    """`value` times `scale`, to three significant figures, as a gain is typed; `value` itself at a scale of 1."""
    return value if scale == 1 else float(f"{value * scale:.3g}")


@functools.cache
def _shipped_presets() -> tuple[list[ArmPreset], list[GripperPreset]]:
    """The arm presets every robot ships with, three of each controller holding every shipped arm in either role, and
    the gripper presets, three of each gripper a shipped arm carries."""
    descriptions = (
        anvil.workcell.ArmDescription.OPENARM_V1,
        anvil.workcell.ArmDescription.OPENARM_V2,
        anvil.workcell.ArmDescription.OPENYAM_V1,
        anvil.workcell.ArmDescription.OPENYAM_V2,
        anvil.workcell.ArmDescription.YAM_V1,
    )
    arm_presets: list[ArmPreset] = []
    for controller in _sections(description=descriptions[0]):
        for level in SHIPPED_LEVELS:
            arms: list[ArmKindGains] = []
            for description in descriptions:
                section = _sections(description=description)[controller]
                joints = [Gains(kp=_scaled(value=joint.kp, scale=level.gain), kd=joint.kd) for joint in section.joints]
                arms += [ArmKindGains(variant=description.variant, role=role, joints=joints) for role in ROLES]
            arm_presets.append(
                ArmPreset(
                    id=_shipped_id(kind="arms", of=controller, level=level.name),
                    name=level.name,
                    controller=controller,
                    arms=arms,
                )
            )
    gripper_presets: dict[int, GripperPreset] = {}
    for description in descriptions:
        gripper = description.gripper
        if isinstance(gripper, anvil.workcell.ExternalGripper):
            continue
        model = f"{gripper.family}/v{gripper.version}"
        for level in SHIPPED_LEVELS:
            assist = {
                "max_torque_nm": _scaled(value=gripper.grip_assist.max_torque_nm, scale=level.squeeze),
                "stiffness_nm_per_m": _scaled(value=gripper.grip_assist.stiffness_nm_per_m, scale=level.stiffness),
                "opening_scale": gripper.grip_assist.opening_scale,
                "shut_torque_nm": gripper.grip_assist.shut_torque_nm,
            }
            preset_id = _shipped_id(kind="gripper", of=model, level=level.name)
            gripper_presets.setdefault(
                preset_id,
                GripperPreset(
                    id=preset_id, name=level.name, gripper=model, kp=gripper.kp, kd=gripper.kd, assist=assist
                ),
            )
    return arm_presets, list(gripper_presets.values())


def shipped(workcell: anvil.workcell.WorkcellConfig | None) -> TuningStore:
    """The profiles and presets every robot ships with, as nobody has changed them: each controller's Low, Medium and
    High, made of the shipped arm preset of that name and the shipped gripper preset of that name for the gripper
    `workcell`'s first arm carries, none with no workcell or for a gripper no shipped arm carries."""
    arm_presets, gripper_presets = _shipped_presets()
    carried = None if workcell is None or not workcell.robot.arms else gripper_of(workcell.robot.arms[0])
    grips = {(preset.gripper, preset.name): preset.id for preset in gripper_presets}
    profiles = [
        TuningProfile(
            id=_shipped_id(kind="profile", of=arms.controller, level=arms.name),
            name=arms.name,
            controller=arms.controller,
            arm_preset=arms.id,
            gripper_preset=grips.get((carried, arms.name)),
        )
        for arms in arm_presets
    ]
    return TuningStore(
        profiles=profiles,
        arm_presets=[preset.model_copy(deep=True) for preset in arm_presets],
        gripper_presets=[preset.model_copy(deep=True) for preset in gripper_presets],
    )


def _with_shipped(saved: TuningStore, workcell: anvil.workcell.WorkcellConfig | None) -> TuningStore:
    """`saved`, as the preferences hold it, with the shipped profiles and presets ahead of its own: each as shipped,
    or as `saved` holds it changed, but those it holds deleted."""
    stock = shipped(workcell=workcell)

    def merged[T: (TuningProfile, ArmPreset, GripperPreset)](own: list[T], shipped_ones: list[T]) -> list[T]:
        changed = {one.id: one for one in own if is_shipped(one.id)}
        kept = [changed.get(one.id, one) for one in shipped_ones if one.id not in saved.shipped_deleted]
        return kept + [one for one in own if not is_shipped(one.id)]

    return saved.model_copy(
        update={
            "profiles": merged(saved.profiles, stock.profiles),
            "arm_presets": merged(saved.arm_presets, stock.arm_presets),
            "gripper_presets": merged(saved.gripper_presets, stock.gripper_presets),
        },
        deep=True,
    )


def _without_shipped(store: TuningStore, workcell: anvil.workcell.WorkcellConfig | None) -> TuningStore:
    """`store`, read with the shipped profiles and presets, as the preferences keep it: without each one still as
    shipped, and holding the number of each one gone from it."""
    stock = shipped(workcell=workcell)

    def own[T: (TuningProfile, ArmPreset, GripperPreset)](held: list[T], shipped_ones: list[T]) -> list[T]:
        as_shipped = {one.id: one for one in shipped_ones}
        return [one for one in held if as_shipped.get(one.id) != one]

    held = {one.id for one in [*store.profiles, *store.arm_presets, *store.gripper_presets]}
    stocked = [one.id for one in [*stock.profiles, *stock.arm_presets, *stock.gripper_presets]]
    return store.model_copy(
        update={
            "profiles": own(store.profiles, stock.profiles),
            "arm_presets": own(store.arm_presets, stock.arm_presets),
            "gripper_presets": own(store.gripper_presets, stock.gripper_presets),
            "shipped_deleted": sorted(one for one in stocked if one not in held),
        }
    )


def load(workcell: anvil.workcell.WorkcellConfig | None) -> TuningStore:
    """Every profile and preset: the shipped ones for `workcell`'s robot, then the operator's own."""
    return _with_shipped(saved=config.load_preferences().tuning, workcell=workcell)


def edit[T](
    change: Callable[[TuningStore], T], workcell: anvil.workcell.WorkcellConfig | None
) -> tuple[TuningStore, T]:
    """Makes `change` to the store as `load` reads it now, read and saved as one change to the preferences, so of two
    edits at once each keeps the other's; a refusal `change` raises saves nothing. The store saved, as `load` reads it,
    and what `change` gave."""
    returned: list[T] = []
    stores: list[TuningStore] = []

    def changed(preferences: config.Preferences) -> config.Preferences:
        store = _with_shipped(saved=preferences.tuning, workcell=workcell)
        returned.append(change(store))
        stores.append(store)
        return preferences.model_copy(update={"tuning": _without_shipped(store=store, workcell=workcell)})

    config.update_preferences(change=changed)
    return stores[-1], returned[0]


def restore_shipped() -> None:
    """Puts every shipped profile and preset back as shipped: those changed and those deleted. The operator's own are
    left as they are."""

    def restored(preferences: config.Preferences) -> config.Preferences:
        saved = preferences.tuning
        store = saved.model_copy(
            update={
                "profiles": [one for one in saved.profiles if not is_shipped(one.id)],
                "arm_presets": [one for one in saved.arm_presets if not is_shipped(one.id)],
                "gripper_presets": [one for one in saved.gripper_presets if not is_shipped(one.id)],
                "shipped_deleted": [],
            }
        )
        return preferences.model_copy(update={"tuning": store})

    config.update_preferences(change=restored)


def profile(store: TuningStore, profile_id: int) -> TuningProfile:
    """The profile numbered `profile_id`; a 404 for a number no profile has."""
    found = next((one for one in store.profiles if one.id == profile_id), None)
    if found is None:
        message = f"no tuning profile {profile_id}; Settings > Gains lists the ones there are"
        raise ApiError(status_code=404, code="not_found", message=message)
    return found


def arm_preset(store: TuningStore, preset_id: int) -> ArmPreset:
    """The arm preset numbered `preset_id`; a 404 for a number no arm preset has."""
    found = next((one for one in store.arm_presets if one.id == preset_id), None)
    if found is None:
        message = f"no arm preset {preset_id}; Settings > Gains lists the ones there are"
        raise ApiError(status_code=404, code="not_found", message=message)
    return found


def gripper_preset(store: TuningStore, preset_id: int) -> GripperPreset:
    """The gripper preset numbered `preset_id`; a 404 for a number no gripper preset has."""
    found = next((one for one in store.gripper_presets if one.id == preset_id), None)
    if found is None:
        message = f"no gripper preset {preset_id}; Settings > Gains lists the ones there are"
        raise ApiError(status_code=404, code="not_found", message=message)
    return found


def gains_for(preset: ArmPreset, arm: anvil.workcell.ArmConfig) -> ArmKindGains | None:
    """The gains `preset` holds for `arm`: its own, by name, else its kind's; `None` when it holds neither."""
    variant, role = arm_kind(arm)
    held = {(gains.variant, gains.role, gains.arm): gains for gains in preset.arms}
    return held.get((variant, role, arm.name)) or held.get((variant, role, None))


def unfit(preset: ArmPreset, workcell: anvil.workcell.WorkcellConfig, controllers: list[str]) -> str | None:
    """Why `preset` cannot be applied to `workcell`'s robot, which holds `controllers`, `None` when it can: its
    controller is not among them, or an arm is of a kind it holds no gains for, or of another number of joints than it
    holds gains for."""
    if preset.controller not in controllers:
        return f"this robot holds no {preset.controller} controller; it holds {', '.join(controllers)}"
    for arm in workcell.robot.arms:
        kind = arm_kind(arm)
        gains = gains_for(preset=preset, arm=arm)
        if gains is None:
            return f"{arm.name} is a {_kind_label(kind)} arm, which the {preset.name} arm preset holds no gains for"
        if len(gains.joints) != len(arm.description.joints):
            return (
                f"{arm.name} has {len(arm.description.joints)} joints and the {preset.name} arm preset's "
                f"{_kind_label(kind)} gains cover {len(gains.joints)}"
            )
    return None


def refuse_unfit(
    profile: TuningProfile, preset: ArmPreset, workcell: anvil.workcell.WorkcellConfig, controllers: list[str]
) -> None:
    """Refuses `profile`, made of `preset`, for `workcell` when `preset` does not fit its robot, which holds
    `controllers`."""
    reason = unfit(preset=preset, workcell=workcell, controllers=controllers)
    if reason is not None:
        message = f"the {profile.name} profile does not fit this robot: {reason}"
        raise ApiError(status_code=422, code="profile_doesnt_fit", message=message)


def gripper_fits(preset: GripperPreset, workcell: anvil.workcell.WorkcellConfig) -> bool:
    return any(gripper_of(arm) == preset.gripper for arm in workcell.robot.arms)


def view(store: TuningStore, workcell: anvil.workcell.WorkcellConfig | None, controllers: list[str]) -> TuningProfiles:
    """Every profile and preset, judged against `workcell`'s robot, which holds `controllers`, each preset with the
    profiles made with it; judged against nothing with no workcell."""
    return TuningProfiles(
        judged=workcell is not None,
        profiles=[
            profile_view(store=store, profile=one, workcell=workcell, controllers=controllers) for one in store.profiles
        ],
        arm_presets=[
            arm_preset_view(store=store, preset=one, workcell=workcell, controllers=controllers)
            for one in store.arm_presets
        ],
        gripper_presets=[
            gripper_preset_view(store=store, preset=one, workcell=workcell) for one in store.gripper_presets
        ],
    )


def profile_view(
    store: TuningStore,
    profile: TuningProfile,
    workcell: anvil.workcell.WorkcellConfig | None,
    controllers: list[str],
) -> TuningProfileView:
    """`profile` judged against `workcell`'s robot, which holds `controllers`, and whether its controller is on it."""
    arms = arm_preset(store=store, preset_id=profile.arm_preset)
    return TuningProfileView(
        **profile.model_dump(),
        unfit=None if workcell is None else unfit(preset=arms, workcell=workcell, controllers=controllers),
        active=store.active.get(profile.controller) == profile.id,
        shipped=is_shipped(profile.id),
    )


def arm_preset_view(
    store: TuningStore, preset: ArmPreset, workcell: anvil.workcell.WorkcellConfig | None, controllers: list[str]
) -> ArmPresetView:
    """`preset` judged against `workcell`'s robot, which holds `controllers`, with the profiles made with it and the
    gains it holds for each of the robot's arms."""
    return ArmPresetView(
        **preset.model_dump(),
        unfit=None if workcell is None else unfit(preset=preset, workcell=workcell, controllers=controllers),
        profiles=[profile.id for profile in with_arm_preset(store=store, preset_id=preset.id)],
        on_arms=None if workcell is None else [gains_for(preset=preset, arm=arm) for arm in workcell.robot.arms],
        shipped=is_shipped(preset.id),
    )


def gripper_preset_view(
    store: TuningStore, preset: GripperPreset, workcell: anvil.workcell.WorkcellConfig | None
) -> GripperPresetView:
    """`preset` judged against `workcell`'s arms, with the profiles made with it and the settings it holds for each of
    the arms that carry its gripper."""
    return GripperPresetView(
        **preset.model_dump(),
        fits=None if workcell is None else gripper_fits(preset=preset, workcell=workcell),
        profiles=[profile.id for profile in with_gripper_preset(store=store, preset_id=preset.id)],
        on_arms=None if workcell is None else [settings_for(preset=preset, arm=arm) for arm in workcell.robot.arms],
        shipped=is_shipped(preset.id),
    )


def settings_for(preset: GripperPreset, arm: anvil.workcell.ArmConfig) -> GripperSettings | None:
    """The settings `preset` holds for `arm`'s gripper: its own, by name, else the preset's; `None` for an arm that
    carries another gripper."""
    if gripper_of(arm) != preset.gripper:
        return None
    own = preset.arms.get(arm.name, preset)
    return GripperSettings(kp=own.kp, kd=own.kd, assist=dict(own.assist))


def applied(
    store: TuningStore,
    profile: TuningProfile,
    settings: Json,
    workcell: anvil.workcell.WorkcellConfig,
    controllers: list[str],
) -> Json:
    """`settings`, a controller's as the SDK writes them, with `profile`'s arm preset's gains written over each arm's
    and its gripper preset's settings over each gripper the preset is for; refused for a profile whose arm preset does
    not fit the robot, which holds `controllers`. How fast the arms move is the workcell's speed limits, which no
    profile changes."""
    arms = arm_preset(store=store, preset_id=profile.arm_preset)
    refuse_unfit(profile=profile, preset=arms, workcell=workcell, controllers=controllers)
    grip = None if profile.gripper_preset is None else gripper_preset(store=store, preset_id=profile.gripper_preset)
    # The settings carry one tuning per arm the controller drives.
    for arm, arm_tuning in zip(workcell.robot.arms, settings["tuning"], strict=False):
        if arm_tuning is None:
            continue
        arm_gains = gains_for(preset=arms, arm=arm)
        for joint, gains in zip(arm_tuning["joints"], arm_gains.joints, strict=True):
            joint["kp"], joint["kd"] = gains.kp, gains.kd
        gripper = arm_tuning["gripper"]
        own = None if grip is None else settings_for(preset=grip, arm=arm)
        if own is not None and gripper is not None:
            gripper["kp"], gripper["kd"] = own.kp, own.kd
            gripper["assist"] = own.assist
    return settings


def captured_arms(settings: Json, workcell: anvil.workcell.WorkcellConfig) -> list[ArmKindGains]:
    """What a controller runs now, as an arm preset holds it: one tuning per kind of arm, the first arm's of that kind,
    and each later arm's own, by name, where it is tuned apart from that."""
    by_kind: dict[tuple[str, str], ArmKindGains] = {}
    captured: list[ArmKindGains] = []
    for arm, arm_tuning in zip(workcell.robot.arms, settings["tuning"], strict=False):
        if arm_tuning is None:
            continue
        kind = arm_kind(arm)
        joints = [Gains(kp=joint["kp"], kd=joint["kd"]) for joint in arm_tuning["joints"]]
        arm_gains = ArmKindGains(variant=kind[0], role=kind[1], joints=joints)
        kind_gains = by_kind.setdefault(kind, arm_gains)
        if kind_gains is arm_gains:
            captured.append(arm_gains)
        elif kind_gains != arm_gains:
            captured.append(arm_gains.model_copy(update={"arm": arm.name}))
    return captured


def captured_gripper(settings: Json, workcell: anvil.workcell.WorkcellConfig, gripper: str | None) -> dict[str, Any]:
    """The settings a controller runs `gripper` with now, the first arm's gripper when none is named, as a preset
    holds them: the first arm's to carry it, and each later arm's own, by name, where it is tuned apart from that."""
    arms = workcell.robot.arms
    if gripper is None:
        gripper = gripper_of(arms[0])
    found: GripperSettings | None = None
    apart: dict[str, GripperSettings] = {}
    for arm, arm_tuning in zip(arms, settings["tuning"], strict=False):
        if arm_tuning is None or arm_tuning["gripper"] is None or gripper_of(arm) != gripper:
            continue
        running = GripperSettings(**{field: arm_tuning["gripper"][field] for field in ("kp", "kd", "assist")})
        if found is None:
            found = running
        elif found != running:
            apart[arm.name] = running
    if found is None:
        carried = ", ".join(sorted({gripper_of(arm) for arm in arms}))
        message = f"no arm of this robot carries {gripper} the controller tunes; the grippers are {carried}"
        raise ApiError(status_code=422, code="refused", message=message)
    return {"gripper": gripper, **found.model_dump(), "arms": apart}


def add_profile(
    store: TuningStore, name: str, controller: str, arm_preset_id: int, gripper_preset_id: int | None
) -> TuningProfile:
    """Adds a profile of `controller` made of the two presets to `store`; refused for an arm preset of another
    controller, whose gains are tuned for how that one drives."""
    arms = arm_preset(store=store, preset_id=arm_preset_id)
    if arms.controller != controller:
        message = f"the {arms.name} arm preset is the {arms.controller} controller's, not the {controller} controller's"
        raise ApiError(status_code=422, code="refused", message=message)
    if gripper_preset_id is not None:
        gripper_preset(store=store, preset_id=gripper_preset_id)
    unique_name(taken=[one.name for one in store.profiles if one.controller == controller], name=name)
    added = TuningProfile(
        id=store.next_id,
        name=name,
        controller=controller,
        arm_preset=arm_preset_id,
        gripper_preset=gripper_preset_id,
    )
    store.next_id += 1
    store.profiles.append(added)
    return added


def add_arm_preset(
    store: TuningStore, name: str, controller: str, settings: Json, workcell: anvil.workcell.WorkcellConfig
) -> ArmPreset:
    """Adds a preset of the arm gains `controller` runs now to `store`."""
    unique_name(taken=[one.name for one in store.arm_presets if one.controller == controller], name=name)
    added = ArmPreset(
        id=store.next_id, name=name, controller=controller, arms=captured_arms(settings=settings, workcell=workcell)
    )
    store.next_id += 1
    store.arm_presets.append(added)
    return added


def add_gripper_preset(
    store: TuningStore, name: str, settings: Json, workcell: anvil.workcell.WorkcellConfig, gripper: str | None
) -> GripperPreset:
    """Adds a preset of the settings a controller runs `gripper` with now to `store`."""
    captured = captured_gripper(settings=settings, workcell=workcell, gripper=gripper)
    unique_name(taken=[one.name for one in store.gripper_presets if one.gripper == captured["gripper"]], name=name)
    added = GripperPreset(id=store.next_id, name=name, **captured)
    store.next_id += 1
    store.gripper_presets.append(added)
    return added


def unique_name(taken: list[str], name: str) -> None:
    """Refuses `name` when it is among `taken`, the names of its kind beside it: a name is how the operator tells them
    apart."""
    if name in taken:
        raise ApiError(status_code=422, code="refused", message=f"{name} is taken; pick another name")


def with_arm_preset(store: TuningStore, preset_id: int) -> list[TuningProfile]:
    return [one for one in store.profiles if one.arm_preset == preset_id]


def with_gripper_preset(store: TuningStore, preset_id: int) -> list[TuningProfile]:
    return [one for one in store.profiles if one.gripper_preset == preset_id]


def unused(made_with: list[TuningProfile], what: str) -> None:
    """Refuses deleting the preset `what` while a profile is made with it, which would then run something else."""
    names = [one.name for one in made_with]
    if names:
        profiles = f"the {', '.join(names)} profile{'s' if len(names) > 1 else ''}"
        message = f"{what} is in {profiles}; change or delete {'those' if len(names) > 1 else 'it'} first"
        raise ApiError(status_code=422, code="refused", message=message)


def remember_active(controller: str, profile_id: int) -> None:
    """Keeps `profile_id` as the profile `controller` is on, which the next robot up starts it on."""
    edit(change=lambda store: store.active.update({controller: profile_id}), workcell=None)


def forget_active(controller: str) -> None:
    """Leaves `controller` on no profile, so the next robot up starts it on the workcell's tuning."""
    if controller in load(workcell=None).active:
        edit(change=lambda store: store.active.pop(controller, None), workcell=None)


def apply_kept(
    handles: dict[str, anvil.control.ControllerHandle], workcell: anvil.workcell.WorkcellConfig, hub: Hub
) -> None:
    """Retunes each controller of `handles` to the profile it was last switched to, as the robot comes up on
    `workcell`. One that was deleted, no longer fits or the controller refuses is forgotten, the controller left on the
    workcell's tuning, so a stale profile never keeps the robot down."""
    store = load(workcell=workcell)
    forgotten: dict[str, int] = {}
    for controller, profile_id in store.active.items():
        handle = handles.get(controller)
        if handle is None:
            continue
        found = next((one for one in store.profiles if one.id == profile_id), None)
        gone = _kept_gone(store=store, found=found, profile_id=profile_id, handle=handle, workcell=workcell)
        if gone is None:
            hub.event(kind="settings", message=f"the {controller} controller starts on the {found.name} profile")
            continue
        forgotten[controller] = profile_id
        hub.event(kind="settings", message=f"the {controller} controller starts on the workcell's tuning: its {gone}")

    def forget(saved: TuningStore) -> None:
        for controller, profile_id in forgotten.items():
            if saved.active.get(controller) == profile_id:
                del saved.active[controller]

    if forgotten:
        edit(change=forget, workcell=workcell)


def _kept_gone(
    store: TuningStore,
    found: TuningProfile | None,
    profile_id: int,
    handle: anvil.control.ControllerHandle,
    workcell: anvil.workcell.WorkcellConfig,
) -> str | None:
    """Retunes `handle` to `found`, and says why it could not when it could not: `None` once the controller runs it."""
    if found is None:
        return f"profile {profile_id} was deleted"
    found_arms = next((one for one in store.arm_presets if one.id == found.arm_preset), None)
    if found_arms is None:
        return f"{found.name} profile's arm preset was deleted"
    # The robot holds the controller `handle` is, the one the profile is for.
    controllers = [found.controller]
    reason = unfit(preset=found_arms, workcell=workcell, controllers=controllers)
    if reason is not None:
        return f"{found.name} profile no longer fits: {reason}"
    settings = applied(
        store=store,
        profile=found,
        settings=json.loads(handle.settings_json()),
        workcell=workcell,
        controllers=controllers,
    )
    try:
        handle.configure_json(settings=json.dumps(settings))
    except (ValueError, RuntimeError) as refused:
        return f"{found.name} profile was refused: {refused}"
    return None
