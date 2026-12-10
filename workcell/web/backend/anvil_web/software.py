"""What this machine runs and the newest on PyPI, the update between them, and remote support. `GET /system/software`,
`GET /system/software/beta`, `POST /system/software/update`, `/system/remote-support`, and `anvil-web update`, the
update's command line.

A beta is offered to a machine already running one, whose updates stay on them; any other asks for it, by checking for
the newest beta and updating to it, which is `anvil-web update --betas`.

Installed with `uv tool install anvil-web`, the update installs the newest with it again. Where `anvil-web setup` made
the web app a service, it is `anvil-web update` as root, which also sets the machine up again for what the new release
needs and restarts the service; a unit of its own runs it, so it outlives that restart, and the rule setup wrote lets
sudo start it without the user's password.
Installed any other way, into an environment of the user's own or from a checkout, the page says what to run instead.
On Windows, which deletes no file a running program holds, the web app exits and a reinstall outside its environment
installs the new release, then starts it again.
"""

import getpass
import importlib.metadata
import json
import logging
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.version import InvalidVersion, Version

from . import service
from .models import ApiError, BetaRelease, RemoteSupport, SoftwareStatus
from .service import PYTHON, SDK, SDK_VERSION, UV_TOOL, WEB, WEB_VERSION, how_to_update

PYPI_JSON = "https://pypi.org/pypi/{package}/json"
SUPPORT_UNIT = "anvil-remote-support.service"
# What the installed web app requires, read once: an update takes its metadata away while this process still runs.
WEB_REQUIREMENTS = importlib.metadata.requires(WEB) or []
# How often PyPI is asked for the newest releases, and how long one ask may take.
CHECK_INTERVAL_S = 900
CHECK_TIMEOUT_S = 10
COMMAND_TIMEOUT_S = 10
# The lines of the last update's output the page shows.
LOG_LINES = 20
# How long the web app keeps answering once a Windows update starts, so the page hears it did, before it exits for the
# reinstall that waits on it.
EXIT_DELAY_S = 0.5

logger = logging.getLogger(__name__)


def newest(versions: list[str], specifier: str = "", prereleases: bool = False) -> str | None:
    """The newest of `versions` within `specifier`, pre-releases only where `prereleases`; `None` for none."""
    allowed = SpecifierSet(specifier)
    found = []
    for text in versions:
        try:
            version = Version(text)
        except InvalidVersion:
            continue
        if (prereleases or not version.is_prerelease) and allowed.contains(version, prereleases=True):
            found.append(version)
    return str(max(found)) if found else None


def _released(package: str) -> list[str]:
    """Every version of `package` PyPI serves, the yanked left out."""
    with urllib.request.urlopen(PYPI_JSON.format(package=package), timeout=CHECK_TIMEOUT_S) as reply:  # noqa: S310
        releases = json.load(reply)["releases"]
    return [version for version, files in releases.items() if files and not all(file["yanked"] for file in files)]


def _sdk_range() -> str:
    """The `anvil-robotics` releases the installed web app runs on, as its metadata says: `>=2.0.1,<3`."""
    for line in WEB_REQUIREMENTS:
        requirement = Requirement(line)
        if requirement.name == SDK and requirement.marker is None:
            return str(requirement.specifier)
    return ""


def _newer(latest: str | None, sdk_latest: str | None) -> bool:
    """Whether either release is newer than the one installed."""
    return (latest is not None and Version(latest) > Version(WEB_VERSION)) or (
        sdk_latest is not None and Version(sdk_latest) > Version(SDK_VERSION)
    )


def newest_beta() -> BetaRelease:
    """The newest releases on PyPI, betas among them, asked now: what `anvil-web update --betas` would install."""
    try:
        latest = newest(versions=_released(package=WEB), prereleases=True)
        sdk_latest = newest(versions=_released(package=SDK), specifier=_sdk_range(), prereleases=True)
    except (OSError, ValueError, KeyError) as error:
        message = (
            f"could not ask PyPI for the newest releases: {error}; check the internet connection of the robot's "
            "computer and try again"
        )
        raise ApiError(status_code=502, code="pypi_unreachable", message=message) from error
    return BetaRelease(
        latest=latest, sdk_latest=sdk_latest, update_available=_newer(latest=latest, sdk_latest=sdk_latest)
    )


class Software:
    """Asks PyPI for the newest releases every 15 minutes, in a thread of its own, and runs the update when told to."""

    def __init__(self) -> None:
        self._latest: tuple[str | None, str | None] = (None, None)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        # An update this process runs itself, where the web app is no service: its output, and whether it runs.
        self._log: list[str] = []
        self._upgrading = threading.Event()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._check, name="software", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()

    def _check(self) -> None:
        # Whether the last ask was answered, so PyPI going away and coming back are each said once.
        answered: bool | None = None
        while not self._stop.is_set():
            # A machine on a beta stays on the betas, which carry it to the next final release either way.
            prereleases = Version(WEB_VERSION).is_prerelease
            try:
                self._latest = (
                    newest(versions=_released(package=WEB), prereleases=prereleases),
                    newest(versions=_released(package=SDK), specifier=_sdk_range(), prereleases=prereleases),
                )
                if answered is False:
                    logger.info("PyPI answers again; the newest anvil-web is %s", self._latest[0])
                answered = True
            except (OSError, ValueError, KeyError) as error:
                # Offline, or PyPI away: nothing to offer, which is not the operator's problem.
                if answered is not False:
                    logger.info(
                        "could not ask PyPI for the newest releases: %s; asking again every %d s, said once it answers",
                        error,
                        CHECK_INTERVAL_S,
                    )
                answered = False
                self._latest = (None, None)
            self._stop.wait(timeout=CHECK_INTERVAL_S)

    def updating(self) -> bool:
        """Whether an update is installing, by hand here or as its own unit, which ends in this process restarting."""
        return self._upgrading.is_set() or service.unit_active(unit=f"{service.UPDATE_UNIT}.service")

    def status(self) -> SoftwareStatus:
        latest, sdk_latest = self._latest
        return SoftwareStatus(
            installed=WEB_VERSION,
            sdk=SDK_VERSION,
            latest=latest,
            sdk_latest=sdk_latest,
            update_available=_newer(latest=latest, sdk_latest=sdk_latest),
            betas=Version(WEB_VERSION).is_prerelease,
            updating=self.updating(),
            command=None if UV_TOOL else how_to_update(),
            needs_password=service.running_as_service() and not service.allowed_without_password(),
            log=self._log[-LOG_LINES:] if self._log else _last_update_log(),
        )

    def update(self, password: str | None, betas: bool) -> None:
        """Starts the update, to the newest beta where `betas`: as a unit of its own through sudo where the web app is a
        service, which restarts it into the new release, refused as `password_required` where no rule of setup's lets
        sudo start it without `password`; on Windows `reinstall.py` once this process exits, which starts it again;
        otherwise `uv tool install` here, and then this process again, on the new release."""
        if not UV_TOOL:
            raise ApiError(status_code=409, code="not_a_tool", message=f"not installed with uv tool: {how_to_update()}")
        uv = service.uv(user=getpass.getuser())
        if uv is None:
            raise ApiError(status_code=409, code="no_uv", message=service.NO_UV)
        if service.running_as_service():
            service.sudo(
                args=service.update_as_unit(user=getpass.getuser(), betas=betas),
                password=password,
                doing="start the update",
            )
            return
        self._log = []
        self._upgrading.set()
        if sys.platform == "win32":
            service.reinstall_from_outside(uv=uv, version=None, betas=betas, restart=True)
            # A moment after answering, as a port change restarts, so the page hears the update started.
            threading.Timer(interval=EXIT_DELAY_S, function=os._exit, args=(0,)).start()
            return
        threading.Thread(target=self._upgrade_and_restart, args=(uv, betas), name="update", daemon=True).start()

    def _upgrade_and_restart(self, uv: str, betas: bool) -> None:
        process = subprocess.Popen(  # noqa: S603
            [uv, *service.tool_install(version=None, betas=betas)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        assert process.stdout is not None  # noqa: S101  piped above
        self._log.extend(line.rstrip() for line in process.stdout)
        if process.wait() != 0:
            # uv takes the old environment away before it builds the new one, so one that fails past resolving leaves
            # none: this release goes back in.
            restored = subprocess.run(  # noqa: S603
                [uv, *service.tool_install(version=WEB_VERSION, betas=False)],
                capture_output=True,
                text=True,
                check=False,
            )
            self._log.extend(line.rstrip() for line in (restored.stdout + restored.stderr).splitlines())
            back = f"uv tool install --force --python {PYTHON} {WEB}=={WEB_VERSION}"
            outcome = "this release is back" if restored.returncode == 0 else f"putting it back failed; `{back}` does"
            self._log.append(f"uv tool install {WEB} failed with {process.returncode}; {outcome}")
            self._upgrading.clear()
            return
        logger.info("upgraded with uv tool; starting again on the new release")
        # The same command again, now the upgraded one; the sim's server, on a pipe this closes, goes with this process.
        os.execv(sys.argv[0], sys.argv)  # noqa: S606


def _last_update_log() -> list[str]:
    """What the last update said: its unit's journal, where a service ran it, or on Windows the reinstall's log."""
    if sys.platform == "win32":
        try:
            return service.REINSTALL_LOG.read_text(encoding="utf-8").splitlines()[-LOG_LINES:]
        except OSError:
            return []
    return service.journal(unit=service.UPDATE_UNIT, lines=LOG_LINES)


def remote_support() -> RemoteSupport:
    """Whether remote support is installed on this machine, starts with it, and runs now."""
    if not Path("/etc/systemd/system", SUPPORT_UNIT).exists():
        return RemoteSupport(installed=False, enabled=False, active=False)
    return RemoteSupport(
        installed=True,
        enabled=service.unit_enabled(unit=SUPPORT_UNIT),
        active=service.unit_active(unit=SUPPORT_UNIT),
    )


def set_remote_support(enabled: bool, password: str | None) -> RemoteSupport:
    """Switches remote support on or off, now and at every boot, as root, given the user's password."""
    verb = "enable" if enabled else "disable"
    service.sudo(
        args=["/usr/bin/systemctl", verb, "--now", SUPPORT_UNIT], password=password, doing=f"{verb} remote support"
    )
    return remote_support()
