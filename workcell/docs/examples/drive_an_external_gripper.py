"""Puts a gripper your own code drives on an arm in the sim, commands its jaw from code, and reads the command back as
your gripper's driver would: the sim moves the jaw, and the episode recorded keeps it."""

import tempfile
import time
from pathlib import Path

import anvil.control
import anvil.hw
import anvil.recorder
import anvil.sim
import anvil.workcell

# How long the sim is given to move the jaw to each command.
SETTLE_S = 0.5

# A gripper's folder, its gripper.yaml saying your code drives it: here the starting point's, its motor taken out, and
# the Anvil gripper's drive friction, which a jaw your code drives does not have, taken out of its URDF.
folder = Path(tempfile.mkdtemp()) / "my-gripper"
anvil.workcell.Gripper.write_template(path=folder)
urdf = folder / "gripper.urdf"
urdf.write_text("\n".join(line for line in urdf.read_text().splitlines() if "<dynamics" not in line))
(folder / "gripper.yaml").write_text(
    "schema_version: 1\nexternal: true\nexcluded_pairs:\n  - [left_finger, right_finger]\n"
)

workcell = anvil.workcell.WorkcellConfig.OPENYAM_V2_SINGLE
workcell.robot.arms[0].description.gripper = anvil.workcell.read_gripper(path=folder)
robot = workcell.robot
# The joints your code drives, each that moves on its own; a finger that mimics another follows it.
[jaw] = robot.layout().external_joints


def settled(runtime: anvil.control.Runtime) -> anvil.control.ExternalJointState:
    """The jaw once the sim has had time to move it."""
    time.sleep(SETTLE_S)
    return runtime.latest().external[jaw]


with anvil.sim.World(robot=robot) as world:
    hw = anvil.hw.SimHw(world=world)
    hw.enable()
    with anvil.control.Runtime(hw=hw, controllers=[anvil.control.JointController(robot=robot)]) as runtime:
        runtime.start()
        runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
        recorder = anvil.recorder.Recorder(workcell=workcell, runtime=runtime)
        recorder.start(session=anvil.recorder.Session(root=folder.parent / "data", task="open and close"))

        # Your code commands the jaw, and nothing else does: no grip of teleop's or a policy's reaches it.
        runtime.command_external(q={jaw: 0.04})
        state = settled(runtime=runtime)
        print(f"commanded {state.q_commanded:.3f} m by {state.commanded_by}; the jaw stands at {state.q:.3f} m")

        # On the arms, your gripper's driver moves the jaw to q_commanded and reports where it stands; the sim measures
        # it itself, so a report there is kept beside its measurement.
        runtime.report_external(q={jaw: state.q_commanded})
        stats = recorder.stop()

print(f"{stats.messages_written} messages recorded")
