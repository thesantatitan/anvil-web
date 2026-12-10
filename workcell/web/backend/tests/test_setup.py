"""What `anvil-web setup` lets the robot's user run as root without a password."""

import shutil
import subprocess
from pathlib import Path

import pytest

from anvil_web import service


def test_sudo_takes_the_rules_setup_writes(tmp_path: Path) -> None:
    # Setup stops at a rule sudo would not take, and an update runs setup: a malformed one fails every update.
    visudo = shutil.which("visudo", path="/usr/sbin:/usr/bin")
    if visudo is None:
        pytest.skip("no visudo to check the rules with")
    draft = tmp_path / "anvil-web"
    draft.write_text(service.sudoers(user="anvil"))
    done = subprocess.run([visudo, "--check", f"--file={draft}"], capture_output=True, text=True, check=False)  # noqa: S603
    assert done.returncode == 0, done.stdout + done.stderr
