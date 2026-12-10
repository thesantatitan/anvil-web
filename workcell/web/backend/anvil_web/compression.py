"""Compressing the episodes on disk: one at a time, on a worker, and only while the robot is idle, so a compression
never holds up the operator. One under way when the robot stops being idle is canceled, its encoders killed and the
episode left as it was, and the recording, driver or motion that made it so goes ahead as if nothing were running.

A Compress from the page asks for one episode. With the `auto_compress` preference on, every finished episode whose
cameras are still JPEGs is queued too, and compressed oldest first: one canceled stays queued for the next idle
stretch, and one that fails is said once and skipped for as long as the backend runs, never retried in a loop. Either
way it is encoded at the settings the `compression` preference keeps.
"""

import concurrent.futures
import json
import logging
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import anvil
import anvil.recorder

from . import config, recorder
from .models import ApiError, Phase
from .recorder import Recording
from .robot import Robot
from .stream import Hub
from .zeroing import Zeroing

logger = logging.getLogger(__name__)

# How often a compression under way checks the robot is still idle: about the longest it keeps the CPU after.
IDLE_POLL_S = 0.1
# How often the worker looks for an episode to compress while it has none; a Compress wakes it at once.
QUEUE_POLL_S = 2.0
# The phases the robot is moving in: a homing, rehoming or dehoming run, a burn-in, or a stop that dehomes first.
MOVING = frozenset({Phase.HOMING, Phase.BURNING_IN, Phase.STOPPING})
# Bytes in a megabyte, as an event says a size.
BYTES_PER_MB = 1e6


def defaults() -> dict[str, Any]:
    """The settings the SDK compresses at unless given others, as its wire."""
    return json.loads(anvil.recorder.CompressSettings().to_json())


def settings() -> anvil.recorder.CompressSettings:
    """The settings every compression runs at: what the preferences keep, laid over the SDK's defaults. Kept ones this
    build does not read are passed over for the defaults, saying why."""
    kept = config.load_preferences().compression
    try:
        return anvil.recorder.CompressSettings.from_json(wire=json.dumps(kept or {}))
    except anvil.InvalidArgumentError as error:
        logger.warning("the compression settings kept in the preferences do not read (%s); the defaults hold", error)
        return anvil.recorder.CompressSettings()


def kept(preferences: config.Preferences, settings: anvil.recorder.CompressSettings) -> config.Preferences:
    """`preferences` keeping `settings`, as the fields that differ from the SDK's defaults, for every compression."""
    differing = config.differences(shipped=defaults(), kept=json.loads(settings.to_json()))
    return preferences.model_copy(update={"compression": differing or None})


class Compressor:
    """The worker that compresses episodes, the one it is compressing, and the ones it will not try again."""

    def __init__(self, hub: Hub, robot: Robot, recording: Recording, zeroing: Zeroing) -> None:
        self._hub = hub
        self._robot = robot
        self._recording = recording
        self._zeroing = zeroing
        # Guards what follows, and is told whenever the episode being compressed changes.
        self._changed = threading.Condition()
        # The episode being compressed, and the compression doing it, while one is.
        self.compressing: Path | None = None
        self._compression: anvil.recorder.Compression | None = None
        # The episode a Compress asked for, until the worker takes it.
        self._asked: Path | None = None
        # Episodes whose compression failed, never tried again unless asked for.
        self._failed: set[Path] = set()
        # Files and directories a caller has set aside, which no compression starts within.
        self._set_aside: list[Path] = []
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._worker: threading.Thread | None = None

    def busy(self) -> str | None:
        """What the robot is doing that a compression steps aside for, or `None` while it is idle: nothing is being
        recorded, no driver is attached, nothing is moving it and no arm is being zeroed."""
        if self._recording.recording or self._recording.starting:
            return "an episode is being recorded"
        if self._robot.driver is not None:
            return "the arms are being controlled"
        if (phase := self._robot.phase) in MOVING:
            return f"the robot is {phase}"
        if self._zeroing.running:
            return "an arm is being zeroed"
        return None

    def ask(self, path: Path) -> None:
        """Compresses the episode at `path` next; refused unless the robot is idle and no other is being compressed."""
        if (reason := self.busy()) is not None:
            message = f"{reason}, and compressing steps aside for it; compress once the robot is idle"
            raise ApiError(status_code=409, code="not_idle", message=message)
        with self._changed:
            if (taken := self.compressing or self._asked) is not None:
                message = f"{taken} is being compressed; one episode at a time"
                raise ApiError(status_code=409, code="compressing", message=message)
            self._asked = path
            self._failed.discard(path)
        self._wake.set()

    def queued(self, root: Path) -> list[Path]:
        """The episodes under `root` waiting to be compressed, oldest first: the one a Compress asked for, and with
        auto-compress on every finished one whose cameras are still JPEGs, bar the one being compressed and those that
        failed."""
        with self._changed:
            asked = self._asked
            waiting = [] if asked is None else [asked]
            if not config.load_preferences().auto_compress:
                return waiting
            skipped = {*self._failed, self.compressing, asked}
            return waiting + [path for path in recorder.uncompressed(root=root) if path not in skipped]

    @contextmanager
    def set_aside(self, within: Path) -> Generator[None]:
        """Keeps every compression out of `within`, an episode or a session, while the caller deletes from it: one
        under way there is canceled and waited out first, since its rename would bring the episode back."""
        with self._changed:
            self._set_aside.append(within)
            if self._asked is not None and self._asked.is_relative_to(within):
                self._asked = None
            while (path := self.compressing) is not None and path.is_relative_to(within):
                self._compression.cancel()
                self._changed.wait()
        try:
            yield
        finally:
            with self._changed:
                self._set_aside.remove(within)

    @contextmanager
    def held(self, path: Path) -> Generator[None]:
        """Keeps a compression from starting on the episode at `path` while the caller writes into it in place; refused
        while one is under way there, since the compressed file it renames over the episode would drop the write."""
        with self._changed:
            if self.compressing == path:
                message = f"{path} is being compressed, which would undo a change made now; change it once that is done"
                raise ApiError(status_code=409, code="compressing", message=message)
            self._set_aside.append(path)
        try:
            yield
        finally:
            with self._changed:
                self._set_aside.remove(path)

    def start(self) -> None:
        self._stopping.clear()
        self._worker = threading.Thread(target=self._work, name="compressor", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        """Ends the worker as the backend shuts down, canceling any compression under way."""
        self._stopping.set()
        self._wake.set()
        if self._worker is not None:
            self._worker.join()

    def _work(self) -> None:
        with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="compression") as runner:
            # What the last look for an episode failed on, said once until it changes or a look succeeds.
            said: str | None = None
            while not self._stopping.is_set():
                try:
                    path = self._take()
                    said = None
                except Exception as error:
                    # Left to propagate it would end the worker, and every compression after it with it.
                    if f"{error!r}" != said:
                        said = f"{error!r}"
                        logger.exception("looking for an episode to compress failed; looking again until it does not")
                    path = None
                if path is None:
                    self._wake.wait(timeout=QUEUE_POLL_S)
                    self._wake.clear()
                    continue
                try:
                    self._hub.event(kind="recording", message=f"compressing {path}")
                    message = self._compress(runner=runner, path=path)
                finally:
                    with self._changed:
                        self.compressing = self._compression = None
                        self._changed.notify_all()
                # Only once it is cleared: the page reloads the list on this event, and none comes after it.
                self._hub.event(kind="recording", message=message)

    def _take(self) -> Path | None:
        """The next episode to compress, now the one being compressed, or `None` while the robot is busy or nothing
        is queued."""
        if self.busy() is not None:
            return None
        root = config.load_preferences().episodes_root
        with self._changed:
            path = next(
                (
                    path
                    for path in self.queued(root=root)
                    if not any(path.is_relative_to(within) for within in self._set_aside)
                ),
                None,
            )
            if path is None:
                return None
            if path == self._asked:
                self._asked = None
            chosen = settings()
            try:
                compression = anvil.recorder.Compression(
                    path=path,
                    crf=chosen.crf,
                    preset=chosen.preset,
                    keyframe_interval_s=chosen.keyframe_interval_s,
                )
            except (ValueError, RuntimeError) as error:
                self._failed.add(path)
                self._hub.event(
                    kind="recording", message=f"{path} cannot be compressed, and is not tried again: {error}"
                )
                return None
            self.compressing, self._compression = path, compression
            return path

    def _compress(self, runner: concurrent.futures.ThreadPoolExecutor, path: Path) -> str:
        """Runs the compression taken, canceling it once the robot is busy or the backend is shutting down; what to
        say of how it went."""
        compression = self._compression
        running = runner.submit(compression.run)
        stopped_for = None
        while not concurrent.futures.wait([running], timeout=IDLE_POLL_S).done:
            reason = "the backend is shutting down" if self._stopping.is_set() else self.busy()
            if reason is not None and stopped_for is None:
                stopped_for = reason
                compression.cancel()
        try:
            stats = running.result()
        except Exception as error:
            # What `anvil` raises is a refusal, not a bug, so it goes without a traceback or a report.
            if isinstance(error, anvil.Error):
                logger.warning("%s was not compressed: %s", path, error)
            else:
                logger.exception("%s was not compressed", path)
            with self._changed:
                self._failed.add(path)
            return f"{path} was not compressed, and is not tried again unless asked: {error}"
        if stats is None:
            why = stopped_for or "its session is being renamed, or it or its session deleted"
            return f"compressing {path} stopped, the episode left as it was: {why}"
        return (
            f"{path} compressed, {stats.source_bytes / BYTES_PER_MB:.1f} MB to "
            f"{stats.compressed_bytes / BYTES_PER_MB:.1f} MB"
        )
