"""Puts the frontend's build in the wheel as `anvil_web/frontend`, and the SDK's docs site as `anvil_web/docs`, where
the app looks for each first; and pins every package the wheel installs to the version `uv.lock` holds.

A wheel built before `pnpm build` carries no frontend and serves the API alone; one built before `mkdocs build` serves
no docs. A release builds both first and checks its wheel has them. An editable install reads them from the checkout
instead, and runs what `uv sync` installed from the lock.

`uv tool install` reads no lockfile: without the pins, a customer's install resolves the ranges in `pyproject.toml`, and
every package they pull in, to whatever is newest that day, a set CI never ran. The pins are each `uv.lock`'s version,
the set CI tested, beside the ranges `uv lock` resolves them from; `pyproject.toml` pins `anvil-robotics` itself.
"""

import os
import subprocess
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BACKEND = Path(__file__).resolve().parent
WORKCELL = BACKEND.parents[1]
FRONTEND_DIST = WORKCELL / "web" / "frontend" / "dist"
DOCS_SITE = WORKCELL / "docs" / "site"


class FrontendHook(BuildHookInterface):
    """Hatch's custom build hook, which it finds by this file's name."""

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if version == "editable":
            return
        if (FRONTEND_DIST / "index.html").is_file():
            build_data["force_include"][str(FRONTEND_DIST)] = "anvil_web/frontend"
        if (DOCS_SITE / "index.html").is_file():
            build_data["force_include"][str(DOCS_SITE)] = "anvil_web/docs"
        build_data["dependencies"].extend(_locked())


def _locked() -> list[str]:
    """Every package `uv.lock` installs with anvil-web, as `name==version`, with the marker of a platform-only one."""
    # The uv building this wheel, which sets it for its build backend.
    uv = os.environ.get("UV")
    if uv is None:
        message = "anvil-web's wheel pins what uv.lock holds, which needs uv: build it with `uv build`"
        raise RuntimeError(message)
    command = [uv, "export", "--frozen", "--no-dev", "--no-emit-project", "--no-emit-package", "anvil-robotics"]
    command += ["--no-hashes", "--no-annotate", "--no-header", "--quiet"]
    exported = subprocess.run(command, cwd=BACKEND, stdout=subprocess.PIPE, text=True, check=True)  # noqa: S603
    return exported.stdout.splitlines()
