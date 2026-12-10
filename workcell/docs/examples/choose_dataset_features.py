"""Records an arm in the sim with a force sensor of your own beside it, and exports the episode as a LeRobot dataset
whose `observation.state` holds the sensor's readings after the joints."""

import json
import math
import tempfile
import time
from pathlib import Path

import anvil.control
import anvil.hw
import anvil.recorder
import anvil.sim
import anvil.workcell

# A wrist force-torque sensor's readings as JSON, one of the two encodings an export reads.
WRENCH = anvil.recorder.Channel(topic="/wrist/ft", message_encoding="json")

workcell = anvil.workcell.WorkcellConfig.OPENYAM_V1_SINGLE
robot = workcell.robot
# Where the episodes go: a scratch directory here, wherever your data lives on a bench.
data_root = Path(tempfile.mkdtemp())

with anvil.sim.World(robot=robot) as world:
    hw = anvil.hw.SimHw(world=world)
    hw.enable()
    with anvil.control.Runtime(hw=hw, controllers=[anvil.control.JointController(robot=robot)]) as runtime:
        runtime.start()
        # Held by a controller: a tick that drives nothing is no frame of a dataset.
        runtime.activate(controller=runtime.controller(kind=anvil.control.JointController))
        recorder = anvil.recorder.Recorder(workcell=workcell, runtime=runtime)
        recorder.start(session=anvil.recorder.Session(root=data_root, task="press on the table"))
        recorder.declare(channel=WRENCH)
        for step in range(100):
            wrench = {"force": {"x": 0.0, "y": 0.0, "z": 5.0 + math.sin(step / 10)}, "torque": [0.0, 0.1, 0.0]}
            recorder.log(topic=WRENCH.topic, message=json.dumps(wrench).encode(), t_ns=anvil.control.monotonic_ns())
            time.sleep(0.01)
        episodes = [recorder.path]
        recorder.stop()

# What the episodes offer: the features an export starts from, their cameras, and each channel's numbers.
choices = anvil.recorder.export_choices(episodes=episodes)
wrench = next(channel for channel in choices.channels if channel.topic == WRENCH.topic)
print(f"{wrench.topic} holds {wrench.fields}")

# The features an export has by itself, with the sensor's readings after the joints in `observation.state`.
state, action, *videos = choices.features
readings = anvil.recorder.Fields(topic=WRENCH.topic, paths=["force.x", "force.y", "force.z", "torque"])
state = anvil.recorder.VectorFeature(key=state.key, sources=[*state.sources, readings])
dataset = anvil.recorder.DatasetExport(
    episodes=episodes, out_dir=data_root / "dataset", features=[state, action, *videos]
).run()

info = json.loads((dataset.path / "meta" / "info.json").read_text())
print(f"observation.state is {info['features']['observation.state']['names']}")
print(f"{dataset.num_frames} frames, {dataset.num_frames_stale[WRENCH.topic]} left out for a stale reading")
