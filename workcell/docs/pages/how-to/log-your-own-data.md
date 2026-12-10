# Log your own data into an episode

Record what the robot cannot see, a force sensor on the wrist say, into the same episode as the arms and the cameras,
each reading at the moment it was taken and with the schema that decodes it, so Foxglove plots it beside the robot and
any MCAP reader reads it back. This runs in the sim as it is; on a bench, read your sensor where it makes readings up.

```python
--8<-- "log_your_own_data.py"
```

1. **State a channel.** A [`Channel`][anvil.recorder.Channel] is a topic of your own, how each message on it is
   encoded, and the [`Schema`][anvil.recorder.Schema] the messages follow. It is checked as you make it, so one that
   would not decode is refused then, saying why, rather than found unreadable after the episode.
2. **Declare it after each start.** [`declare`][anvil.recorder.Recorder.declare] puts the channel, schema and all, into
   the episode being recorded. A channel lasts one episode: declare it again after the next
   [`start`][anvil.recorder.Recorder.start].
3. **Log each reading as it comes.** [`log`][anvil.recorder.Recorder.log] takes one message, encoded as its channel
   says, and `t_ns`, when the reading was taken, from [`monotonic_ns`][anvil.control.monotonic_ns] on the machine
   recording. The episode places it there on its timeline, beside the ticks and the frames of that moment, however late
   it is logged.

## Preferred encodings

JSON and protobuf are the two a [`DatasetExport`][anvil.recorder.DatasetExport] reads, so a channel in either can go
into a LeRobot dataset: [choose what a dataset holds](choose-dataset-features.md) says how. Log in one of them unless
something else has to read the channel as it is.

| your messages | `message_encoding` | the schema's `encoding` | the schema's `data` |
|---|---|---|---|
| JSON | `json` | `jsonschema`, or no schema | the JSON Schema's text |
| protobuf | `protobuf` | `protobuf` | the message's `.proto` and every file it imports, as a serialized `FileDescriptorSet` |

A protobuf schema is named by the message's full name, package included, `DoubleValue.DESCRIPTOR.full_name` above. In
Foxglove, a Plot panel takes a field by its path, `/wrist/force.f_n`.

## Also recorded

These record, and Foxglove draws them, as the preferred ones do, but an export to LeRobot reads none of their fields:
one whose features name such a channel is refused.

| your messages | `message_encoding` | the schema's `encoding` | the schema's `data` |
|---|---|---|---|
| ROS 2 | `cdr` | `ros2msg`, `ros2idl` or `omgidl` | the definition's text |
| ROS 1 | `ros1` | `ros1msg` | the definition's text |
| FlatBuffers | `flatbuffer` | `flatbuffer` | the binary schema |
| CBOR, MessagePack | `cbor`, `msgpack` | no schema | |

The web app records the same from a program of yours over HTTP, from the box or another machine: its Data page, under
Log your own data, says how.
