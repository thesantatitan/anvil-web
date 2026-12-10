"""`WS /api/v1/stream`: the robot as it runs, pushed to every page that asks, at the rate each asks for.

A client sends `{"subscribe": {"state": 30, "robot": 5, "events": true}}`, a rate in hertz per topic, up to 60, and
`events` on or off, and may send it again to change; a rate above 60 Hz is sent at 60. Each message is `{"topic",
"t_ns", "data"}`, sent at most at the rate asked and only when its data differs from what that client last had of the
topic, so a page idling on a robot at rest is sent nothing. `{"flush": id}` asks for every topic it subscribes to at
once, as things stand, changed or not, followed by `{"topic": "flushed", "data": id}`: what a page waits on after an
action, so it never shows what came before the action once the action is done. One publisher thread reads the loop
once a pass and fans each topic out to the clients it is due for; the async side only forwards what it queued, so the
event loop never calls the SDK. Events are pushed as they happen, from whichever thread they happen on.
"""

import asyncio
import contextlib
import json
import logging
import math
import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Any, Protocol

import anvil.control
import anvil.workcell
from fastapi import WebSocket
from fastapi.encoders import jsonable_encoder

from . import stalls
from .models import Event, StreamTopic

# The topics a client asks a rate of, and the one it switches on or off.
TOPICS = {
    "state": "the loop's latest: q, qd, tau, drive status (by name, and whether each is a fault), temperatures and the "
    "winding cutoff each drive reads (null where it did not say), each actuator's jaw opening in meters (grip_m, null "
    "for all but a gripper's motor), the actuators a guard or a joint limit clamped on the last tick (clamped) and on "
    "any tick since the active controller was activated (clamped_since_activation), the commanded positions, the "
    "active controller and how far its gains have ramped (gain_ramp, 0 to 1, null while no controller is active), "
    "achieved_hz and late_us, and each joint of an external gripper, in the order GET /workcell/urdf/joints numbers "
    "them as external: where it stands (external_q, null where neither measured nor reported), whether the hw "
    "interface measured that, as the sim does (external_measured), how long ago the customer's code last reported it "
    "(external_reported_age_s), what it was last commanded to (external_q_commanded), by whom, code or the "
    "controller's name (external_commanded_by), and how long ago (external_commanded_age_s), each null for one never "
    "reported or commanded; and the frames the loop has sent each drive, had answered and had the kernel refuse since "
    "the robot came up (frames_sent, frames_answered, frames_refused, all zeros in the sim); t_ns is the hw stamp",
    "robot": "the robot's status, as GET /robot gives it, who drives among it; t_ns is the hw stamp, null while the "
    "robot is down",
    "driver": "the attached driver's status, as GET /driver gives it in status; null while none is attached",
    "recording": "the recording's status, as GET /recording gives it",
    "cameras": "the open cameras, as GET /cameras gives them, with the rate each delivers and the frames it dropped",
    "shares": "of the drives' CAN frames the share answered, and of the worst camera's frames the share that arrived, "
    "as percentages over the health_window preference, as GET /shares gives them",
}
EVENTS = "events"
FLUSHED = "flushed"
# Said of a message that is no subscription, with one that is.
NOT_A_SUBSCRIPTION = 'not a subscription, {"subscribe": {"state": 30, "events": true}}'
EVENTS_DESCRIPTION = (
    "what happened, as it happens: {kind, message, t_ns, at}, kind one of phase, fault, driver, settings, recording, "
    "lerobot, headset, refused; t_ns on this host's CLOCK_MONOTONIC, at its wall clock; GET /events has the recent ones"
)
# Events kept for a page that opens after they happened.
RECENT_EVENTS = 200
MAX_RATE_HZ = 60.0
# The pass that reads the loop runs at least this often while nobody asks for more, so a fault is found and said.
WATCH_HZ = 10.0
# How long the `state` the stream sent stays something a remote command can be relative to, by its hw stamp: longer
# than a policy takes to infer and play out a chunk of actions.
STATES_KEPT_NS = 5_000_000_000
# Messages a client may fall behind by before it is closed, and the code it is closed with: try again later.
CLIENT_BACKLOG = 256
CLOSE_TRY_AGAIN = 1013

logger = logging.getLogger(__name__)
# Where every event is said too, a fault as a warning: the journal's copy of what the page's timeline shows.
events_logger = logging.getLogger("anvil_web.events")


class Sample(Protocol):
    """What the publisher reads each pass: the hw stamp of the loop's latest, `None` while there is no loop, and the
    data of each of `topics` that has any."""

    def __call__(self, topics: frozenset[str]) -> tuple[int | None, dict[str, Any]]: ...


def topics() -> list[StreamTopic]:
    capped = f"; sent at {MAX_RATE_HZ:g} Hz at most, however fast it is asked for"
    return [
        *(StreamTopic(name=name, description=description + capped) for name, description in TOPICS.items()),
        StreamTopic(name=EVENTS, description=EVENTS_DESCRIPTION),
    ]


def state(snapshot: anvil.control.Snapshot, layout: anvil.workcell.RobotLayout) -> dict[str, Any]:
    """The `state` topic's data: the robot's actuators of the loop's latest, and its external joints. A trace outlives
    the controller that ticked it, so the last tick's clamps are only the active controller's."""
    num_actuators = layout.num_actuators
    external = [snapshot.external[name] for name in layout.external_joints]
    now_ns = time.monotonic_ns()

    def age_s(ns: int | None) -> float | None:
        return None if ns is None else (now_ns - ns) / 1e9

    trace = snapshot.trace if snapshot.active is not None else None
    grip_m: list[float | None] = [None] * num_actuators
    for arm in snapshot.arms:
        if arm.gripper is not None:
            grip_m[arm.gripper.actuator] = arm.gripper.opening_m
    return {
        "q": snapshot.q[:num_actuators],
        "qd": snapshot.qd[:num_actuators],
        "tau": snapshot.tau[:num_actuators],
        "status_names": snapshot.status_names,
        "status_faults": snapshot.status_faults,
        "temp_mos_c": snapshot.temp_mos_c[:num_actuators],
        "temp_rotor_c": snapshot.temp_rotor_c[:num_actuators],
        "temp_rotor_cutoff_c": snapshot.temp_rotor_cutoff_c[:num_actuators],
        "grip_m": grip_m,
        "q_commanded": [motor_cmd.position for motor_cmd in snapshot.robot_command.actuators[:num_actuators]],
        "active": snapshot.active,
        "gain_ramp": None if snapshot.trace is None else snapshot.trace.gain_ramp,
        "clamped": [] if trace is None else sorted({*trace.guards_fired_actuators, *trace.limit_clamped_actuators}),
        "clamped_since_activation": sorted(
            {*snapshot.guards_fired_since_activation_actuators, *snapshot.limit_clamped_since_activation_actuators}
        ),
        "achieved_hz": snapshot.achieved_hz,
        "late_us": snapshot.timing.late_us,
        "external_q": [joint.q for joint in external],
        "external_measured": [joint.q_measured is not None for joint in external],
        "external_reported_age_s": [age_s(ns=joint.reported_ns) for joint in external],
        "external_q_commanded": [joint.q_commanded for joint in external],
        "external_commanded_by": [joint.commanded_by for joint in external],
        "external_commanded_age_s": [age_s(ns=joint.commanded_ns) for joint in external],
        "frames_sent": snapshot.link.sent[:num_actuators],
        "frames_answered": snapshot.link.answered[:num_actuators],
        "frames_refused": snapshot.link.refused[:num_actuators],
    }


def _envelope(topic: str, t_ns: int | None, data: Any) -> str:  # noqa: ANN401  a topic's data, of its own shape
    return _wrap(topic=topic, t_ns=t_ns, data_json=_json(data=data))


def _json(data: Any) -> str:  # noqa: ANN401  a topic's data, of its own shape
    return json.dumps(jsonable_encoder(data))


def _wrap(topic: str, t_ns: int | None, data_json: str) -> str:
    return f'{{"topic": {json.dumps(topic)}, "t_ns": {json.dumps(t_ns)}, "data": {data_json}}}'


class _Client:
    """One open socket: what it asked for, when each topic is next due for it, and its queue on its event loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        # Bounded by hand to `CLIENT_BACKLOG`, so the one that overflows it can be told to go.
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self.rates_hz: dict[str, float] = {}
        self.due_s: dict[str, float] = {}
        self.events = False
        # The flushes asked for and not yet answered, oldest first: every topic is due, and these follow them.
        self.flushes: list[Any] = []
        # Each topic's data as this client last had it, read and written by the publisher thread alone.
        self.sent: dict[str, str] = {}

    def offer(self, text: str) -> None:
        """Queues `text`, called on the client's event loop. A client that has fallen this far behind is closed rather
        than sent less: one missing a message would go on showing what it said before, unchanged since and so never sent
        again, and a page reconnecting is sent everything as it stands."""
        if self.queue.qsize() < CLIENT_BACKLOG:
            self.queue.put_nowait(text)
            return
        while not self.queue.empty():
            self.queue.get_nowait()
        self.queue.put_nowait(None)

    def send(self, text: str) -> None:
        """Queues `text` from any thread. A loop already closed is a client gone, and is dropped as it goes."""
        with contextlib.suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.offer, text)


class Hub:
    """Every open socket, and the publisher thread feeding them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clients: list[_Client] = []
        self._changed = threading.Event()
        self._stopped = threading.Event()
        self._thread: threading.Thread | None = None
        self._recent: deque[Event] = deque(maxlen=RECENT_EVENTS)
        # The measured positions of each `state` sampled for a client, by its hw stamp, oldest first.
        self._states: deque[tuple[int, list[float]]] = deque()

    def start(self, sample: Sample) -> None:
        self._stopped.clear()
        self._thread = threading.Thread(target=self._run, kwargs={"sample": sample}, name="stream", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped.set()
        self._changed.set()
        if self._thread is not None:
            self._thread.join()

    def event(self, kind: str, message: str, fields: dict[str, str] | None = None) -> None:
        """Pushes an event to every client that has events on, from whichever thread it happened on, keeps it, and logs
        it."""
        event = Event(
            kind=kind, message=message, t_ns=anvil.control.monotonic_ns(), at=datetime.now(tz=UTC), fields=fields or {}
        )
        text = _envelope(topic=EVENTS, t_ns=event.t_ns, data=event)
        with self._lock:
            self._recent.append(event)
            listening = [client for client in self._clients if client.events]
        for client in listening:
            client.send(text=text)
        events_logger.log(logging.WARNING if kind == "fault" else logging.INFO, "%s: %s", kind, message)

    def recent(self) -> list[Event]:
        """The last `RECENT_EVENTS` events, oldest first."""
        with self._lock:
            return list(self._recent)

    def measured_q(self, t_ns: int) -> list[float] | None:
        """The positions measured at the `state` stamped `t_ns`, as the stream sent them, `None` when no state sampled
        in the last `STATES_KEPT_NS` was stamped so."""
        with self._lock:
            return next((q for kept_ns, q in self._states if kept_ns == t_ns), None)

    def _keep_state(self, t_ns: int | None, data: dict[str, Any]) -> None:
        """Keeps the positions of a pass's `state`, if it sampled one."""
        if t_ns is None or "state" not in data:
            return
        q = data["state"]["q"]
        with self._lock:
            # The newest again is a pass that sampled the same tick as the last, for another client: kept already.
            if self._states and t_ns == self._states[-1][0]:
                return
            # A stamp before the newest is a new loop's clock, a sim's started again: what came before is not it.
            if self._states and t_ns < self._states[-1][0]:
                self._states.clear()
            self._states.append((t_ns, q))
            while t_ns - self._states[0][0] > STATES_KEPT_NS:
                self._states.popleft()

    async def serve(self, websocket: WebSocket) -> None:
        """Runs one socket until it closes: its subscriptions in, its queue out."""
        await websocket.accept()
        client = _Client(loop=asyncio.get_running_loop())
        with self._lock:
            self._clients.append(client)
        forwarding = asyncio.create_task(_forward(websocket=websocket, client=client))
        try:
            while (message := await websocket.receive())["type"] != "websocket.disconnect":
                text = message.get("text") or message.get("bytes") or ""
                refusal = self._receive(client=client, text=text)
                if refusal is not None:
                    data = Event(
                        kind="refused", message=refusal, t_ns=anvil.control.monotonic_ns(), at=datetime.now(tz=UTC)
                    )
                    client.offer(text=_envelope(topic=EVENTS, t_ns=data.t_ns, data=data))
        finally:
            with self._lock:
                self._clients.remove(client)
            forwarding.cancel()
            await asyncio.gather(forwarding, return_exceptions=True)

    def _receive(self, client: _Client, text: str | bytes) -> str | None:
        """Takes a client's subscription, replacing the last, or its flush; why it was refused, else `None`."""
        try:
            message = json.loads(text)
            if "flush" in message:
                return self._flush(client=client, flush=message["flush"])
            subscription = message["subscribe"]
            rates_hz = {topic: rate for topic, rate in subscription.items() if topic != EVENTS}
            events = subscription.get(EVENTS, False)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as error:
            return f"{NOT_A_SUBSCRIPTION}: {text!r} ({error})"
        # Taken as sent, so neither "no" turns the events on nor a true turns a topic on at 1 Hz.
        if not isinstance(events, bool) or any(type(rate) not in {int, float} for rate in rates_hz.values()):
            return f"{NOT_A_SUBSCRIPTION}: {text!r} (events is true or false, and each topic's rate a number of hertz)"
        rates_hz = {topic: float(rate) for topic, rate in rates_hz.items()}
        if any(not math.isfinite(rate) or rate < 0 for rate in rates_hz.values()):
            return f"{NOT_A_SUBSCRIPTION}: {text!r} (a topic's rate is hertz, 0 or more, and 0 to leave it off)"
        if unknown := sorted(set(rates_hz) - set(TOPICS)):
            return f"no {', '.join(unknown)} topic; the topics are {', '.join([*TOPICS, EVENTS])}"
        now_s = time.monotonic()
        with self._lock:
            client.events = events
            client.rates_hz = {topic: min(rate, MAX_RATE_HZ) for topic, rate in rates_hz.items() if rate > 0}
            client.due_s = {topic: client.due_s.get(topic, now_s) for topic in client.rates_hz}
        self._changed.set()
        return None

    def _flush(self, client: _Client, flush: Any) -> None:  # noqa: ANN401  the client's own id, sent back as it came
        now_s = time.monotonic()
        with self._lock:
            client.flushes.append(flush)
            client.due_s = dict.fromkeys(client.due_s, now_s)
        self._changed.set()

    def _run(self, sample: Sample) -> None:
        """Passes until stopped, each at the earliest a topic is due for anyone and at least at the watch rate."""
        # What the last pass failed on, said once until it changes or a pass succeeds.
        said: str | None = None
        while not self._stopped.is_set():
            try:
                with stalls.working(on="a stream pass"):
                    self._pass(sample=sample)
                said = None
            except Exception as error:
                # The next pass retries; a stopped stream would hide the robot from every page.
                if f"{error!r}" != said:
                    said = f"{error!r}"
                    logger.exception("a stream pass failed; passing again until one does not")
            with self._lock:
                next_s = min((due for client in self._clients for due in client.due_s.values()), default=None)
            timeout_s = 1.0 / WATCH_HZ if next_s is None else min(1.0 / WATCH_HZ, next_s - time.monotonic())
            if timeout_s > 0:
                self._changed.wait(timeout=timeout_s)
            self._changed.clear()

    def _pass(self, sample: Sample) -> None:
        """Reads the loop once and sends each client the topics due for it, advancing when each is next due."""
        now_s = time.monotonic()
        due: list[tuple[_Client, list[str]]] = []
        flushed: list[tuple[_Client, Any]] = []
        with self._lock:
            for client in self._clients:
                topics_due = [topic for topic, due_s in client.due_s.items() if due_s <= now_s]
                if client.flushes and len(topics_due) == len(client.due_s):
                    flushed.extend((client, flush) for flush in client.flushes)
                    client.flushes = []
                    # A flush sends every topic, changed or not.
                    client.sent = {}
                for topic in topics_due:
                    next_s = client.due_s[topic] + 1.0 / client.rates_hz[topic]
                    # Behind by more than a period: carry on from now rather than send a burst to catch up.
                    client.due_s[topic] = next_s if next_s > now_s else now_s + 1.0 / client.rates_hz[topic]
                if topics_due:
                    due.append((client, topics_due))
        t_ns, data = sample(topics=frozenset(topic for _, topics_due in due for topic in topics_due))
        self._keep_state(t_ns=t_ns, data=data)
        data_json = {topic: _json(data=value) for topic, value in data.items()}
        texts: dict[str, str] = {}
        for client, topics_due in due:
            for topic in topics_due:
                if topic not in data_json or client.sent.get(topic) == data_json[topic]:
                    continue
                client.sent[topic] = data_json[topic]
                if topic not in texts:
                    texts[topic] = _wrap(topic=topic, t_ns=t_ns, data_json=data_json[topic])
                client.send(text=texts[topic])
        # After the topics, on the same queue, so a client has them all once it reads this.
        for client, flush in flushed:
            client.send(text=_envelope(topic=FLUSHED, t_ns=None, data=flush))


async def _forward(websocket: WebSocket, client: _Client) -> None:
    while (text := await client.queue.get()) is not None:
        await websocket.send_text(text)
    # A slow page is the page's problem, not the backend's; which one says whether it is one page or all of them.
    peer = websocket.client
    logger.info(
        "the stream client at %s fell %s messages behind and was closed, to reconnect afresh",
        "an unknown address" if peer is None else f"{peer.host}:{peer.port}",
        CLIENT_BACKLOG,
    )
    await websocket.close(code=CLOSE_TRY_AGAIN)
