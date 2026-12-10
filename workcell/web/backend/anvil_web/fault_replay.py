"""`GET /robot/fault-replay`: the last seconds of the loop before the robot's latest fault, for the page to play back.

A thread samples the loop while the robot is up, keeping the `state` topic's data of the last `REPLAY_S`, and keeps
what it held when a drive first reports a fault or the loop fails, until the next fault replaces it. It runs whether or
not a page is open, since the fault worth replaying is the one nobody was watching.
"""

import threading
from collections import deque
from datetime import UTC, datetime

from . import stream
from .models import FaultReplay, ReplayFrame
from .robot import Phase, Robot

# How much of the loop before a fault is kept, and how often it is sampled: enough to see the arms move smoothly.
REPLAY_S = 5.0
REPLAY_RATE_HZ = 30


class FaultReplays:
    """The sampler, and the clip of the latest fault."""

    def __init__(self, robot: Robot) -> None:
        self._robot = robot
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._frames: deque[ReplayFrame] = deque(maxlen=round(REPLAY_S * REPLAY_RATE_HZ))
        # The robot's `up_since` the frames are of, and whether the fault they end at was kept: one fault, one clip.
        self._up_since: datetime | None = None
        self._kept = False
        self.latest: FaultReplay | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._sample, name="fault-replay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        if self._thread is not None:
            self._thread.join()

    def _sample(self) -> None:
        while not self._stopped.wait(timeout=1 / REPLAY_RATE_HZ):
            self.look()

    def look(self) -> None:
        """Samples the loop once, keeping the frames as the latest clip where this is the first look at a fault."""
        robot = self._robot
        if robot.up_since != self._up_since:
            self._up_since, self._kept = robot.up_since, False
            self._frames.clear()
        snapshot, layout = robot.snapshot(), robot.layout
        why = robot.error if robot.phase == Phase.FAILED else None
        if snapshot is not None and layout is not None:
            state = stream.state(snapshot=snapshot, layout=layout)
            # A failed robot's snapshot is the tick it faulted on, the clip's last frame once.
            if not self._frames or self._frames[-1].t_ns != snapshot.t_ns:
                self._frames.append(ReplayFrame(t_ns=snapshot.t_ns, state=state))
            faults = zip(robot.joints, state["status_faults"], state["status_names"], strict=False)
            why = ", ".join(f"{arm} {joint} reports {status}" for (arm, joint), fault, status in faults if fault) or why
        if not why:
            self._kept = False
        elif not self._kept and self._frames:
            self.latest = FaultReplay(at=datetime.now(tz=UTC), why=why, frames=list(self._frames))
            self._kept = True
