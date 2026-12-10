"""The web app as a systemd service, which `anvil-web setup` makes it on a Linux machine that drives Anvil's arms: the
machine set up first, with `anvil-robotics setup`, then what the page does as root allowed without a password, then the
service, running `anvil-web serve` from this installation as the user who drives the robot, at every boot;
`anvil-web undo-setup` takes all three off again. And `anvil-web update`, which
upgrades the installation and, where it is a service, sets the machine and the service up again from the new release,
putting the last one back when it does not come up.
"""

import getpass
import importlib.metadata
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from packaging.version import Version

from . import DIRECT_URL, config
from .models import ApiError
from .port import saved_port

UNIT = "anvil-web.service"
UNIT_FILE = Path("/etc/systemd/system") / UNIT
WEB = "anvil-web"
SDK = "anvil-robotics"
# This installation as this process loaded it, read once: an update replaces it on disk while this process still runs.
WEB_VERSION = importlib.metadata.version(WEB)
SDK_VERSION = importlib.metadata.version(SDK)
# Whether `uv tool install` made this installation, by the receipt it leaves in each environment it makes.
UV_TOOL = (Path(sys.prefix) / "uv-receipt.toml").is_file()
# The Python this installation runs on, which an update keeps: given none, uv takes the newest it finds, which our
# dependencies may have no wheels for yet.
PYTHON = f"{sys.version_info.major}.{sys.version_info.minor}"
# The SDK's control loop asks for SCHED_FIFO 80; the service's limit has to be at least that,
# or the loop runs at the default policy and says why.
RTPRIO = 80
# Where `uv`'s own installer puts it, under its user's home, which a service's PATH does not hold.
UV_INSTALLED = Path(".local") / "bin" / "uv"
NO_UV = f"no uv on the PATH or at ~/{UV_INSTALLED}: install it from https://docs.astral.sh/uv/"
# The unit the page's update runs in where the web app is a service, which outlives that service's restart.
UPDATE_UNIT = "anvil-update"
# What the Windows reinstall says it did, which the web app it starts again shows: there is no service's journal there.
REINSTALL_LOG = Path.home() / ".anvil" / "update.log"
# Windows' DETACHED_PROCESS and CREATE_NEW_PROCESS_GROUP: a reinstall that outlives the web app and its console.
DETACHED = 0x0000_0008 | 0x0000_0200
# How long a restarted service gets to answer before the release it runs is taken for broken.
ANSWER_TIMEOUT_S = 60
COMMAND_TIMEOUT_S = 10
# Each script under helpers/ does one thing that takes root. Setup installs a root-owned copy of each and writes the
# rules that let the robot's user run those copies, and start the update, through sudo without a password: never the
# helpers in the package, which the user can write. A machine never set up has neither, and the page asks for the
# password there.
HELPERS = Path(__file__).resolve().with_name("helpers")
HELPERS_INSTALLED = Path("/usr/local/sbin")
SUDOERS = Path("/etc/sudoers.d/anvil-web")


def how_to_update() -> str:
    """What updates a web app installed some other way than `uv tool`: pip in its environment, or git in a checkout."""
    if DIRECT_URL is not None and json.loads(DIRECT_URL).get("dir_info", {}).get("editable"):
        return "git pull, then uv sync, in the checkout it runs from"
    return f"{Path(sys.executable)} -m pip install --upgrade {WEB}"


def set_up() -> bool:
    """Whether `anvil-web setup` set this machine up, and `undo-setup` has not taken it off since: by the service's
    unit, which setup writes. An update of such a machine ends in the new release's setup, which brings to it
    whatever that release newly needs of the machine; an update of any other touches nothing but the installation."""
    return UNIT_FILE.exists()


def running_as_service() -> bool:
    """Whether systemd runs this process as the service `anvil-web setup` wrote: by the cgroup it runs in, which a
    process anything else started is never in, as one under another unit inherits its `INVOCATION_ID`."""
    return set_up() and Path("/proc/self/cgroup").read_text().rstrip().endswith(f"/{UNIT}")


def uv(user: str) -> str | None:
    """The `uv` `user`'s installation upgrades with: the PATH's, else uv's installer's in their home, whoever asks, root
    among them; `None` where neither is."""
    installed = Path(f"~{user}").expanduser() / UV_INSTALLED
    return shutil.which("uv") or (str(installed) if installed.is_file() else None)


def update_as_unit(user: str, betas: bool) -> list[str]:
    """What starts `anvil-web update` for `user` in a unit of its own, for `sudo`: the page's update where the web app
    is a service. Setup's rule names exactly this, with and without `betas`, so sudo runs it without a password and
    nothing else by it."""
    return [
        "/usr/bin/systemd-run",
        f"--unit={UPDATE_UNIT}",
        "--collect",
        "--quiet",
        # A unit starts with systemd's environment, not sudo's, so it is told this itself.
        "--setenv=PYTHONDONTWRITEBYTECODE=1",
        str(Path(sys.executable).with_name(WEB)),
        "update",
        "--user",
        user,
        *(["--betas"] if betas else []),
    ]


def _systemctl(*args: str) -> str:
    systemctl = shutil.which("systemctl")
    if systemctl is None:
        return ""
    done = subprocess.run(  # noqa: S603
        [systemctl, *args], capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, check=False
    )
    return done.stdout.strip()


def unit_active(unit: str) -> bool:
    # Listed rather than asked for by name: asking after a unit that is not loaded, as the update's is between runs,
    # has systemd look for its file and say in the journal, under the unit, that there is none.
    listed = _systemctl("list-units", "--all", "--plain", "--no-legend", unit).split()
    return len(listed) > 2 and listed[2] in {"active", "activating"}  # noqa: PLR2004  UNIT LOAD ACTIVE


def unit_enabled(unit: str) -> bool:
    return _systemctl("is-enabled", unit) == "enabled"


def journal(unit: str, lines: int) -> list[str]:
    """The last `lines` lines `unit` wrote in its last run; none for a user outside adm and systemd-journal."""
    journalctl = shutil.which("journalctl")
    if journalctl is None:
        return []
    done = subprocess.run(  # noqa: S603
        [journalctl, f"_SYSTEMD_UNIT={unit}.service", "--lines", str(lines), "--output", "json"],
        capture_output=True,
        text=True,
        timeout=COMMAND_TIMEOUT_S,
        check=False,
    )
    entries = []
    for line in done.stdout.splitlines():
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    if not entries:
        return []
    last = entries[-1].get("_SYSTEMD_INVOCATION_ID")
    said = [entry["MESSAGE"] for entry in entries if entry.get("_SYSTEMD_INVOCATION_ID") == last]
    # A line that is not UTF-8 comes as its bytes.
    return [bytes(message).decode(errors="replace") if isinstance(message, list) else message for message in said][
        -lines:
    ]


def tool_install(version: str | None, betas: bool) -> list[str]:
    """The `uv` arguments that install `version` of the web app, or the newest, a beta among them where `betas`.

    An install rather than `uv tool upgrade`, which keeps the version an earlier install pinned: a box rolled back or
    pushed to would never update again. Pre-releases are allowed on a machine running one, so a box on the beta stream
    gets the next beta rather than being moved back to the last final release, and with a pre-release asked for. On the
    Python this one runs on, since `--force` forgets the one the receipt names.
    """
    beta = ["--prerelease", "allow"] if betas or Version(version or WEB_VERSION).is_prerelease else []
    return ["tool", "install", "--force", "--python", PYTHON, *beta, WEB if version is None else f"{WEB}=={version}"]


def reinstall_from_outside(uv: str, version: str | None, betas: bool, restart: bool) -> None:
    """Starts `reinstall.py`, which installs `version`, or the newest, a beta among them where `betas`, with `uv tool`
    once this process exits: Windows deletes no file a running program holds, and this environment's interpreter holds
    them all, so it runs from the one this environment was made from. Where `restart`, it starts the web app again with
    this process's arguments, from a console of its own; otherwise it says what it did in this one."""
    plan = {
        "pid": os.getpid(),
        "env": sys.prefix,
        "log": str(REINSTALL_LOG),
        "version": WEB_VERSION,
        "install": [uv, *tool_install(version=version, betas=betas)],
        "restore": [uv, *tool_install(version=WEB_VERSION, betas=False)],
        "manual": f"uv tool install --force --python {PYTHON} {WEB}",
        "restart": [str(Path(sys.executable).with_name(f"{WEB}.exe")), *sys.argv[1:]] if restart else None,
    }
    script = Path(__file__).with_name("reinstall.py")
    subprocess.Popen(  # noqa: S603  the interpreter this environment was made from, on this package's own script
        [str(Path(sys.base_prefix) / "python.exe"), "-I", str(script), json.dumps(plan)],
        creationflags=DETACHED if restart else 0,
    )


def free(host: str, port: int) -> bool:
    """Whether nothing on this machine listens on `port` at `host`, so the web app can."""
    with socket.socket() as probe:
        # As uvicorn binds, so connections a stopped web app left waiting out TCP's close do not count as a listener.
        if sys.platform != "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def held_links() -> list[str]:
    """Each CAN link some process holds right now, with what holds it: the bus lock damiao-bus takes, so a recipe
    outside the web app counts."""
    import fcntl  # noqa: PLC0415  Unix's alone, and only Linux reaches here

    held = []
    for lock in sorted(Path("/run/lock").glob("anvil-can-*.lock")):
        # Read-only: fs.protected_regular refuses root an O_CREAT open of another user's file in /run/lock.
        with lock.open() as opened:
            try:
                fcntl.flock(opened, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                held.append(f"{lock.name.removeprefix('anvil-can-').removesuffix('.lock')}: {opened.read().strip()}")
    return held


# What the user's Python runs under as root: writing no bytecode, which root would own in their environment, so the user
# could never replace or remove it, `uv tool install --force` on an update among them.
AS_ROOT_ENV = ["/usr/bin/env", "PYTHONDONTWRITEBYTECODE=1"]


def sudo(args: list[str], password: str | None, doing: str, timeout_s: float = COMMAND_TIMEOUT_S) -> None:
    """Runs `args` as root through sudo, `password` the user's; refused with the reason when sudo or the command is.
    With no password sudo is never left waiting for one: it runs what a sudoers rule lets the user run without, as
    `anvil-web setup` writes them, and refuses the rest as `password_required`."""
    found = shutil.which("sudo")
    if found is None:
        raise ApiError(status_code=409, code="no_sudo", message=f"the robot's computer has no sudo to {doing} with")
    given = ["--non-interactive"] if password is None else ["--stdin", "--prompt="]
    done = subprocess.run(  # noqa: S603
        [found, *given, "--", *args],
        input=None if password is None else f"{password}\n",
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if done.returncode == 0:
        return
    said = done.stderr.strip() or done.stdout.strip()
    if password is None and "password" in said:
        message = f"this needs {getpass.getuser()}'s password, to {doing} as root"
        raise ApiError(status_code=403, code="password_required", message=message)
    if "incorrect password" in said or "try again" in said:
        message = f"sudo refused the password for {getpass.getuser()}, so this did not {doing}"
        raise ApiError(status_code=403, code="wrong_password", message=message)
    raise ApiError(status_code=500, code="command_failed", message=f"could not {doing}: {said}")


def helper(name: str) -> list[str]:
    """What runs the helper `name`, for `sudo`: the root-owned copy setup installed, which the user runs without a
    password, or on a machine never set up the package's own, which takes one."""
    installed = HELPERS_INSTALLED / name
    return [str(installed)] if installed.is_file() else ["bash", str(HELPERS / name)]


def allowed_without_password() -> bool:
    """Whether setup let the robot's user run the helpers and the page's update without a password: by the installed
    copies of the helpers, which setup writes together with the rule, and which the user can see where the rule is
    root's alone."""
    return all((HELPERS_INSTALLED / packaged.name).is_file() for packaged in HELPERS.iterdir())


def _sudoers_command(args: list[str]) -> str:
    """`args` as a sudoers rule names a command run with exactly these arguments."""
    return " ".join(re.sub(r"([\\,:=])", r"\\\1", arg) for arg in args)


def sudoers(user: str) -> str:
    """The rules that let `user` run as root without a password each helper's installed copy, with no argument, and the
    page's update."""
    commands = [
        *(f'{HELPERS_INSTALLED / packaged.name} ""' for packaged in sorted(HELPERS.iterdir())),
        *(_sudoers_command(args=update_as_unit(user=user, betas=betas)) for betas in (False, True)),
    ]
    return "".join(f"{user} ALL=(root) NOPASSWD: {command}\n" for command in commands)


def _allow_without_password(user: str) -> None:
    """Installs a root-owned copy of each helper and writes `sudoers` for `user`."""
    for packaged in sorted(HELPERS.iterdir()):
        installed = HELPERS_INSTALLED / packaged.name
        print(f"installing {installed}, which {user} may run as root without a password")  # noqa: T201
        subprocess.run(  # noqa: S603
            ["install", "-D", "--owner=root", "--group=root", "--mode=0755", str(packaged), str(installed)],  # noqa: S607
            check=True,
        )
    print(f"letting {user} run them, and update the web app from the page, without a password, in {SUDOERS}")  # noqa: T201
    with tempfile.NamedTemporaryFile(mode="w") as draft:
        draft.write(sudoers(user=user))
        draft.flush()
        # Checked before it goes in: a malformed drop-in breaks sudo for everything.
        subprocess.run(["visudo", "--check", "--quiet", f"--file={draft.name}"], check=True)  # noqa: S603, S607
        subprocess.run(["install", "-D", "--mode=0440", draft.name, str(SUDOERS)], check=True)  # noqa: S603, S607


def _as_root(argv: list[str]) -> None:
    """Runs this command again as root through sudo, which asks for the password, unless it already is root."""
    if os.geteuid() != 0:
        os.execvp("sudo", ["sudo", *AS_ROOT_ENV, sys.executable, "-m", "anvil_web", *argv])  # noqa: S606, S607


def _unit(user: str, home: str) -> str:
    executable = Path(sys.executable).with_name(WEB)
    return f"""# Written by `anvil-web setup`: the web app, served on the LAN from {executable.parent.parent}.
# It holds no hardware until the robot is brought up from the page.
[Unit]
Description=anvil web app
After=network-online.target
Wants=network-online.target

[Service]
User={user}
WorkingDirectory={home}
# The port is the one saved in Settings, which the page restarts this onto.
ExecStart={executable} serve --host {config.EVERY_INTERFACE}
# Reports to Sentry a stop the backend could not say why of itself: a signal, the watchdog, the out-of-memory killer.
ExecStopPost={executable} report-exit
LimitRTPRIO={RTPRIO}
# Started once it serves, and restarted once it stops answering for a minute, as the backend says.
Type=notify
WatchdogSec=60
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
"""


def _answers(port: int) -> bool:
    """Whether the service serves the API on `port`, given up to `ANSWER_TIMEOUT_S`."""
    url = f"http://127.0.0.1:{port}/api/v1/system"
    deadline_s = time.monotonic() + ANSWER_TIMEOUT_S
    while time.monotonic() < deadline_s:
        try:
            with urllib.request.urlopen(url, timeout=COMMAND_TIMEOUT_S):
                return True
        except OSError:
            time.sleep(1)
    return False


def setup(user: str, force: bool) -> None:
    """`anvil-web setup`: `anvil-robotics setup` for `user`, the root helpers they may run without a password, then
    the service, restarted onto this installation."""
    if sys.platform != "linux":
        sys.exit("setup makes the web app a systemd service on Linux; here, run `anvil-web serve`")
    _as_root(argv=["setup", "--user", user, *(["--force"] if force else [])])
    # A restart drops whatever the web app is driving, so it waits for an idle robot unless told otherwise.
    if (busy := held_links()) and not force:
        sys.exit(
            "a robot is up, so the web app cannot restart; nothing was set up. Held CAN interfaces:\n  "
            + "\n  ".join(busy)
            + "\nbring the robot down and run this again, or pass --force"
        )
    done = subprocess.run([sys.executable, "-m", "anvil", "setup", "--user", user], check=False)  # noqa: S603
    if done.returncode != 0:
        sys.exit(done.returncode)
    _allow_without_password(user=user)
    home = Path(f"~{user}").expanduser()
    print(f"writing the web app's service, {UNIT_FILE}, to run {Path(sys.executable).with_name(WEB)} as {user}")  # noqa: T201
    UNIT_FILE.write_text(_unit(user=user, home=home))
    _systemctl("daemon-reload")
    _systemctl("enable", "--quiet", UNIT)
    # Restarted rather than only started, so an update serves the release it just installed. The unit is Type=notify,
    # so the restart returns once the backend says it serves, or fails.
    _systemctl("restart", UNIT)
    port = saved_port(home=home)
    if not _answers(port=port):
        sys.exit(f"the web app did not come up on port {port}; journalctl --unit {UNIT} says why")
    print(f"✓ the web app runs as {UNIT}: open http://{os.uname().nodename}:{port}")  # noqa: T201


def undo_setup(user: str, force: bool) -> None:
    """`anvil-web undo-setup`: the service stopped and removed, with the root helpers and their rule, then
    `anvil-robotics undo-setup` for `user`.

    Leaves this installation, which `anvil-web serve` still runs, and the saved workcell and preferences.
    """
    if sys.platform != "linux":
        sys.exit("undo-setup takes off what setup did to a Linux machine; on this one, setup changed nothing to undo")
    _as_root(argv=["undo-setup", "--user", user, *(["--force"] if force else [])])
    # Stopping the service drops whatever the web app is driving, so it waits for an idle robot unless told otherwise.
    if (busy := held_links()) and not force:
        sys.exit(
            "a robot is up, so the web app cannot stop; nothing was undone. Held CAN interfaces:\n  "
            + "\n  ".join(busy)
            + "\nbring the robot down and run this again, or pass --force"
        )
    drop_ins = UNIT_FILE.with_name(f"{UNIT}.d")
    if UNIT_FILE.exists() or drop_ins.exists():
        print(f"stopping the web app's service and removing {UNIT_FILE}")  # noqa: T201
        _systemctl("disable", "--now", "--quiet", UNIT)
        UNIT_FILE.unlink(missing_ok=True)
        # `systemctl edit`'s drop-ins outlive the unit, and would change the one the next setup writes.
        shutil.rmtree(drop_ins, ignore_errors=True)
        _systemctl("daemon-reload")
    print(f"removing {SUDOERS} and the root helpers it names")  # noqa: T201
    for written in (SUDOERS, *(HELPERS_INSTALLED / packaged.name for packaged in HELPERS.iterdir())):
        written.unlink(missing_ok=True)
    done = subprocess.run([sys.executable, "-m", "anvil", "undo-setup", "--user", user], check=False)  # noqa: S603
    if done.returncode != 0:
        sys.exit(done.returncode)
    print(f"✓ setup undone; {WEB} stays installed: `anvil-web serve` runs it, `uv tool uninstall {WEB}` removes it")  # noqa: T201


def update(version: str | None, user: str, uv_path: str, force: bool, betas: bool) -> None:
    """`anvil-web update`: the newest release, a beta among them where `betas`, or `version`, with `uv tool`.

    Where the web app is a service, as root: the machine and the service set up again from the new release, and the last
    one put back when it does not answer.
    """
    if not UV_TOOL:
        sys.exit(f"this web app was not installed with uv tool: {how_to_update()}")
    if sys.platform == "win32":
        reinstall_from_outside(uv=uv_path, version=version, betas=betas, restart=False)
        print(f"installing {WEB} once this exits, and once the web app has stopped too; start it again after")  # noqa: T201
        return
    _update_here(version=version, user=user, uv_path=uv_path, force=force, betas=betas)


def _update_here(version: str | None, user: str, uv_path: str, force: bool, betas: bool) -> None:
    """`update` with `uv tool` from this process, which a Unix machine lets replace the files it runs from."""
    as_service = set_up()
    if as_service:
        _as_root(
            argv=[
                "update",
                "--user",
                user,
                "--uv",
                uv_path,
                *(["--version", version] if version else []),
                *(["--force"] if force else []),
                *(["--betas"] if betas else []),
            ]
        )
        if (busy := held_links()) and not force:
            sys.exit(
                "a robot is up, so the web app cannot restart; nothing was updated. Held CAN interfaces:\n  "
                + "\n  ".join(busy)
                + "\nbring the robot down and run this again, or pass --force"
            )

    def install(wanted: str | None) -> int:
        args = tool_install(version=wanted, betas=betas)
        # The installation stays its user's: as root, uv runs as them, in their home.
        runner = ["sudo", "--user", user, "--set-home"] if os.geteuid() == 0 else []
        return subprocess.run([*runner, uv_path, *args], check=False).returncode  # noqa: S603

    if install(wanted=version) != 0:
        # uv takes the old environment away before it builds the new one, so one that fails past resolving leaves none.
        if install(wanted=WEB_VERSION) != 0:
            sys.exit(
                f"uv could not install {WEB} {version or 'from PyPI'}, nor put {WEB_VERSION} back: "
                f"`uv tool install --force --python {PYTHON} {WEB}=={WEB_VERSION}` once the network or disk is back"
            )
        sys.exit(f"uv could not install {WEB} {version or 'from PyPI'}; {WEB_VERSION} is back")
    if not as_service:
        print(f"✓ {WEB} is up to date; start it again to run the new release")  # noqa: T201
        return
    # The new release's own setup, in a process of its own: this one runs the old release's code.
    executable = str(Path(sys.executable).with_name(WEB))
    if subprocess.run([executable, "setup", "--user", user, "--force"], check=False).returncode == 0:  # noqa: S603
        return
    print(f"✗ the new release did not come up; putting {WEB_VERSION} back")  # noqa: T201
    if install(wanted=WEB_VERSION) == 0:
        subprocess.run([executable, "setup", "--user", user, "--force"], check=False)  # noqa: S603
    sys.exit(1)
