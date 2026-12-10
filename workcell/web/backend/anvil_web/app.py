"""The FastAPI app: the routes over the resources, the mapping of every failure to one error body, and the page.

Every route is a plain `def`, which FastAPI runs on its threadpool, so the event loop never calls the SDK.
"""

import asyncio
import errno
import functools
import hashlib
import itertools
import json
import logging
import math
import mimetypes
import os
import platform
import signal
import socket
import threading
import time
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from contextlib import ExitStack, asynccontextmanager, suppress
from http import HTTPStatus
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

import anvil
import anvil.apps
import anvil.camera
import anvil.control
import anvil.hw
import anvil.kinematics
import anvil.recorder
import anvil.sim
import anvil.workcell
from anvil._telemetry import report, track
from anvil.apps import QUEST_BUTTONS
from anvil.camera import CameraControl, Mode, Relink, VideoDevice
from fastapi import APIRouter, Body, FastAPI, File, HTTPException, Query, Request, Response, UploadFile, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles
from packaging.version import Version
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Match, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send

import anvil_web

from . import (
    agent_mcp,
    archive,
    burn_in,
    camera_stream,
    compression,
    config,
    diagnostics,
    end_effectors,
    errors,
    hardware,
    homing,
    host,
    inspection,
    lerobot,
    logs,
    motion_limits,
    motors,
    network,
    origin,
    placement,
    policy,
    projects,
    protection,
    reach,
    recorder,
    sdk_schemas,
    service,
    sim_view,
    software,
    stalls,
    stream,
    tuning,
    viewers,
    watchdog,
    zeroing,
)
from .burn_in import BurnIns
from .cameras import Cameras
from .compression import Compressor
from .drivers import DRIVERS, episode_replay, keyboard, leader_follower, quest
from .fault_replay import FaultReplays
from .gloves import Gloves
from .headset import Headset
from .lerobot import Exporter
from .live import Live
from .models import (
    NOT_UP,
    ActivationGuardView,
    AnnotationPresetEdit,
    ApiError,
    ArmPresetCreate,
    ArmPresetPatch,
    ArmPresetView,
    BetaRelease,
    BurnInStart,
    BurnInStatus,
    CalibrationSaved,
    CameraControlSet,
    CameraDevice,
    CameraStatus,
    CanCard,
    CanCardRecovery,
    CanLink,
    CollisionBox,
    Collisions,
    CommandNotApplied,
    CompressionView,
    ControllerChoice,
    ControllerStatus,
    Dataset,
    DatasetExportStart,
    DeclaredChannel,
    Discarded,
    Disk,
    DrawnRobot,
    DriverAttach,
    DriverInfo,
    DriverState,
    Driving,
    DrivingChange,
    EnableLink,
    Engagement,
    Episode,
    EpisodeAnnotation,
    EpisodeInspection,
    EpisodeOutcome,
    EpisodePick,
    EpisodesMove,
    ErrorBody,
    ErrorCode,
    Event,
    ExportChoices,
    ExportChoicesAsk,
    ExternalPositions,
    FaultReplay,
    GloveModeChange,
    GloveSide,
    GlovesStatus,
    GoodShares,
    GripperPresetCreate,
    GripperPresetPatch,
    GripperPresetView,
    HardwareReport,
    HeadsetStatus,
    Homing,
    HostSetup,
    HostSetupRequest,
    KeyboardConfigView,
    LensFov,
    LiveStatus,
    LoggedMessages,
    LogLine,
    MotionLimits,
    MotorDetails,
    NetworkStatus,
    PageCrash,
    PageEvent,
    Phase,
    Placement,
    PlacementChange,
    PolicyState,
    PortChange,
    Preferences,
    PresetShape,
    Project,
    ProjectCreate,
    ProtectionView,
    QuestConfigView,
    QuestEnabled,
    QuestFeel,
    ReachArm,
    ReachEnvelope,
    RecordingChannel,
    RecordingStart,
    RecordingStatus,
    RecordingStop,
    RemoteSupport,
    RemoteSupportChange,
    ReplayCheck,
    RobotDown,
    RobotStatus,
    SessionCreate,
    SessionInfo,
    SessionRename,
    SimChoice,
    SimPick,
    SimPicked,
    SoftwareStatus,
    SoftwareUpdate,
    SpeedLimitsChange,
    StreamTopic,
    SystemInfo,
    TunedArm,
    TuningProfileCreate,
    TuningProfilePatch,
    TuningProfiles,
    TuningProfileView,
    UploadedEndEffector,
    UrdfJoint,
    UsbControllerRecovery,
    Viewer,
    WebPort,
    WorkcellVersion,
    ZeroingCommit,
    ZeroingStart,
    ZeroingStatus,
    ZeroInPlace,
)
from .port import saved_port
from .recorder import Recording
from .robot import CONTROLLERS, Guards, Robot, held_controllers, load_workcell, merge_patch
from .sdk_schemas import ControllerSettings, ForceFeedback, RobotConfig, StatedGripper, Workcell
from .shares import Shares
from .sim import offered_scenes

# The page, served beside the API on the same port: the frontend's build, which the wheel carries inside the package,
# else a dev checkout's `pnpm build`. `None` while neither is there, and the API is served without it.
_PACKAGE = Path(__file__).resolve().parent
FRONTEND = next(
    (
        root
        for root in (_PACKAGE / "frontend", _PACKAGE.parents[1] / "frontend" / "dist")
        if (root / "index.html").is_file()
    ),
    None,
)
# The page's build, named by its index.html, which names every asset by its content's hash: what an open page compares
# against the one it loaded.
PAGE_BUILD = (
    None if FRONTEND is None else hashlib.blake2b((FRONTEND / "index.html").read_bytes(), digest_size=8).hexdigest()
)
NOT_BUILT = (
    "<!doctype html><title>anvil</title><p>The frontend is not built: run <code>pnpm install && pnpm build</code> in"
    " <code>web/frontend</code> and restart anvil-web. The API is at <a href='/docs'>/docs</a>.</p>"
)
# The SDK's documentation site the Developer page shows: the mkdocs build the wheel carries, else a dev checkout's.
# `None` while neither is there, or only one built before it carried the instructions an agent is given.
DOCS = next(
    (
        root
        for root in (_PACKAGE / "docs", _PACKAGE.parents[2] / "docs" / "site")
        if (root / agent_mcp.INSTRUCTIONS).is_file()
    ),
    None,
)
# How long a restart waits, so the answer saying it will reaches the page first.
RESTART_DELAY_S = 0.5
# Taken by the first restart asked for and never let go: a second signal would have uvicorn skip the shutdown.
_RESTARTING = threading.Lock()
DOCS_MISSING = (
    "the SDK's docs are not built, and a new project's AGENTS.md is written from them: run `uv run mkdocs build`"
    " in docs, beside web, and restart anvil-web"
)
DOCS_NOT_BUILT = (
    "<!doctype html><title>anvil</title><p>The SDK's docs are not built: run <code>uv run mkdocs build</code> in"
    " <code>docs</code>, beside <code>web</code>, and restart anvil-web.</p>"
)

# Each mesh's ETag by its filename, worked out once: the SDK carries the meshes, so they change only with a restart.
_mesh_etags: dict[str, str] = {}

recent_logs = logs.keep()
hub = stream.Hub()
cameras = Cameras(hub=hub, workcell=lambda: robot.workcell or load_workcell(), in_sim=lambda: robot.sim)
recording = Recording(hub=hub, cameras=cameras)
shares = Shares()
burn_ins = BurnIns()
enabled = hardware.Enabled()
zeroings = zeroing.Zeroing()
motor_details = motors.Motors()
headset = Headset()
live = Live(cameras=cameras)
robot = Robot(recording=recording, live=live, hub=hub, headset=headset)
gloves = Gloves(
    switch_quest=lambda side, on: _switch_quest(
        hand=anvil.apps.QuestHand(side.value), on=on, by="its glove", kind="settings"
    )
)
compressor = Compressor(hub=hub, robot=robot, recording=recording, zeroing=zeroings)
exporter = Exporter(hub=hub, compressor=compressor)
fault_replays = FaultReplays(robot=robot)
# Set while the cameras' images are for the box's own screen alone, as the preferences say; read at every frame sent.
cameras_private = threading.Event()
releases = software.Software()


def _bytes(media_type: str) -> dict[int | str, dict[str, Any]]:
    """The 200 of a route answering with bytes of `media_type`, as OpenAPI documents it rather than as JSON."""
    return {200: {"content": {media_type: {}}}}


# How often the same refusal is recorded at most, and by refusal when it last was and how many came since.
REFUSAL_REPEAT_S = 60.0
_REFUSALS: dict[tuple[str, str | None, str], tuple[float, int]] = {}
_REFUSALS_LOCK = threading.Lock()
# The `anvil` failures a client can act on, each with the status and code it is answered with.
_ANSWERED: tuple[tuple[type[anvil.Error], int, str], ...] = (
    (anvil.NotFoundError, 404, "not_found"),
    (anvil.BusyError, 409, "busy"),
    (anvil.control.HwFaultError, 503, "hw_fault"),
    (anvil.UnreachableError, 503, "unreachable"),
    (anvil.TimedOutError, 504, "timed_out"),
)

# The most a request's body may hold: far over any JSON the API takes, a batch of recorded messages among it.
MAX_BODY_BYTES = 4 * 2**20
# The most an upload of files may hold, an end effector's folder: meshes exported from CAD run to hundreds of megabytes,
# and they come from the robot's own computer or the bench beside it.
MAX_UPLOAD_BYTES = 2**30
UPLOAD_ROUTES = {("POST", "/api/v1/workcell/end-effectors")}
# The most each preference keyed by names a client chooses may hold as JSON, far over what a workcell names, so many
# small patches cannot grow the preferences every route reads without bound.
MAX_NAMED_PREFERENCE_BYTES = 64 * 2**10
NAMED_PREFERENCES = ("options", "keep_out_rules", "glove_calibrations", "view_frustums")
# How much of a number past a float's range a refusal quotes.
MAX_SHOWN_NUMBER_CHARS = 24
# What a DELETE answers where there was nothing there to stop or take away, beside what it answers where there was.
NOTHING_THERE: dict[int | str, dict[str, Any]] = {204: {"description": "There was nothing there"}}
# What a headset's outcome buttons say an episode went as.
MARKS = {"mark_success": anvil.recorder.Outcome.SUCCESS, "mark_failure": anvil.recorder.Outcome.FAILURE}
# What a headset's controller buttons switch their controller to: on, off, or the other way for `None`.
SWITCHES = {"controller_on": True, "controller_off": False, "toggle_controller": None}
# Who a headset's take-over buttons hand the arms to: teleop, the policy, or the other for `None`.
TAKE_OVERS = {"take_arms": Driving.TELEOP, "hand_back": Driving.POLICY, "take_over": None}
# Why the policy routes have nothing to say: it exists once first handed the arms, which teleop-only never does.
NO_POLICY = (
    'the policy has not had the arms since the robot came up; PUT /driving {"by": "policy"} hands them to it first'
)

logger = logging.getLogger(__name__)


def _serve_requests() -> None:
    """Does what a driver asks for on the path the routes take, so a headset button is refused as a click would be."""
    while (request := robot.requests.get()) is not None:
        try:
            with stalls.working(on=f"the driver's {request} request"):
                _serve(request=request)
        # A refusal, as a route maps it; anything else is a bug, said with its traceback. Left to propagate either would
        # end this thread, and every headset button after it would do nothing.
        except errors.REFUSALS as error:
            hub.event(kind="refused", message=str(error))
        except Exception as error:
            logger.exception("%s failed", request)
            hub.event(kind="fault", message=f"{request} failed: {type(error).__name__}: {error}")


def _serve(request: str) -> None:
    """One request a driver made, by its name and, after a colon, what it names."""
    verb, _, argument = request.partition(":")
    if verb == "say":
        hub.event(kind="headset", message=argument)
    elif verb == "rehome":
        robot.rehome()
    elif verb == "record_start" or (verb == "toggle_recording" and not recording.recording):
        _start_recording(body=RecordingStart())
    elif verb == "switch_profile":
        _apply_profile(profile_id=int(argument))
    elif verb in MARKS:
        _mark(outcome=MARKS[verb])
    elif verb == "annotate":
        _annotate(preset_id=int(argument), kind="headset")
    elif verb in SWITCHES:
        _switch_quest(hand=anvil.apps.QuestHand(argument), on=SWITCHES[verb], by="its headset button", kind="headset")
    elif verb in TAKE_OVERS:
        if robot.policy is None:
            message = (
                'no policy drives to take over from; PUT /driving {"by": "policy"} hands it the arms (Policy with '
                "DAgger in Robot & control)"
            )
            raise ApiError(status_code=409, code="no_policy", message=message)
        other = Driving.TELEOP if robot.driving == Driving.POLICY else Driving.POLICY
        robot.drive(by=TAKE_OVERS[verb] or other)
    else:
        # `record_stop`, or `toggle_recording` while an episode records: labeled with the outcome it carries.
        recording.stop(discard=False, outcome=anvil.recorder.Outcome(argument or "unlabeled"))


def _sample(topics: frozenset[str]) -> tuple[int | None, dict[str, Any]]:
    """One pass of the stream: the loop read once, and every topic asked for that has data right now."""
    snapshot = robot.snapshot()
    data: dict[str, Any] = {}
    if "robot" in topics:
        data["robot"] = robot.status_of(snapshot=snapshot)
    layout = robot.layout
    if "state" in topics and snapshot is not None and layout is not None:
        data["state"] = stream.state(snapshot=snapshot, layout=layout)
    if "driver" in topics:
        driver = robot.driver
        data["driver"] = None if driver is None else driver.status()
    if "recording" in topics:
        data["recording"] = recording.status()
    if "cameras" in topics:
        data["cameras"] = cameras.status()
    if "shares" in topics:
        data["shares"] = _shares(snapshot=snapshot)
    return (None if snapshot is None else snapshot.t_ns), data


def _shares(snapshot: anvil.control.Snapshot | None) -> GoodShares:
    return shares.read(
        window=config.load_preferences().health_window,
        recording=recording.status(),
        snapshot=snapshot,
        cameras=cameras.counts(),
        now_s=time.monotonic(),
    )


def _error_context() -> dict[str, dict[str, object]]:
    """What the backend was doing as an error struck, read without the robot's lock, which the thread it struck may
    hold."""
    return {"robot": {"phase": robot.phase, "sim": robot.sim, "driver": robot.driver_fields()["driver"]}}


def _say_stale_page() -> None:
    """Says so when a dev checkout's page build is older than its source, which would otherwise be served as if current;
    the wheel's build is never stale."""
    if FRONTEND is None or FRONTEND.is_relative_to(_PACKAGE):
        return
    built_s = (FRONTEND / "index.html").stat().st_mtime
    changed_s = max(
        (path.stat().st_mtime for path in (FRONTEND.parent / "src").rglob("*") if path.is_file()), default=0
    )
    if changed_s > built_s:
        logger.warning(
            "serving the page built into %s, which its source has changed since; run pnpm build in %s, or ./dev.sh",
            FRONTEND,
            FRONTEND.parent,
        )


class _Started(logging.Filter):
    """Swaps uvicorn's startup lines for the web app's: where to open the page, said once uvicorn listens, and, run by
    hand, how else to run it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.msg == "Application startup complete.":
            return False
        if not str(record.msg).startswith("Uvicorn running on"):
            return True
        on_lan = config.HOST == config.EVERY_INTERFACE
        urls = (
            [f"http://localhost:{config.PORT}", *network.page_urls(port=config.PORT)]
            if on_lan
            else [f"http://{config.HOST}:{config.PORT}"]
        )
        lines = [f"Anvil Web App running on {' or '.join(urls)}"]
        if not service.running_as_service():
            lines.append(f"Add --port to serve on another port: anvil-web serve --port {config.PORT + 1}")
            setup = "full setup, which prepares this machine to drive the arms and starts the web app at every boot"
            if service.UV_TOOL:
                lines.append(f"For {setup}, run anvil-web setup")
            else:
                # The note on a line of its own, so the command above it pastes into a shell as it stands.
                lines += [
                    f"For {setup}, run",
                    "    uv tool install --python 3.12 anvil-web && anvil-web setup",
                    "    (uvx won't work for this)",
                ]
        for line in lines:
            logging.getLogger(record.name).info(line)
        return False


_STARTED = _Started()


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    errors.watch_backend(context=_error_context)
    stalls.watch()
    # Down as the backend starts, so on what the robot comes up next: the sim where this host has no hardware to drive,
    # whatever a saved preference says, which is left as it was saved.
    robot.sim = config.load_preferences().sim or anvil.hw.host_unsupported() is not None
    # uvicorn's own logger, which its startup lines go to on the console, so these sit in line with them.
    uvicorn_logger = logging.getLogger("uvicorn.error")
    uvicorn_logger.info(
        "anvil-web %s (anvil %s, %s) on %s, %s",
        service.WEB_VERSION,
        Version(service.SDK_VERSION),
        "a service" if service.running_as_service() else "run by hand",
        platform.machine(),
        f"Activate brings the robot up in the sim, on {config.SIM_WORLD.address or 'a server of its own'}"
        if robot.sim
        else "Activate brings the robot up on the hardware",
    )
    uvicorn_logger.addFilter(_STARTED)
    _say_stale_page()
    _say_unclean_stop()
    _track_update()
    _follow_preferences(preferences=config.load_preferences())
    requests = threading.Thread(target=_serve_requests, name="requests", daemon=True)
    requests.start()
    hub.start(sample=_sample)
    compressor.start()
    fault_replays.start()
    releases.start()
    watchdog.ready(loop=asyncio.get_running_loop())
    async with agent_mcp.serving(mcp=AGENT_MCP):
        startup_s = round(time.monotonic() - anvil_web.IMPORTED_S, 2)
        track(
            event="Web App Started",
            properties={"startup_s": startup_s, "service": service.running_as_service(), "sim": robot.sim},
        )
        yield
    logger.info("shutting down with the robot %s", robot.phase)
    await asyncio.to_thread(releases.stop)
    await asyncio.to_thread(gloves.close)
    await asyncio.to_thread(exporter.stop)
    await asyncio.to_thread(compressor.stop)
    await asyncio.to_thread(fault_replays.stop)
    # A burn-in holds the robot until it is stopped: stopped, it goes back to rest and lets the close below have it.
    if burn_ins.running:
        burn_ins.ask(what="stop")
    await asyncio.to_thread(enabled.release)
    # An automatic run is held rather than let go, which would drop its arm.
    await asyncio.to_thread(zeroings.close)
    # Shutting down with the drives enabled would drop the arms where they are; the way back is the dehome.
    await asyncio.to_thread(robot.close)
    await asyncio.to_thread(hub.stop)
    robot.requests.put(None)
    await asyncio.to_thread(requests.join)


def _say_unclean_stop() -> None:
    """Deals with what the backend before this one left behind when it stopped without bringing the robot down: the
    drives it left enabled are taken back, off the startup's path since reading the buses takes a second, and the
    episode it was recording is said to be cut short."""
    if config.UP_MARKER_PATH.exists() and robot.sim:
        logger.warning(
            "a backend on metal stopped without bringing the robot down (up since %s), and the sim is chosen now, so "
            "this one leaves the drives as they are: they may still be enabled and holding",
            config.UP_MARKER_PATH.read_text(),
        )
        config.UP_MARKER_PATH.unlink()
    if config.UP_MARKER_PATH.exists():
        kwargs = {"up_since": config.UP_MARKER_PATH.read_text()}
        threading.Thread(target=robot.take_back, kwargs=kwargs, name="take-back", daemon=True).start()
    if config.RECORDING_MARKER_PATH.exists():
        message = f"the backend stopped while recording {config.RECORDING_MARKER_PATH.read_text()}, which was cut short"
        hub.event(kind="recording", message=message)
        config.RECORDING_MARKER_PATH.unlink()


def _track_update() -> None:
    """Records how the update the backend before this one started went: whether this one runs other releases."""
    if not config.UPDATE_MARKER_PATH.exists():
        return
    updated_from = json.loads(config.UPDATE_MARKER_PATH.read_text())
    config.UPDATE_MARKER_PATH.unlink()
    now = {"web": service.WEB_VERSION, "sdk": service.SDK_VERSION}
    properties = {"from": updated_from, "to": now, "updated": updated_from != now}
    track(event="Software Update Finished", properties=properties)


class _NotFiniteError(ValueError):
    """A number in a request's JSON that is not finite, by the text it was written as."""


def _finite(token: str) -> float:
    number = float(token)
    if not math.isfinite(number):
        raise _NotFiniteError(token)
    return number


def _within_float(token: str) -> int:
    # An integer no float holds is refused as 1e400 is; past Python's digit limit `int` refuses it itself.
    try:
        number = int(token)
        float(number)
    except (ValueError, OverflowError):
        raise _NotFiniteError(token) from None
    return number


def _not_a_number(token: str) -> float:
    raise _NotFiniteError(token)


class _FiniteJsonRequest(Request):
    """A request whose JSON body is refused, as a body that is not JSON is, where it holds `NaN`, `Infinity` or a
    number, integer or not, past a float's range: Python reads them, but JSON has no such numbers and every check past
    here takes them for finite ones."""

    async def json(self) -> Any:  # noqa: ANN401  any JSON
        body = await self.body()
        try:
            return json.loads(body, parse_float=_finite, parse_int=_within_float, parse_constant=_not_a_number)
        except _NotFiniteError as error:
            token = str(error)
            shown = token if len(token) <= MAX_SHOWN_NUMBER_CHARS else f"{token[:MAX_SHOWN_NUMBER_CHARS]}…"
            message = f"{shown} is not a finite number, and JSON has no other kind; give a finite one"
            text = body.decode(errors="replace")
            raise json.JSONDecodeError(message, text, text.find(token)) from None


class _FiniteJsonRoute(APIRoute):
    """A route that reads its body as `_FiniteJsonRequest` does."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            return await handler(_FiniteJsonRequest(scope=request.scope, receive=request.receive))

        return handle


# FastAPI's own OpenTelemetry hook is off: nothing here sets it up, and it reaches into opentelemetry-api internals that
# a release can change under it, failing every request.
app = FastAPI(
    title="anvil",
    version=service.WEB_VERSION,
    lifespan=_lifespan,
    telemetry={"tracing": False, "metrics": False, "logs": False},
)
# Every refusal and failure has the one body, whatever the status.
api = APIRouter(
    prefix="/api/v1",
    route_class=_FiniteJsonRoute,
    responses={
        "4XX": {"model": ErrorBody, "description": "Refused: `code` says why, `message` what to do"},
        "5XX": {"model": ErrorBody, "description": "Failed: `code` says where, `message` what happened"},
    },
)
# The robot and the docs over MCP, for a coding agent.
AGENT_MCP = agent_mcp.server(docs=DOCS, app=app)


@app.exception_handler(ApiError)
def _api_error(_request: Request, error: ApiError) -> JSONResponse:
    _track_refused(request=_request, status_code=error.status_code, code=error.body.code)
    return JSONResponse(status_code=error.status_code, content=error.body.model_dump(mode="json", exclude_none=True))


def _track_refused(request: Request, status_code: int, code: str) -> None:
    """Records an action the operator asked for and was refused, by its route and code: where people get stuck. A read
    is left out, since a page polls one, and the message, which can name a file. The same refusal is recorded once a
    minute at most, with how many there were since, as a client streaming commands is refused at its own rate."""
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    route = request.scope.get("route")
    refusal = (request.method, route.path if isinstance(route, Route) else None, code)
    now_s = time.monotonic()
    with _REFUSALS_LOCK:
        recorded_at_s, count = _REFUSALS.get(refusal, (-REFUSAL_REPEAT_S, 0))
        if now_s - recorded_at_s < REFUSAL_REPEAT_S:
            _REFUSALS[refusal] = (recorded_at_s, count + 1)
            return
        _REFUSALS[refusal] = (now_s, 0)
    method, route_path, _ = refusal
    properties = {"method": method, "route": route_path, "status": status_code, "code": code, "count": count + 1}
    track(event="Request Refused", properties=properties)


@app.exception_handler(anvil.Error)
@app.exception_handler(ValidationError)
def _refused(_request: Request, error: Exception) -> JSONResponse:
    """What `anvil` raises is a refusal with the library's own message, or the failure a client can act on that its
    class names; a panic caught at its boundary is a bug. A model refuses what it is handed alike. A plain ValueError or
    RuntimeError is a bug, which `_AnsweringBugs` answers."""
    if isinstance(error, anvil.PanicError):
        # The SDK has reported the panic itself, so this line carries no traceback for `errors` to report again.
        logger.error("%s %s panicked in the SDK: %s", _request.method, _request.url.path, error)
        return _internal(_request=_request, error=error)
    status_code, code = next(
        ((status_code, code) for raised, status_code, code in _ANSWERED if isinstance(error, raised)), (422, "refused")
    )
    message = _validation_text(errors=error.errors(include_url=False)) if isinstance(error, ValidationError) else None
    body = ErrorBody(code=code, message=message or str(error))
    _track_refused(request=_request, status_code=status_code, code=code)
    return JSONResponse(status_code=status_code, content=body.model_dump(mode="json", exclude_none=True))


def _internal(_request: Request, error: Exception) -> JSONResponse:
    """Anything else is a bug here, said with its message rather than swallowed."""
    body = ErrorBody(code=ErrorCode.INTERNAL, message=f"{type(error).__name__}: {error}")
    return JSONResponse(status_code=500, content=body.model_dump(mode="json", exclude_none=True))


class _AnsweringBugs:
    """Answers what a request raised that no handler maps, a bug, as a 500 with its message, logging it with its
    traceback for `errors` to report. Starlette's own catch-all raises it on after answering, and uvicorn then closes
    the connection a client sends its next request on."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def sending(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, receive, sending)
        except Exception as error:
            # Half an answer cannot become another; the connection goes as Starlette's would.
            if started:
                raise
            logger.exception("%s %s failed", scope["method"], scope["path"])
            await _internal(_request=Request(scope=scope), error=error)(scope, receive, send)


class _Watched:
    """Watches each request as `stalls` does until its answer starts: a streamed body runs as long as it is read."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        work = stalls.start(on=f"{scope['method']} {scope['path']}")

        async def sending(message: Message) -> None:
            if message["type"] == "http.response.start":
                stalls.finish(work=work)
            await send(message)

        try:
            await self._app(scope, receive, sending)
        finally:
            stalls.finish(work=work)


class _HeadersSent(Exception):  # noqa: N818  not an error: how a HEAD stops its GET once the headers are out
    """Stops the GET a HEAD runs once its headers are sent, before a body is made."""


class _Head:
    """Answers HEAD on every path that takes GET, the page's among them, as GET with no body; FastAPI registers GET
    alone. The GET is stopped as its headers go out, so a streamed body, an archive's tar, is never read."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self._app(scope, receive, send)
            return

        async def headers_only(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.start":
                await send({"type": "http.response.body", "body": b""})
                raise _HeadersSent

        with suppress(_HeadersSent):
            await self._app({**scope, "method": "GET"}, receive, headers_only)


class _Capped:
    """Refuses a request whose body runs past `MAX_BODY_BYTES` with a 413 as the bytes arrive, before it is read whole:
    every body the API takes is JSON a person or a program states, and one far bigger is a mistake or an attack. An
    upload of files, one of `UPLOAD_ROUTES`, may run to `MAX_UPLOAD_BYTES`."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        upload = (scope["method"], scope["path"]) in UPLOAD_ROUTES
        most_bytes = MAX_UPLOAD_BYTES if upload else MAX_BODY_BYTES
        received_bytes = 0

        async def capped() -> Message:
            nonlocal received_bytes
            message = await receive()
            received_bytes += len(message.get("body", b""))
            if received_bytes > most_bytes:
                detail = (
                    f"the upload runs past {most_bytes // 2**30} GiB; simplify its meshes and upload it again"
                    if upload
                    else f"the body runs past {most_bytes // 2**20} MiB; send less at once"
                )
                raise HTTPException(status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE, detail=detail)
            return message

        await self._app(scope, capped, send)


app.add_middleware(_AnsweringBugs)
app.add_middleware(_Watched)
app.add_middleware(_Head)
app.add_middleware(_Capped)

# Starlette's own refusals by status, each with the code it is answered with; any other status it refuses with is a
# request it could not read.
_STARLETTE_CODES = {404: ErrorCode.NOT_FOUND, 405: ErrorCode.METHOD_NOT_ALLOWED, 413: ErrorCode.TOO_LARGE}


@app.exception_handler(StarletteHTTPException)
def _http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
    """What Starlette refuses before a route runs, a method the path does not take or a body it cannot parse, in the
    shape every other error has. A 405 allows every method some route takes the path by, where Starlette names only
    the first route's."""
    code = _STARLETTE_CODES.get(error.status_code, ErrorCode.BAD_REQUEST)
    body = ErrorBody(code=code, message=f"{request.method} {request.url.path}: {error.detail}")
    headers = error.headers
    if error.status_code == HTTPStatus.METHOD_NOT_ALLOWED:
        allowed = _allowed(scope=request.scope)
        if not allowed:
            # An API path no route takes by any method, which only the page's caught.
            body = ErrorBody(
                code=ErrorCode.NOT_FOUND, message=f"no route {request.url.path}; the API's routes are at /docs"
            )
            return JSONResponse(
                status_code=HTTPStatus.NOT_FOUND, content=body.model_dump(mode="json", exclude_none=True)
            )
        headers = {**(headers or {}), "Allow": ", ".join(allowed)}
    return JSONResponse(
        status_code=error.status_code, content=body.model_dump(mode="json", exclude_none=True), headers=headers
    )


def _allowed(scope: Scope) -> list[str]:
    """The methods some route takes `scope`'s path by, HEAD wherever GET is; the page's GET only off the API's paths."""
    path = scope["path"]
    on_api = path == "/api" or path.startswith("/api/")
    methods: set[str] = set()
    # The API's own, which the app holds as one router.
    for route in [*app.routes, *api.routes]:
        if not isinstance(route, Route) or (on_api and route.endpoint is get_page):
            continue
        if route.matches(scope)[0] != Match.NONE:
            methods |= route.methods or set()
    if "GET" in methods:
        methods.add("HEAD")
    return sorted(methods)


@app.exception_handler(RequestValidationError)
def _invalid(_request: Request, error: RequestValidationError) -> JSONResponse:
    # Each error's place starts with the part of the request it is in: the body, the query, the path.
    errors = [{**said, "loc": said["loc"][1:]} for said in error.errors()]
    body = ErrorBody(code=ErrorCode.REFUSED, message=_validation_text(errors=errors))
    return JSONResponse(status_code=422, content=body.model_dump(mode="json", exclude_none=True))


def _validation_text(errors: Sequence[Mapping[str, Any]]) -> str:
    """Pydantic's errors as a person reads them: each field, what is wrong with it, and the value it was given, e.g.
    `gain_slew_s should be less than or equal to 10, not 20` for pydantic's `Input should be ...`."""
    said = []
    for error in errors:
        field = ".".join(str(part) for part in error["loc"]) or "the body"
        if error["type"] == "extra_forbidden":
            said.append(f"{field} is not a field of this request")
            continue
        if error["type"] == "json_invalid":
            said.append(f"the body is not JSON at character {error['loc'][-1]}: {error['ctx']['error']}")
            continue
        if error["type"] == "missing":
            said.append(f"{field} is missing")
            continue
        _, _, should = error["msg"].partition(" ")
        wrong = f"{field} {should}" if should.startswith("should ") else f"{field}: {error['msg']}"
        given = error.get("input")
        plain = given is None or isinstance(given, (str, int, float, bool))
        said.append(wrong + (f", not {json.dumps(given)}" if plain else ""))
    return "; ".join(said)


@api.get("/robot")
def get_robot() -> RobotStatus:
    """The robot's phase, and the loop's numbers while there is a loop to read."""
    return robot.status()


@api.get("/robot/fault-replay")
def get_robot_fault_replay() -> FaultReplay | None:
    """The loop's last seconds before the robot's latest fault, since the backend started; `null` before any."""
    return fault_replays.latest


@api.post("/robot")
def post_robot() -> RobotStatus:
    """Brings the robot up: the readiness check on metal, the drives enabled and the loop started under `joint`,
    holding where the arms are, each controller on the tuning profile it was last switched to. Nothing moves. With
    strict start on, as it is unless turned off, a drive, CAN interface or camera that does not answer refuses it with
    `readiness_failed`, a gripper's drive aside; off, the robot comes up without what did not answer, which is never
    driven and holds no motion of the rest up."""
    _refuse_while_updating()
    # Lit up to tell an arm by a page that closed before turning them off: bringing the robot up is the end of that.
    enabled.release()
    # A scene chosen since the sim's world was set up takes its place now, while nothing drives it, and the cameras
    # watching the old one follow the robot into the new.
    if robot.sim and robot.phase == Phase.DOWN:
        cameras.follow_world(robot=load_workcell().robot)
    return robot.up()


@api.put("/robot/external/commanded", status_code=204)
def put_robot_external_commanded(body: ExternalPositions) -> None:
    """Commands the joints of an external gripper, one the customer's own code drives, to positions, as
    `anvil.control.Runtime.command_external` does: the customer's code reads the command off the `state` topic and
    drives the gripper there, and in the sim the sim does. It stands until the joint is commanded again. Only while the
    robot is up; a name that is not one of the robot's external joints, `GET /workcell/urdf/joints`' with `external`
    set, is refused and nothing is commanded."""
    _runtime_up().command_external(q=body.q)


@api.put("/robot/external/reported", status_code=204)
def put_robot_external_reported(body: ExternalPositions) -> None:
    """Tells the stack where the joints of an external gripper stand, as `anvil.control.Runtime.report_external` does:
    the viewer draws the gripper there and a recording keeps it beside each tick, until the joint is reported again,
    where the sim does not measure it itself. Only while the robot is up; refused as `PUT /robot/external/commanded`
    is."""
    _runtime_up().report_external(q=body.q)


def _runtime_up() -> anvil.control.Runtime:
    """The robot's runtime; refused while the robot is down."""
    runtime = robot.runtime
    if runtime is None:
        raise ApiError(status_code=409, code="no_robot", message=NOT_UP)
    return runtime


@api.put("/robot/sim")
def put_robot_sim(body: SimChoice) -> RobotStatus:
    """Chooses what Activate brings the robot up on, the sim or the drives on the CAN links, kept for the next start.
    Only while the robot is down: up, it stays on what it came up on. Open cameras follow at once, and choosing the
    drives closes the sim's world, which is set up again as Activate or a camera next wants it. The drives are refused
    on a host that cannot drive them, as `hardware_unsupported` in `GET /robot` says."""
    if not body.sim:
        _refuse_without_hardware()
    if robot.phase != Phase.DOWN:
        message = f"the robot is {robot.phase}, on what it came up on; switch once it is down"
        if robot.phase != Phase.STOPPING:
            message = f"the robot is {robot.phase}, on what it came up on; DELETE /robot (Deactivate) before switching"
        raise ApiError(status_code=409, code="robot_up", message=message)
    with robot.held_down(doing="the robot is being switched between the sim and the hardware"):
        if body.sim != robot.sim:
            config.update_preferences(change=lambda preferences: preferences.model_copy(update={"sim": body.sim}))
            robot.sim = body.sim
            cameras.follow()
            if not body.sim:
                config.SIM_WORLD.close()
            on = "in the sim" if body.sim else "on the hardware"
            hub.event(kind="settings", message=f"POST /robot (Activate) brings the robot up {on} now")
    return robot.status()


@api.get("/robot/sim/scenes")
def get_robot_sim_scenes(stand: anvil.workcell.Stand | None = None) -> list[str]:
    """The scenes the sim can stand a robot on `stand` in, by name, which the preferences' `sim_scene` chooses from for
    the next Activate: the workbench scenes the sim ships, to a robot on a stand, and none to one on no stand, whose
    `stand` is left out; a `sim_scene` of `null` stands a robot on its stand."""
    return offered_scenes(stand=stand)


@api.post("/robot/sim/window", status_code=204)
def post_robot_sim_window() -> None:
    """Opens MuJoCo's window on the sim's world, on the machine the sim runs on, setting the world up first if nothing
    has yet; one already open stays as it is. Only while the sim is chosen."""
    if not robot.sim:
        raise ApiError(
            status_code=409, code="not_sim", message="the hardware is chosen; choose the sim to open its window"
        )
    config.SIM_WORLD.world(robot=(robot.workcell or load_workcell()).robot).show_window()


@api.post("/robot/sim/reset-props", status_code=204)
def post_robot_sim_reset_props() -> None:
    """Puts every loose body of the sim's scene, what the arms knocked off the bench, back where the scene sets it, at
    rest; the robot is left as it is, up and driven or down. Only while the sim is chosen."""
    _sim_world().reset_props()


@api.get("/robot/sim/view", response_class=Response, responses=_bytes(media_type="image/jpeg"))
def get_robot_sim_view(width_px: int = 768, height_px: int = 576) -> Response:
    """One JPEG of the sim's world through its free camera, the view the Sim tab shows, from where
    `PUT /robot/sim/free-camera` last put it. Only while the sim is chosen. A size outside 64 to 1920 by 64 to 1200 px
    is rendered at the nearest inside it."""
    jpeg = sim_view.snapshot(world=_sim_world(), width_px=width_px, height_px=height_px)
    return Response(content=jpeg, media_type="image/jpeg")


@api.get("/robot/sim/free-camera")
def get_robot_sim_free_camera() -> anvil.sim.FreeCamera:
    """Where the sim's free camera looks from. Only while the sim is chosen."""
    return _sim_world().free_camera()


@api.put("/robot/sim/free-camera")
def put_robot_sim_free_camera(body: anvil.sim.FreeCamera) -> anvil.sim.FreeCamera:
    """Moves the sim's free camera, the one the Sim tab orbits too. Only while the sim is chosen."""
    sim_world = _sim_world()
    sim_world.set_free_camera(free_camera=body)
    return sim_world.free_camera()


@api.post("/robot/sim/pick")
def post_robot_sim_pick(body: SimPick) -> SimPicked | None:
    """What the sim's free camera sees at a point of its picture, `null` where only sky is. Only while the sim is
    chosen."""
    sim_world = _sim_world()
    picked = sim_world.pick(x_frac=body.x_frac, y_frac=body.y_frac, aspect_ratio=body.aspect_ratio)
    if picked is None:
        return None
    in_world = anvil.kinematics.Pose(position=picked.point_m, orientation=(0.0, 0.0, 0.0, 1.0))
    in_robot = sim_world.robot_pose.inverse().compose(other=in_world)
    return SimPicked(body=picked.body, point_m=picked.point_m, robot_point_m=tuple(in_robot.position))


def _sim_world() -> anvil.sim.World:
    """The sim's world, set up for the robot if nothing has yet; refused while the hardware is chosen."""
    if not robot.sim:
        raise ApiError(
            status_code=409, code="not_sim", message="the hardware is chosen; choose the sim to see its world"
        )
    return config.SIM_WORLD.world(robot=(robot.workcell or load_workcell()).robot)


@api.websocket("/sim/view")
async def sim_view_socket(websocket: WebSocket) -> None:
    """The sim's world through its free camera, as JPEGs, moved as the page asks; see `sim_view`."""
    await sim_view.serve(websocket=websocket, world=_sim_world)


@api.delete("/robot", status_code=202, responses=NOTHING_THERE, response_model=None)
def delete_robot(body: RobotDown | None = None) -> Response | None:
    """Brings the robot down: the homing run backwards to rest first unless `dehome` is false, then the loop stopped and
    the drives disabled. Answered at once; `GET /robot` says when it is down."""
    if not robot.down(dehome=body is None or body.dehome):
        return Response(status_code=204)
    return None


@api.post("/robot/home", status_code=202)
def post_home() -> None:
    """Plays the homing run each arm's description states, from where the arms are. Answered at once."""
    robot.home()


@api.post("/robot/rehome", status_code=202)
def post_rehome() -> None:
    """Goes straight back to the last row of the homing run. Answered at once."""
    robot.rehome()


@api.post("/robot/dehome", status_code=202)
def post_dehome() -> None:
    """Plays the homing run backwards, to rest. Answered at once."""
    robot.dehome()


@api.post("/robot/controller")
def post_controller(body: ControllerChoice) -> RobotStatus:
    """Makes `controller` active, warm-started from what is on the wire, so nothing steps. Refused while a driver is
    attached."""
    return robot.switch_controller(controller=body.controller)


@api.post("/robot/estop")
async def post_estop() -> RobotStatus:
    """Freezes the arms where they are, whatever the robot is doing, torque on: a software stop, which the robot's own
    power switch is the hardware one beside. `POST /robot/release` goes on from there."""
    # On the event loop, so slow routes holding every worker thread cannot queue the stop behind them.
    return robot.estop()


@api.post("/robot/release")
def post_release() -> RobotStatus:
    """After the e-stop: the robot active again under `joint`, holding where the arms froze, with no driver attached.
    Refused after a fault, which only bringing the robot down recovers."""
    return robot.release()


@api.post("/robot/hold")
def post_hold() -> RobotStatus:
    """Detaches the driver, if one is attached, and holds the arms where they are under `joint`."""
    return robot.hold()


@api.get("/controllers")
def get_controllers() -> list[ControllerStatus]:
    active = robot.active()
    return [ControllerStatus(name=name, active=name == active) for name in robot.controllers]


@api.get("/controllers/{controller}/settings")
def get_settings(controller: str) -> ControllerSettings:
    """What `controller` runs now, as its settings type states it."""
    return robot.settings(controller=controller)


@api.patch("/controllers/{controller}/settings")
def patch_settings(controller: str, patch: Annotated[dict[str, Any], Body()]) -> ControllerSettings:
    """A JSON merge-patch over the controller's settings, taken at once, its gains ramping there over the `gain_slew_s`
    preference. The controller stays on its tuning profile, which the patch is a change to that nothing keeps: the next
    robot up starts on the profile as saved. Refused for an arm's `guards.limits.position` other than true, since every
    joint is held to its travel, and for a `guards.gain_slew_ns` other than the `gain_slew_s` preference sets."""
    return robot.configure(controller=controller, patch=patch)


@api.post("/controllers/{controller}/settings/save")
def post_settings_save(controller: str) -> Workcell:
    """Saves the tuning `controller` runs now into the saved workcell, which a robot brought up next runs: each chain
    joint's gains into that controller's section of its arm's tuning, the gravity corrections and the gripper's gains
    and assist, which every controller reads, onto the arm; `ee_pose`'s rest posture goes into its section's IK too,
    and its other IK parameters are not kept."""
    workcell = robot.save_settings(controller=controller)
    return json.loads(workcell.to_json())


@api.get("/controllers/{controller}/settings/calibration")
def get_settings_calibration(controller: str) -> CalibrationSaved:
    """Whether the saved workcell holds the calibration `controller` runs, each chain joint's gravity correction and
    `ee_pose`'s rest posture: `POST .../save-calibration` saves it."""
    return CalibrationSaved(saved=robot.calibration_saved(controller=controller))


@api.post("/controllers/{controller}/settings/save-calibration")
def post_settings_save_calibration(controller: str) -> Workcell:
    """Saves into the saved workcell what `controller` runs that is the robot's own and no profile's: each chain
    joint's gravity correction, onto the arm, and `ee_pose`'s rest posture, into its section's IK. Its gains, speeds
    and gripper settings are left as the workcell has them."""
    workcell = robot.save_calibration(controller=controller)
    return json.loads(workcell.to_json())


@api.post("/controllers/{controller}/settings/reset")
def post_settings_reset(controller: str) -> ControllerSettings:
    """Retunes the controller back to the workcell's tuning, which it came up with; it is then on no profile."""
    at_up = robot.reset_settings(controller=controller)
    tuning.forget_active(controller=controller)
    return at_up


@api.get("/tuning/profiles")
def get_tuning_profiles() -> TuningProfiles:
    """Every tuning profile and the arm and gripper presets they are made of, judged against the robot that is up,
    else the saved workcell's: its arms and the controllers it holds. With no workcell saved, they are unjudged."""
    return _tuning_view(store=_tuning_load())


@api.post("/tuning/profiles")
def post_tuning_profile(body: TuningProfileCreate) -> TuningProfileView:
    """Makes a profile of an arm preset and a gripper preset, to switch to, answering it; nothing is retuned until it
    is."""
    if body.controller not in CONTROLLERS:
        message = f"there is no {body.controller} controller; a profile is one of {', '.join(CONTROLLERS)}'s"
        raise ApiError(status_code=422, code="refused", message=message)
    store, profile = _tuning_edit(
        change=lambda store: tuning.add_profile(
            store=store,
            name=body.name,
            controller=body.controller,
            arm_preset_id=body.arm_preset,
            gripper_preset_id=body.gripper_preset,
        )
    )
    hub.event(kind="settings", message=f"the {profile.name} profile was made for the {body.controller} controller")
    return _profile_view(store=store, profile=profile)


@api.patch("/tuning/profiles/{profile_id}")
def patch_tuning_profile(profile_id: int, body: TuningProfilePatch) -> TuningProfileView:
    """Changes the profile as `body` says, answering it as changed."""

    def change(store: config.TuningStore) -> config.TuningProfile:
        profile = tuning.profile(store=store, profile_id=profile_id)
        if body.arm_preset is not None:
            arms = tuning.arm_preset(store=store, preset_id=body.arm_preset)
            if arms.controller != profile.controller:
                message = (
                    f"the {arms.name} arm preset is the {arms.controller} controller's, not {profile.controller}'s"
                )
                raise ApiError(status_code=422, code="refused", message=message)
            # The profile a controller is on is applied again once saved, so one that would not fit is refused unsaved.
            if robot.workcell is not None and store.active.get(profile.controller) == profile.id:
                tuning.refuse_unfit(
                    profile=profile, preset=arms, workcell=robot.workcell, controllers=robot.controllers
                )
            profile.arm_preset = arms.id
        if body.name is not None:
            taken = [
                one.name for one in store.profiles if one.controller == profile.controller and one.id != profile.id
            ]
            tuning.unique_name(taken=taken, name=body.name)
            profile.name = body.name
        if "gripper_preset" in body.model_fields_set:
            if body.gripper_preset is not None:
                tuning.gripper_preset(store=store, preset_id=body.gripper_preset)
            profile.gripper_preset = body.gripper_preset
        return profile

    store, profile = _tuning_edit(change=change)
    # A new name alone changes no gain, so the controller on the profile is left as it is.
    if body.arm_preset is not None or "gripper_preset" in body.model_fields_set:
        _reapply(store=store, profiles=[profile])
    hub.event(kind="settings", message=f"the {profile.name} profile was changed")
    return _profile_view(store=store, profile=profile)


@api.delete("/tuning/profiles/{profile_id}", status_code=204)
def delete_tuning_profile(profile_id: int) -> None:
    """Deletes the profile; a controller on it stays tuned as it is, on no profile. Its presets are kept."""

    def change(store: config.TuningStore) -> config.TuningProfile:
        profile = tuning.profile(store=store, profile_id=profile_id)
        store.profiles.remove(profile)
        if store.active.get(profile.controller) == profile.id:
            del store.active[profile.controller]
        return profile

    _, profile = _tuning_edit(change=change)
    hub.event(kind="settings", message=f"the {profile.name} profile was deleted")


@api.post("/tuning/profiles/{profile_id}/apply")
def post_tuning_profile_apply(profile_id: int) -> TuningProfileView:
    """Retunes the profile's controller to it, its gains ramping there over the `gain_slew_s` preference, and keeps
    it as the profile the controller is on, which the next robot up starts it on; with the robot down, only keeps it.
    Answers the profile, now `active`, either way; `GET /controllers/{controller}/settings` reads what runs. Refused
    for one that does not fit the robot."""
    _apply_profile(profile_id=profile_id)
    store = _tuning_load()
    return _profile_view(store=store, profile=tuning.profile(store=store, profile_id=profile_id))


@api.post("/tuning/shipped/restore")
def post_tuning_shipped_restore() -> TuningProfiles:
    """Puts the profiles and presets every robot ships with back as shipped, those changed and those deleted, and
    answers every profile and preset there then is. The operator's own are left alone, and a controller on a profile
    put back is applied it again."""
    tuning.restore_shipped()
    store = _tuning_load()
    _reapply(store=store, profiles=[profile for profile in store.profiles if tuning.is_shipped(profile.id)])
    hub.event(kind="settings", message="the shipped tuning profiles were put back as shipped")
    return _tuning_view(store=store)


@api.post("/tuning/arm-presets")
def post_arm_preset(body: ArmPresetCreate) -> ArmPresetView:
    """Saves a preset of the arm gains `body` gives, else of those the controller runs now, answering it.
    With none given it is refused while the robot is down."""
    if body.tuning is None:
        workcell, settings = _running_workcell(), robot.settings(controller=body.controller)
    else:
        workcell, settings = _given(given=body.tuning)
    store, added = _tuning_edit(
        change=lambda store: tuning.add_arm_preset(
            store=store, name=body.name, controller=body.controller, settings=settings, workcell=workcell
        )
    )
    hub.event(kind="settings", message=f"the {added.name} arm preset was saved for the {body.controller} controller")
    return _arm_preset_view(store=store, preset=added)


@api.patch("/tuning/arm-presets/{preset_id}")
def patch_arm_preset(preset_id: int, body: ArmPresetPatch) -> ArmPresetView:
    """Renames the arm preset, and gives it new gains, as `body` says, answering it as changed."""
    given = None if body.tuning is None else _given(given=body.tuning)

    def change(store: config.TuningStore) -> config.ArmPreset:
        preset = tuning.arm_preset(store=store, preset_id=preset_id)
        if body.name is not None:
            taken = [
                one.name for one in store.arm_presets if one.controller == preset.controller and one.id != preset.id
            ]
            tuning.unique_name(taken=taken, name=body.name)
            preset.name = body.name
        if given is not None:
            workcell, settings = given
            preset.arms = tuning.captured_arms(settings=settings, workcell=workcell)
        elif body.capture:
            settings = robot.settings(controller=preset.controller)
            preset.arms = tuning.captured_arms(settings=settings, workcell=_running_workcell())
        return preset

    store, preset = _tuning_edit(change=change)
    _reapply(store=store, profiles=tuning.with_arm_preset(store=store, preset_id=preset.id))
    hub.event(kind="settings", message=f"the {preset.name} arm preset was changed")
    return _arm_preset_view(store=store, preset=preset)


@api.delete("/tuning/arm-presets/{preset_id}", status_code=204)
def delete_arm_preset(preset_id: int) -> None:
    """Deletes the arm preset; refused while a profile is made with it."""

    def change(store: config.TuningStore) -> config.ArmPreset:
        preset = tuning.arm_preset(store=store, preset_id=preset_id)
        made_with = tuning.with_arm_preset(store=store, preset_id=preset.id)
        tuning.unused(made_with=made_with, what=f"the {preset.name} preset")
        store.arm_presets.remove(preset)
        return preset

    _, preset = _tuning_edit(change=change)
    hub.event(kind="settings", message=f"the {preset.name} arm preset was deleted")


@api.post("/tuning/gripper-presets")
def post_gripper_preset(body: GripperPresetCreate) -> GripperPresetView:
    """Saves a preset of the gripper settings `body` gives, else of those the controller runs now, answering it. With
    none given it is refused while the robot is down."""
    if body.tuning is None:
        workcell, settings = _running_workcell(), robot.settings(controller=body.controller)
    else:
        workcell, settings = _given(given=body.tuning)
    store, added = _tuning_edit(
        change=lambda store: tuning.add_gripper_preset(
            store=store, name=body.name, settings=settings, workcell=workcell, gripper=body.gripper
        )
    )
    hub.event(kind="settings", message=f"the {added.name} gripper preset was saved")
    return _gripper_preset_view(store=store, preset=added)


@api.patch("/tuning/gripper-presets/{preset_id}")
def patch_gripper_preset(preset_id: int, body: GripperPresetPatch) -> GripperPresetView:
    """Renames the gripper preset, and gives it new settings, as `body` says, answering it as changed."""
    if body.tuning is not None:
        workcell, settings = _given(given=body.tuning)
    elif body.capture_from is not None:
        workcell, settings = _running_workcell(), robot.settings(controller=body.capture_from)
    else:
        workcell, settings = None, None

    def change(store: config.TuningStore) -> config.GripperPreset:
        preset = tuning.gripper_preset(store=store, preset_id=preset_id)
        if body.name is not None:
            taken = [one.name for one in store.gripper_presets if one.gripper == preset.gripper and one.id != preset.id]
            tuning.unique_name(taken=taken, name=body.name)
            preset.name = body.name
        if settings is not None and workcell is not None:
            captured = tuning.captured_gripper(settings=settings, workcell=workcell, gripper=preset.gripper)
            fields = ("kp", "kd", "assist", "arms")
            preset.kp, preset.kd, preset.assist, preset.arms = (captured[field] for field in fields)
        return preset

    store, preset = _tuning_edit(change=change)
    _reapply(store=store, profiles=tuning.with_gripper_preset(store=store, preset_id=preset.id))
    hub.event(kind="settings", message=f"the {preset.name} gripper preset was changed")
    return _gripper_preset_view(store=store, preset=preset)


@api.delete("/tuning/gripper-presets/{preset_id}", status_code=204)
def delete_gripper_preset(preset_id: int) -> None:
    """Deletes the gripper preset; refused while a profile is made with it."""

    def change(store: config.TuningStore) -> config.GripperPreset:
        preset = tuning.gripper_preset(store=store, preset_id=preset_id)
        made_with = tuning.with_gripper_preset(store=store, preset_id=preset.id)
        tuning.unused(made_with=made_with, what=f"the {preset.name} preset")
        store.gripper_presets.remove(preset)
        return preset

    _, preset = _tuning_edit(change=change)
    hub.event(kind="settings", message=f"the {preset.name} gripper preset was deleted")


def _reapply(store: config.TuningStore, profiles: list[config.TuningProfile]) -> None:
    """Applies again each of `profiles` its controller is on, so an edit to it or to a preset it is made of runs at
    once; nothing while the robot is down."""
    if robot.workcell is None:
        return
    for profile in profiles:
        if store.active.get(profile.controller) == profile.id:
            _apply_profile(profile_id=profile.id)


def _apply_profile(profile_id: int) -> None:
    """Retunes a profile's controller to it, on the path a click and a headset button share; with the robot down, keeps
    it for the next robot up to start the controller on."""
    store = _tuning_load()
    profile = tuning.profile(store=store, profile_id=profile_id)
    if robot.workcell is None:
        arms = tuning.arm_preset(store=store, preset_id=profile.arm_preset)
        saved = load_workcell()
        tuning.refuse_unfit(
            profile=profile, preset=arms, workcell=saved, controllers=held_controllers(robot_config=saved.robot)
        )
        tuning.remember_active(controller=profile.controller, profile_id=profile.id)
        hub.event(
            kind="settings", message=f"the {profile.controller} controller will start on the {profile.name} profile"
        )
        return
    settings = tuning.applied(
        store=store,
        profile=profile,
        settings=robot.settings(controller=profile.controller),
        workcell=_running_workcell(),
        controllers=robot.controllers,
    )
    robot.configure(controller=profile.controller, patch={"tuning": settings["tuning"]})
    tuning.remember_active(controller=profile.controller, profile_id=profile.id)
    hub.event(kind="settings", message=f"the {profile.controller} controller switched to the {profile.name} profile")


def _judging() -> tuple[anvil.workcell.WorkcellConfig | None, list[str]]:
    """What a tuning is judged against: the workcell the robot is up with, else the saved one, else nothing, and the
    controllers its robot holds."""
    workcell = robot.workcell
    if workcell is not None:
        return workcell, robot.controllers
    if not config.WORKCELL_PATH.exists():
        return None, []
    saved = load_workcell()
    return saved, held_controllers(robot_config=saved.robot)


def _tuning_load() -> config.TuningStore:
    """Every profile and preset, the shipped ones as they are for the robot a tuning is judged against."""
    return tuning.load(workcell=_judging()[0])


def _tuning_edit[T](change: Callable[[config.TuningStore], T]) -> tuple[config.TuningStore, T]:
    return tuning.edit(change=change, workcell=_judging()[0])


def _given(given: list[TunedArm | None]) -> tuple[anvil.workcell.WorkcellConfig, dict[str, Any]]:
    """The tuning a request gave a preset to hold, as a controller's settings carry one, and the workcell whose arms it
    is the tuning of: the one the robot is up with, else the saved one. Refused with neither, or for a tuning that is
    not an entry per arm."""
    workcell = _judging()[0]
    if workcell is None:
        message = "no workcell is saved, so there are no arms for the tuning to be of; save one under Settings first"
        raise ApiError(status_code=404, code="no_workcell", message=message)
    arms = workcell.robot.arms
    if len(given) != len(arms):
        message = f"the tuning has {len(given)} entries and the robot {len(arms)} arms; give one per arm, in its order"
        raise ApiError(status_code=422, code="refused", message=message)
    return workcell, {"tuning": [None if arm is None else arm.model_dump() for arm in given]}


def _tuning_view(store: config.TuningStore) -> TuningProfiles:
    workcell, controllers = _judging()
    return tuning.view(store=store, workcell=workcell, controllers=controllers)


def _profile_view(store: config.TuningStore, profile: config.TuningProfile) -> TuningProfileView:
    workcell, controllers = _judging()
    return tuning.profile_view(store=store, profile=profile, workcell=workcell, controllers=controllers)


def _arm_preset_view(store: config.TuningStore, preset: config.ArmPreset) -> ArmPresetView:
    workcell, controllers = _judging()
    return tuning.arm_preset_view(store=store, preset=preset, workcell=workcell, controllers=controllers)


def _gripper_preset_view(store: config.TuningStore, preset: config.GripperPreset) -> GripperPresetView:
    return tuning.gripper_preset_view(store=store, preset=preset, workcell=_judging()[0])


def _running_workcell() -> anvil.workcell.WorkcellConfig:
    workcell = robot.workcell
    if workcell is None:
        raise ApiError(status_code=409, code="no_robot", message=NOT_UP)
    return workcell


@api.get("/workcell")
def get_workcell() -> Workcell:
    """The saved workcell, as `PUT /workcell` takes it; a 404 when none is saved."""
    return json.loads(load_workcell().to_json())


@api.put("/workcell")
def put_workcell(wire: Annotated[Workcell, Body()]) -> Workcell:
    """Saves the workcell, refused with nothing saved unless its robot composes and each camera rides on a link it has.
    Its robot comes up as saved on the next Activate, and is changed only while it is down, when in the sim it stands in
    the world as saved at once, or a `fault` event says why it did not; its cameras live apart from the robot, so ones
    open follow it at once, opened and closed as it now says, unless an episode is reading them; and a robot up takes
    its keep-out boxes from the collision stop's next look, a box gone taking its rule with it."""
    workcell = anvil.workcell.WorkcellConfig.from_json(wire=json.dumps(wire), strict=True)
    with robot.saving_workcell():
        if robot.phase not in {Phase.DOWN, Phase.FAILED} and workcell.robot != load_workcell().robot:
            _refuse_while_up(doing="changing its robot")
        workcell.save(path=config.WORKCELL_PATH)
        # A box gone takes its rule with it, so a new box of its name starts from the default.
        names = {box.name for box in workcell.keep_out}
        preferences = config.update_preferences(
            change=lambda current: current.model_copy(
                update={
                    "keep_out_rules": {name: rule for name, rule in current.keep_out_rules.items() if name in names}
                }
            )
        )
        # A robot saved while down in the sim stands in its world at once, its lift at the height saved, and what
        # watches the world before follows it into the next. The workcell is saved by then, so a sim that cannot is
        # said, not refused: the next Activate stands it again.
        if robot.sim and robot.phase in {Phase.DOWN, Phase.FAILED}:
            try:
                cameras.follow_world(robot=workcell.robot)
            except anvil.Error as error:
                hub.event(kind="fault", message=f"the sim did not stand the saved workcell's robot: {error}")
        # The cameras open from the robot's workcell while it is up, closed or not now.
        if robot.workcell is not None:
            robot.workcell.cameras = workcell.cameras
        robot.set_collisions(keep_out=workcell.keep_out, preferences=preferences)
    if cameras.cameras is not None and not recording.recording:
        cameras.open()
    hub.event(kind="settings", message="the workcell was saved")
    roles = [arm.role for arm in workcell.robot.arms]
    camera_roles = [camera.role for camera in workcell.cameras]
    track(
        event="Workcell Configured",
        properties={
            "variant": workcell.robot.variant,
            "followers": roles.count(anvil.workcell.Role.FOLLOWER),
            "leaders": roles.count(anvil.workcell.Role.LEADER),
            "scene_cameras": camera_roles.count(anvil.workcell.CameraRole.SCENE),
            "wrist_cameras": camera_roles.count(anvil.workcell.CameraRole.WRIST),
            "keep_out_boxes": len(workcell.keep_out),
        },
    )
    return json.loads(workcell.to_json())


@api.get("/collisions")
def get_collisions() -> Collisions:
    """What happens as the arms close on themselves and on each of the saved workcell's keep-out boxes, and whether
    collision avoidance, still experimental, lets the rules act at all."""
    workcell, preferences = load_workcell(), config.load_preferences()
    return Collisions(
        self_collision=preferences.self_collision,
        within_arm_collision=preferences.within_arm_collision,
        boxes=[
            CollisionBox(
                name=keep_out.name,
                center_m=keep_out.center_m,
                size_m=keep_out.size_m,
                rule=preferences.keep_out_rules.get(keep_out.name, config.CollisionRule()),
            )
            for keep_out in workcell.keep_out
        ],
        collision_avoidance=preferences.collision_avoidance,
    )


@api.put("/collisions")
def put_collisions(collisions: Collisions) -> Collisions:
    """Saves the keep-out boxes into the workcell, in place of the ones it had, and what happens as the arms close on
    each and on themselves into the preferences; a box gone takes its rule with it. A robot up takes them from the
    collision stop's next look, with nothing else about it changed."""
    rules = {box.name: box.rule for box in collisions.boxes}
    with robot.saving_workcell():
        workcell = load_workcell()
        workcell.keep_out = [
            anvil.workcell.KeepOutBox(name=box.name, center_m=box.center_m, size_m=box.size_m)
            for box in collisions.boxes
        ]
        workcell.save(path=config.WORKCELL_PATH)
        preferences = config.update_preferences(
            change=lambda current: current.model_copy(
                update={
                    "self_collision": collisions.self_collision,
                    "within_arm_collision": collisions.within_arm_collision,
                    "keep_out_rules": rules,
                }
            )
        )
        robot.set_collisions(keep_out=workcell.keep_out, preferences=preferences)
    boxes = len(collisions.boxes)
    hub.event(
        kind="settings",
        message=f"the collision settings were saved: the robot itself and {boxes} keep-out box"
        f"{'' if boxes == 1 else 'es'}",
    )
    return get_collisions()


@api.post("/workcell/check")
def post_workcell_check(wire: Annotated[Workcell, Body()]) -> anvil.hw.Report:
    """The readiness check of the workcell given, as `PUT /workcell` takes it, without saving it: whether this hardware
    fits a preset before it is chosen. Holds the robot down while it reads the buses."""
    _refuse_without_hardware()
    return hardware.check(
        robot=robot, workcell=anvil.workcell.WorkcellConfig.from_json(wire=json.dumps(wire), strict=True)
    )


@api.put("/workcell/version")
def put_workcell_version(body: WorkcellVersion) -> Workcell:
    """Saves the workcell with each arm rebuilt as `version` of its family, the shipped description of that build in
    place of the one it had, keeping the gripper it carries: what switching an OpenYAM's mount makes it.
    Everything else about the workcell stays. Refused while the robot is up."""
    with robot.saving_workcell():
        _refuse_while_up(doing="switching its arms' version")
        workcell = load_workcell()
        if workcell.robot.urdf is not None:
            message = "the workcell stands its own URDF, which carries the arms' build; edit it to change their version"
            raise ApiError(status_code=422, code="refused", message=message)
        for arm in workcell.robot.arms:
            rebuilt = anvil.workcell.ArmDescription.shipped(variant=f"{arm.description.family}/v{body.version}")
            # The shipped run, its grips opened to the same share of the gripper kept, read off the arm with none,
            # since the grips it ships with may open past that gripper.
            rebuilt.gripper, rebuilt.home = arm.description.gripper, None
            rebuilt.home = rebuilt.shipped_home()
            arm.description = rebuilt
        workcell.save(path=config.WORKCELL_PATH)
    hub.event(kind="settings", message=f"the workcell's arms were saved as {workcell.robot.variant}")
    return json.loads(workcell.to_json())


@api.post("/workcell/swap")
def post_workcell_swap() -> Workcell:
    """Swaps the buses of a two-sided workcell's arms, for arms whose drives' records do not place them. Refused while
    the robot is up."""
    with robot.saving_workcell():
        _refuse_while_up(doing="swapping its arms' CAN interfaces")
        workcell = load_workcell()
        arms = workcell.robot.arms
        sided = sum(arm.side is not None for arm in arms)
        if len(arms) != 2 or sided != 2:  # noqa: PLR2004  a pair is two
            message = (
                f"a swap is between two arms with sides, and this workcell has {len(arms)} arm(s), {sided} with sides"
            )
            raise ApiError(status_code=422, code="refused", message=message)
        arms[0].bus, arms[1].bus = arms[1].bus, arms[0].bus
        workcell.save(path=config.WORKCELL_PATH)
    hub.event(kind="settings", message="the workcell's arms swapped CAN interfaces")
    return json.loads(workcell.to_json())


@api.get("/workcell/camera-links")
def get_workcell_camera_links() -> list[str]:
    """The saved workcell's robot's camera links, every `*_cam` link of its URDF: where a camera's `link` puts it, and
    what the sim renders as that camera."""
    return load_workcell().robot.camera_links()


@api.get("/workcell/presets/{name}/camera-links")
def get_workcell_preset_camera_links(name: str) -> list[str]:
    """The preset's robot's camera links, as `GET /workcell/camera-links` gives the saved one's."""
    return _preset(name=name).robot.camera_links()


@api.post("/workcell/camera-links")
def post_workcell_camera_links(wire: Annotated[RobotConfig, Body()]) -> list[str]:
    """The camera links of the robot `wire` states, as `GET /workcell/camera-links` gives the saved one's: what a camera
    kept across a change of robot can still ride on."""
    return anvil.workcell.RobotConfig.from_json(wire=json.dumps(wire)).camera_links()


@api.post("/workcell/drawn")
def post_workcell_drawn(wire: Annotated[RobotConfig, Body()]) -> DrawnRobot:
    """The robot `wire` states as a page draws one, as `GET /workcell/urdf`, its joints and its tool frame links give
    the saved one's: for showing a robot, or an end effector on it, before it is saved. Each mesh of an uploaded end
    effector is named by its absolute path, which `GET /workcell/urdf/files` serves."""
    robot_config = anvil.workcell.RobotConfig.from_json(wire=json.dumps(wire))
    return DrawnRobot(
        urdf=robot_config.composed_urdf(),
        joints=_urdf_joints(robot_config=robot_config),
        tcp_links=[arm.tcp_link for arm in robot_config.layout().arms],
    )


@api.get("/workcell/end-effectors/template", response_class=Response, responses=_bytes(media_type="application/zip"))
def get_workcell_end_effector_template() -> Response:
    """The Anvil gripper's own folder, zipped, to start an end effector built on it from: its URDF and meshes, and its
    settings, each explained, as `POST /workcell/end-effectors` takes it back."""
    headers = {"Content-Disposition": f'attachment; filename="{end_effectors.TEMPLATE_DIR}.zip"'}
    return Response(content=end_effectors.template(), media_type="application/zip", headers=headers)


@api.get("/workcell/end-effectors")
def get_workcell_end_effectors() -> list[UploadedEndEffector]:
    """Every end effector of the customer's own uploaded, by the name `POST /workcell/end-effectors` gave it, each as
    it reads or why its folder no longer does, and whether the saved workcell carries it."""
    return end_effectors.uploaded(workcell=_saved_workcell())


@api.post("/workcell/end-effectors")
def post_workcell_end_effectors(
    files: Annotated[list[UploadFile], File()], on_our_motor: bool = False
) -> UploadedEndEffector:
    """Keeps the end effector of the customer's own that `files` hold, a folder with any URDF of it and its meshes,
    each file named by its path in the folder, or one zip of the folder, in `~/.anvil/end-effectors/` under the zip's
    or the folder's name, `-2`, `-3` and on after one taken, and gives it as it reads. The URDF need not be written
    for an Anvil arm: what reading it assumed is in the reply. One stating nothing of who drives it is `on_our_motor`,
    our gripper motor, or driven by the customer's code; where its URDF does not say enough for our motor, `wants` says
    what `PUT /workcell/end-effectors/{name}/settings` has to settle. The saved workcell is unchanged until `PUT
    /workcell` puts it on an arm. A 422 says what is wrong with the upload."""
    uploaded = [(file.filename or "", file.file.read()) for file in files]
    return end_effectors.install(files=uploaded, on_our_motor=on_our_motor)


@api.put("/workcell/end-effectors/{name}/settings")
def put_workcell_end_effector_settings(name: str, settings: Annotated[StatedGripper, Body()]) -> UploadedEndEffector:
    """Saves what the URDF of the end effector uploaded as `name` cannot say, where it bolts on, who drives it, how
    wide it opens, and gives it as it then reads; a field left out is left to what reading the URDF assumes. A 422 for
    settings the URDF cannot be read with, which change nothing. The saved workcell carries its own copy, unchanged
    until `PUT /workcell` puts this one on an arm again."""
    return end_effectors.configure(name=name, settings=settings)


@api.get(
    "/workcell/end-effectors/{name}/download",
    response_class=Response,
    responses=_bytes(media_type="application/zip"),
)
def get_workcell_end_effector_download(name: str) -> Response:
    """The folder of the end effector uploaded as `name`, zipped under that name, as `POST /workcell/end-effectors`
    takes it back: a copy to keep, or to change and upload again."""
    headers = {"Content-Disposition": f'attachment; filename="{name}.zip"'}
    return Response(content=end_effectors.archive(name=name), media_type="application/zip", headers=headers)


@api.delete("/workcell/end-effectors/{name}", status_code=204)
def delete_workcell_end_effector(name: str) -> None:
    """Removes the end effector uploaded as `name`; a 409 for the one the saved workcell carries, whose meshes are in
    it."""
    end_effectors.remove(name=name, workcell=_saved_workcell())


def _saved_workcell() -> anvil.workcell.WorkcellConfig | None:
    """The saved workcell, `None` where none is."""
    return anvil.workcell.WorkcellConfig.load(path=config.WORKCELL_PATH) if config.WORKCELL_PATH.exists() else None


@api.get("/workcell/lenses")
def get_workcell_lenses() -> list[LensFov]:
    """Every lens a camera's `lens` may name, with its field of view."""
    return [LensFov(lens=lens, fov_h_deg=lens.fov_h_deg, fov_v_deg=lens.fov_v_deg) for lens in anvil.workcell.Lens]


@api.get("/workcell/presets")
def get_workcell_presets() -> list[PresetShape]:
    """Every shipped workcell's name and the shape it is: the arms' variant, `single` or `bimanual`, and whether each
    follower has a leader. Which driver moves the arms is a preference, not part of the shape."""
    return [
        PresetShape(name=preset.name, variant=preset.variant, arms=preset.arms, leaders=preset.leaders)
        for preset in anvil.workcell.WorkcellConfig.preset_shapes()
    ]


@api.get("/workcell/presets/{name}")
def get_workcell_preset(name: str) -> Workcell:
    """The preset's wire JSON, as `PUT /workcell` takes it."""
    return json.loads(_preset(name=name).to_json())


@api.get("/workcell/presets/{name}/urdf", response_class=Response, responses=_bytes(media_type="text/xml"))
def get_workcell_preset_urdf(name: str) -> Response:
    """The preset's robot as `GET /workcell/urdf` gives the saved one's, for a page drawing a workcell before it is
    saved."""
    return Response(content=_preset(name=name).robot.composed_urdf(), media_type="text/xml")


@api.get("/workcell/presets/{name}/urdf/joints")
def get_workcell_preset_urdf_joints(name: str) -> list[UrdfJoint]:
    """Each moving joint of `GET /workcell/presets/{name}/urdf`, as `GET /workcell/urdf/joints` gives the saved
    one's."""
    return _urdf_joints(robot_config=_preset(name=name).robot)


@functools.cache
def _presets() -> dict[str, anvil.workcell.WorkcellConfig]:
    """Every shipped workcell, read once: they are compiled into the SDK, and reading them all takes some 300 ms."""
    return anvil.workcell.WorkcellConfig.presets()


def _preset(name: str) -> anvil.workcell.WorkcellConfig:
    presets = _presets()
    if name not in presets:
        message = f"no {name} preset; the presets are {', '.join(presets)}"
        raise ApiError(status_code=404, code="not_found", message=message)
    return presets[name]


@api.get("/workcell/urdf", response_class=Response, responses=_bytes(media_type="text/xml"))
def get_workcell_urdf() -> Response:
    """The saved workcell's robot as one URDF, its units and their grippers composed."""
    return Response(content=load_workcell().robot.composed_urdf(), media_type="text/xml")


@api.get("/workcell/placement")
def get_workcell_placement() -> Placement:
    """Where each copy of the saved workcell's unit stands, which fingers each arm's gripper carries, and how near the
    robot comes to itself with every joint at zero."""
    return placement.placement(workcell=load_workcell())


@api.patch("/workcell/placement")
def patch_workcell_placement(change: PlacementChange) -> Placement:
    """Moves the units and swaps the fingers `change` names in the saved workcell, while the robot is down."""
    with robot.saving_workcell():
        _refuse_while_up(doing="moving its units or swapping their fingers")
        workcell = placement.placed(workcell=load_workcell(), change=change)
        workcell.save(path=config.WORKCELL_PATH)
    hub.event(kind="settings", message="the workcell's placement was saved")
    return placement.placement(workcell=workcell)


@api.get("/workcell/limits")
def get_workcell_limits() -> MotionLimits:
    """The limits of each arm of the saved workcell's robot: each chain joint's travel, which its description fixes,
    and how fast its target and the arm's tool frame move, with what the arm ships with beside each."""
    return motion_limits.limits(workcell=load_workcell())


@api.put("/workcell/limits")
def put_workcell_limits(change: SpeedLimitsChange) -> MotionLimits:
    """Sets how fast each arm's chain joints and tool frame move, every controller's alike: saved with the workcell,
    and held from the next Activate. Refused, with nothing saved, while the robot is up, whose controllers hold the arms
    to the limits it came up with, and for a speed past a joint's top speed. A joint's travel is its description's, and
    is not set here."""
    with robot.saving_workcell():
        _refuse_while_up(doing="changing its speed limits")
        workcell = motion_limits.limited(workcell=load_workcell(), change=change)
        workcell.save(path=config.WORKCELL_PATH)
    hub.event(kind="settings", message="the workcell's speed limits were saved")
    return motion_limits.limits(workcell=workcell)


def _refuse_while_up(doing: str) -> None:
    """Refuses a change to the saved robot while one is up: what the collision stop and the controllers stand the arms
    by is the workcell the robot came up with, so a robot up would run one workcell while the page drew another. Asked
    holding `robot.saving_workcell()`, so none comes up between this and the save."""
    if robot.phase not in {Phase.DOWN, Phase.FAILED}:
        message = f"the robot is {robot.phase}; DELETE /robot (Deactivate) before {doing}"
        raise ApiError(status_code=409, code="robot_up", message=message)


def _refuse_without_hardware() -> None:
    """Refuses what would open a CAN bus on a host that cannot drive the hardware, as `hardware_unsupported` in
    `GET /robot` says, rather than answering as if nothing were plugged in or failing at the first bus opened."""
    if unsupported := anvil.hw.host_unsupported():
        message = f"this host cannot drive the hardware: {unsupported}"
        raise ApiError(status_code=422, code="no_hardware", message=message)


def _refuse_without_cameras() -> None:
    """Refuses what would list or open a UVC camera on a host that has none, as `cameras_unsupported` in `GET /robot`
    says, rather than answering as if nothing were plugged in or failing at the first device opened."""
    if unsupported := anvil.camera.host_unsupported():
        message = f"this host cannot open a camera: {unsupported}"
        raise ApiError(status_code=422, code="no_hardware", message=message)


def _refuse_without_hands() -> None:
    """Refuses scanning for the RealHands on a host that cannot drive one, as `hands_unsupported` in `GET /robot` says,
    rather than answering as if none were plugged in."""
    if unsupported := anvil.hw.RealHand.host_unsupported():
        message = f"this host cannot drive a RealHand: {unsupported}"
        raise ApiError(status_code=422, code="no_hardware", message=message)


@api.get("/workcell/homing")
def get_workcell_homing() -> Homing:
    """The saved workcell's homing run, each arm's: the park pose, any waypoints, and the home pose."""
    return homing.homing(workcell=load_workcell())


@api.put("/workcell/homing/rows/{index}")
def put_workcell_homing_row(index: int) -> Homing:
    """Sets row `index` of the homing run to where the arms stand now, moved there by hand under the float driver:
    row 0 is the park pose, the last row the home pose. Saved, and played from the robot's next motion."""
    return _taught(change=lambda workcell: homing.set_row(workcell=workcell, index=index, q=_standing()))


@api.post("/workcell/homing/rows/{index}")
def post_workcell_homing_row(index: int) -> Homing:
    """Adds a waypoint where the arms stand now before row `index`, between the park pose and the home pose."""
    return _taught(change=lambda workcell: homing.insert_row(workcell=workcell, index=index, q=_standing()))


@api.delete("/workcell/homing/rows/{index}")
def delete_workcell_homing_row(index: int) -> Homing:
    """Takes the waypoint at row `index` out of the homing run; the park and home poses stay."""
    return _taught(change=lambda workcell: homing.remove_row(workcell=workcell, index=index))


@api.post("/workcell/homing/restore")
def post_workcell_homing_restore() -> Homing:
    """Puts back the homing run each arm ships with, authored for an arm standing upright."""
    return _taught(change=lambda workcell: homing.restore(workcell=workcell))


def _standing() -> list[float]:
    snapshot = robot.snapshot()
    if snapshot is None:
        message = "the robot is not up; bring it up, move the arms where the row goes, then set it"
        raise ApiError(status_code=409, code="no_robot", message=message)
    return snapshot.q


def _taught(change: Callable[[anvil.workcell.WorkcellConfig], anvil.workcell.WorkcellConfig]) -> Homing:
    """Makes `change` to the saved workcell's homing run, saves it, and has the robot up home through it."""
    with robot.saving_workcell():
        workcell = change(load_workcell())
        workcell.save(path=config.WORKCELL_PATH)
        robot.take_homing(workcell=workcell)
    hub.event(kind="settings", message="the workcell's homing run was saved")
    return homing.homing(workcell=workcell)


@api.get("/workcell/export", response_class=Response, responses=_bytes(media_type="application/zip"))
def get_workcell_export() -> Response:
    """The saved workcell's robot as it stands, a zip of its composed URDF and every mesh it names beside it, for a
    program off the box: a simulator, a viewer, a planner."""
    headers = {"Content-Disposition": f'attachment; filename="{placement.EXPORT_DIR}.zip"'}
    return Response(content=placement.exported(workcell=load_workcell()), media_type="application/zip", headers=headers)


@api.get("/workcell/urdf/joints")
def get_workcell_urdf_joints() -> list[UrdfJoint]:
    """Each moving joint of `GET /workcell/urdf`, the actuator of the `state` topic's `q` it follows and the motor
    behind it, so a page poses the robot from the loop and names what it draws: the joint is
    `scale * q[actuator] + offset`."""
    return _urdf_joints(robot_config=load_workcell().robot)


def _urdf_joints(robot_config: anvil.workcell.RobotConfig) -> list[UrdfJoint]:
    layout = robot_config.layout()
    motors = layout.actuator_motors
    tau_max_nm = anvil.hw.torque_full_scales_nm(robot=robot_config)
    return [
        UrdfJoint(
            name=urdf_joint.name,
            actuator=urdf_joint.actuator,
            external=urdf_joint.external,
            scale=urdf_joint.scale,
            offset=urdf_joint.offset,
            arm=None if urdf_joint.actuator is None else motors[urdf_joint.actuator].arm,
            joint=None if urdf_joint.actuator is None else motors[urdf_joint.actuator].joint,
            tau_max_nm=None if urdf_joint.actuator is None else tau_max_nm[urdf_joint.actuator],
            travel_rad=None if urdf_joint.actuator is None else list(layout.actuator_travel_rad[urdf_joint.actuator]),
        )
        for urdf_joint in robot_config.urdf_joints()
    ]


@api.get("/workcell/reach-envelope")
def get_workcell_reach_envelope() -> ReachEnvelope:
    """Where each follower's gripper can reach, as `python -m anvil_web.reach` computed it for the arms' variant and
    committed: the surface of the voxels its tool point lands in within the arm's limits, in the frame of the unit
    carrying it. No arm for a variant with none computed."""
    robot_config = load_workcell().robot
    envelope = reach.read(variant=robot_config.variant)
    if envelope is None:
        return ReachEnvelope(voxel_m=reach.VOXEL_M, arms=[])
    arms = []
    for arm, arm_layout in zip(robot_config.arms, robot_config.layout().arms, strict=True):
        if arm.role != anvil.workcell.Role.FOLLOWER:
            continue
        # A unit placed in a workcell names its joints as it does alone, behind its mount's prefix.
        joint = arm_layout.chain_joints[0]
        unit_arm = next((unit_arm for unit_arm in envelope["arms"] if joint.endswith(unit_arm["joint"])), None)
        if unit_arm is not None:
            arms.append(ReachArm(joint=joint, voxels=unit_arm["voxels"]))
    return ReachEnvelope(voxel_m=envelope["voxel_m"], arms=arms)


@api.get("/workcell/urdf/tcp_links")
def get_workcell_urdf_tcp_links() -> list[str]:
    """Each arm's tool frame, a link of `GET /workcell/urdf`, in actuator order: where a page draws its gripper as
    being."""
    return [arm.tcp_link for arm in load_workcell().robot.layout().arms]


@api.get(
    "/workcell/urdf/files/{filename:path}",
    response_class=Response,
    responses=_bytes(media_type="application/octet-stream"),
)
def get_workcell_urdf_file(filename: str, request: Request) -> Response:
    """A mesh `GET /workcell/urdf` draws, by the filename it gives, its path in the descriptions tree, e.g.
    `arms/openarm/v2/meshes/body_link0_aluminium.obj`: the bytes the SDK carries, so the box needs no description
    tree. Revalidated by its ETag, since a mesh changes only with an update. An end effector read from a folder names
    its meshes by their absolute paths: those the saved workcell names and those in an uploaded end effector's folder
    are served, each read from disk and hashed for its ETag every time, since its folder may be uploaded again."""
    if filename.startswith("/"):
        if not end_effectors.holds_mesh(filename=filename) and filename not in load_workcell().robot.mesh_files():
            message = f"{filename} is no mesh of the saved workcell's, nor of an uploaded end effector's"
            raise ApiError(status_code=404, code="not_found", message=message)
        mesh = anvil.recorder.mesh(filename=filename)
        etag = _etag(mesh=mesh)
    else:
        etag = _mesh_etags.get(filename)
        if etag is not None and request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-cache"})
        try:
            mesh = anvil.recorder.mesh(filename=filename)
        except ValueError as error:
            raise ApiError(status_code=404, code="not_found", message=str(error)) from error
        etag = _mesh_etags.setdefault(filename, _etag(mesh=mesh))
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content=mesh, media_type="application/octet-stream", headers=headers)


def _etag(mesh: bytes) -> str:
    """A mesh's ETag: a hash of its bytes."""
    return f'"{hashlib.blake2b(mesh, digest_size=16).hexdigest()}"'


@api.get("/drivers")
def get_drivers() -> list[DriverInfo]:
    """Every driver, judged against the workcell the robot is up with, else the saved one. Each attaches only to a
    robot that is up, the first of its preconditions while it is not."""
    workcell = robot.workcell or load_workcell()
    robot_status = robot.status()
    up = [] if robot_status.phase == Phase.UP else [NOT_UP]
    drivers = []
    for module in DRIVERS.values():
        reasons = module.fits(workcell=workcell)
        drivers.append(
            DriverInfo(
                name=module.NAME,
                title=module.TITLE,
                fits=not reasons,
                reasons=reasons,
                preconditions=up + module.preconditions(robot_status=robot_status),
                options_schema=module.Options.model_json_schema(),
            )
        )
    return drivers


@api.put("/driver")
def put_driver(body: DriverAttach) -> DriverState:
    robot.attach_driver(name=body.name, options=body.options)
    return get_driver()


@api.get("/driver")
def get_driver() -> DriverState:
    # Each read once: a detach between them clears the fields one by one, and this sees a half-cleared driver.
    driver, module, options = robot.driver, robot.driver_module, robot.driver_options
    driver_status = None if driver is None or module is None else driver.status()
    if driver_status is None or module is None:
        return DriverState(name=None, options={}, status={})
    return DriverState(name=module.NAME, options=options, status=driver_status)


@api.delete("/driver", responses=NOTHING_THERE, response_model=None)
def delete_driver() -> Response | None:
    if not robot.detach_driver():
        return Response(status_code=204)
    return None


@api.post("/driver/replay-check")
def post_driver_replay_check(body: episode_replay.Options) -> ReplayCheck:
    """What attaching the episode replay driver with `body` would do, before anything moves: the plan, a warning where
    the robot is not the physical one the episode was recorded on, and every refusal the attach would meet."""
    return episode_replay.check(
        options=body,
        robot_config=robot.robot_config,
        robot_status=robot.status(),
        readiness=robot.readiness,
        recording=recording,
    )


@api.post(
    "/policy/command",
    status_code=204,
    response_model=None,
    responses={
        202: {"model": CommandNotApplied, "description": "Taken while teleop has the arms, and not applied"},
    },
)
def post_policy_command(
    target: Annotated[
        policy.JointTarget | policy.EePoseTarget | policy.TrajectoryTarget, Body(discriminator="controller")
    ],
) -> JSONResponse | None:
    """One command from the policy, for the controller it names, made active when it is not. `ee_pose` and `joint`
    carry the arms all the way to the last command's target and hold there, so a client streams small steps at 10 Hz
    or faster for a path; a `joint_trajectory` is sent once. While teleop has taken the arms over, a command is taken
    and not applied, answered 202, so a policy runs on through the intervention and its first command once the arms
    are handed back drives them. Refused as `nothing_driving` while nothing drives, after the e-stop's Release say, and
    as `no_policy` before the policy is first handed them. A command with `relative_to_t_ns` moves by deltas from the
    recent `state` the stream sent with that `t_ns`."""
    _refuse_stopped(then='PUT /driving {"by": "policy"} hands the policy the arms again')
    robot_policy = robot.policy
    if robot_policy is None:
        raise ApiError(status_code=409, code="no_policy", message=NO_POLICY)
    if target.relative_to_t_ns is not None:
        measured_q = hub.measured_q(t_ns=target.relative_to_t_ns)
        if measured_q is None:
            message = (
                f"no state stamped {target.relative_to_t_ns} among those the stream sent in the last "
                f"{stream.STATES_KEPT_NS / 1e9:g} s; send the t_ns of a recent state message from WS /api/v1/stream"
            )
            raise ApiError(status_code=422, code="unknown_state", message=message)
        target = (
            policy.absolute_pose(target=target, observed=robot.tool_poses(q=measured_q))
            if isinstance(target, policy.EePoseTarget)
            else policy.absolute(target=target, measured_q=measured_q)
        )
    driver = robot.driver_module
    if robot_policy.send(target=target, driver=None if driver is None else driver.NAME):
        return None
    message = (
        f"the {driver.NAME} driver has taken the arms over, so this command was not applied; the first sent once they "
        'are handed back, with PUT /driving {"by": "policy"} or a headset button, drives them'
    )
    not_applied = CommandNotApplied(driving=Driving.TELEOP, message=message)
    return JSONResponse(status_code=202, content=not_applied.model_dump(mode="json"))


@api.put("/policy", status_code=204)
def put_policy(body: policy.PolicyNaming) -> None:
    """Names the policy's client, a checkpoint say, in every episode recorded from now on, the robot up or not."""
    robot.name_policy(client=body.client)


@api.get("/policy")
def get_policy() -> PolicyState:
    """Who has the arms, and what the policy has sent: a policy's commands move them while `driving` is
    `policy`. Before the policy is first handed the arms, the robot up or not, nothing sent."""
    return _policy()


@api.put("/driving")
def put_driving(body: DrivingChange) -> PolicyState:
    """Hands the arms to the teleop driver or to the policy; they hold between the two, and the Quest drives
    once its grip closes again. Handed to teleop with leaders, each leader is first played to its follower, the robot
    `homing` meanwhile, so leader-follower takes over with nothing to move."""
    robot.drive(by=body.by)
    return _policy()


def _policy() -> PolicyState:
    """The policy's side, or before it first had the arms, its idle state: nothing sent, nothing refused."""
    idle = PolicyState(
        driving=robot.driving,
        client=robot.policy_client,
        controller=None,
        commands=0,
        blocked=0,
        since_last_sent_s=None,
        paused=False,
    )
    return robot.policy_state() or idle


@api.post("/driver/keyboard", status_code=204)
def post_driver_keyboard(keyboard_input: keyboard.KeyboardInput) -> None:
    """What the page's keyboard and mouse say, for the keyboard driver. Send the keys and sticks held at
    10 Hz or faster while any is: they last 300 ms after the last say, so a page that stops saying stops the arm."""
    driver = robot.driver
    if not isinstance(driver, keyboard.Keyboard):
        message = (
            'the keyboard driver is not attached; PUT /driver {"name": "keyboard"} first (Keyboard & Mouse, in Robot '
            "& control)"
        )
        raise ApiError(status_code=409, code="no_keyboard_driver", message=message)
    _refuse_stopped(then='PUT /driver {"name": "keyboard"} attaches the keyboard again')
    if robot.driving == Driving.POLICY:
        message = 'the policy drives the arms; PUT /driving {"by": "teleop"} hands them back to the keyboard'
        raise ApiError(status_code=409, code="policy_driving", message=message)
    driver.input(keyboard_input=keyboard_input)


def _refuse_stopped(then: str) -> None:
    """Refuses a driver's or the policy's input while the e-stop holds the arms or the robot has failed, saying so
    rather than the pause they share with a motion, and `then`, what gives them the arms again after Release."""
    if robot.phase == Phase.ESTOPPED:
        raise ApiError(status_code=409, code="estopped", message=f"{robot.error}, then {then}")
    if robot.phase == Phase.FAILED:
        raise ApiError(status_code=409, code="failed", message=f"the robot stopped: {robot.error}")


@api.get("/quest")
def get_quest(prepare: bool = False) -> HeadsetStatus:
    """The headset's checks, while a page watches it or the Quest driver drives with it; reading renews the watch. With
    `prepare`, a watched headset is taken over to drive with, set up, awake and running the teleop app, for as long as
    it is read so every few seconds; without, it is left its own."""
    return headset.status(prepare=prepare)


@api.post("/quest")
def post_quest(prepare: bool = False) -> HeadsetStatus:
    """Starts watching the headset for a page, without the robot or a driver: plugged in, authorized, the teleop app
    installed, its batteries, and nothing on it taken over unless `prepare` asks, as on `GET /quest`. The watch lapses
    once nobody has read `GET /quest` for a while, or at `DELETE /quest`."""
    return headset.watch(prepare=prepare)


@api.delete("/quest", responses=NOTHING_THERE, response_model=None)
def delete_quest() -> Response | None:
    if not headset.unwatch():
        return Response(status_code=204)
    return None


@api.get("/quest/config")
def get_quest_config() -> QuestConfigView:
    driver, family = _quest_driver(), load_workcell().robot.arms[0].description.family
    attached_wire = None if driver is None else driver.config_json()
    wire = quest.configured(family=family).to_json() if attached_wire is None else attached_wire
    return QuestConfigView(
        family=family,
        attached=attached_wire is not None,
        config=json.loads(wire),
        buttons=list(QUEST_BUTTONS),
        actions=[action.value for action in anvil.apps.QuestAction],
    )


@api.patch("/quest/config")
def patch_quest_config(patch: Annotated[dict[str, Any], Body()]) -> QuestConfigView:
    """A JSON merge-patch over the configuration `GET /quest/config` gives, kept for the family's next attach and
    taken at once by an attached Quest driver: the bindings edited with no robot up."""
    family = load_workcell().robot.arms[0].description.family
    return _take_quest_config(family=family, edit=lambda current: merge_patch(target=current, patch=patch))


@api.delete("/quest/config")
def delete_quest_config() -> QuestConfigView:
    """Puts the configuration back to the one shipped for the saved workcell's arm family, at once on an attached Quest
    driver and for the family's next attach; where the headset is listened for stays, as no page sets it."""
    family = load_workcell().robot.arms[0].description.family
    shipped = json.loads(anvil.apps.QuestConfig.shipped(family=family).to_json())
    reset = _take_quest_config(family=family, edit=lambda current: {**shipped, "address": current["address"]})
    hub.event(kind="settings", message=f"the {family} Quest configuration was reset to the shipped one")
    return reset


def _take_quest_config(family: str, edit: Callable[[dict[str, Any]], dict[str, Any]]) -> QuestConfigView:
    """Hands what `edit` makes of the configuration in force to an attached Quest driver, or checks it, and keeps it for
    `family`'s next attach, read and kept as one change to the preferences, so of two edits at once each keeps the
    other's."""

    def change(preferences: config.Preferences) -> config.Preferences:
        driver = _quest_driver()
        attached_wire = None if driver is None else driver.config_json()
        current = quest.configured(family=family).to_json() if attached_wire is None else attached_wire
        quest_config = anvil.apps.QuestConfig.from_json(wire=json.dumps(edit(json.loads(current))), strict=True)
        if driver is None or not driver.set_config(quest_config=quest_config):
            # Checked here, as an attached driver checks it, so a configuration the next attach refuses is not kept.
            quest_config.validate()
        return quest.kept(preferences=preferences, family=family, quest_config=quest_config)

    config.update_preferences(change=change)
    return get_quest_config()


@api.post("/quest/feel", status_code=204)
def post_quest_feel(body: QuestFeel) -> None:
    """Plays one cue on one controller as its haptic is set, as the Settings page lets it be felt. Refused with no Quest
    driver attached, and by the driver with no headset connected that takes commands: a streamer older than 1.3.0."""
    driver = _quest_driver()
    if driver is None or not driver.play(cue=body.cue, hand=body.hand):
        message = 'the Quest driver is not attached; PUT /driver {"name": "quest"} first (Quest teleop)'
        raise ApiError(status_code=409, code="no_quest_driver", message=message)


@api.get("/quest/enabled")
def get_quest_enabled() -> QuestEnabled:
    enabled = quest.enabled()
    return QuestEnabled(left=enabled[anvil.apps.QuestHand.LEFT], right=enabled[anvil.apps.QuestHand.RIGHT])


@api.put("/quest/enabled")
def put_quest_enabled(body: QuestEnabled) -> QuestEnabled:
    """Lets each controller drive or not, at once on an attached Quest driver and on every attach after it until the
    backend stops; each starts enabled."""
    driver, before = _quest_driver(), quest.enabled()
    quest.set_enabled(hand=anvil.apps.QuestHand.LEFT, enabled=body.left, driver=driver)
    quest.set_enabled(hand=anvil.apps.QuestHand.RIGHT, enabled=body.right, driver=driver)
    for hand, enabled in quest.enabled().items():
        if enabled != before[hand]:
            hub.event(kind="settings", message=f"the {hand} Quest controller was switched {'on' if enabled else 'off'}")
    return get_quest_enabled()


def _switch_quest(hand: anvil.apps.QuestHand, on: bool | None, by: str, kind: str) -> None:
    """Sets `hand`'s Quest controller on or off, or flips it for `None`, as `PUT /quest/enabled` does; `by` says what
    asked, and `kind` the event that says so."""
    was = quest.enabled()[hand]
    now = not was if on is None else on
    if now == was:
        return
    quest.set_enabled(hand=hand, enabled=now, driver=_quest_driver())
    switched = "on" if now else "off"
    hub.event(kind=kind, message=f"the {hand} Quest controller was switched {switched} by {by}")


def _gloves_shown() -> None:
    """Refuses a glove route while the gloves are not turned on among the experimental features."""
    if not config.load_preferences().udcap_gloves:
        message = 'the UDCap gloves are off; PATCH /preferences {"udcap_gloves": true} (Settings › Experimental)'
        raise ApiError(status_code=409, code="alpha_off", message=message)


@api.get("/gloves")
def get_gloves() -> GlovesStatus:
    """The glove receiver's slots and each glove's calibration and mode, the RealHands found on the CAN links, whether
    each is driven and whether the arm on its side is set up as carrying it, and the pairing or calibration under
    way."""
    _gloves_shown()
    return GlovesStatus.model_validate(gloves.status(workcell=load_workcell()))


@api.post("/gloves/scan")
def post_gloves_scan() -> GlovesStatus:
    """Finds which CAN links a RealHand answers on, asking each without moving it; a second or two. Each one found is
    driven from then on, in its glove's mode."""
    _gloves_shown()
    _refuse_without_hands()
    gloves.scan()
    return get_gloves()


@api.put("/gloves/mode")
def put_gloves_mode(body: GloveModeChange) -> GlovesStatus:
    """Puts one RealHand in a mode, as its glove's B would: off, holding where it is, following the glove's fingers, or
    grasping. Refused for a glove with no calibration, and while pairing or calibrating."""
    _gloves_shown()
    gloves.set_mode(side=body.side, mode=body.mode)
    return get_gloves()


@api.post("/gloves/pair", status_code=202)
def post_gloves_pair(body: GloveSide) -> GlovesStatus:
    """Starts pairing a glove into an empty slot: the wearer turns it on and holds its power button until its lights
    flash green. `GET /gloves` follows it."""
    _gloves_shown()
    gloves.pair(side=body.side)
    return get_gloves()


@api.post("/gloves/unpair")
def post_gloves_unpair() -> GlovesStatus:
    """Clears the receiver's pairings, both gloves at once, which the receiver does as one."""
    _gloves_shown()
    gloves.unpair()
    hub.event(kind="settings", message="both gloves were unpaired")
    return get_gloves()


@api.post("/gloves/calibrate", status_code=202)
def post_gloves_calibrate() -> GlovesStatus:
    """Starts calibrating every paired glove: each pose held in turn, then each glove's calibration saved by its name.
    `GET /gloves` follows it."""
    _gloves_shown()
    gloves.calibrate()
    return get_gloves()


@api.post("/gloves/mount")
def post_gloves_mount() -> GlovesStatus:
    """Sets each arm a RealHand was found on up as carrying it, as the hand's description gives it: its CAN ID and its
    mass, as the arm's external gripper. Refused while the robot is up."""
    _gloves_shown()
    with robot.saving_workcell():
        _refuse_while_up(doing="setting the arms up for the RealHand")
        workcell = load_workcell()
        changed = gloves.mount(workcell=workcell)
        if changed:
            workcell.save(path=config.WORKCELL_PATH)
    if changed:
        hub.event(kind="settings", message=f"{' and '.join(changed)} were set up as carrying the RealHand")
    return get_gloves()


@api.get("/force-feedback")
def get_force_feedback() -> ForceFeedback:
    """The leaders' force feedback: as the robot up runs it, else what the next robot with leaders comes up with,
    whatever the workcell is now, so it is set before leaders are chosen."""
    if "leader_follower" in robot.controllers:
        return robot.settings(controller="leader_follower")["force_feedback"]
    return leader_follower.kept()


@api.patch("/force-feedback")
def patch_force_feedback(patch: Annotated[dict[str, Any], Body()]) -> ForceFeedback:
    """A JSON merge-patch over what `GET /force-feedback` gives, kept for every robot with leaders brought up next, and
    taken at once by one up, the leaders' gains slewing to it: `{"enabled": true}` turns it on at the share it was left
    at. Kept whatever the workcell is now, for the next robot with leaders."""
    if "leader_follower" not in robot.controllers:
        feedback = leader_follower.kept(patch=patch)
        leader_follower.keep(patch=patch)
        return feedback
    settings = robot.configure(controller="leader_follower", patch={"force_feedback": patch})
    leader_follower.keep(patch=patch)
    return settings["force_feedback"]


@api.get("/protection")
def get_protection() -> ProtectionView:
    """The limits motor protection holds the robot to: the levels, each some way short of the temperature a drive lets
    go of its joint at, and what happens at each. What it makes of the motors now is `GET /robot`'s `protection`."""
    held = json.loads(protection.limits().to_json())
    return ProtectionView.model_validate({"limits": held, "shipped": protection.shipped()})


@api.patch("/protection")
def patch_protection(patch: Annotated[dict[str, Any], Body()]) -> ProtectionView:
    """A JSON merge-patch over the limits `GET /protection` gives, kept for every robot brought up next and taken at
    once by one that is up, every level starting over as not tripped; a field set to `null` goes back to the shipped
    one. `{"temperature": {"levels": []}}` watches no temperature."""

    def change(preferences: config.Preferences) -> config.Preferences:
        wire = json.dumps(merge_patch(target=get_protection().limits, patch=patch))
        limits = anvil.control.ProtectionLimits.from_json(wire=wire, strict=True)
        robot.set_protection(limits=limits)
        return protection.kept(preferences=preferences, limits=limits)

    config.update_preferences(change=change)
    hub.event(kind="settings", message="the motor protection levels were changed")
    return get_protection()


@api.get("/activation-guard")
def get_activation_guard() -> ActivationGuardView:
    """Whether each Activate is watched for a joint moving on its own as the drives take the arms up, how far one may
    and for how long, and what the SDK ships. What it caught is the robot's `error`, which a trip fails it with."""
    setting = config.load_preferences().activation_guard
    held = anvil.control.ActivationGuard(max_deg=setting.max_deg, window_s=setting.window_s)
    shipped = anvil.control.ActivationGuard()
    return ActivationGuardView.model_validate(
        {
            "on": setting.on,
            "guard": {"max_deg": held.max_deg, "window_s": held.window_s},
            "shipped": {"max_deg": shipped.max_deg, "window_s": shipped.window_s},
        }
    )


@api.patch("/activation-guard")
def patch_activation_guard(patch: Annotated[dict[str, Any], Body()]) -> ActivationGuardView:
    """A JSON merge-patch over `on`, `max_deg` and `window_s`, kept for the next Activate; a field set to `null` goes
    back to the shipped one. A guard the SDK would refuse is refused here, before it is kept."""

    def change(preferences: config.Preferences) -> config.Preferences:
        current = preferences.activation_guard.model_dump(exclude_defaults=True)
        setting = config.ActivationGuardSetting.model_validate(merge_patch(target=current, patch=patch))
        anvil.control.ActivationGuard(max_deg=setting.max_deg, window_s=setting.window_s).validate()
        return preferences.model_copy(update={"activation_guard": setting})

    config.update_preferences(change=change)
    hub.event(kind="settings", message="the activation guard was changed; it takes effect at the next Activate")
    return get_activation_guard()


@api.get("/compression")
def get_compression() -> CompressionView:
    """The settings every compression runs at, a Compress's and auto-compress's alike, and the SDK's defaults."""
    chosen = json.loads(compression.settings().to_json())
    return CompressionView.model_validate({"settings": chosen, "defaults": compression.defaults()})


@api.patch("/compression")
def patch_compression(patch: Annotated[dict[str, Any], Body()]) -> CompressionView:
    """A JSON merge-patch over the settings `GET /compression` gives, kept for every compression started next; a field
    set to `null` goes back to the SDK's default. `{"crf": 18, "keyframe_interval_s": 0.5}` keeps more detail and seeks
    faster, in a larger file. One under way finishes at the settings it started with."""

    def change(preferences: config.Preferences) -> config.Preferences:
        wire = json.dumps(merge_patch(target=get_compression().settings, patch=patch))
        settings = anvil.recorder.CompressSettings.from_json(wire=wire, strict=True)
        return compression.kept(preferences=preferences, settings=settings)

    config.update_preferences(change=change)
    hub.event(kind="settings", message="the compression settings were changed")
    return get_compression()


@api.get("/engagement")
def get_engagement() -> Engagement:
    """Whether the followers mirror their leaders while the leader_follower controller is active; refused for a robot
    without leaders."""
    return Engagement(engaged=robot.settings(controller="leader_follower")["engaged"])


@api.put("/engagement")
def put_engagement(body: Engagement) -> Engagement:
    """Engages the followers, each moved to its leader before mirroring resumes, or disengages them, holding them still
    with the leaders floating; taken at once and kept until the robot goes down."""
    settings = robot.configure(controller="leader_follower", patch={"engaged": body.engaged})
    return Engagement(engaged=settings["engaged"])


@api.get("/keyboard/config")
def get_keyboard_config() -> KeyboardConfigView:
    driver = _keyboard_driver()
    wire = keyboard.configured().to_json() if driver is None else driver.config_json()
    return KeyboardConfigView(
        attached=driver is not None,
        config=json.loads(wire),
        keys=list(anvil.apps.KEYBOARD_KEYS),
        actions=[action.value for action in anvil.apps.KeyboardAction],
    )


@api.patch("/keyboard/config")
def patch_keyboard_config(patch: Annotated[dict[str, Any], Body()]) -> KeyboardConfigView:
    """A JSON merge-patch over the configuration `GET /keyboard/config` gives, kept for the next attach and taken at
    once by an attached keyboard driver: `{"bindings": {"i": "move_forward", "w": null}}` moves forward from W to I.
    Read and kept as one change to the preferences, so of two patches at once each keeps the other's."""

    def change(preferences: config.Preferences) -> config.Preferences:
        wire = json.dumps(merge_patch(target=get_keyboard_config().config, patch=patch))
        driver = _keyboard_driver()
        keyboard_config = anvil.apps.KeyboardConfig.from_json(wire=wire, strict=True)
        if driver is not None:
            driver.set_config(keyboard_config=keyboard_config)
        else:
            # Checked here, as an attached driver checks it, so a configuration the next attach refuses is not kept.
            keyboard_config.validate()
        return keyboard.kept(preferences=preferences, keyboard_config=keyboard_config)

    config.update_preferences(change=change)
    return get_keyboard_config()


def _keyboard_driver() -> keyboard.Keyboard | None:
    driver = robot.driver
    return driver if isinstance(driver, keyboard.Keyboard) else None


def _quest_driver() -> quest.Quest | None:
    driver = robot.driver
    return driver if isinstance(driver, quest.Quest) else None


@api.get("/preferences", response_model=Preferences)
def get_preferences() -> config.Preferences:
    return config.load_preferences()


@api.patch("/preferences", response_model=Preferences)
def patch_preferences(patch: Annotated[dict[str, Any], Body()], request: Request) -> config.Preferences:
    """A JSON merge-patch over the preferences, so a page changing one leaves the rest as another page set them."""
    # What `GET /preferences` answers patches back whole: `position_limits` is always true and never saved.
    stated = {key: value for key, value in patch.items() if (key, value) != ("position_limits", True)}
    return _set_preferences(
        change=lambda current: _checked(
            preferences=config.Preferences.model_validate(
                merge_patch(target=current.model_dump(mode="json"), patch=stated)
            ),
            current=current,
            on_the_box=_on_the_box(request),
        )
    )


def _set_preferences(change: Callable[[config.Preferences], config.Preferences]) -> config.Preferences:
    before = config.load_preferences()
    completed = before.setup_guide.completed
    preferences = config.update_preferences(change=change)
    _follow_preferences(preferences=preferences)
    # A scene chosen while the robot is down in the sim stands it there at once, as a lift height saved then does, and
    # what watches the world follows it into the new one.
    changed = preferences.sim_scene != before.sim_scene and robot.phase in {Phase.DOWN, Phase.FAILED}
    if changed and robot.sim and config.WORKCELL_PATH.is_file():
        cameras.follow_world(robot=load_workcell().robot)
    for step in preferences.setup_guide.completed:
        if step not in completed:
            track(event="Setup Guide Step Completed", properties={"step": step})
    robot.set_guards(guards=Guards.of(preferences=preferences))
    robot.set_collisions(keep_out=None, preferences=preferences)
    hub.event(kind="settings", message="the preferences were changed")
    return preferences


def _follow_preferences(preferences: config.Preferences) -> None:
    """Keeps what is read too often to read the preferences for as they say, and the gloves open only while they are
    shown."""
    if preferences.cameras_on_box_only:
        cameras_private.set()
    else:
        cameras_private.clear()
    if preferences.udcap_gloves:
        gloves.open()
    else:
        gloves.close()
    live.follow(runtime=robot.runtime, workcell=robot.workcell)


def _refuse_unknown_scene(chosen: str | None, current: str | None) -> None:
    """Refuses a scene the sim does not offer the workcell, none while none is saved, but the one saved already, which a
    release that dropped it keeps."""
    workcell = robot.workcell or (load_workcell() if config.WORKCELL_PATH.is_file() else None)
    offered = [] if workcell is None else offered_scenes(stand=workcell.robot.stand)
    if chosen not in {None, current, *offered}:
        message = f"the sim has no scene {chosen!r} for this workcell; it has {', '.join(offered) or 'none'}"
        raise ApiError(status_code=422, code="refused", message=message)


def _checked(preferences: config.Preferences, current: config.Preferences, on_the_box: bool) -> config.Preferences:
    """`preferences`, refused naming the drivers when it offers one there is not, but the one saved already, which a
    release that dropped it keeps; when it changes the tuning profiles or the annotation presets, which their own routes
    keep numbered, the Quest's or the keyboard's configuration, the force feedback, the motor protection or the
    compression settings, which their own routes check, or the sim chosen, which `PUT /robot/sim` switches; when it
    moves the episodes, the LeRobot exports or the projects anywhere but a directory on the box it can read and write,
    or into one another, or moves one a recording or an export is using, or pins a session there is not; when it moves
    the live view onto a port the web app or the headset's teleop takes; when it grows a preference keyed by names past
    `MAX_NAMED_PREFERENCE_BYTES`; when a page off the box would change who sees the cameras, which would leave keeping
    them to the box's screen meaning nothing."""
    if preferences.driver not in {None, current.driver, *DRIVERS}:
        message = f"no {preferences.driver} driver; the drivers are {', '.join(DRIVERS)}"
        raise ApiError(status_code=422, code="refused", message=message)
    # Each by its field and the route that changes it.
    owned = {
        ("tuning", "/tuning"): (preferences.tuning, current.tuning),
        ("annotation_presets", "/annotation-presets"): (preferences.annotation_presets, current.annotation_presets),
        ("quest_configs", "/quest/config"): (preferences.quest_configs, current.quest_configs),
        ("keyboard_config", "/keyboard/config"): (preferences.keyboard_config, current.keyboard_config),
        ("force_feedback", "/force-feedback"): (preferences.force_feedback, current.force_feedback),
        ("motor_protection", "/protection"): (preferences.motor_protection, current.motor_protection),
        ("activation_guard", "/activation-guard"): (preferences.activation_guard, current.activation_guard),
        ("compression", "/compression"): (preferences.compression, current.compression),
    }
    if changed := [f"{field} is changed through {route}" for (field, route), (new, was) in owned.items() if new != was]:
        message = f"{'; '.join(changed)}, not here"
        raise ApiError(status_code=422, code="refused", message=message)
    for field in NAMED_PREFERENCES:
        named = preferences.model_dump(mode="json", include={field})[field]
        if named == current.model_dump(mode="json", include={field})[field]:
            continue
        if (size_bytes := len(json.dumps(named))) > MAX_NAMED_PREFERENCE_BYTES:
            message = (
                f"{field} would hold {size_bytes} bytes of JSON, past the {MAX_NAMED_PREFERENCE_BYTES} it may; set "
                f"the entries no longer used to null"
            )
            raise ApiError(status_code=422, code="refused", message=message)
    if preferences.sim != current.sim:
        message = "sim is changed through PUT /robot/sim, which switches the robot over, not here"
        raise ApiError(status_code=422, code="refused", message=message)
    _refuse_unknown_scene(chosen=preferences.sim_scene, current=current.sim_scene)
    if preferences.port != current.port:
        message = "port is changed through PUT /system/port, which restarts the web app onto it, not here"
        raise ApiError(status_code=422, code="refused", message=message)
    _refuse_taken_live_port(preferences=preferences, current=current)
    _check_folders(preferences=preferences, current=current)
    if preferences.pinned_session not in {None, current.pinned_session}:
        recorder.session_named(root=preferences.episodes_root, name=preferences.pinned_session)
    if preferences.cameras_on_box_only != current.cameras_on_box_only and not on_the_box:
        message = (
            f"who sees the cameras is changed only on the screen plugged into the robot's computer, at "
            f"http://localhost:{config.PORT}"
        )
        raise ApiError(status_code=403, code="cameras_private", message=message)
    return preferences


def _refuse_taken_live_port(preferences: config.Preferences, current: config.Preferences) -> None:
    """Refuses `preferences` moving the live view to the port the web app serves on, now or from its next start, or the
    one the headset's teleop connects to: whichever of the two started second would not."""
    port = preferences.foxglove_live_port
    if port == current.foxglove_live_port:
        return
    if port in {config.PORT, current.port}:
        taker = "the web app itself serves"
    elif port == _headset_port():
        taker = "the headset's teleop connects"
    else:
        return
    message = f"port {port} is where {taker}; pick another for the live view"
    raise ApiError(status_code=422, code="refused", message=message)


def _check_folders(preferences: config.Preferences, current: config.Preferences) -> None:
    """Refuses `preferences` moving the episodes, the LeRobot exports or the projects anywhere but a directory on the
    box the web app can read and write, or into one another, or moving one a recording or an export is using."""
    # Each by the name the page gives it, with its default, which is made on first use and so may not be there yet.
    folders = {
        "episodes": (preferences.episodes_root, current.episodes_root, config.DEFAULT_EPISODES_ROOT),
        "LeRobot exports": (
            preferences.lerobot_exports_root,
            current.lerobot_exports_root,
            config.DEFAULT_LEROBOT_EXPORTS_ROOT,
        ),
        "projects": (preferences.projects_root, current.projects_root, config.DEFAULT_PROJECTS_ROOT),
    }
    for name, (folder, was, default) in folders.items():
        if folder not in {was, default} and not (
            folder.is_absolute() and folder.is_dir() and os.access(path=folder, mode=os.R_OK | os.W_OK | os.X_OK)
        ):
            message = (
                f"{str(folder)!r} is not a folder on the robot's computer that the web app can read and write, so it "
                f"cannot be the {name} folder; give the full path of one already there that it can, starting with /"
            )
            raise ApiError(status_code=422, code="refused", message=message)
    if any(folder != was for folder, was, _default in folders.values()):
        _refuse_nested(folders={name: folder for name, (folder, _was, _default) in folders.items()})
    if preferences.episodes_root != current.episodes_root:
        if recording.recording or recording.starting:
            message = "an episode is being recorded into the episodes folder; move it once the recording stops"
            raise ApiError(status_code=409, code="already_recording", message=message)
        exporter.refuse_reading(within=current.episodes_root, doing="move the episodes folder")
    if preferences.lerobot_exports_root != current.lerobot_exports_root and exporter.exporting is not None:
        message = (
            f"the LeRobot dataset {exporter.exporting} is being exported into the LeRobot exports folder; move it once "
            "the export is done"
        )
        raise ApiError(status_code=409, code="exporting", message=message)


def _refuse_nested(folders: dict[str, Path]) -> None:
    """Refuses `folders`, each by the name the page gives it, where one is another or inside it: a session listed among
    the episodes would be a dataset or a project, and deleting one would delete the other."""
    for (name, folder), (other_name, other) in itertools.combinations(folders.items(), 2):
        resolved, other_resolved = folder.resolve(), other.resolve()
        if resolved.is_relative_to(other_resolved) or other_resolved.is_relative_to(resolved):
            message = (
                f"the {name} folder {str(folder)!r} and the {other_name} folder {str(other)!r} overlap; give each a "
                "folder of its own, neither inside the other"
            )
            raise ApiError(status_code=422, code="refused", message=message)


def _on_the_box(request: Request | WebSocket) -> bool:
    return viewers.on_the_box(
        client_host=None if request.client is None else request.client.host, host_header=request.headers.get("host")
    )


def _refuse_cameras(request: Request) -> None:
    if cameras_private.is_set() and not _on_the_box(request):
        raise ApiError(status_code=403, code="cameras_private", message=viewers.CAMERAS_PRIVATE)


@api.get("/viewer")
def get_viewer(request: Request) -> Viewer:
    return Viewer(on_the_box=_on_the_box(request))


@api.post("/cameras")
def post_cameras() -> list[CameraStatus]:
    """Opens every camera the workcell states that is not open, and again one that stopped delivering, unless an episode
    is reading them. In the sim they render its robot, stood in the world for them whether or not it is up. They stay
    open while a page watches them or an episode records them, and close a few seconds after neither does."""
    return cameras.open()


@api.get("/cameras")
def get_cameras() -> list[CameraStatus]:
    return cameras.status()


@api.get("/cameras/devices")
def get_camera_devices() -> list[VideoDevice]:
    """The box's video devices."""
    _refuse_without_cameras()
    return anvil.camera.devices()


@api.get("/cameras/devices/modes")
def get_camera_modes(device: str) -> list[Mode]:
    _refuse_without_cameras()
    return anvil.camera.modes(device=device)


@api.get("/cameras/devices/frame", response_class=Response, responses=_bytes(media_type="image/jpeg"))
def get_camera_device_frame(device: str, request: Request) -> Response:
    """One JPEG of what `device` sees, so a camera can be told apart before it is named; it is opened for the frame
    unless the workcell has it open."""
    _refuse_without_cameras()
    _refuse_cameras(request)
    return Response(content=cameras.device_frame(device=device), media_type="image/jpeg")


@api.post("/cameras/devices/relink")
def post_camera_relink(body: CameraDevice) -> Relink:
    """Restarts the camera at `device` until it is at USB 3, if it is a RealSense D405 that came up at USB 2, which it
    stays at until restarted or plugged in again, closing it here while it restarts; any other camera is left as it is.
    `anvil.camera.relink` in a script. Every camera found at USB 2 so is restarted once before it opens anyway."""
    _refuse_without_cameras()
    return cameras.relink(device=body.device)


@api.post("/cameras/usb-controller/recover")
def post_camera_usb_controller_recover(body: UsbControllerRecovery) -> list[CameraStatus]:
    """Brings back, without a restart, the USB controller behind the camera at `device` that stopped responding, as one
    can when a camera on it disconnects while streaming, then opens the cameras again: every camera as it is after.
    `anvil.camera.recover_usb_controller` in a script, `sudo anvil-usb-controller-rebind <pci address>` in a terminal.
    On a computer `anvil-web setup` set up it takes no password, and is done before the cameras open anyway; on any
    other it is refused as `password_required` until given the password of the user the web app runs as, for sudo. A
    controller that answers is left as it is."""
    _refuse_without_cameras()
    cameras.recover_usb_controller(device=body.device, password=body.password)
    return cameras.status()


@api.get("/cameras/devices/controls")
def get_camera_controls(device: str) -> list[CameraControl]:
    """Every setting the device offers — brightness, exposure, white balance — with what it holds now. Reads only."""
    _refuse_without_cameras()
    return anvil.camera.controls(device=device)


@api.put("/cameras/devices/controls", status_code=204)
def put_camera_control(body: CameraControlSet) -> None:
    """Sets one of the device's settings now, streaming or not. Saving it into the workcell's camera, `controls`, is
    what has it written every time the camera opens."""
    _refuse_without_cameras()
    anvil.camera.set_control(device=body.device, key=body.key, value=body.value)


@api.websocket("/cameras/stream")
async def cameras_socket(websocket: WebSocket) -> None:
    """Every open camera a page asks for, at the rate it asks, as the cameras' own JPEGs; see `camera_stream`."""
    private = None if _on_the_box(websocket) else cameras_private
    await camera_stream.serve(websocket=websocket, cameras=cameras, private=private)


@api.get("/cameras/{name}/frame", response_class=Response, responses=_bytes(media_type="image/jpeg"))
def get_camera_frame(name: str, request: Request) -> Response:
    _refuse_cameras(request)
    return Response(content=cameras.frame(name=name), media_type="image/jpeg")


@api.post("/recording", status_code=202)
def post_recording(body: RecordingStart | None = None) -> RecordingStatus:
    """Starts recording, `starting` until the episode opens; a `recording` event says when it has, or why it did not."""
    _start_recording(body=body or RecordingStart())
    return recording.status()


@api.get("/recording")
def get_recording() -> RecordingStatus:
    return recording.status()


@api.get("/live")
def get_live() -> LiveStatus:
    return live.status()


@api.get("/live/layout")
def get_live_layout() -> JSONResponse:
    """The Foxglove layout that draws the live view, the robot, each camera and every joint, as a file to import into
    Foxglove; refused while it is not serving."""
    layout = live.layout()
    if layout is None:
        message = live.status().error or "the live view is not serving; turn it on in Settings and bring the robot up"
        raise ApiError(status_code=409, code="not_serving", message=message)
    headers = {"Content-Disposition": 'attachment; filename="anvil-live.foxglove-layout.json"'}
    return JSONResponse(content=layout, headers=headers)


@api.get("/shares")
def get_shares() -> GoodShares:
    """How much of the drives' and the cameras' frames got through, over the `health_window` preference."""
    return _shares(snapshot=robot.snapshot())


@api.delete("/recording", response_model=anvil.recorder.RecorderStats, responses=NOTHING_THERE)
def delete_recording(body: RecordingStop | None = None) -> anvil.recorder.RecorderStats | Response:
    body = body or RecordingStop()
    try:
        return recording.stop(discard=body.discard, outcome=body.outcome, note=body.note)
    except ApiError as refused:
        if refused.body.code != ErrorCode.NOT_RECORDING:
            raise
    return Response(status_code=204)


@api.put("/recording/channels", status_code=204)
def put_recording_channel(body: RecordingChannel) -> None:
    """Declares a channel of the client's own, a sensor's say, into every episode recorded from now on, the one being
    recorded included, so messages can be posted on it; one on a topic declared already replaces it from the next
    episode. Held until the backend stops: a program declares its channels each time it starts."""
    recording.declare(channel=body.channel())


@api.get("/recording/channels")
def get_recording_channels() -> list[DeclaredChannel]:
    """Every channel declared, the drivers' own among them, each with whether an export to LeRobot reads it."""
    return [DeclaredChannel.of(channel=channel) for channel in recording.channels()]


@api.post("/recording/messages", status_code=204)
def post_recording_messages(body: LoggedMessages) -> None:
    """Writes each message into the episode being recorded, in order, on a channel `PUT /recording/channels` declared;
    taken and dropped while nothing records, so a program can post all the time. A message without `t_ns` is stamped as
    the web app writes it."""
    for message in body.messages:
        recording.log(topic=message.topic, message=message.data, t_ns=message.t_ns)


@api.get("/sessions")
def get_sessions() -> list[SessionInfo]:
    preferences = config.load_preferences()
    return recorder.sessions(root=preferences.episodes_root, pinned=preferences.pinned_session)


@api.post("/sessions")
def post_sessions(body: SessionCreate) -> SessionInfo:
    """Makes the session, or says again what one that exists is of, and pins it when asked."""
    preferences = config.load_preferences()
    session = anvil.recorder.Session(
        root=preferences.episodes_root, name=body.name, task=body.task, operator=body.operator
    )
    if body.pin:
        recording.pin(name=session.name)
    return _session_info(name=session.name)


@api.post("/sessions/{name}/pin")
def post_session_pin(name: str) -> SessionInfo:
    """Where a recording that names no session goes from now on, the headset's record buttons included."""
    preferences = config.load_preferences()
    recorder.session_named(root=preferences.episodes_root, name=name)
    recording.pin(name=name)
    return _session_info(name=name)


@api.post("/sessions/{name}/rename")
def post_session_rename(name: str, body: SessionRename) -> SessionInfo:
    """Renames the session, its directory with it, stopping a compression in it first; one pinned stays pinned under
    its new name. Refused while an episode is being recorded into it or exported from it, and for a name another
    session has."""
    root = config.load_preferences().episodes_root
    exporter.refuse_reading(within=root / name, doing="rename it")
    with compressor.set_aside(within=root / name):
        recording.rename_session(root=root, name=name, new_name=body.name)
    return _session_info(name=body.name)


@api.delete("/sessions/{name}", status_code=204)
def delete_session(name: str) -> None:
    """Deletes the session and every episode in it, stopping a compression in it first; refused while one is being
    recorded into it or exported from it. One pinned is unpinned, so a recording that names no session goes into a new
    one."""
    root = config.load_preferences().episodes_root
    exporter.refuse_reading(within=root / name, doing="delete it")
    with compressor.set_aside(within=root / name):
        recording.remove_session(root=root, name=name)


@api.delete("/sessions/{name}/episodes/last", response_model=Discarded, responses=NOTHING_THERE)
def delete_session_last_episode(name: str) -> Discarded | Response:
    root = config.load_preferences().episodes_root
    exporter.refuse_reading(within=root / name, doing="delete its newest episode")
    with compressor.set_aside(within=root / name):
        discarded = recording.discard_last(root=root, name=name)
    if discarded is None:
        return Response(status_code=204)
    return Discarded(index=int(discarded))


def _session_info(name: str) -> SessionInfo:
    return next(session for session in get_sessions() if session.name == name)


@api.get("/episodes")
def get_episodes() -> list[Episode]:
    root = config.load_preferences().episodes_root
    # Queued first: one that starts compressing in between is then listed as both, never as neither.
    queued = compressor.queued(root=root)
    return recorder.episodes(root=root, compressing=compressor.compressing, queued=queued)


@api.post("/episodes/move")
def post_episodes_move(body: EpisodesMove) -> SessionInfo:
    """Moves each of `body.episodes`, `<session>/<index>`, into the session `body.session`, made when there is none, as
    its next episodes, each with its layout. What an episode says about itself keeps the session and task it was
    recorded under. A compression of one is stopped first, its file left as it was. Refused for the episode being
    recorded and one being exported."""
    root = config.load_preferences().episodes_root
    picked = recorder.picked(root=root, sessions=[], episodes=body.episodes, recording=recording.path)
    for path in picked:
        exporter.refuse_reading(within=path, doing="move it")
    with ExitStack() as held:
        for path in picked:
            held.enter_context(compressor.set_aside(within=path))
        recording.move_episodes(root=root, episodes=picked, name=body.session)
    return _session_info(name=body.session)


@api.get("/episodes/disk")
def get_episodes_disk() -> Disk:
    return recorder.disk(root=config.load_preferences().episodes_root)


@api.get("/episodes/archive", response_class=StreamingResponse, responses=_bytes(media_type="application/x-tar"))
def get_episodes_archive(
    session: Annotated[list[str] | None, Query()] = None, episode: Annotated[list[str] | None, Query()] = None
) -> StreamingResponse:
    """Every episode of each `session` and each `episode`, `<session>/<index>`, as one tar laid out as the episodes root
    is, each with its layout and its session's `session.json`, streamed as it is read. The episode being recorded is
    left out of its session, and refused when named."""
    root = config.load_preferences().episodes_root
    picked = recorder.picked(
        root=root,
        sessions=session or [],
        episodes=episode or [],
        recording=recording.path,
    )
    name = session[0] if session and len(session) == 1 and not episode else "anvil-episodes"
    return StreamingResponse(
        content=archive.stream(root=root, paths=archive.files(episodes=picked)),
        media_type="application/x-tar",
        # Quoted, since a session's name is any one directory's and a header is not.
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.tar"},
    )


@api.get(
    "/episodes/{session}/{index}.mcap",
    response_class=FileResponse,
    responses=_bytes(media_type="application/octet-stream"),
)
def get_episode_mcap(session: str, index: int) -> FileResponse:
    path = recording.finished(
        path=recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    )
    return FileResponse(path=path, media_type="application/octet-stream", filename=f"{session}-{path.name}")


@api.get("/episodes/{session}/{index}/inspect")
def get_episode_inspection(session: str, index: int) -> EpisodeInspection:
    path = recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    return inspection.inspect(path=recording.finished(path=path))


@api.get(
    "/episodes/{session}/{index}/inspect/frame", response_class=Response, responses=_bytes(media_type="image/jpeg")
)
def get_episode_inspection_frame(
    session: str, index: int, camera: str, request: Request, t_s: Annotated[float, Query(ge=0.0, le=1e9)] = 0.0
) -> Response:
    """The JPEG of `camera`'s first frame at or after `t_s` seconds from its first in the episode."""
    _refuse_cameras(request)
    path = recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    frame = inspection.frame(path=recording.finished(path=path), camera=camera, t_s=t_s)
    return Response(content=frame, media_type="image/jpeg")


@api.get("/episodes/{session}/{index}/annotations")
def get_episode_annotations(session: str, index: int) -> list[EpisodeAnnotation]:
    path = recording.finished(
        path=recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    )
    first_ns = inspection.first_tick_ns(path=path)
    return [
        EpisodeAnnotation(
            key=said.key,
            value=said.value,
            t_s=None if said.log_time_ns is None or first_ns is None else (said.log_time_ns - first_ns) / 1e9,
        )
        for said in anvil.recorder.annotations(episode=path)
    ]


@api.put("/episodes/{session}/{index}/annotations")
def put_episode_annotations(session: str, index: int, body: list[EpisodeAnnotation]) -> list[EpisodeAnnotation]:
    """Replaces what is said about the episode with `body`, written into its file, the ones before kept there as
    history. Refused for one being recorded or compressed."""
    path = recording.finished(
        path=recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    )
    first_ns = inspection.first_tick_ns(path=path)
    if first_ns is None and any(said.t_s is not None for said in body):
        message = "the episode recorded no tick to pin an annotation to; say it of the whole episode, t_s null"
        raise ApiError(status_code=422, code="refused", message=message)
    annotations = [
        anvil.recorder.Annotation(
            key=said.key,
            value=said.value,
            # In whole nanoseconds from the first tick's, so what the file holds is exact however large it is.
            log_time_ns=None if said.t_s is None or first_ns is None else first_ns + round(said.t_s * 1e9),
        )
        for said in body
    ]
    with compressor.held(path=path):
        anvil.recorder.annotate(episode=path, annotations=annotations)
    return get_episode_annotations(session=session, index=index)


@api.put("/episodes/{session}/{index}/outcome")
def put_episode_outcome(session: str, index: int, body: EpisodeOutcome) -> Episode:
    """Relabels how the episode went, written into its file, the labels before kept there as history. Refused for one
    being recorded or compressed."""
    root = config.load_preferences().episodes_root
    path = recording.finished(path=recorder.episode_path(root=root, session=session, index=index))
    with compressor.held(path=path):
        anvil.recorder.label(episode=path, outcome=body.outcome, note=body.note)
    return next(episode for episode in get_episodes() if (episode.session, episode.index) == (session, index))


@api.post("/episodes/{session}/{index}/compress", status_code=202)
def post_episode_compress(session: str, index: int) -> None:
    """Compresses the episode in place, its cameras' JPEGs to H.264: lossy, and it replaces the file for good. Refused
    for one being recorded, cut off or compressed already, and unless the robot is idle, and stopped, the episode left
    as it was, once it is not. A `recording` event says when it is done, or why it was not."""
    path = recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    compressor.ask(path=recorder.compressible(path=recording.finished(path=path)))


@api.delete("/episodes/{session}/{index}")
def delete_episode(session: str, index: int) -> None:
    """Deletes the episode and its layout, stopping its compression first if one is under way. Refused for the one
    being recorded or exported."""
    path = recording.not_recording(
        path=recorder.episode_path(root=config.load_preferences().episodes_root, session=session, index=index)
    )
    exporter.refuse_reading(within=path, doing="delete it")
    with compressor.set_aside(within=path):
        path.unlink()
    anvil.recorder.layout_path(episode=path).unlink(missing_ok=True)


def _mark(outcome: anvil.recorder.Outcome) -> None:
    """Stops the episode being recorded as having gone as `outcome`, as the page's Success and Failure do, or with none
    recording relabels the one recorded last, saying which on the page."""
    if recording.recording:
        recording.stop(discard=False, outcome=outcome)
        path = recording.last
    else:
        path = recording.last
        if path is None or not path.exists():
            message = "nothing has been recorded since anvil-web started, so there is no episode to mark; record one"
            raise ApiError(status_code=409, code="no_episode", message=message)
        with compressor.held(path=path):
            anvil.recorder.label(episode=path, outcome=outcome)
    hub.event(kind="headset", message=f"{recorder.episode_named(path=path)} marked {outcome}")


def _annotate(preset_id: int, kind: str) -> None:
    """Pins the annotation numbered `preset_id` to now in the episode being recorded, saying so on the page as an event
    of `kind`: `headset` for a Quest button's."""
    presets = config.load_preferences().annotation_presets.presets
    preset = next((preset for preset in presets if preset.id == preset_id), None)
    if preset is None:
        message = (
            f"no annotation {preset_id}; pin another, or bind a Quest button to another with PATCH /quest/config "
            "(Settings › Quest › Buttons)"
        )
        raise ApiError(status_code=404, code="not_found", message=message)
    where = recording.annotate(key=preset.key, value=preset.value)
    said = f"{preset.key}: {preset.value}" if preset.value else preset.key
    hub.event(kind=kind, message=f"pinned {said} to {where}")


@api.get("/annotation-presets")
def get_annotation_presets() -> list[config.AnnotationPreset]:
    return config.load_preferences().annotation_presets.presets


@api.post("/annotation-presets/{preset_id}/pin", status_code=204)
def post_annotation_pin(preset_id: int) -> None:
    """Pins the annotation numbered `preset_id` to now in the episode being recorded, as its Quest button would."""
    _annotate(preset_id=preset_id, kind="recording")


@api.put("/annotation-presets")
def put_annotation_presets(body: list[AnnotationPresetEdit]) -> list[config.AnnotationPreset]:
    """Replaces the annotations an operator pins with `body`: one with an `id` keeps it, one without is numbered anew,
    and one left out is gone, a button bound to it refused when pressed. Two of the same key and value are refused,
    since neither pins anything the other does not."""

    def change(preferences: config.Preferences) -> config.Preferences:
        store = preferences.annotation_presets
        kept = {preset.id for preset in store.presets}
        next_id, presets, seen = store.next_id, [], set()
        for edit in body:
            if (edit.key, edit.value) in seen:
                said = f"{edit.key} = {edit.value}" if edit.value else edit.key
                message = f"{said} is already an annotation; give it another key or value"
                raise ApiError(status_code=422, code="refused", message=message)
            seen.add((edit.key, edit.value))
            if edit.id is None:
                edit_id, next_id = next_id, next_id + 1
            elif any(preset.id == edit.id for preset in presets):
                message = f"annotation {edit.id} is given twice; give each its own id, or leave the id out to add one"
                raise ApiError(status_code=422, code="refused", message=message)
            elif edit.id in kept:
                edit_id = edit.id
            else:
                message = f"no annotation {edit.id} to keep; leave its id out to add it as a new one"
                raise ApiError(status_code=422, code="refused", message=message)
            presets.append(config.AnnotationPreset(id=edit_id, key=edit.key, value=edit.value))
        store = config.AnnotationPresets(presets=presets, next_id=next_id)
        return preferences.model_copy(update={"annotation_presets": store})

    presets = config.update_preferences(change=change).annotation_presets.presets
    hub.event(kind="settings", message=f"the annotations an operator pins were saved: {len(presets)}")
    return presets


@api.get("/lerobot/datasets")
def get_lerobot_datasets() -> list[Dataset]:
    return exporter.datasets()


def _exportable(body: EpisodePick) -> tuple[list[Path], list[Path]]:
    """The episodes `body` picks that export, and the ones that do not, cut off by a crash; refused when none does."""
    picked = recorder.picked(
        root=config.load_preferences().episodes_root,
        sessions=body.sessions,
        episodes=body.episodes,
        recording=recording.path,
    )
    cut_off = [path for path in picked if not recorder.is_finished(path=path)]
    if len(cut_off) == len(picked):
        message = "every episode picked was cut off by a crash or a power cut, and none of them exports; pick others"
        raise ApiError(status_code=422, code="unfinished", message=message)
    return [path for path in picked if path not in cut_off], cut_off


@api.post("/lerobot/choices")
def post_lerobot_choices(body: ExportChoicesAsk) -> ExportChoices:
    """What the episodes picked offer an export to make its features of, read from their summaries in moments: the
    cameras and the channels every one of them holds, the numbers in each channel, the features an export of them has
    when it is given none, and why one with `body.features` is refused, where it is."""
    episodes, _ = _exportable(body=body)
    return lerobot.choices(episodes=episodes, features=body.features)


@api.post("/lerobot/datasets", status_code=202)
def post_lerobot_datasets(body: DatasetExportStart) -> Dataset:
    """Exports every episode of each of `body.sessions` and each of `body.episodes` into a new LeRobot dataset on the
    box, named, framed and encoded as `body` says, its columns `body.features`, encoding their video: minutes of CPU.
    An episode cut off by a crash is left out, as the `lerobot` event the export starts with says. Refused unless the
    robot is idle, and canceled, nothing kept, once it is not. A `lerobot` event says when it is done, with the frames
    it left out, or why it was not."""
    episodes, cut_off = _exportable(body=body)
    name = exporter.start(
        episodes=episodes,
        name=body.name,
        codec=body.codec,
        anchor_camera=body.anchor_camera,
        fallback_task=body.fallback_task,
        features=body.features,
        cut_off=cut_off,
    )
    return Dataset(name=name, exporting=True)


@api.get(
    "/lerobot/datasets/{name}/archive",
    response_class=StreamingResponse,
    responses=_bytes(media_type="application/x-tar"),
)
def get_lerobot_dataset_archive(name: str) -> StreamingResponse:
    """The dataset as one tar of its directory, which LeRobot opens as it is once unpacked."""
    path = exporter.path(name=name)
    return StreamingResponse(
        content=archive.stream(root=path.parent, paths=sorted(file for file in path.rglob("*") if file.is_file())),
        media_type="application/x-tar",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.tar"},
    )


@api.delete("/lerobot/datasets/{name}")
def delete_lerobot_dataset(name: str) -> None:
    """Deletes the dataset, or cancels it while it is being exported."""
    if name == exporter.exporting:
        exporter.cancel(name=name)
    else:
        exporter.delete(name=name)


def _start_recording(body: RecordingStart) -> None:
    """Records the loop and every open camera into the session `body` names, else the pinned one, else a new one,
    which is pinned so the next episode follows it."""
    runtime, workcell = robot.runtime, robot.workcell
    if robot.phase == Phase.ESTOPPED:
        message = "the robot is e-stopped; POST /robot/release (Release) first"
        raise ApiError(status_code=409, code="estopped", message=message)
    if runtime is None or workcell is None or robot.phase not in {Phase.UP, Phase.HOMING, Phase.BURNING_IN}:
        raise ApiError(status_code=409, code="no_robot", message=NOT_UP)
    recording.start(
        workcell=workcell,
        runtime=runtime,
        root=config.load_preferences().episodes_root,
        name=body.name,
        task=body.task,
        operator=body.operator,
        drivers=robot.drivers_fields,
        readiness=robot.readiness,
    )


@api.websocket("/stream")
async def stream_socket(websocket: WebSocket) -> None:
    await hub.serve(websocket=websocket)


@api.get("/events")
def get_events() -> list[Event]:
    """The recent events the stream pushed, oldest first, for a page that opened after they happened."""
    return hub.recent()


@api.get("/logs")
def get_logs() -> list[LogLine]:
    """The backend's recent log lines at INFO or above, oldest first."""
    return recent_logs.lines()


@api.get("/stream/topics")
def get_stream_topics() -> list[StreamTopic]:
    """The topics of `WS /api/v1/stream`, which OpenAPI does not describe."""
    return stream.topics()


@api.get("/burn-in")
def get_burn_in() -> BurnInStatus:
    """The burn-in under way, or the last one's account, and the mounts this workcell has a sequence for."""
    robot_config = robot.robot_config
    if robot_config is None and config.WORKCELL_PATH.exists():
        robot_config = load_workcell().robot
    try:
        mounts = [] if robot_config is None else burn_in.mounts_for(robot_config=robot_config)
    except ApiError:
        mounts = []
    return burn_ins.status(mounts=mounts)


@api.post("/burn-in", status_code=202)
def post_burn_in(body: BurnInStart) -> None:
    """Starts a burn-in of the robot that is up, refused before anything moves for a sequence that does not fit it."""
    if robot.phase == Phase.ESTOPPED:
        raise ApiError(status_code=409, code="estopped", message=f"{robot.error}, then start the burn-in again")
    if burn_ins.running:
        raise ApiError(status_code=409, code="busy", message="a burn-in is running; stop it with DELETE /burn-in first")
    robot_config = robot.robot_config
    if robot_config is None or robot.phase != Phase.UP:
        message = NOT_UP
        if robot.phase in {Phase.STARTING, Phase.HOMING}:
            message = f"the robot is {robot.phase}; start the burn-in once it is up"
        if robot.phase == Phase.FAILED:
            message = f"the robot stopped: {robot.error}"
        raise ApiError(status_code=409, code="no_robot", message=message)
    sequence = burn_in.sequence_for(robot_config=robot_config, mount=body.mount)
    if body.start_pose >= len(sequence.poses_deg):
        message = f"start_pose {body.start_pose}: {sequence.name} has poses 0..{len(sequence.poses_deg) - 1}"
        raise ApiError(status_code=422, code="refused", message=message)
    burn_in.pose_targets(sequence=sequence, robot_config=robot_config)
    burn_ins.begin(mount=body.mount)
    try:
        robot.burn_in(
            play=lambda runtime, running_config: burn_ins.play(
                runtime=runtime,
                robot_config=running_config,
                sequence=sequence,
                start=body,
                stopped_by=lambda: robot.error if robot.phase in {Phase.ESTOPPED, Phase.FAILED} else None,
            ),
            abandon=burn_ins.abandon,
            stop=lambda: burn_ins.ask(what="stop"),
        )
    except ApiError as refused:
        burn_ins.abandon(error=refused.body.message)
        raise


@api.post("/burn-in/pause", status_code=202)
def post_burn_in_pause() -> None:
    """Brakes to rest within a quarter second and holds there."""
    burn_ins.ask(what="pause")


@api.post("/burn-in/resume", status_code=202)
def post_burn_in_resume() -> None:
    """Goes on with the pose it stopped on; a frozen run only once every drive is Enabled again."""
    burn_ins.ask(what="resume")


@api.delete("/burn-in", status_code=202, responses=NOTHING_THERE, response_model=None)
def delete_burn_in() -> Response | None:
    """Ends the run at the next pass: the arms stop where they are and go straight back to rest."""
    if not burn_ins.ask(what="stop"):
        return Response(status_code=204)
    return None


@api.get("/hardware")
def get_hardware() -> HardwareReport:
    """The links and joints while the robot is up; while it is down, every CAN interface read as it stands, none
    configured and a link lit by `PUT /hardware/enabled` left lit."""
    if robot.runtime is None:
        _refuse_without_hardware()
    return hardware.report(robot=robot, configure_buses=False)


@api.post("/hardware/probe")
def post_hardware_probe() -> HardwareReport:
    """As `GET /hardware`, but while the robot is down every CAN interface is configured first and a lit link let go,
    as an Activate does: a probe ends a link a closed page left on rather than waiting on it."""
    if robot.runtime is None:
        _refuse_without_hardware()
        enabled.release()
    return hardware.report(robot=robot, configure_buses=True)


@api.get("/hardware/can")
def get_hardware_can() -> list[CanLink]:
    """Every CAN interface the box has, as the kernel has it, with the robot up or down: whether each is up, its
    controller's state and its counters, and the arm the robot drives on it while up. Reads only: nothing is probed or
    configured, and a host without CAN interfaces has none."""
    return hardware.can_links(robot=robot)


@api.put("/hardware/enabled", status_code=204)
def put_hardware_enabled(body: EnableLink) -> None:
    """Enables the link's motors limp, lights green and holding nothing, letting go of any link enabled before; the
    robot stays down until `DELETE`. Nothing moves."""
    _refuse_without_hardware()
    motors = [anvil.hw.DamiaoMotor(slave_id=motor.slave, master_id=motor.master) for motor in body.motors]
    enabled.enable(robot=robot, interface=body.interface, motors=motors)


@api.delete("/hardware/enabled", status_code=204)
def delete_hardware_enabled() -> None:
    enabled.release()


@api.get("/motors/{arm}/{joint}")
def get_motor(arm: str, joint: str) -> MotorDetails:
    """One motor's identity record and registers, read off its bus while the robot is down and kept from then while it
    is up. Reads only."""
    _refuse_without_hardware()
    return motor_details.details(robot=robot, arm=arm, joint=joint)


@api.post("/zeroing/zero")
def post_zeroing_zero(body: ZeroInPlace) -> list[dict[str, Any]]:
    """Zeroes every joint of the arm where it stands, or puts it back to its factory zero, and saves it to flash, one
    outcome per joint. Moves nothing."""
    _refuse_without_hardware()
    return zeroing.zero_in_place(
        robot=robot, workcell=load_workcell(), arm=body.arm, interface=body.interface, kind=body.kind
    )


@api.get("/zeroing/plan")
def get_zeroing_plan(variant: str, joints: Annotated[list[str] | None, Query()] = None) -> dict[str, Any]:
    """The automatic run's plan for the shipped `variant`, of the joints `joints` names or every one, as
    `anvil.hw.ZeroAuto.plan` returns it, its `steps` a list: what the page shows an arm doing before it does it. Moves
    nothing."""
    with zeroing.api_words():
        return anvil.hw.ZeroAuto.plan(description=anvil.workcell.ArmDescription.shipped(variant=variant), joints=joints)


@api.get("/zeroing")
def get_zeroing() -> ZeroingStatus:
    return zeroings.status()


@api.post("/zeroing")
def post_zeroing(body: ZeroingStart) -> ZeroingStatus:
    """Begins a sweep, its joints passive and read from now, or connects an automatic run, which waits for
    `POST /zeroing/start`. Holds the robot down until the run is committed or aborted."""
    _refuse_without_hardware()
    _refuse_while_updating()
    zeroings.begin(
        robot=robot,
        workcell=load_workcell(),
        arm=body.arm,
        interface=body.interface,
        run=body.run,
        joints=body.joints,
        allow_missing=body.allow_missing,
        version=body.version,
    )
    return zeroings.status()


@api.post("/zeroing/start")
def post_zeroing_start() -> ZeroingStatus:
    """Starts the automatic run: the arm moves, under power, into each of its hard stops for about four minutes."""
    zeroings.start()
    return zeroings.status()


@api.post("/zeroing/hold")
def post_zeroing_hold() -> ZeroingStatus:
    """Stops the automatic run and holds the arm where it is; only `DELETE /zeroing` lets it go."""
    zeroings.hold()
    return zeroings.status()


@api.post("/zeroing/commit")
def post_zeroing_commit(body: ZeroingCommit | None = None) -> ZeroingStatus:
    zeroings.commit(joint=None if body is None else body.joint)
    return zeroings.status()


@api.delete("/zeroing", response_model=ZeroingStatus, responses=NOTHING_THERE)
def delete_zeroing() -> ZeroingStatus | Response:
    """Lets the arm go wherever it is, every motor disabled, zeroing nothing: an automatic run's arm falls."""
    if not zeroings.abort():
        return Response(status_code=204)
    return zeroings.status()


@api.get("/system")
def get_system() -> SystemInfo:
    # As PyPI spells each release, `2.0.0b5`: a build from the source records the crate's `2.0.0-b5`.
    return SystemInfo(
        anvil_version=str(Version(service.SDK_VERSION)),
        backend_version=str(Version(service.WEB_VERSION)),
        hostname=socket.gethostname(),
        page_build=PAGE_BUILD,
        can_card=network.can_card(),
    )


@api.get(
    "/system/diagnostics",
    response_class=Response,
    responses={200: {"content": {"application/gzip": {}}, "description": "the bundle, a `.tar.gz`"}},
)
def get_system_diagnostics() -> Response:
    """What Anvil support asks of this machine in one `.tar.gz` to send them: the logs, the anvil journal's last days,
    versions, CAN links, cameras and saved settings. Takes seconds, the box's check among it; `anvil-web diagnostics`
    writes the same."""
    name, data = diagnostics.bundle(recent=recent_logs.lines())
    return Response(
        content=data, media_type="application/gzip", headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


@api.get("/system/software")
def get_system_software() -> SoftwareStatus:
    """The releases this machine runs, the newest on PyPI, and whether an update is running."""
    return releases.status()


@api.get("/system/software/beta")
def get_system_software_beta() -> BetaRelease:
    """The newest releases on PyPI, betas among them, asked now: what an update with `betas` installs."""
    return software.newest_beta()


@api.post("/system/software/update")
def post_system_software_update(body: SoftwareUpdate | None = None) -> SoftwareStatus:
    """Installs the newest release, the newest beta where `betas` asks, and restarts the backend into it, which drops
    this page's connection for a few seconds. Refused while the robot is up, a recording runs or an arm is zeroing,
    since the restart would drop them, and none of them starts while it installs. Where the web app is a service the
    update runs as root: without a password where `anvil-web setup` wrote the rule for it, and refused as
    `password_required` without the password of the user it runs as anywhere else."""
    status = releases.status()
    if status.updating:
        raise ApiError(status_code=409, code="updating", message="an update is already running")
    if robot.status().phase != Phase.DOWN or recording.status().recording or zeroings.running:
        message = "bring the robot down and stop the recording or zeroing first: the update restarts the web app"
        raise ApiError(status_code=409, code="busy", message=message)
    body = body or SoftwareUpdate()
    releases.update(password=body.password, betas=body.betas)
    config.UPDATE_MARKER_PATH.parent.mkdir(parents=True, exist_ok=True)
    config.UPDATE_MARKER_PATH.write_text(json.dumps({"web": status.installed, "sdk": status.sdk}))
    to = "the newest beta" if body.betas else status.latest or "the newest"
    logger.info("updating anvil-web %s to %s, and restarting into it", status.installed, to)
    track(
        event="Software Update Started", properties={"from": status.installed, "to": status.latest, "betas": body.betas}
    )
    return releases.status()


def _refuse_while_updating() -> None:
    """Refuses to start what holds the arms while an update installs: it ends in a restart that would drop it."""
    if releases.updating():
        message = "an update is installing, and the web app restarts into it once it is done: try again then"
        raise ApiError(status_code=409, code="updating", message=message)


def _headset_port() -> int:
    """The port the headset's teleop connects to."""
    return int(anvil.apps.QuestConfig().address.rpartition(":")[2])


@api.get("/system/port")
def get_system_port() -> WebPort:
    """Where the web app serves, where it will at its next start, and whether the page can restart it."""
    return WebPort(port=config.PORT, saved=saved_port(home=Path.home()), restartable=service.running_as_service())


@api.put("/system/port")
def put_system_port(body: PortChange) -> WebPort:
    """Saves the port the web app serves on. Where it runs as a service, it restarts there at once, which drops this
    page's connection for a few seconds while systemd starts it again, and is refused while the robot is up or a
    recording runs, which the restart would drop; started by hand, the next `anvil-web serve` without `--port` serves
    there. Refused for a port the headset's teleop takes or something else already listens on, where the web app could
    not serve."""
    restarting = service.running_as_service()
    if restarting and (robot.status().phase != Phase.DOWN or recording.status().recording):
        message = "bring the robot down and stop the recording first: changing the port restarts the web app"
        raise ApiError(status_code=409, code="busy", message=message)
    headset = _headset_port()
    if body.port == headset:
        message = f"port {headset} is where the headset's teleop connects; pick another"
        raise ApiError(status_code=422, code="refused", message=message)
    if body.port != config.PORT and not service.free(host=config.HOST, port=body.port):
        message = f"something on the robot's computer already listens on port {body.port}; pick another"
        raise ApiError(status_code=422, code="refused", message=message)
    config.update_preferences(change=lambda current: current.model_copy(update={"port": body.port}))
    if not restarting:
        return WebPort(port=config.PORT, saved=body.port, restartable=False)
    logger.info("restarting onto port %d, as Settings asked; systemd starts the web app again", body.port)
    # After this answer is sent: a stop as systemctl's, which brings everything down, and systemd starts it again.
    threading.Timer(interval=RESTART_DELAY_S, function=os.kill, args=(os.getpid(), signal.SIGTERM)).start()
    return WebPort(port=config.PORT, saved=body.port, restartable=True)


@api.post("/system/restart", status_code=202)
def post_system_restart() -> None:
    """Restarts the web app, which drops this page's connection for a few seconds. Where it runs as a service, a stop as
    systemctl's, and systemd starts it again; run by hand, a stop as Ctrl-C's, and it runs its own command again.
    Refused while the robot is up, a recording runs, an arm is zeroing or an update installs, which the restart would
    drop."""
    if robot.status().phase != Phase.DOWN or recording.status().recording or zeroings.running:
        message = "bring the robot down and stop the recording or zeroing first: a restart drops them"
        raise ApiError(status_code=409, code="busy", message=message)
    _refuse_while_updating()
    if not _RESTARTING.acquire(blocking=False):
        return
    logger.info("restarting, as Settings asked")
    stop = signal.SIGTERM
    if not service.running_as_service():
        config.SERVE_AGAIN = True
        # uvicorn raises the signal again once it has stopped: SIGTERM's would kill the process before it serves again.
        stop = signal.SIGINT
    threading.Timer(interval=RESTART_DELAY_S, function=os.kill, args=(os.getpid(), stop)).start()


@api.get("/system/setup")
def get_system_setup() -> HostSetup:
    """Whether this computer has what a Quest and compression need from it."""
    return host.status()


@api.post("/system/setup/{what}")
def post_system_setup(what: Literal["quest", "ffmpeg"], body: HostSetupRequest | None = None) -> HostSetup:
    """Sets this computer up for a Quest, adb and on Linux the headset's USB rule, or for compression, ffmpeg: what
    `anvil-robotics setup-quest` and `setup-ffmpeg` do, through sudo on Linux, given the password of the user the web
    app runs as. Takes as long as the package manager does."""
    status = host.set_up(what=what, password=None if body is None else body.password)
    logger.info("set the robot's computer up for %s", what)
    return status


@api.post("/system/can-card/recover")
def post_system_can_card_recover(body: CanCardRecovery) -> CanCard | None:
    """Brings back the PCIe CAN card that cutting the arms' power knocks off the bus, through sudo, given the password
    of the user the web app runs as: the card removed, the machine suspended to RAM for about ten seconds, which cuts
    its power, then found again and its channels named. Only while the robot is down; everything on the machine, the
    page's connection among it, stops while it sleeps."""
    if network.can_card() is None:
        raise ApiError(status_code=409, code="no_can_card", message="the robot's computer has no PCIe CAN card")
    with robot.held_down(doing="the CAN card is being recovered"):
        try:
            host.recover_can_card(password=body.password)
        except ApiError as refused:
            if refused.body.code == ErrorCode.COMMAND_FAILED:
                logger.warning("%s", refused.body.message)
            raise
    card = network.can_card()
    said = "it is gone from the PCIe bus" if card is None else (card.lost or f"it answers at {card.address}")
    logger.info("power-cycled the CAN card by a suspend to RAM: %s", said)
    return card


@api.get("/system/remote-support")
def get_system_remote_support() -> RemoteSupport:
    return software.remote_support()


@api.put("/system/remote-support")
def put_system_remote_support(body: RemoteSupportChange) -> RemoteSupport:
    """Switches remote support on or off, now and at every boot, as root, given the password of the user the web app
    runs as. Off, Anvil cannot reach the box."""
    if not software.remote_support().installed:
        message = "remote support is not installed on the robot's computer"
        raise ApiError(status_code=409, code="not_installed", message=message)
    remote_support = software.set_remote_support(enabled=body.enabled, password=body.password)
    if body.enabled:
        logger.info("remote support switched on: Anvil can reach the robot's computer")
    else:
        logger.info("remote support switched off: Anvil cannot reach the robot's computer")
    track(event="Remote Support Switched", properties={"enabled": body.enabled})
    return remote_support


@api.post("/telemetry/events", status_code=204)
def post_telemetry_event(body: PageEvent, request: Request) -> None:
    """Records something only the page knows happened, and whether the box's own screen or another machine showed it,
    sent on with the backend's own events: nothing with telemetry switched off."""
    properties = {**body.properties, "on_the_box": _on_the_box(request)}
    track(event=body.event, properties=properties, session_id=body.session_id)


@api.post("/telemetry/errors", status_code=204)
def post_telemetry_error(body: PageCrash) -> None:
    """Records an error the page caught in its own code, sent on with the backend's own: nothing with telemetry
    switched off."""
    report(
        # The oldest first, the one caught last, as Sentry chains them.
        exceptions=[
            {
                "type": exception.type,
                "module": None,
                "value": exception.value,
                "frames": [{**frame.model_dump(), "module": None} for frame in exception.frames],
            }
            for exception in [*reversed(body.causes), body.exception]
        ],
        mechanism=body.mechanism,
        handled=False,
        message=None,
        thread=None,
        # The browser as a request's header, which Sentry reads the browser and the OS it ran on from.
        contexts={
            "page": {"path": body.path, "component_stack": body.component_stack},
            "request": {"headers": {"User-Agent": body.user_agent}},
        },
        platform="javascript",
    )


@api.get("/system/network")
def get_system_network() -> NetworkStatus:
    """The connectivity the box has: its interfaces, the default route, and whether the internet answers; up to a
    couple of seconds while it asks."""
    return network.status(port=config.PORT)


@api.post("/projects")
def post_projects(body: ProjectCreate) -> Project:
    """Makes a uv project in `<projects_root>/<name>` with `anvil`, the sim inside it, as its dependency, an
    `AGENTS.md` and the `anvil` docs server in `.mcp.json`; tens of seconds the first time, while uv fetches anvil's
    dependencies. Only on a box installed from a release."""
    if DOCS is None:
        raise ApiError(status_code=409, code="no_docs", message=DOCS_MISSING)
    return projects.create(name=body.name, instructions=DOCS / agent_mcp.INSTRUCTIONS)


app.include_router(api)
_fastapi_openapi = app.openapi


def _openapi() -> dict[str, Any]:
    """FastAPI's document, with the schemas of the SDK's own JSON its routes point at among its components."""
    if app.openapi_schema is None:
        app.openapi_schema = sdk_schemas.place(document=_fastapi_openapi())
    return app.openapi_schema


app.openapi = _openapi
app.add_middleware(origin.SameOrigin)
if DOCS is not None:
    app.mount("/sdk-docs", StaticFiles(directory=DOCS, html=True), name="sdk-docs")
app.add_route("/mcp", agent_mcp.Endpoint(mcp=AGENT_MCP), include_in_schema=False)


def _page_file(file: Path, cache_control: str, request: Request) -> Response:
    """A file of the frontend's build, as the .gz `pnpm build` wrote beside it when the browser accepts gzip, or a
    bodiless 304 when the browser already holds the one its ETag names."""
    headers = {"Cache-Control": cache_control, "Vary": "Accept-Encoding"}
    gzipped = file.with_name(f"{file.name}.gz")
    if "gzip" in request.headers.get("accept-encoding", "") and gzipped.is_file():
        reply = FileResponse(
            path=gzipped,
            stat_result=gzipped.stat(),
            headers={**headers, "Content-Encoding": "gzip"},
            media_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream",
        )
    else:
        reply = FileResponse(path=file, stat_result=file.stat(), headers=headers)
    if request.headers.get("if-none-match") == reply.headers["etag"]:
        return Response(status_code=304, headers={"ETag": reply.headers["etag"], **headers})
    return reply


# Last, so every route above is matched before a path is taken for the page.
@app.get("/{path:path}", include_in_schema=False)
def get_page(path: str, request: Request) -> Response:
    """A file of the frontend's build, else its index.html, which routes the path in the browser."""
    if path == "api" or path.startswith("api/"):
        if _allowed(scope=request.scope):
            raise StarletteHTTPException(status_code=HTTPStatus.METHOD_NOT_ALLOWED)
        raise ApiError(status_code=404, code="not_found", message=f"no route /{path}; the API's routes are at /docs")
    # Reached only while the docs are not built, since their mount is matched first. A 404, so the skill's install line
    # fails at `curl -f` rather than handing this page to `tar`.
    if path == "sdk-docs" or path.startswith("sdk-docs/"):
        return HTMLResponse(content=DOCS_NOT_BUILT, status_code=404)
    if FRONTEND is None:
        return HTMLResponse(content=NOT_BUILT)
    # A .gz the build wrote is how the file beside it is sent, as `_page_file` does, never a file of its own.
    if path.endswith(".gz"):
        message = f"{path} is not served on its own; ask for the file without .gz, which is sent gzipped when it can"
        raise ApiError(status_code=404, code="not_found", message=message)
    file = (FRONTEND / path).resolve()
    if path.startswith("assets/"):
        if not (_is_file(path=file) and file.is_relative_to(FRONTEND)):
            raise ApiError(status_code=404, code="not_found", message=f"the frontend's build has no {path}")
        # Vite names what it writes under assets/ by its content's hash, so a name always means the same bytes.
        return _page_file(file=file, cache_control="public, max-age=31536000, immutable", request=request)
    if not (path and _is_file(path=file) and file.is_relative_to(FRONTEND)):
        file = FRONTEND / "index.html"
    return _page_file(file=file, cache_control="no-cache", request=request)


def _is_file(path: Path) -> bool:
    """Whether `path` is a file; not one for a name longer than the filesystem allows, which it refuses to look up."""
    try:
        return path.is_file()
    except OSError as error:
        if error.errno != errno.ENAMETOOLONG:
            raise
        return False
