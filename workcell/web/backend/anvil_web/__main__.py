"""`anvil-web`: the web app.

anvil-web serve                                   # every interface, the port saved in Settings or 8026
anvil-web serve --host 127.0.0.1 --port 8001      # this machine only
anvil-web serve --sim-server 127.0.0.1:7447       # a robot brought up in the sim stands in the server running there
anvil-web setup                                   # Linux: anvil-robotics setup, then the web app as a service; sudo
anvil-web undo-setup                              # the service and anvil-robotics setup taken off; this stays installed
anvil-web setup-gpu                               # Linux: anvil-robotics setup-gpu, for an NVIDIA GPU; sudo, a reboot
anvil-web update                                  # the newest release; as root where the web app is a service
anvil-web update --version 2.0.0                  # that one: a rollback, or a pin
anvil-web report-exit                             # the service's ExecStopPost: reports a stop the backend could not

`anvil-web <command> --help` says what each takes.
"""

import argparse
import getpass
import os
import sys
from pathlib import Path

import uvicorn

from anvil_web import config, diagnostics, errors, logs, service
from anvil_web.port import DEFAULT_PORT, saved_port
from anvil_web.sim import Sim

DEFAULT_HOST = config.HOST
# How long a stop waits for the page's sockets before cutting them: a tab that stops reading would otherwise hold the
# stop until systemd kills the process, skipping the shutdown that dehomes the robot.
SHUTDOWN_GRACE_S = 5
# Off: the camera socket carries JPEGs, which deflate cannot shrink, and compressing them took the event loop's thread.
WS_PER_MESSAGE_DEFLATE = False


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="anvil-web", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    serve = commands.add_parser("serve", help="serve the web app and its API")
    serve.add_argument("--host", default=DEFAULT_HOST, help=f"the address to listen on (default: {DEFAULT_HOST})")
    serve.add_argument(
        "--port",
        type=int,
        help=f"the port to listen on (default: the one saved in Settings, else {DEFAULT_PORT})",
    )
    serve.add_argument(
        "--sim-server",
        metavar="HOST:PORT",
        help="where a sim server already listens, e.g. on the machine you sit at, started with --viewer to watch it; "
        "without it a headless one is started as the sim is first wanted. Whether the robot comes up in the sim is "
        "chosen on the page, with the robot and its control",
    )
    # Whoever runs it, or, run through sudo, whoever ran sudo.
    user = os.environ.get("SUDO_USER") or getpass.getuser()
    setup = commands.add_parser(
        "setup",
        help="what driving Anvil's arms needs from this Linux machine, then the web app as a service that starts at "
        "every boot; asks for sudo",
    )
    setup.add_argument("--user", default=user, help="who drives the robot and runs the web app (default: you)")
    setup.add_argument("--force", action="store_true", help="restart the web app even with a robot up")
    undo_setup = commands.add_parser(
        "undo-setup",
        help="take off what setup did: the web app's service, then what `anvil-robotics undo-setup` takes off; leaves "
        "this installation, which `uv tool uninstall anvil-web` removes, and the saved workcell; asks for sudo",
    )
    undo_setup.add_argument("--user", default=user, help="who the machine was set up for (default: you)")
    undo_setup.add_argument("--force", action="store_true", help="stop the web app even with a robot up")
    commands.add_parser(
        "setup-gpu",
        help="an NVIDIA GPU: `anvil-robotics setup-gpu`, NVIDIA's driver and the stock kernel it needs in place of the "
        "PREEMPT_RT one; asks for sudo, then a reboot",
    )
    update = commands.add_parser(
        "update", help="install the newest release with uv tool, and where the web app is a service, restart it into it"
    )
    update.add_argument("--version", help="this release instead, e.g. 2.0.0: a rollback, or a pin")
    update.add_argument("--user", default=user, help="whose installation it is (default: you)")
    update.add_argument("--uv", default=None, help="the uv to install with (default: the PATH's, else ~/.local/bin's)")
    update.add_argument("--force", action="store_true", help="restart the web app even with a robot up")
    update.add_argument("--betas", action="store_true", help="a beta too, where one is the newest release")
    diagnostics_command = commands.add_parser(
        "diagnostics",
        help="write what Anvil support asks of this machine, its logs, versions, CAN links, cameras and saved "
        "settings, to a .tar.gz to send them",
    )
    diagnostics_command.add_argument(
        "--out", type=Path, default=Path.cwd(), help="the folder to write it to (default: this one)"
    )
    commands.add_parser(
        "report-exit", help="report a stop of the service the backend could not say why of itself, as systemd tells it"
    )
    args = parser.parse_args()
    if args.command == "serve":
        port = args.port if args.port is not None else saved_port(home=Path.home())
        # Before the app starts, which takes its time and says nothing of why the port could not be had.
        if not service.free(host=args.host, port=port):
            parser.exit(status=1, message=f"{_taken(port=port)}\n")
        _serve(host=args.host, port=port, sim_server=args.sim_server)
    elif args.command == "setup":
        service.setup(user=args.user, force=args.force)
    elif args.command == "undo-setup":
        service.undo_setup(user=args.user, force=args.force)
    elif args.command == "setup-gpu":
        os.execv(sys.executable, [sys.executable, "-m", "anvil", "setup-gpu"])  # noqa: S606
    elif args.command == "update":
        uv = args.uv or service.uv(user=args.user)
        if uv is None:
            parser.exit(status=1, message=f"{service.NO_UV}\n")
        service.update(version=args.version, user=args.user, uv_path=uv, force=args.force, betas=args.betas)
    elif args.command == "diagnostics":
        name, data = diagnostics.bundle(recent=None)
        (args.out / name).write_bytes(data)
        print(f"✓ {args.out / name}: send it to Anvil support")  # noqa: T201
    elif args.command == "report-exit":
        errors.exited()
    else:
        parser.print_help()


def _taken(port: int) -> str:
    """Why `anvil-web serve` cannot listen on `port`, and what to do instead."""
    if (
        not service.running_as_service()
        and port == saved_port(home=Path.home())
        and service.unit_active(unit=service.UNIT)
    ):
        return (
            f"the web app already runs as the {service.UNIT} on port {port}: open http://localhost:{port}, or stop it "
            f"with `sudo systemctl stop {service.UNIT}` to serve it by hand"
        )
    return f"port {port} is already taken, by another anvil-web or another program; serve on another with --port"


def _serve(host: str, port: int, sim_server: str | None) -> None:
    errors.watch_process()
    # Before the sim starts, so what its server says as it comes up is kept and printed as the app's lines are.
    logs.keep()
    # uvicorn imports the app in this process, so it reads the module this sets. The sim's world goes with the process,
    # and the server with it where the world started one.
    config.SIM_WORLD = Sim(address=sim_server, scene=lambda: config.load_preferences().sim_scene)
    config.HOST, config.PORT = host, port
    try:
        uvicorn.run(
            "anvil_web.app:app",
            host=host,
            port=port,
            timeout_graceful_shutdown=SHUTDOWN_GRACE_S,
            ws_per_message_deflate=WS_PER_MESSAGE_DEFLATE,
            # Every poll and every streamed command would be a line: the journal keeps what happened, not each request.
            access_log=False,
        )
    finally:
        config.SIM_WORLD.close()
    if config.SERVE_AGAIN:
        os.execv(sys.argv[0], sys.argv)  # noqa: S606


if __name__ == "__main__":
    main()
