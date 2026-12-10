"""Reinstalls the web app on Windows from outside the environment it replaces, which Windows will not let `uv tool
install` delete while any program runs from it: the web app, the sim's server and the telemetry publisher all do.

Run by the interpreter that environment was made from, with only the standard library, as
`python -I reinstall.py <json>`: it waits for every program started from the environment to exit, stopping the
publisher, which the next library to load starts again; installs; puts the release that ran back where that fails; then
starts the web app again where it was asked to. What it did goes to the log the restarted web app shows, and to the
console where one is attached.
"""

import ctypes
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

# How long the web app and the sim's server get to exit once asked to, before the reinstall gives up on them.
EXIT_TIMEOUT_S = 60
POLL_S = 0.5
# A program started from the environment that ends at once when told to and starts again on its own.
PUBLISHER = "telemetry-publisher.exe"
# Windows' SYNCHRONIZE access right, all waiting on a process needs, and INFINITE.
SYNCHRONIZE = 0x0010_0000
INFINITE = 0xFFFF_FFFF
# A console of its own for the restarted web app, since the one it was started in is the old one's; and none for what
# this runs meanwhile, which would each open a window on a desktop where this has no console.
CREATE_NEW_CONSOLE = 0x0000_0010
CREATE_NO_WINDOW = 0x0800_0000


def main(plan: dict) -> None:
    log = Path(plan["log"])
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text("", encoding="utf-8")

    def say(line: str) -> None:
        print(line, flush=True)  # noqa: T201  the console's, where one is attached
        with log.open("a", encoding="utf-8") as appended:
            appended.write(line + "\n")

    _wait_for(pid=plan["pid"])
    still = _running_from(env=Path(plan["env"]))
    deadline = time.monotonic() + EXIT_TIMEOUT_S
    while still and time.monotonic() < deadline:
        for pid, name in still:
            if name.lower() == PUBLISHER:
                subprocess.run(  # noqa: S603
                    ["taskkill", "/F", "/PID", str(pid)],  # noqa: S607  Windows' own
                    capture_output=True,
                    check=False,
                    creationflags=CREATE_NO_WINDOW,
                )
        time.sleep(POLL_S)
        still = _running_from(env=Path(plan["env"]))
    if still:
        names = ", ".join(sorted({name for _, name in still}))
        say(
            f"the web app, or another program on its Python, still runs from {plan['env']} ({names}), so nothing was "
            f"installed; stop it and run `{plan['manual']}`"
        )
        return
    if _run(command=plan["install"], say=say) != 0:
        if _run(command=plan["restore"], say=say) != 0:
            say(f"installing failed, and putting {plan['version']} back failed too; `{plan['manual']}` does")
            return
        say(f"installing failed; {plan['version']} is back")
    if plan["restart"]:
        subprocess.Popen(plan["restart"], creationflags=CREATE_NEW_CONSOLE)  # noqa: S603
        say("started the web app again")


def _wait_for(pid: int) -> None:
    """Returns once process `pid` has exited, at once where it already has."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)  # noqa: FBT003  a C call's positional flag
    if not handle:
        return
    kernel32.WaitForSingleObject(ctypes.c_void_p(handle), INFINITE)
    kernel32.CloseHandle(ctypes.c_void_p(handle))


def _running_from(env: Path) -> list[tuple[int, str]]:
    """Each program running from a file under `env`, by process ID and name. A uv environment's `python.exe` is a
    launcher that waits on the interpreter it starts, so this also counts the interpreters that hold its libraries."""
    under = (str(env) + "\\").replace("'", "''")
    query = (
        "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith("
        f"'{under}', [StringComparison]::OrdinalIgnoreCase) }} | ForEach-Object {{ \"$($_.ProcessId) $($_.Name)\" }}"
    )
    listed = subprocess.run(  # noqa: S603
        ["powershell", "-NoProfile", "-Command", query],  # noqa: S607  Windows' own
        capture_output=True,
        text=True,
        check=False,
        creationflags=CREATE_NO_WINDOW,
    )
    running = []
    for line in listed.stdout.splitlines():
        pid, _, name = line.strip().partition(" ")
        if pid.isdigit():
            running.append((int(pid), name))
    return running


def _run(command: list[str], say: Callable[[str], None]) -> int:
    """Runs `command`, saying each line it writes, and returns its exit code."""
    process = subprocess.Popen(  # noqa: S603
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, creationflags=CREATE_NO_WINDOW
    )
    assert process.stdout is not None  # noqa: S101  piped above
    for line in process.stdout:
        say(line.rstrip())
    return process.wait()


if __name__ == "__main__":
    main(plan=json.loads(sys.argv[1]))
