"""Records an arm in the sim with a sensor of your own beside it, on two channels of yours: one JSON with a JSON Schema,
one protobuf, each reading at the moment it was taken."""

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
from google.protobuf import descriptor_pb2
from google.protobuf.wrappers_pb2 import DoubleValue  # stands in for a message of your own, compiled by protoc


def file_descriptor_set(message_class: type) -> bytes:
    """The protobuf schema of `message_class`: its `.proto` file and every file that file imports."""
    files, todo, seen = descriptor_pb2.FileDescriptorSet(), [message_class.DESCRIPTOR.file], set()
    while todo:
        file = todo.pop()
        if file.name not in seen:
            seen.add(file.name)
            todo.extend(file.dependencies)
            file.CopyToProto(files.file.add())
    return files.SerializeToString()


# A force sensor's readings as JSON, the schema saying what is in them so Foxglove offers the fields to plot.
FORCE_SCHEMA = {"type": "object", "properties": {"f_n": {"type": "number"}, "torque_nm": {"type": "number"}}}
FORCE = anvil.recorder.Channel(
    topic="/wrist/force",
    message_encoding="json",
    schema=anvil.recorder.Schema(name="WristForce", encoding="jsonschema", data=json.dumps(FORCE_SCHEMA).encode()),
)
# Its temperature as protobuf, decoded by the message's own schema.
TEMPERATURE = anvil.recorder.Channel(
    topic="/wrist/temperature_c",
    message_encoding="protobuf",
    schema=anvil.recorder.Schema(
        name=DoubleValue.DESCRIPTOR.full_name, encoding="protobuf", data=file_descriptor_set(message_class=DoubleValue)
    ),
)

workcell = anvil.workcell.WorkcellConfig.OPENYAM_V1_SINGLE
robot = workcell.robot
# Where the episodes go: a scratch directory here, wherever your data lives on a bench.
data_root = Path(tempfile.mkdtemp())

with anvil.sim.World(robot=robot) as world:
    hw = anvil.hw.SimHw(world=world)
    hw.enable()
    with anvil.control.Runtime(hw=hw, controllers=[anvil.control.JointController(robot=robot)]) as runtime:
        runtime.start()
        recorder = anvil.recorder.Recorder(workcell=workcell, runtime=runtime)
        recorder.start(session=anvil.recorder.Session(root=data_root, task="press on the table"))
        # Declared into each episode, after its start.
        for channel in (FORCE, TEMPERATURE):
            recorder.declare(channel=channel)
        for step in range(100):
            # Stamped as the reading is taken, on the clock the episode's timeline is on.
            taken_ns = anvil.control.monotonic_ns()
            force = {"f_n": 5.0 + math.sin(step / 10), "torque_nm": 0.1 * math.cos(step / 10)}
            recorder.log(topic=FORCE.topic, message=json.dumps(force).encode(), t_ns=taken_ns)
            recorder.log(
                topic=TEMPERATURE.topic, message=DoubleValue(value=31.5 + step / 100).SerializeToString(), t_ns=taken_ns
            )
            time.sleep(0.01)
        episode = recorder.path
        stats = recorder.stop()

print(f"recorded {episode}: {stats.messages_written} messages, 200 of them the sensor's")
