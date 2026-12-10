"""What Anvil support asks of a machine, in one file a customer sends: `GET /system/diagnostics` and `anvil-web
diagnostics`. The web app's journal and its last lines, the kernel's over the last days whatever the boots between, the
anvil journal's last days, the CAN links, the USB devices and cameras, the box's check where it has one, the versions
and the saved workcell and preferences, none of which hold a secret. What a machine lacks, a command or a file, is said
in the bundle rather than failing it.
"""

import io
import os
import platform
import shutil
import socket
import subprocess
import tarfile
import time
from datetime import UTC, datetime
from pathlib import Path

from . import service
from .config import PREFERENCES_PATH, WORKCELL_PATH
from .models import LogLine

# How far back the bundle reaches: a problem is reported a day or two after it happened, often several reboots on.
DAYS = 3
# Each file of the bundle a command writes, and the command; the box's own check only where provisioning installed it.
# The kernel's lines by their transport, since `--dmesg` reads the running boot alone.
COMMANDS = {
    "journal-anvil-web.txt": ["journalctl", "--unit", "anvil-web", "--lines", "5000", "--no-pager"],
    "journal-anvil-web-previous-boot.txt": ["journalctl", "--unit", "anvil-web", "--boot", "-1", "--no-pager"],
    "kernel.txt": ["journalctl", "_TRANSPORT=kernel", "--since", f"-{DAYS}d", "--lines", "20000", "--no-pager"],
    "can.txt": ["ip", "-details", "-statistics", "link", "show", "type", "can"],
    "usb.txt": ["lsusb", "-t"],
    "cameras.txt": ["v4l2-ctl", "--list-devices"],
    "check.txt": ["/usr/local/sbin/anvil-check"],
}
# Files copied as they are, under the bundle's name for each.
FILES = {
    "device.json": Path("/etc/anvil/device.json"),
    "image.txt": Path("/etc/anvil/image"),
    "kernel-choice.txt": Path("/etc/anvil/kernel"),
    "os-release.txt": Path("/etc/os-release"),
    "workcell.json": WORKCELL_PATH,
    "web.json": PREFERENCES_PATH,
}
# The anvil journal's file per UTC day, written by `core/telemetry`, whose `journal_dir` this follows: a past day is
# `.jsonl.zst`, today `.jsonl`.
JOURNAL_DAY = "*.jsonl*"
# How long any one command may take; the check waits on the web app, which answers alongside this.
COMMAND_TIMEOUT_S = 90


def bundle(recent: list[LogLine] | None) -> tuple[str, bytes]:
    """The bundle's file name and its bytes, a `.tar.gz`. `recent` is the web app's own last log lines, where this runs
    inside it; the command line has none to give."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    name = f"anvil-diagnostics-{socket.gethostname()}-{stamp}"
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        _add(archive=archive, name=f"{name}/versions.txt", text=_versions())
        if recent is not None:
            text = "".join(f"{line.at.isoformat()} {line.level} {line.logger}: {line.message}\n" for line in recent)
            _add(archive=archive, name=f"{name}/web-app-recent.txt", text=text)
        for file_name, command in COMMANDS.items():
            _add(archive=archive, name=f"{name}/{file_name}", text=_run(command=command))
        for file_name, path in FILES.items():
            try:
                text = path.read_text(errors="replace")
            except OSError as error:
                text = f"not read: {path}: {error.strerror}\n"
            _add(archive=archive, name=f"{name}/{file_name}", text=text)
        days = sorted(journal_dir().glob(JOURNAL_DAY))
        for day in days[-DAYS:]:
            archive.add(name=day, arcname=f"{name}/anvil-journal/{day.name}")
        kept = "".join(f"{day.name} {day.stat().st_size} bytes\n" for day in days[-DAYS:])
        left = f"left out: {len(days) - DAYS} earlier day(s)\n" if len(days) > DAYS else ""
        none = f"no anvil journal in {journal_dir()}\n" if not days else ""
        _add(archive=archive, name=f"{name}/anvil-journal.txt", text=kept + left + none)
    return f"{name}.tar.gz", buffer.getvalue()


def journal_dir() -> Path:
    """Where the SDK's libraries keep the anvil journal for the user this runs as."""
    state_home = Path(os.environ.get("XDG_STATE_HOME", ""))
    return (state_home if state_home.is_absolute() else Path.home() / ".local/state") / "anvil/journal"


def _versions() -> str:
    return (
        f"anvil-web {service.WEB_VERSION}\n"
        f"anvil-robotics {service.SDK_VERSION}\n"
        f"Python {platform.python_version()}\n"
        f"{platform.platform()}\n"
        f"{socket.gethostname()}\n"
    )


def _run(command: list[str]) -> str:
    """What `command` printed, out and err together, or why it did not run."""
    if shutil.which(command[0]) is None:
        return f"not run: no {command[0]} on this machine\n"
    try:
        done = subprocess.run(  # noqa: S603  a fixed command, no shell
            command, capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return f"not finished: {' '.join(command)} ran past {COMMAND_TIMEOUT_S} s\n"
    return f"$ {' '.join(command)}\n{done.stdout}{done.stderr}(exit {done.returncode})\n"


def _add(archive: tarfile.TarFile, name: str, text: str) -> None:
    data = text.encode()
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mtime = int(time.time())
    archive.addfile(tarinfo=info, fileobj=io.BytesIO(data))
