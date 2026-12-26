"""Starts the engine: `python -I -m nx_engine --mode desktop --data-dir <folder>`.

With `--mode server` it is a team server (R2), see docs/decisions/E02.1.md: it reads its settings from
`core/server_settings.py`, listens on the network, and stops on a signal. `--mode gateway` is its gateway in a pod of
its own, see `core/gateway_pod.py`. The rest of this text is about the app.

How the engine and the program that starts it talk (docs/decisions/E01.1.md, agreed with dev39):

- The first line on standard input is `{"protocol": 1, "token": "..."}`. The token never appears on a command
  line or in a log. With `"first_workspace": "ask"` the engine makes no workspace on a new computer, and the
  status says `core.no_workspace`, so that the app can ask for a name and a folder. With
  `"interrupted_jobs": "ask"` a job that a crash or a power cut stopped waits as paused, with the code
  `core.job_interrupted` and the time that is lost. Other fields are ignored.
- Standard input stays open. `{"command": "shutdown"}`, or the end of standard input, asks for a clean stop.
  That way no engine is left behind when the app is gone, on any system.
- Standard output carries only messages, one JSON object a line: `ready` with the port, or `failed` with a code,
  a plain sentence and a next step. Logs go to standard error.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import threading
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO, Literal

import uvicorn

from . import __version__, agent_requests
from .core import availability, bundle_files, events, own_input, server, server_settings
from .core.api import create_app
from .core.disks import size_text
from .core.errors import AppError
from .core.modules import enabled_modules
from .core.own_certificate import OwnCertificate
from .core.server_log import leave_out_addresses, use_json
from .core.settings import Settings

PROTOCOL = 1
log = logging.getLogger("nx_engine")


class _QuietServer(uvicorn.Server):
    """Stops without waiting for screens that listen for events."""

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # A screen that listens for events never hangs up by itself, and the server would wait for it.
        events.stop_listening()
        await super().shutdown(sockets)


class _Server(_QuietServer):
    """Tells the program that started the engine when it is ready, and on which port."""

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and sockets:
            port = sockets[0].getsockname()[1]
            _send(event="ready", protocol=PROTOCOL, port=port, version=__version__)


def _send(**message: Any) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=True) + "\n")
    sys.stdout.flush()


def _fail(error: Exception) -> int:
    """Say why the engine cannot start, in words for the start screen."""
    code, detail = getattr(error, "code", None), getattr(error, "detail", None)
    next_step = getattr(error, "next_step", None)
    if not (code and detail and next_step):
        log.error("The engine could not start", exc_info=error)
        code = "core.start_failed"
        detail = "The engine could not start."
        next_step = (
            "Start the app again. If it happens again, create a diagnostics file for support."
        )
    _send(event="failed", code=code, detail=detail, next_step=next_step)
    return 1


def _read_start(orders: BinaryIO) -> tuple[str, Literal["make", "ask"], Literal["go_on", "ask"]]:
    """Return the token, what to do when there is no workspace yet, and what to do with interrupted jobs."""
    line = orders.readline()
    try:
        message = json.loads(line)
        if message["protocol"] != PROTOCOL:
            raise ValueError("unknown protocol")
        return (
            str(message["token"]),
            "ask" if message.get("first_workspace") == "ask" else "make",
            "ask" if message.get("interrupted_jobs") == "ask" else "go_on",
        )
    except (ValueError, KeyError, TypeError):
        # Never log the line itself: it may hold a token.
        raise SystemExit(
            'nx-engine: the first line of standard input must be {"protocol": 1, "token": "..."}. '
            "Developers start the engine with `uv run nx dev`."
        ) from None


def _stop_with_parent(server: uvicorn.Server, orders: BinaryIO) -> None:
    """Stop cleanly on a shutdown command, or when the program that started the engine is gone."""
    for line in orders:
        try:
            if json.loads(line).get("command") == "shutdown":
                break
        except (ValueError, AttributeError):
            log.warning("Ignored a line on standard input that is not a command")
    server.should_exit = True


def _restore(settings: Settings, args: argparse.Namespace) -> None:
    """Fill an empty installation from a backup, then bring it to this version."""
    from . import restored_files
    from .core import restore

    modules = enabled_modules(settings.enable_modules, settings.disable_modules)
    steps: dict[str, int] = {}

    def progress(done: int, total: int | None, note: str) -> None:
        tenth = 10 * done // total if total else 0
        if steps.get(note) != tenth:
            steps[note] = tenth
            log.info("%s: %d%%", note, 10 * tenth)

    report = restore.restore(
        settings,
        modules,
        args.restore,
        prefix=args.backup_prefix or None,
        failed_at=args.failed_at,
        progress=progress,
        key=restored_files.KEY,
    )
    if report:
        sys.stdout.write(report.text() + "\n")
    else:
        log.info("This installation was restored before. Nothing is restored again.")
        server.migrate(settings, modules)


def _list_backups(settings: Settings, prefix: str | None) -> None:
    """Say which backups can be restored."""
    from .core.backup_place import Place

    assert settings.server
    with TemporaryDirectory() as folder:
        place = Place(settings.server, Path(folder), prefix)
        for head in place.heads():
            key = "" if head.key_id in place.keys else f", needs the backup key {head.key_id}"
            state = "complete" if head.is_complete else "NOT COMPLETE"
            sys.stdout.write(
                f"{head.id}  {head.snapshot_at:%Y-%m-%d %H:%M} UTC  {state}, {head.rows:,} rows, "
                f"{head.files:,} files, {size_text(head.size)}, version {head.app_version}{key}\n"
            )


def _server(args: argparse.Namespace) -> int:
    """Run a team server, or prepare one."""
    try:
        settings = server_settings.read(os.environ)
        modules = enabled_modules(settings.enable_modules, settings.disable_modules)
        if args.list_backups:
            _list_backups(settings, args.backup_prefix or None)
            return 0
        if args.restore:
            _restore(settings, args)
            return 0
        if args.bring_bundle:
            copied = bundle_files.bring(args.bring_bundle, settings.data_dir)
            log.info("%d files of the bundle were copied to the volume", copied)
            return 0
        if args.start_work:
            server.let_work(settings)
            return 0
        if args.check:
            found = server.check(settings)
            for finding in found:
                answer = f"yes, but note: {finding.warning}." if finding.warning else "yes"
                if finding.problem:
                    answer = f"NO. {finding.problem} {finding.problem.next_step}"
                sys.stdout.write(f"{finding.what}: {answer}\n")
            return 1 if any(finding.problem for finding in found) else 0
        if args.migrate:
            server.migrate(settings, modules)
            return 0
        assert settings.server
        if settings.server.ca_file:
            server_settings.trust_more(settings.server.ca_file, settings.data_dir)
        availability.use_source(agent_requests.counted)
        app = create_app(settings)
        if settings.server.sign_in:
            app.openapi()  # Who may do what is read from it. It takes seconds, and the first person would wait.
    except AppError as error:
        log.error("%s %s", error.detail, error.next_step)
        return 1
    certificate = OwnCertificate(settings.server.tls_dir) if settings.server.tls_dir else None
    config = uvicorn.Config(
        app,
        ssl_context_factory=(lambda *_: certificate.context) if certificate else None,
        host="0.0.0.0",  # noqa: S104 - a pod. Who may reach it is decided by the cluster and by the token
        port=settings.server.port,
        log_config=None,
        access_log=False,
        timeout_graceful_shutdown=20,
    )
    if certificate:
        certificate.keep_looking()
    _QuietServer(config).run()
    return 0


def _gateway() -> int:
    """Run the gateway of a team server, in a pod of its own."""
    from .core import gateway_pod

    try:
        gateway_pod.main()
    except AppError as error:
        log.error("%s %s", error.detail, error.next_step)
        return 1
    return 0


def _moment(text: str) -> datetime:
    moment = datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("add a time zone, such as Z for UTC")
    return moment


def main(argv: list[str] | None = None) -> int:
    """Run the engine and return its exit code."""
    parser = argparse.ArgumentParser(prog="nx-engine", description="The engine of Nx FineTuningApp")
    parser.add_argument("--mode", choices=["desktop", "server", "gateway"], default="desktop")
    parser.add_argument(
        "--migrate", action="store_true", help="server: upgrade the database, then stop"
    )
    parser.add_argument(
        "--check", action="store_true", help="server: say what an installation lacks, then stop"
    )
    parser.add_argument(
        "--restore",
        metavar="BACKUP",
        help="server: fill an empty installation from the backup with this ID, or from the `latest`, then stop",
    )
    parser.add_argument(
        "--list-backups", action="store_true", help="server: list the backups, then stop"
    )
    parser.add_argument(
        "--start-work",
        action="store_true",
        help="server: let a restored server run jobs, schedules and backups, because the old one is off",
    )
    parser.add_argument(
        "--bring-bundle",
        type=Path,
        metavar="FOLDER",
        help="server: copy the models and packs of a bundle to the volume, then stop",
    )
    parser.add_argument(
        "--backup-prefix", help="with the two above: the folder where another installation has them"
    )
    parser.add_argument(
        "--failed-at",
        type=_moment,
        metavar="TIME",
        help="with --restore: when the old server stopped, such as 2026-12-25T10:00Z, to say how much is lost",
    )
    parser.add_argument("--data-dir", type=Path, help="where workspaces are kept")
    parser.add_argument(
        "--write-openapi", type=Path, metavar="FILE", help="describe the API, then stop"
    )
    args = parser.parse_args(argv)

    if args.write_openapi:
        app = create_app(Settings.from_env())
        text = json.dumps(app.openapi(), indent=2, ensure_ascii=False)
        args.write_openapi.parent.mkdir(parents=True, exist_ok=True)
        args.write_openapi.write_text(text, encoding="utf-8")
        return 0

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    leave_out_addresses()
    if args.mode != "desktop":
        use_json(
            "engine" if args.mode == "server" else "gateway",
            content=os.environ.get("NX_LOG_CONTENT") == "1",
        )
    if args.mode == "gateway":
        return _gateway()
    if args.mode == "server":
        return _server(args)
    token, first_workspace, interrupted_jobs = _read_start(orders := own_input.take())
    try:
        app = create_app(
            Settings.from_env(
                data_dir=args.data_dir,
                token=token,
                first_workspace=first_workspace,
                interrupted_jobs=interrupted_jobs,
            )
        )
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        config = uvicorn.Config(app, log_config=None, access_log=False, timeout_graceful_shutdown=5)
        server = _Server(config)
        threading.Thread(target=_stop_with_parent, args=(server, orders), daemon=True).start()
        server.run(sockets=[listener])
    except Exception as error:
        return _fail(error)
    if not server.started:
        start_error = getattr(app.state, "start_error", None)
        return _fail(start_error or RuntimeError("the server did not start"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
