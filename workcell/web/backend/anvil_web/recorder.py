"""The recording resource: one episode at a time of the running robot and its open cameras, and the sessions and
episodes on disk.

A start makes its session at once, so a name no session can have is refused to whoever asked, and opens the episode on a
worker of its own, since that starts the recorder's threads and a route returns at once; a stop is waited on, since
finishing the file joins them and the stop's reply is what the episode counted, and waits for a start under way first.
"""

import contextlib
import dataclasses
import errno
import json
import logging
import os
import shutil
import struct
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple

import anvil
import anvil.control
import anvil.hw
import anvil.recorder
import anvil.workcell
from anvil.recorder import sessions as list_sessions
from mcap.exceptions import McapError
from mcap.reader import make_reader

from . import config
from .cameras import Cameras
from .models import ApiError, Disk, Episode, RecordingStatus, SessionInfo
from .stream import Hub

logger = logging.getLogger(__name__)

# The metadata record the recorder writes what an episode counted into, as JSON under its one key.
STATS_METADATA = "anvil.stats"
STATS_KEY = "stats"
# The metadata record a compressed episode says how it was compressed in.
COMPRESSION_METADATA = "anvil.compression"
# A camera's frames as recorded, which compressing turns into H.264.
JPEG_SCHEMA = "foxglove.CompressedImage"
# The metadata record saying how an episode went, under its `outcome` key.
OUTCOME_METADATA = "anvil.outcome"
# The metadata record saying what an episode is, written as it starts.
EPISODE_METADATA = "anvil.episode"
# The key in it naming each arm and its actuators, as JSON, in actuator order.
ARMS_KEY = "arms"
# A camera's frames are on `/camera/<name>/image`.
CAMERA_PREFIX = "/camera/"
IMAGE_SUFFIX = "/image"
# What the web app's own events in an episode name as their source.
SOURCE = "web"
# The free space a recording needs to start: minutes of every camera, and room left for the box itself.
MIN_FREE_BYTES = 2_000_000_000
# An episode recording is stopped once the disk under it has less than this free, ahead of the disk filling, which
# would end the episode part way and leave the box itself without room.
STOP_FREE_BYTES = 1_000_000_000
# How often the disk under an episode being recorded is looked at: nothing says when it fills, and every camera at once
# writes some megabytes a second.
DISK_CHECK_S = 2.0
# How long a stop waits for a start or another stop under way, which opening the cameras can take seconds of.
STOP_WAIT_S = 30.0


class Recording:
    """The episode being recorded, or none. One lock covers a start and a stop: a start while another or a stop holds it
    is refused as busy, and a stop waits its turn."""

    def __init__(self, hub: Hub, cameras: Cameras) -> None:
        self._hub = hub
        self._cameras = cameras
        self._lock = threading.Lock()
        # Held while the stats are read and while a stop frees the recorder they are read from, so a read never makes
        # a stop busy.
        self._stats_lock = threading.Lock()
        # Held while an event is written, and while an episode opens with who drives the arms, read under it: a change
        # of hands is then written after the opening events, or read by them.
        self._events_lock = threading.Lock()
        self.recorder: anvil.recorder.Recorder | None = None
        self.session: anvil.recorder.Session | None = None
        self.started_at: datetime | None = None
        # When it started on this host's monotonic clock, which no clock step moves: what `elapsed_s` counts from.
        self._started_s: float | None = None
        # A start's worker is opening the episode: POST /recording has answered and the recording has not begun.
        self.starting = False
        # Why the last start did not start, or the last episode was stopped short, until the next start is asked for.
        self.error: str | None = None
        # Set as the episode being recorded stops, which ends the watch on the disk under it.
        self._stopped = threading.Event()
        # The episode this process recorded last and kept, which a headset's outcome mark labels while none records.
        self.last: Path | None = None
        # Every channel of a driver's or a client's own, by topic, declared into each episode as it is first logged on.
        self._channels: dict[str, anvil.recorder.Channel] = {}
        # Those declared into the episode being recorded.
        self._declared: dict[str, anvil.recorder.Channel] = {}

    @property
    def recording(self) -> bool:
        recorder = self.recorder
        return recorder is not None and recorder.recording()

    @property
    def path(self) -> Path | None:
        """The file of the episode being recorded, while one is."""
        recorder = self.recorder
        return recorder.path if recorder is not None and recorder.recording() else None

    def not_recording(self, path: Path) -> Path:
        """`path`, refused while it is the episode being recorded."""
        if path == self.path:
            message = f"{episode_named(path=path)} is being recorded; stop the recording first"
            raise ApiError(status_code=409, code="already_recording", message=message)
        return path

    def finished(self, path: Path) -> Path:
        """`path`, refused while it is the episode being recorded, which is not a finished file until it stops, and when
        its recording was cut off."""
        return readable(path=self.not_recording(path=path))

    def start(  # noqa: PLR0913, PLR0917  each is a separate thing an episode is made of
        self,
        workcell: anvil.workcell.WorkcellConfig,
        runtime: anvil.control.Runtime,
        root: Path,
        name: str | None,
        task: str | None,
        operator: str | None,
        drivers: Callable[[], Sequence[tuple[str, Mapping[str, str]]]],
        readiness: anvil.hw.Report | None,
    ) -> anvil.recorder.Session:
        """Starts the next episode of the session `name` under `root`, else of the pinned one, else of a new one, which
        is pinned so the next episode follows it, on a worker; its session, made at once. Refused while the disk under
        it is nearly full, since the episode would stop being written part way, and the box with it, and for a name no
        session can have."""
        free_bytes = shutil.disk_usage(_existing(path=root)).free
        if free_bytes < MIN_FREE_BYTES:
            message = (
                f"only {free_bytes / 1e9:.1f} GB is free on the disk {root} is on, and recording needs "
                f"{MIN_FREE_BYTES / 1e9:.0f} GB; delete or compress episodes in Data, or free space on the robot's "
                "computer"
            )
            raise ApiError(status_code=507, code="disk_full", message=message)
        self._take()
        if self.recording:
            self._lock.release()
            message = (
                f"{episode_named(path=self.recorder.path)} is being recorded; stop it with DELETE /recording first"
            )
            raise ApiError(status_code=409, code="already_recording", message=message)
        try:
            # Read holding the lock, which a rename or a delete of the pinned session holds as it repins it.
            if name is None:
                name = config.load_preferences().pinned_session
            session = anvil.recorder.Session(root=root, name=name, task=task, operator=operator)
            if name is None:
                self.pin(name=session.name)
        except BaseException:
            self._lock.release()
            raise
        self.starting, self.error, self.session = True, None, session
        threading.Thread(
            target=self._start,
            kwargs={
                "workcell": workcell,
                "runtime": runtime,
                "root": root,
                "session": session,
                "drivers": drivers,
                "readiness": readiness,
            },
            name="recording",
            daemon=True,
        ).start()
        return session

    def pin(self, name: str) -> None:
        """Has a recording that names no session go into the session `name` from now on, the headset's included."""
        config.update_preferences(change=lambda preferences: preferences.model_copy(update={"pinned_session": name}))
        self._hub.event(kind="recording", message=f"recording goes into {name}")

    def stop(
        self, discard: bool, outcome: anvil.recorder.Outcome = anvil.recorder.Outcome.UNLABELED, note: str | None = None
    ) -> anvil.recorder.RecorderStats:
        """Finishes the episode with how it went, `outcome` and the `note` saying why, and hands back what it counted;
        `discard` deletes its file and layout after. One asked for while a start is under way stops what it started."""
        if not self._lock.acquire(timeout=STOP_WAIT_S):
            message = f"a recording has been starting or stopping for {STOP_WAIT_S:.0f} s; try again"
            raise ApiError(status_code=409, code="busy", message=message)
        try:
            recorder = self.recorder
            if recorder is None or not recorder.recording():
                raise ApiError(status_code=409, code="not_recording", message="nothing is being recorded")
            path = recorder.path
            try:
                with self._stats_lock:
                    stats = recorder.stop(outcome=outcome, note=note)
            finally:
                # Stopped either way: one that fails, its episode having stopped being written, is over too.
                self._stopped.set()
                with self._stats_lock:
                    self.recorder = self.session = self.started_at = self._started_s = None
                config.RECORDING_MARKER_PATH.unlink(missing_ok=True)
                self._cameras.release_episode()
            if discard and path is not None:
                path.unlink()
                anvil.recorder.layout_path(episode=path).unlink(missing_ok=True)
            self.last = None if discard else path
            self._hub.event(kind="recording", message=f"{path} {'discarded' if discard else 'recorded'}")
        finally:
            self._lock.release()
        return stats

    def annotate(self, key: str, value: str) -> str:
        """Pins `key` and `value` to now in the episode being recorded, saying where: which, how far in."""
        recorder, started_s = self.recorder, self._started_s
        if recorder is None or not recorder.recording() or started_s is None:
            message = "nothing is being recorded; an annotation is pinned into an episode as it records"
            raise ApiError(status_code=409, code="not_recording", message=message)
        recorder.annotate(key=key, value=value)
        elapsed_s = int(time.monotonic() - started_s)
        return f"{episode_named(path=recorder.path)} at {elapsed_s // 60}:{elapsed_s % 60:02d}"

    def status(self) -> RecordingStatus:
        recorder, session = self.recorder, self.session
        path = None if recorder is None else recorder.path
        counted, failed = self._counted()
        can_good_pct, frames_good_pct = good_pct(stats=counted)
        return RecordingStatus(
            recording=path is not None,
            starting=self.starting,
            path=None if path is None else str(path),
            session=None if session is None else session.name,
            started_at=self.started_at,
            elapsed_s=None if (started_s := self._started_s) is None else time.monotonic() - started_s,
            error=failed or self.error,
            can_good_pct=can_good_pct,
            frames_good_pct=frames_good_pct,
        )

    def _counted(self) -> tuple[dict[str, Any], str | None]:
        """What the episode being recorded has counted so far, and why it stopped being written once it has; nothing
        while none is."""
        with self._stats_lock:
            recorder = self.recorder
            if recorder is None or not recorder.recording():
                return {}, None
            return dataclasses.asdict(recorder.stats()), recorder.failed()

    def _start(  # noqa: PLR0913, PLR0917  as start
        self,
        workcell: anvil.workcell.WorkcellConfig,
        runtime: anvil.control.Runtime,
        root: Path,
        session: anvil.recorder.Session,
        drivers: Callable[[], Sequence[tuple[str, Mapping[str, str]]]],
        readiness: anvil.hw.Report | None,
    ) -> None:
        try:
            # Held open for the episode, which opens them with no page watching.
            cameras, unopened = self._cameras.hold_for_episode()
            recorder = anvil.recorder.Recorder(workcell=workcell, runtime=runtime, cameras=cameras, readiness=readiness)
            recorder.start(session=session)
            self.started_at = datetime.now(tz=UTC)
            self._started_s = time.monotonic()
            config.RECORDING_MARKER_PATH.write_text(str(recorder.path))
            self._stopped = threading.Event()
            self._declared = {}
            # Who drives the arms as the episode opens, each an event of its kind, read as `event` starts writing into
            # it; a driver or a policy attached or detached after, or a switch between the two, says so itself.
            with self._events_lock:
                self.recorder = recorder
                for kind, fields in drivers():
                    recorder.event(source=SOURCE, kind=kind, fields=fields)
            threading.Thread(
                target=self._watch_disk, kwargs={"root": root, "stopped": self._stopped}, name="disk", daemon=True
            ).start()
            self._hub.event(kind="recording", message=f"recording {recorder.path}")
            for camera, reason in unopened.items():
                missing = f"the episode is recorded without the {camera} camera, which did not open: {reason}"
                self._hub.event(kind="recording", message=missing)
        except Exception as error:
            self._cameras.release_episode()
            # What `anvil` raises is a refusal, not a bug, so it goes without a traceback or a report.
            if isinstance(error, anvil.Error):
                logger.warning("the recording did not start: %s", error)
            else:
                logger.exception("the recording did not start")
            self.session, self.error = None, f"the recording did not start: {error}"
            self._hub.event(kind="recording", message=f"the recording did not start: {error}")
        finally:
            self.starting = False
            self._lock.release()

    def _watch_disk(self, root: Path, stopped: threading.Event) -> None:
        """Stops the episode being recorded under `root` once the disk it is on is nearly full, saying so, until it is
        `stopped` otherwise."""
        while not stopped.wait(timeout=DISK_CHECK_S):
            free_bytes = shutil.disk_usage(root).free
            if free_bytes >= STOP_FREE_BYTES:
                continue
            message = (
                f"the episode was stopped with only {free_bytes / 1e9:.1f} GB free on the disk {root} is on, before "
                "it filled; delete or compress episodes in Data, or free space on the robot's computer"
            )
            try:
                self.stop(discard=False, note=message)
            except ApiError:
                # Another stop got there first.
                return
            except anvil.Error as error:
                message = f"{message}; the episode was cut short: {error}"
            self.error = message
            self._hub.event(kind="recording", message=message)
            return

    def discard_last(self, root: Path, name: str) -> str | None:
        """Deletes the newest episode of the session `name` under `root`; refused while one is being recorded into it,
        since the newest is that one."""
        self._take()
        try:
            session = self.session
            if self.recording and session is not None and session.name == name:
                message = f"the newest episode of {name} is being recorded; stop the recording first"
                raise ApiError(status_code=409, code="already_recording", message=message)
            discarded = session_named(root=root, name=name).discard_last_episode()
            if discarded is not None:
                self._hub.event(kind="recording", message=f"{name}/{discarded} discarded")
        finally:
            self._lock.release()
        return discarded

    def rename_session(self, root: Path, name: str, new_name: str) -> None:
        """Renames the session `name` under `root` to `new_name`, one pinned staying pinned under it; refused while an
        episode is being recorded into it, whose file would move under the recorder."""
        self._take()
        try:
            self._refuse_recording_into(name=name, doing="renaming it")
            session = session_named(root=root, name=name)
            session.rename(name=new_name)
            if self.last is not None and self.last.parent == root / name:
                self.last = session.path / self.last.name
            # Before the lock goes, so a start that names no session never finds the pin on a session gone.
            config.update_preferences(
                change=lambda preferences: _repinned(preferences=preferences, name=name, new_name=new_name)
            )
        finally:
            self._lock.release()
        self._hub.event(kind="recording", message=f"the session {name} was renamed {new_name}")

    def remove_session(self, root: Path, name: str) -> None:
        """Deletes the session `name` under `root` and every episode in it, unpinning one pinned, so a recording that
        names no session goes into a new one; refused while one is being recorded into it."""
        self._take()
        try:
            self._refuse_recording_into(name=name, doing="deleting it")
            session_named(root=root, name=name).remove()
            if self.last is not None and self.last.parent == root / name:
                self.last = None
            config.update_preferences(
                change=lambda preferences: _repinned(preferences=preferences, name=name, new_name=None)
            )
        finally:
            self._lock.release()
        self._hub.event(kind="recording", message=f"the session {name} and its episodes were deleted")

    def move_episodes(self, root: Path, episodes: Sequence[Path], name: str) -> None:
        """Moves each of `episodes` under `root` into the session `name`, made when there is none, as its next episodes
        in the order given; refused for the one being recorded, which the recorder still writes."""
        self._take()
        try:
            for path in episodes:
                self.not_recording(path=path)
            session = anvil.recorder.Session(root=root, name=name)
            for path in episodes:
                taken = session.path / f"{session.take_episode(episode=path)}.mcap"
                if self.last == path:
                    self.last = taken
        finally:
            self._lock.release()
        self._hub.event(kind="recording", message=f"{len(episodes)} episodes were moved into the session {name}")

    def _refuse_recording_into(self, name: str, doing: str) -> None:
        session = self.session
        if self.recording and session is not None and session.name == name:
            message = f"an episode of {name} is being recorded; stop the recording before {doing}"
            raise ApiError(status_code=409, code="already_recording", message=message)

    def event(self, kind: str, fields: Mapping[str, str] | None = None) -> None:
        """Writes an event of the web app's into the episode being recorded, if one is: something the loop cannot know,
        such as an e-stop."""
        with self._events_lock:
            recorder = self.recorder
            if recorder is None or not recorder.recording():
                return
            # A stop on another thread may win the race; the episode it was for is closed by then.
            with contextlib.suppress(RuntimeError):
                recorder.event(source=SOURCE, kind=kind, fields=fields)

    def declare(self, channel: anvil.recorder.Channel) -> None:
        """Declares `channel`, one of a driver's or a client's own, into every episode from now on: into the one being
        recorded at once, which refuses another channel on a topic it has, and into each later one as it is first logged
        on. One declared again on its topic replaces it from the next episode."""
        recorder = self.recorder
        if recorder is not None and recorder.recording():
            recorder.declare(channel=channel)
            self._declared[channel.topic] = channel
        self._channels[channel.topic] = channel

    def channels(self) -> list[anvil.recorder.Channel]:
        """Every channel declared, by topic."""
        return [self._channels[topic] for topic in sorted(self._channels)]

    def log(self, topic: str, message: bytes, t_ns: int | None = None) -> None:
        """Writes `message` on `topic`, a channel `declare` declared, at `t_ns`, into the episode being recorded, if one
        is; refused for a topic never declared, recording or not. `None` stamps it now, once the episode it goes into
        is known, so it is never stamped before that one began."""
        channel = self._channels.get(topic)
        if channel is None:
            message = f"{topic} is not declared; PUT /api/v1/recording/channels with its channel first"
            raise ApiError(status_code=422, code="undeclared", message=message)
        recorder = self.recorder
        if recorder is None or not recorder.recording():
            return
        # A stop on another thread may win the race; the episode it was for is closed by then.
        with contextlib.suppress(RuntimeError):
            if self._declared.get(topic) is not channel:
                recorder.declare(channel=channel)
                self._declared[topic] = channel
            recorder.log(topic=topic, message=message, t_ns=anvil.control.monotonic_ns() if t_ns is None else t_ns)

    def _take(self) -> None:
        if not self._lock.acquire(blocking=False):
            message = "a recording is starting or stopping; wait for it to finish"
            raise ApiError(status_code=409, code="busy", message=message)


def _repinned(preferences: config.Preferences, name: str, new_name: str | None) -> config.Preferences:
    """`preferences` with the pin moved from the session `name` to `new_name`, `None` unpinning it; as they are when
    another session is pinned."""
    if preferences.pinned_session != name:
        return preferences
    return preferences.model_copy(update={"pinned_session": new_name})


def disk(root: Path) -> Disk:
    """The disk the episodes root `root` is on, or would be."""
    usage = shutil.disk_usage(_existing(path=root))
    return Disk(free_bytes=usage.free, total_bytes=usage.total, low=usage.free < MIN_FREE_BYTES)


def _existing(path: Path) -> Path:
    """`path`, or the nearest directory above it that exists: where a root not made yet would be."""
    return next(parent for parent in (path, *path.parents) if parent.exists())


def episodes(root: Path, compressing: Path | None, queued: Collection[Path]) -> list[Episode]:
    """Every episode under `root`, by session and index, saying which is `compressing` and which are `queued` to be."""
    listed = []
    for path, stat in _episode_stats(root=root):
        read = _summary(path=path, mtime_ns=stat.st_mtime_ns)
        can_good_pct, frames_good_pct = good_pct(stats=read.stats)
        listed.append(
            Episode(
                session=path.parent.name,
                index=int(path.stem),
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
                recorded_at=read.recorded_at,
                duration_s=read.duration_s,
                can_good_pct=can_good_pct,
                frames_good_pct=frames_good_pct,
                message_count=read.message_count,
                topic_count=read.topic_count,
                cameras=list(read.cameras),
                outcome=read.outcome,
                note=read.note,
                annotations=list(read.annotations),
                relabeled=read.relabeled,
                compressed=read.compressed,
                finished=read.finished,
                compressing=path == compressing,
                queued=path in queued,
            )
        )
    return listed


def uncompressed(root: Path) -> list[Path]:
    """Every finished episode under `root` with a camera's JPEGs in it, oldest first: what compressing would shrink."""
    stamped = [(path, stat.st_mtime_ns) for path, stat in _episode_stats(root=root)]
    return [
        path
        for path, mtime_ns in sorted(stamped, key=lambda stamped: stamped[1])
        if _summary(path=path, mtime_ns=mtime_ns).jpegs
    ]


def _episode_stats(root: Path) -> list[tuple[Path, os.stat_result]]:
    """Every episode file under `root`, `<session>/<NNNN>.mcap`, by session and index, with its `stat`; one deleted
    between the listing and its `stat` is left out. Forgets what it read of a file no longer there."""
    if not root.is_dir():
        return []
    stats = []
    for path in sorted(root.glob("*/*.mcap")):
        if not path.stem.isdigit():
            continue
        try:
            stats.append((path, path.stat()))
        except FileNotFoundError:
            continue
    present = {path for path, _ in stats}
    # Listed before it is pruned, since another thread may be reading in an episode meanwhile.
    for gone in [path for path in list(_summaries) if path.is_relative_to(root) and path not in present]:
        _summaries.pop(gone, None)
    return stats


def good_pct(stats: Mapping[str, Any]) -> tuple[float | None, float | None]:
    """Of what an episode counted, the share of the drives' link frames answered, and of the frames its worst camera
    sent, the share the recorder got, as percentages; each `None` where nothing was counted, as in a file older than
    the count."""
    sent = stats.get("link_sent", 0)
    can = 100 * stats.get("link_answered", 0) / sent if sent else None
    received = stats.get("frames_received", {})
    missed = stats.get("frames_missed", {})
    shares = [
        100 * count / (count + missed.get(camera, 0))
        for camera, count in received.items()
        if count + missed.get(camera, 0)
    ]
    return can, min(shares, default=None)


class _Summary(NamedTuple):
    """What `episodes` lists of a file, as `Episode` has it, `stats` being what the recorder counted."""

    recorded_at: datetime | None
    duration_s: float | None
    stats: dict[str, Any]
    message_count: int | None
    topic_count: int | None
    cameras: tuple[str, ...]
    outcome: anvil.recorder.Outcome | None
    note: str | None
    annotations: tuple[str, ...]
    # Whether a label was appended after the one stopping it wrote: a relabel.
    relabeled: bool
    compressed: bool
    # Whether a camera's frames are still the JPEGs recorded, which compressing would shrink.
    jpegs: bool
    # Whether the file was finished: one cut off, by a crash or a power cut, holds what it got to without its summary.
    finished: bool


# What `_summary` last read of each episode, with the version of the file it read: one entry per file there is, so a
# listing of any number of episodes reads each file once until it changes.
_summaries: dict[Path, tuple[int, _Summary]] = {}


def _summary(path: Path, mtime_ns: int) -> _Summary:
    """An episode's length, its counts, what it recorded, what was said about it, whether it is compressed and whether a
    camera's JPEGs are in it, read off its summary once per version of the file; nothing for one not finished, as the
    episode being recorded is, or one whose recording was killed."""
    kept = _summaries.get(path)
    if kept is not None and kept[0] == mtime_ns:
        return kept[1]
    read = _read_summary(path=path)
    _summaries[path] = (mtime_ns, read)
    return read


def _read_summary(path: Path) -> _Summary:
    try:
        with path.open("rb") as stream:
            reader = make_reader(stream)
            summary = reader.get_summary()
            records = list(reader.iter_metadata())
            metadata = {record.name: record.metadata for record in records}
    except (McapError, OSError, struct.error):
        return _Summary(
            recorded_at=None,
            duration_s=None,
            stats={},
            message_count=None,
            topic_count=None,
            cameras=(),
            outcome=None,
            note=None,
            annotations=(),
            relabeled=False,
            compressed=False,
            jpegs=False,
            finished=False,
        )
    statistics = None if summary is None else summary.statistics
    topics = set() if summary is None else {channel.topic for channel in summary.channels.values()}
    counted = metadata.get(STATS_METADATA, {}).get(STATS_KEY)
    # The newest record of a name is what the file says: a relabel appends one.
    said = metadata.get(OUTCOME_METADATA, {})
    outcome = said.get("outcome")
    return _Summary(
        # A log time is the wall clock's, as it read when recording started.
        recorded_at=None if statistics is None else datetime.fromtimestamp(statistics.message_start_time / 1e9, tz=UTC),
        duration_s=None if statistics is None else (statistics.message_end_time - statistics.message_start_time) / 1e9,
        stats={} if counted is None else json.loads(counted),
        message_count=None if statistics is None else statistics.message_count,
        topic_count=None if summary is None else len(topics),
        cameras=tuple(recorded_cameras(topics=topics)),
        # One a newer release names, which this one does not know, is listed as unlabeled.
        outcome=anvil.recorder.Outcome(outcome) if outcome in anvil.recorder.Outcome else None,
        note=said.get("note"),
        annotations=tuple(f"{said.key}: {said.value}" for said in anvil.recorder.annotations(episode=path)),
        relabeled=sum(record.name == OUTCOME_METADATA for record in records) > 1,
        compressed=COMPRESSION_METADATA in metadata,
        jpegs=statistics is not None
        and any(
            summary.schemas[channel.schema_id].name == JPEG_SCHEMA and statistics.channel_message_counts.get(channel_id)
            for channel_id, channel in summary.channels.items()
            if channel.topic.startswith(CAMERA_PREFIX) and channel.schema_id in summary.schemas
        ),
        finished=True,
    )


def is_finished(path: Path) -> bool:
    """Whether the episode at `path` reads to its end: one cut off by a crash or a power cut, or still being recorded,
    has no summary."""
    return _summary(path=path, mtime_ns=path.stat().st_mtime_ns).finished


def readable(path: Path) -> Path:
    """`path`, refused when its recording was cut off, which only deleting it or downloading it whole takes."""
    if not is_finished(path=path):
        message = (
            f"{episode_named(path=path)} does not read to its end: its recording was cut off, by a crash or a power "
            "cut; download it in an archive, GET /episodes/archive, to recover what it holds, or delete it"
        )
        raise ApiError(status_code=422, code="unfinished", message=message)
    return path


def compressible(path: Path) -> Path:
    """`path`, refused when it holds no camera's JPEGs, compressed already or recording none, which a compression would
    only fail on."""
    read = _summary(path=path, mtime_ns=path.stat().st_mtime_ns)
    if read.compressed:
        message = f"{episode_named(path=path)} is compressed already"
        raise ApiError(status_code=409, code="already_compressed", message=message)
    if not read.jpegs:
        message = f"{episode_named(path=path)} recorded no camera, so there is nothing to compress"
        raise ApiError(status_code=422, code="nothing_to_compress", message=message)
    return path


def recorded_cameras(topics: Iterable[str]) -> list[str]:
    """The cameras an episode recorded, by name, from its channels' topics."""
    return sorted(
        topic.removeprefix(CAMERA_PREFIX).removesuffix(IMAGE_SUFFIX)
        for topic in topics
        if topic.startswith(CAMERA_PREFIX) and topic.endswith(IMAGE_SUFFIX)
    )


def episode_named(path: Path) -> str:
    """The episode at `path` as the page names it: `episode #0001 of fatherly-sawfly`."""
    return f"episode #{path.stem} of {path.parent.name}"


def episode_path(root: Path, session: str, index: int) -> Path:
    """The file of episode `index` of `session` under `root`, refused unless it is one there."""
    path = root / session / f"{index:04d}.mcap"
    try:
        found = path.parent.parent == root and session not in {".", ".."} and path.is_file()
    except OSError as error:
        # A name longer than the filesystem allows names no episode.
        if error.errno != errno.ENAMETOOLONG:
            raise
        found = False
    if not found:
        message = f"no episode #{index:04d} in the session {session!r} under {root}; Data lists the ones there are"
        raise ApiError(status_code=404, code="not_found", message=message)
    return path


def picked(root: Path, sessions: Collection[str], episodes: Collection[str], recording: Path | None) -> list[Path]:
    """The episode files of every session in `sessions` and every one of `episodes`, each `<session>/<index>`, under
    `root`; the one `recording` left out of a session's, and refused when named, since it is not finished."""
    paths = set()
    for name in sessions:
        session = session_named(root=root, name=name)
        paths.update(path for path in session.path.glob("*.mcap") if path.stem.isdigit() and path != recording)
    for named in episodes:
        session, _, index = named.rpartition("/")
        if not index.isdigit():
            message = f"{named!r} names no episode; name one as <session>/<index>, e.g. folds/3"
            raise ApiError(status_code=422, code="refused", message=message)
        path = episode_path(root=root, session=session, index=int(index))
        if path == recording:
            message = f"episode #{path.stem} of {session} is being recorded; download it once it stops"
            raise ApiError(status_code=409, code="already_recording", message=message)
        paths.add(path)
    if not paths:
        message = "nothing picked: pick a session with an episode in it, or an episode"
        raise ApiError(status_code=422, code="nothing_picked", message=message)
    return sorted(paths)


def sessions(root: Path, pinned: str | None) -> list[SessionInfo]:
    """Every session under `root`, the most recently written first, saying which is `pinned`."""
    return [
        SessionInfo(
            name=summary.name,
            task=summary.task,
            operator=summary.operator,
            episodes=summary.episodes,
            modified_at=summary.modified_at,
            pinned=summary.name == pinned,
        )
        for summary in list_sessions(root=root)
    ]


def session_named(root: Path, name: str) -> anvil.recorder.Session:
    """The session `name` under `root`, refused naming the sessions there when it is not one of them."""
    known = [summary.name for summary in list_sessions(root=root)]
    if name not in known:
        message = f"no session {name!r} under {root}; the sessions are {', '.join(known) or 'none yet'}"
        raise ApiError(status_code=404, code="not_found", message=message)
    return anvil.recorder.Session(root=root, name=name)
