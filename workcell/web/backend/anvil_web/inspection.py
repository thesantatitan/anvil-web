"""An episode read back for the page's Inspect: its measured joints, thinned to what a plot draws, where teleop took
the arms from the policy, and any camera's frame at a time into it.

Each channel's times are its own log times from its first message, since a log time is a stamp moved onto the wall
clock, the loop's from CLOCK_MONOTONIC and a camera's from its driver's clock, the sim's own in a sim: two channels'
zeroes are their first messages, not one moment.

A compressed episode's camera is H.264, a frame of which is decoded by ffmpeg from the keyframe at or before it.
"""

import json
import math
import re
import shutil
import struct
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

from mcap.exceptions import McapError
from mcap.reader import make_reader
from mcap_protobuf.decoder import DecoderFactory

from .models import ApiError, Driving, EpisodeInspection, InspectionActuator, Intervention
from .recorder import ARMS_KEY, CAMERA_PREFIX, EPISODE_METADATA, IMAGE_SUFFIX, SOURCE, recorded_cameras

STATE_TOPIC = "/robot/state"
EVENTS_TOPIC = "/events"
# Samples an inspection carries at most, evenly spread: a minute at 100 Hz is 6000, a plot 300 px wide draws far fewer.
INSPECT_SAMPLES = 600
# A compressed camera's schema, one H.264 access unit per message.
VIDEO_SCHEMA = "foxglove.CompressedVideo"
# An H.264 NAL unit's type, the low five bits of the byte after its start code: an IDR slice is a keyframe's.
NAL_TYPE = re.compile(rb"\x00\x00\x01(.)", flags=re.DOTALL)
NAL_TYPE_MASK = 0x1F
H264_IDR = 5
# The JPEG quality a decoded frame is sent at, ffmpeg's 2 (best) to 31.
JPEG_QUALITY = "3"


def inspect(path: Path) -> EpisodeInspection:
    """The episode at `path`, read once per version of the file."""
    try:
        return _inspect(path=path, mtime_ns=path.stat().st_mtime_ns)
    except (McapError, struct.error) as error:
        raise _unfinished(path=path, error=error) from error


def _unfinished(path: Path, error: McapError | struct.error) -> ApiError:
    message = f"{path} does not read to its end ({error}): its recording was cut off, by a crash or a power cut"
    return ApiError(status_code=422, code="unfinished", message=message)


@lru_cache(maxsize=8)
def _inspect(path: Path, mtime_ns: int) -> EpisodeInspection:  # noqa: ARG001  the cache's key, a rewritten file read again
    t_ns: list[int] = []
    q_rad: list[list[float]] = []
    # Each `driving` event the web app wrote: its log time, and who it handed the arms to.
    driving: list[tuple[int, str]] = []
    with path.open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        metadata = {record.name: record.metadata for record in reader.iter_metadata()}
        if EPISODE_METADATA not in metadata:
            message = f"{path} has no {EPISODE_METADATA} metadata, so it is not an episode the recorder wrote"
            raise ApiError(status_code=422, code="not_an_episode", message=message)
        summary = reader.get_summary()
        topics = [] if summary is None else [channel.topic for channel in summary.channels.values()]
        for _schema, channel, message, decoded in reader.iter_decoded_messages(topics=[STATE_TOPIC, EVENTS_TOPIC]):
            if channel.topic == STATE_TOPIC:
                t_ns.append(message.log_time)
                q_rad.append(list(decoded.q))
            elif decoded.source == SOURCE and decoded.kind == "driving":
                driving.append((message.log_time, {field.key: field.value for field in decoded.fields}.get("by", "")))
    step = max(1, math.ceil(len(t_ns) / INSPECT_SAMPLES))
    first_ns = t_ns[0] if t_ns else 0
    duration_s = (t_ns[-1] - first_ns) / 1e9 if t_ns else 0.0
    return EpisodeInspection(
        duration_s=duration_s,
        actuators=_actuators(arms=metadata[EPISODE_METADATA].get(ARMS_KEY), count=len(q_rad[0]) if q_rad else 0),
        t_s=[(stamp_ns - first_ns) / 1e9 for stamp_ns in t_ns[::step]],
        q_rad=q_rad[::step],
        cameras=recorded_cameras(topics=topics),
        interventions=_interventions(driving=driving, first_ns=first_ns, duration_s=duration_s),
    )


def _interventions(driving: list[tuple[int, str]], first_ns: int, duration_s: float) -> list[Intervention]:
    """Each span teleop had the arms after taking them from the policy, from `driving`, the episode's `driving` events
    as log times and who each handed the arms to; the first says who had them as it opened, so it starts none."""
    interventions = []
    taken_s = None
    driving_by = None
    for log_ns, by in driving:
        t_s = min(max((log_ns - first_ns) / 1e9, 0.0), duration_s)
        if by == Driving.TELEOP and driving_by == Driving.POLICY:
            taken_s = t_s
        elif by == Driving.POLICY and taken_s is not None:
            interventions.append(Intervention(start_s=taken_s, end_s=t_s))
            taken_s = None
        driving_by = by
    if taken_s is not None:
        interventions.append(Intervention(start_s=taken_s, end_s=duration_s))
    return interventions


def first_tick_ns(path: Path) -> int | None:
    """The log time of the episode's first `/robot/state` sample, which an annotation's `t_s` counts from; `None` for
    one that recorded no tick."""
    try:
        with path.open("rb") as stream:
            for _schema, _channel, message in make_reader(stream).iter_messages(topics=[STATE_TOPIC]):
                return message.log_time
    except (McapError, struct.error) as error:
        raise _unfinished(path=path, error=error) from error
    return None


def _actuators(arms: str | None, count: int) -> list[InspectionActuator]:
    """Each of an episode's `count` actuators, its arm and motor, as the arms it recorded, `arms`, name them; by index
    in one that names none, as a pre-release build's does."""
    if arms is None:
        return [InspectionActuator(arm="", joint=f"actuator {actuator}", gripper=False) for actuator in range(count)]
    return [
        InspectionActuator(arm=arm["name"], joint=actuator["joint"], gripper=actuator["gripper"])
        for arm in json.loads(arms)
        for actuator in arm["actuators"]
    ]


def frame(path: Path, camera: str, t_s: float) -> bytes:
    """The JPEG of `camera`'s first frame at or after `t_s` from its first, else its last, decoded where the episode is
    compressed; refused for a camera the episode did not record."""
    try:
        return _frame(path=path, camera=camera, t_s=t_s)
    except (McapError, struct.error) as error:
        raise _unfinished(path=path, error=error) from error


def _frame(path: Path, camera: str, t_s: float) -> bytes:
    topic = f"{CAMERA_PREFIX}{camera}{IMAGE_SUFFIX}"
    with path.open("rb") as stream:
        reader = make_reader(stream, decoder_factories=[DecoderFactory()])
        first = next(reader.iter_decoded_messages(topics=[topic]), None)
        if first is None:
            message = f"episode #{path.stem} recorded no {camera} camera; Inspect's cameras are the ones it recorded"
            raise ApiError(status_code=404, code="not_found", message=message)
        start_ns = first[2].log_time + max(0, round(t_s * 1e9))
        found = next(reader.iter_decoded_messages(topics=[topic], start_time=start_ns), None)
        if found is None:
            found = next(reader.iter_decoded_messages(topics=[topic], reverse=True))
        if found[0].name != VIDEO_SCHEMA:
            return found[3].data
        units = []
        for _schema, _channel, _message, video in reader.iter_decoded_messages(
            topics=[topic], end_time=found[2].log_time + 1, reverse=True
        ):
            units.append(video.data)
            if _keyframe(unit=video.data):
                break
    return _decoded(units=units[::-1])


def _keyframe(unit: bytes) -> bool:
    return any(match[0] & NAL_TYPE_MASK == H264_IDR for match in NAL_TYPE.findall(unit))


def _decoded(units: list[bytes]) -> bytes:
    """The last of `units`, H.264 access units from a keyframe on, decoded and sent as a JPEG, at the lowest priority
    as the encoder is, since Inspect playing decodes a frame per camera after another while the loop may be running."""
    if shutil.which("ffmpeg") is None:
        message = (
            "the episode is compressed, and ffmpeg is not on PATH to decode it: POST /system/setup/ffmpeg "
            "(Settings › Data) sets it up, as does `anvil-robotics setup-ffmpeg`"
        )
        raise ApiError(status_code=503, code="no_ffmpeg", message=message)
    command = [
        *("ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "h264", "-i", "-"),
        *("-vf", f"select=eq(n\\,{len(units) - 1})", "-frames:v", "1"),
        *("-f", "image2pipe", "-c:v", "mjpeg", "-q:v", JPEG_QUALITY, "-"),
    ]
    if sys.platform == "win32":
        # Windows has no `nice`; the class under below normal, idle, gets no time while the loop keeps a core busy.
        lowest = {"creationflags": subprocess.BELOW_NORMAL_PRIORITY_CLASS}
    else:
        command = ["nice", "-n", "19", *command]
        lowest = {}
    decoded = subprocess.run(command, input=b"".join(units), capture_output=True, check=False, **lowest)  # noqa: S603
    if decoded.returncode != 0 or not decoded.stdout:
        message = f"ffmpeg could not decode the frame: {decoded.stderr.decode(errors='replace').strip()}"
        raise ApiError(status_code=500, code="undecodable", message=message)
    return decoded.stdout
