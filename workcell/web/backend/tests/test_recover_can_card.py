"""`anvil-can-card-recover` run against a sysfs tree, a systemctl and a kernel of the test's own: what it takes off the
bus, and what it says, when the machine sleeps and when a driver will not let it."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from anvil_web import host, network, service

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the script drives Linux's sysfs and systemd")

CARD = "0000:09:00.0"
GPU = "0000:01:00.0"
# What logind's suspend does, as far as the script can tell: the units it wants before it, then the kernel. `pre_fails`
# fails NVIDIA's unit, and with it every unit that requires it; `kernel` says whether the kernel sleeps or a driver
# refuses. A device whose `remove` was written is off the bus until a sleep cuts its power and the rescan finds it.
SYSTEMCTL = """\
#!/usr/bin/env bash
set -euo pipefail
fake="${FAKE}"
echo "$*" >> "${fake}/calls"
read_or_zero() { cat "${fake}/$1" 2>/dev/null || echo 0; }
case "$1" in
    show)
        case "$2:$4" in
            --property=Wants:systemd-suspend.service) cat "${fake}/wants" ;;
            --property=After:systemd-suspend.service) cat "${fake}/after" ;;
            --property=InactiveEnterTimestampMonotonic:*) read_or_zero ended ;;
            --property=ExecMainExitTimestampMonotonic:*) read_or_zero off_ended ;;
            --property=ExecMainStatus:*) read_or_zero off_status ;;
            --property=LoadState:*) echo loaded ;;
        esac ;;
    is-failed) [ -f "${fake}/failed-$3" ] ;;
    suspend)
        units="${FAKE_UNITS}"
        cp "${units}/anvil-can-card-off.service" "${fake}/off-unit"
        if [ -f "${fake}/pre_fails" ]; then
            touch "${fake}/failed-nvidia-suspend.service"
        elif [ -L "${units}/systemd-suspend.service.wants/anvil-can-card-off.service" ]; then
            eval "$(sed --quiet 's/^ExecStart=//p' "${units}/anvil-can-card-off.service")"
            echo $(( $(read_or_zero off_ended) + 1 )) > "${fake}/off_ended"
        fi
        for removed in "${FAKE_SYS}"/bus/pci/devices/*/remove; do
            if [ "$(cat "${removed}")" = 1 ]; then
                : > "${removed}"
                mv "$(dirname "${removed}")" "${fake}/off/"
            fi
        done
        stats="${FAKE_SYS}/power/suspend_stats"
        if [ "$(cat "${fake}/kernel")" = sleeps ]; then
            echo $(( $(cat "${stats}/success") + 1 )) > "${stats}/success"
            mv "${fake}"/off/* "${FAKE_SYS}/bus/pci/devices/" 2>/dev/null || true
        else
            echo $(( $(cat "${stats}/fail") + 1 )) > "${stats}/fail"
            echo "${GPU}" > "${stats}/last_failed_dev"
            echo -5 > "${stats}/last_failed_errno"
            echo suspend > "${stats}/last_failed_step"
        fi
        echo $(( $(read_or_zero ended) + 1 )) > "${fake}/ended" ;;
esac
"""


def _device(devices: Path, address: str, vendor: str, device: str) -> Path:
    (devices / address).mkdir(parents=True)
    (devices / address / "vendor").write_text(f"{vendor}\n")
    (devices / address / "device").write_text(f"{device}\n")
    (devices / address / "remove").write_text("")
    # Its config space, which begins with its vendor id, little-endian: a device that answers.
    (devices / address / "config").write_bytes(int(vendor, 16).to_bytes(2, "little") + bytes(62))
    return devices / address


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A devbox with its CAN card answering and an NVIDIA GPU, whose suspend wants nvidia-suspend.service first."""
    sys_root = tmp_path / "sys"
    devices = sys_root / "bus" / "pci" / "devices"
    _device(devices=devices, address=CARD, vendor="0x1fd4", device="0x2000")
    gpu = _device(devices=devices, address=GPU, vendor="0x10de", device="0x2489")
    (sys_root / "bus" / "pci" / "drivers" / "nvidia").mkdir(parents=True)
    (gpu / "driver").symlink_to("../../drivers/nvidia")
    (sys_root / "bus" / "pci" / "rescan").write_text("")
    (sys_root / "class" / "rtc" / "rtc0").mkdir(parents=True)
    (sys_root / "class" / "rtc" / "rtc0" / "wakealarm").write_text("")
    stats = sys_root / "power" / "suspend_stats"
    stats.mkdir(parents=True)
    (sys_root / "power" / "mem_sleep").write_text("s2idle [deep]\n")
    for name, value in {"success": "0", "fail": "0", "last_failed_dev": "", "last_failed_errno": "0"}.items():
        (stats / name).write_text(f"{value}\n")
    (stats / "last_failed_step").write_text("\n")

    fake = tmp_path / "fake"
    (fake / "off").mkdir(parents=True)
    (fake / "wants").write_text("nvidia-suspend.service nvidia-resume.service\n")
    (fake / "after").write_text("sleep.target nvidia-suspend.service systemd-journald.socket system.slice\n")
    (fake / "kernel").write_text("sleeps\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "systemctl").write_text(SYSTEMCTL)
    (bin_dir / "id").write_text("#!/usr/bin/env bash\necho 0\n")
    for tool in bin_dir.iterdir():
        tool.chmod(0o755)

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE", str(fake))
    monkeypatch.setenv("GPU", GPU)
    monkeypatch.setenv("FAKE_SYS", str(sys_root))
    monkeypatch.setenv("FAKE_UNITS", str(tmp_path / "units"))
    monkeypatch.setattr(network, "PCI_DEVICES", devices)
    monkeypatch.setattr(network, "_ip", lambda **_: [])
    # The helper names every path itself, as a script run as root must: the test's copy names the test's.
    script = (service.HELPERS / host.RECOVER_CAN_CARD).read_text()
    off_bus = tmp_path / "run" / "can-card-off-bus"
    for name, real, fake_path in (
        ("SYS", "/sys", sys_root),
        ("UNITS", "/run/systemd/system", tmp_path / "units"),
        ("OFF_BUS", network.CARD_OFF_BUS, off_bus),
    ):
        assert f'{name}="{real}"' in script, f"the helper no longer names {real} as {name}"
        script = script.replace(f'{name}="{real}"', f'{name}="{fake_path}"')
    (tmp_path / "anvil-can-card-recover").write_text(script)
    monkeypatch.setattr(network, "CARD_OFF_BUS", off_bus)
    return tmp_path


def _recover(box: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        ["bash", str(box / "anvil-can-card-recover")],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        cwd=box,
    )


def test_a_suspend_nvidia_refuses_leaves_a_healthy_card_on_the_bus_and_names_the_driver(box: Path) -> None:
    (box / "fake" / "pre_fails").touch()
    (box / "fake" / "kernel").write_text("refuses\n")
    done = _recover(box)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "the nvidia driver refused to suspend 0000:01:00.0 (error -5 at its suspend step)" in done.stderr
    assert "nvidia-suspend.service failed" in done.stderr
    assert "left as it was" in done.stderr
    unit = (box / "fake" / "off-unit").read_text()
    assert "Requires=nvidia-suspend.service \n" in unit, unit
    assert network.can_card() == network.CanCard(address=CARD, lost=None)
    assert not list((box / "units").rglob("*.service")), "the card's unit outlived the suspend"


def test_a_card_left_off_the_bus_by_a_refused_suspend_is_lost_until_a_suspend_brings_it_back(box: Path) -> None:
    (box / "fake" / "kernel").write_text("refuses\n")
    done = _recover(box)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "the CAN card was already off the bus, so restart the computer" in done.stderr, done.stderr
    card = network.can_card()
    assert card is not None
    assert card.address == CARD
    assert card.lost is not None
    assert "taken off the PCIe bus" in card.lost, card.lost

    (box / "fake" / "kernel").write_text("sleeps\n")
    done = _recover(box)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "already off the PCIe bus" in done.stdout
    assert network.can_card() == network.CanCard(address=CARD, lost=None)
    assert "restart anvil-can.service" in (box / "fake" / "calls").read_text()
