"""The backend's own bugs, reported to Sentry through `anvil._telemetry` beside the SDK's panics: an exception the
backend or uvicorn logged, a route or a socket that raised among them, one a thread died of and one the process died of,
each with what the backend was doing; and the process dying outright, which `anvil-web report-exit` reports after it, or
the next start where nothing ran after it. A refusal is not a bug, and a panic is the SDK's to report, which it has, so
neither goes."""

import faulthandler
import importlib.metadata
import logging
import os
import re
import sys
import threading
from collections.abc import Callable
from types import TracebackType

import anvil
from anvil._telemetry import exceptions_of, log, report
from pydantic import ValidationError

from . import config, logs
from .models import ApiError

# What is not a bug: a refusal, `anvil`'s, the backend's own or a model's, and a panic, which `anvil` reported itself.
# A plain ValueError or RuntimeError is neither: `anvil`'s derive from those, but a bug raises them too.
REFUSALS = (anvil.Error, ApiError, ValidationError)
# How systemd says the service stopped where the process said why itself, or had nothing to say: a clean stop, and an
# exit, which an exception the process died of was reported before. Any other result, a signal, a core dump, the
# watchdog, the out-of-memory killer, a timeout, is reported after it.
SAID_BY_THE_PROCESS = ("success", "exit-code")
# How systemd says something outside it sent the process SIGKILL, which no bug sends: systemd's own kills, a stop that
# hung and the kernel's out-of-memory killer, are results of their own, `timeout` and `oom-kill`.
KILLED_FROM_OUTSIDE = ("signal", "KILL")
# The line the crash trace starts with, naming the release that wrote it: a dump left for the next start to report may
# be read by a newer release after an update. faulthandler writes no line starting with it.
TRACE_HEADER = "# written by "
# How faulthandler's dump says what killed the process: `Fatal Python error: Segmentation fault`.
FATAL = "Fatal Python error: "
# A frame of faulthandler's dump: `  File "/path/to/module.py", line 12 in function`.
DUMPED_FRAME = re.compile(r'^  File "(?P<file>.+)", line (?P<line>\d+) in (?P<function>.+)$')

# What the backend was doing as an error struck, by name, each a JSON object.
type Context = Callable[[], dict[str, dict[str, object]]]


def watch_process() -> None:
    """Reports the exception the process dies of from here on, and has faulthandler dump every thread's stack to
    `config.CRASH_TRACE_PATH` as a signal kills it, for `anvil-web report-exit` to report; first reporting a dump the
    last run left there, which a backend started by hand has no `report-exit` after it to report."""
    config.CRASH_TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    _report_left()
    # Held open for as long as the process runs, which faulthandler writes to from its signal handler, after the header.
    trace = config.CRASH_TRACE_PATH.open(mode="w")
    web, sdk = importlib.metadata.version("anvil-web"), importlib.metadata.version("anvil-robotics")
    trace.write(f"{TRACE_HEADER}anvil-web {web} on anvil-robotics {sdk}\n")
    trace.flush()
    faulthandler.enable(file=trace)
    previous = sys.excepthook

    def died(kind: type[BaseException], error: BaseException, traceback: TracebackType | None) -> None:
        _report(
            error=error,
            mechanism="excepthook",
            handled=False,
            message=None,
            thread=threading.current_thread().name,
            contexts={},
        )
        previous(kind, error, traceback)

    sys.excepthook = died


def watch_backend(context: Context) -> None:
    """Reports the backend's bugs from here on, each with what `context` says it was doing: an exception logged at
    ERROR on the loggers `logs` keeps, and one a thread died of."""
    logged = _Logged(context=context)
    for name in logs.LOGGERS:
        logging.getLogger(name).addHandler(logged)
    previous = threading.excepthook

    def thread_died(dying: threading.ExceptHookArgs) -> None:
        if dying.exc_value is not None:
            _report(
                error=dying.exc_value,
                mechanism="threading",
                handled=False,
                message=None,
                thread=None if dying.thread is None else dying.thread.name,
                contexts=context(),
            )
        previous(dying)

    threading.excepthook = thread_died


def exited() -> None:
    """`anvil-web report-exit`, the service's `ExecStopPost`: reports the backend dying where nothing in it could say
    why, as systemd tells it, with the stacks faulthandler dumped as it went; and logging a SIGKILL from outside, which
    is no bug."""
    result = os.environ.get("SERVICE_RESULT", "success")
    if result in SAID_BY_THE_PROCESS:
        return
    code, status = os.environ.get("EXIT_CODE"), os.environ.get("EXIT_STATUS")
    # No bug to report, and no dump to empty: faulthandler writes nothing as SIGKILL ends the process.
    if (result, status) == KILLED_FROM_OUTSIDE:
        log(
            level="warn",
            logger="anvil_web",
            message="the web app was killed with SIGKILL from outside systemd: by hand, by a script, or by a "
            "user-space out-of-memory killer such as earlyoom; systemd restarts it",
            thread=None,
        )
        return
    dump = config.CRASH_TRACE_PATH.read_text() if config.CRASH_TRACE_PATH.exists() else ""
    report(
        exceptions=[
            {
                "type": result,
                "module": None,
                "value": f"{code} {status}",
                "frames": _dumped_frames(dump=dump),
            }
        ],
        mechanism="systemd",
        handled=False,
        message=None,
        thread=None,
        contexts={"exit": {"result": result, "code": code, "status": status, "faulthandler": dump}},
    )
    # Said, so the next start does not say it again.
    config.CRASH_TRACE_PATH.write_text("")


def _report_left() -> None:
    """Reports the dump the last run left in the crash trace, where nothing has since: faulthandler writes past the
    header only as a signal kills the process, and `report-exit` empties what it reports."""
    dump = config.CRASH_TRACE_PATH.read_text() if config.CRASH_TRACE_PATH.exists() else ""
    header, _, stacks = dump.partition("\n") if dump.startswith(TRACE_HEADER) else ("", "", dump)
    if not stacks.strip():
        return
    written_by = header.removeprefix(TRACE_HEADER) or "a release that names none"
    fatal = next((line for line in stacks.splitlines() if line.startswith(FATAL)), f"{FATAL}unknown")
    report(
        exceptions=[
            {
                "type": fatal.removeprefix(FATAL),
                "module": None,
                "value": f"{written_by} died on a signal, said on the next start",
                "frames": _dumped_frames(dump=stacks),
            }
        ],
        mechanism="faulthandler",
        handled=False,
        message=None,
        thread=None,
        contexts={"exit": {"written_by": written_by, "faulthandler": dump}},
    )


class _Logged(logging.Handler):
    """Reports each bug logged with its exception."""

    def __init__(self, context: Context) -> None:
        super().__init__(level=logging.ERROR)
        self._context = context

    def emit(self, record: logging.LogRecord) -> None:
        if record.exc_info is None or record.exc_info[1] is None:
            return
        try:
            _report(
                error=record.exc_info[1],
                mechanism="logging",
                handled=True,
                message=record.getMessage(),
                thread=record.threadName,
                contexts=self._context(),
            )
        except Exception:  # noqa: BLE001  a handler that raises would break the logging call it sits under
            self.handleError(record)


def _report(  # noqa: PLR0913, PLR0917  each is a separate thing a report says
    error: BaseException,
    mechanism: str,
    handled: bool,
    message: str | None,
    thread: str | None,
    contexts: dict[str, dict[str, object]],
) -> None:
    """Reports `error` where it is a bug: an `Exception`, and not a refusal. An interrupt or an exit is neither."""
    if not isinstance(error, Exception) or isinstance(error, REFUSALS):
        return
    report(
        exceptions=exceptions_of(error=error),
        mechanism=mechanism,
        handled=handled,
        message=message,
        thread=thread,
        contexts=contexts,
    )


def _dumped_frames(dump: str) -> list[dict[str, object]]:
    """The stack of the thread the signal struck, from faulthandler's dump, outermost first: the dump has it innermost
    first, under `Current thread`."""
    lines = dump.splitlines()
    start = next((at for at, line in enumerate(lines) if line.startswith("Current thread")), None)
    if start is None:
        return []
    frames = []
    for line in lines[start + 1 :]:
        if (dumped := DUMPED_FRAME.match(line)) is None:
            break
        frames.append(
            {"file": dumped["file"], "function": dumped["function"], "line": int(dumped["line"]), "module": None}
        )
    return frames[::-1]
