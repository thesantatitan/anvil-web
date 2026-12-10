"""What the stack needs from this computer that a Python package cannot install, and the page setting it up: adb and,
on Linux, the headset's USB rule for a Quest; ffmpeg for compression. `GET /system/setup`, `POST /system/setup/<what>`,
which run `anvil-robotics setup-quest` or `setup-ffmpeg`: through sudo, given the user's password, on Linux; as the user
on macOS, where Homebrew installs both, and on Windows, where winget does. And the PCIe CAN card brought back from off
the bus, `POST /system/can-card/recover`, which runs `anvil-can-card-recover` through sudo, with no password on a
computer `anvil-web setup` set up, and a dead USB controller brought back on a computer not set up to do that without a
password, which runs the SDK's own copy of `anvil-usb-controller-rebind` through sudo.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import anvil.camera

from .models import ApiError, HostSetup
from .service import AS_ROOT_ENV, held_links, helper, sudo

# What quest.sh writes, beside adb, for adb to open the headset on Linux; macOS needs none.
QUEST_RULE = Path("/etc/udev/rules.d/99-meta-quest.rules")
# apt or Homebrew fetching and installing a package, which takes minutes on a slow link.
SETUP_TIMEOUT_S = 900
# What Recover runs as root, of `service.HELPERS`.
RECOVER_CAN_CARD = "anvil-can-card-recover"
# Up to a minute for the suspend to start and end, then up to anvil-can.service's 30 s for the card's channels to
# appear; the sleep itself is not counted, this process being suspended through it.
RECOVER_TIMEOUT_S = 120
# Twice what the rebind helper gives a controller to register its buses.
REBIND_USB_TIMEOUT_S = 10
# Where winget links what it installs from an archive, adb and ffmpeg among them, on Windows: the user's PATH gains it
# at the first such install, which this process, started before, never sees.
WINGET_LINKS = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Links"


def status() -> HostSetup:
    linux = sys.platform == "linux"
    return HostSetup(
        quest=shutil.which("adb") is not None and (not linux or QUEST_RULE.exists()),
        ffmpeg=shutil.which("ffmpeg") is not None,
        needs_password=linux,
    )


def set_up(what: str, password: str | None) -> HostSetup:
    """Runs `anvil-robotics setup-<what>`; refused with what it said when it fails."""
    command = [sys.executable, "-m", "anvil", f"setup-{what}"]
    if sys.platform == "linux":
        doing = f"set the robot's computer up for {what}"
        sudo(args=[*AS_ROOT_ENV, *command], password=password, doing=doing, timeout_s=SETUP_TIMEOUT_S)
        return status()
    done = subprocess.run(  # noqa: S603
        command, capture_output=True, text=True, timeout=SETUP_TIMEOUT_S, check=False
    )
    if done.returncode != 0:
        said = (done.stdout + done.stderr).strip().splitlines()[-3:]
        raise ApiError(status_code=500, code="command_failed", message=f"could not set up {what}: {' '.join(said)}")
    if sys.platform == "win32" and str(WINGET_LINKS) not in os.environ["PATH"].split(os.pathsep):
        os.environ["PATH"] += os.pathsep + str(WINGET_LINKS)
    return status()


def recover_can_card(password: str | None) -> None:
    """Runs `anvil-can-card-recover` as root, which suspends the machine to RAM to cut the CAN card's power: without
    a password on a machine `anvil-web setup` set up, and refused as `password_required` without one on any other.
    Refused while a process outside the web app holds a CAN link, which the suspend would freeze and the card's removal
    cut off, and with what the command said when it fails."""
    if busy := held_links():
        message = f"a process holds the CAN interfaces, so the card was not recovered: {'; '.join(busy)}; stop it first"
        raise ApiError(status_code=409, code="links_held", message=message)
    sudo(
        args=helper(name=RECOVER_CAN_CARD),
        password=password,
        doing="recover the CAN card",
        timeout_s=RECOVER_TIMEOUT_S,
    )


def rebind_usb_controller(pci: str, password: str | None) -> None:
    """Runs the `anvil-usb-controller-rebind` the SDK carries on the USB controller at `pci` as root, which binds it to
    its driver again, on a computer with no rule that lets the user run the installed one; refused with what it said
    when it fails. Whether the controller has died is the caller's to judge first: the helper rebinds any with nothing
    on it."""
    sudo(
        args=["bash", str(anvil.camera.usb_controller_rebind_helper()), pci],
        password=password,
        doing="bring the USB controller back",
        timeout_s=REBIND_USB_TIMEOUT_S,
    )
