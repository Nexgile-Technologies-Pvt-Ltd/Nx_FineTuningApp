"""The commands of `uv run nx`."""

from __future__ import annotations

import argparse
import re
import sys

from .shell import OutsideError, TaskError, say


def _part(text: str) -> str:
    found = re.fullmatch(r"(\d+)/(\d+)", text)
    if not found or not int(found[1]) <= int(found[2]) or found[2] == "0":
        raise argparse.ArgumentTypeError("write it like 2/4, for the second of four shares, or 0/4")
    return text


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit code."""
    parser = argparse.ArgumentParser(
        prog="nx", description="Install, run and check Nx FineTuningApp."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    setup = commands.add_parser("setup", help="install everything the repository needs")
    setup.add_argument("--ci", action="store_true", help="for GitHub: never change a lockfile")

    dev = commands.add_parser("dev", help="start the app for development")
    dev.add_argument(
        "--web",
        action="store_true",
        help="show the screens in a browser instead of the desktop window",
    )
    dev.add_argument(
        "--enable",
        action="append",
        default=[],
        metavar="MODULE",
        help="start a hidden module as well",
    )
    dev.add_argument(
        "--disable", action="append", default=[], metavar="MODULE", help="leave a module out"
    )

    check = commands.add_parser("check", help="lint, types, rules and tests of what you changed")
    check.add_argument(
        "--all", action="store_true", help="check everything, not only the modules that changed"
    )
    check.add_argument("--base", help="compare with this commit instead of origin/main")
    check.add_argument(
        "--fix", action="store_true", help="format the code and fix simple lint errors first"
    )

    check.add_argument(
        "--part",
        type=_part,
        help="for GitHub: only this share of the Python tests, for example 2/4. 0/4 does all other checks",
    )
    check.add_argument(
        "--ci", action="store_true", help="for GitHub: mark failures, run failed tests twice"
    )

    test = commands.add_parser("test", help="run tests: everything, or only the modules you name")
    test.add_argument("modules", nargs="*", metavar="module")

    e2e = commands.add_parser("e2e", help="start the app and test its screens")
    e2e.add_argument(
        "tests",
        nargs="*",
        metavar="test",
        help="run only these files of apps/desktop/e2e, for example `projects.browser`",
    )
    e2e.add_argument(
        "--window", action="store_true", help="fail when the desktop window is missing"
    )
    e2e.add_argument(
        "--enable",
        action="append",
        default=[],
        metavar="MODULE",
        help="start a hidden module as well",
    )
    e2e.add_argument(
        "--disable",
        action="append",
        default=[],
        metavar="MODULE",
        help="leave a module out, so that its stand-in answers",
    )
    commands.add_parser("client", help="build the TypeScript client from the engine's API")

    commands.add_parser("report-unstable", help="for GitHub: open issues for unstable tests")

    migration = commands.add_parser(
        "migration", help="write a migration from the changes in a module's models.py"
    )
    migration.add_argument("module")
    migration.add_argument("message", help='what changes, for example "add a colour to greetings"')

    release = commands.add_parser(
        "mark-release", help="remember the tables of a release, so that later ones work with it"
    )
    release.add_argument("version", help="for example 1.0.0")

    args = parser.parse_args(argv)
    try:
        return _run(args)
    except TaskError as error:
        say(f"\nnx {args.command}: {error}")
        if getattr(args, "ci", False):
            from .ci import annotate

            outside = isinstance(error, OutsideError)
            annotate("Outside service failed" if outside else f"nx {args.command}", str(error))
        return 1
    except KeyboardInterrupt:
        return 130


def _run(args: argparse.Namespace) -> int:
    # Imported here so that a mistake in one command never breaks the others.
    if args.command == "setup":
        from .setup import setup

        return setup(ci=args.ci)

    if args.command == "check":
        from .check import check

        return check(
            everything=args.all,
            base=args.base,
            fix=args.fix,
            on_github=args.ci,
            part=args.part,
        )
    if args.command == "report-unstable":
        from .ci import report_unstable

        return report_unstable()

    from .setup import ensure_installed

    ensure_installed()
    if args.command == "dev":
        from .dev import dev

        return dev(web=args.web, enable=args.enable, disable=args.disable)
    if args.command == "test":
        from .check import test

        return test(args.modules)
    if args.command == "e2e":
        from .dev import e2e

        return e2e(args.tests, need_window=args.window, enable=args.enable, disable=args.disable)
    if args.command == "client":
        from .client import build_client

        build_client()
        return 0
    if args.command == "mark-release":
        from .release import mark_release

        return mark_release(args.version)
    from .migration import new_migration

    return new_migration(args.module, args.message)


if __name__ == "__main__":
    sys.exit(main())
