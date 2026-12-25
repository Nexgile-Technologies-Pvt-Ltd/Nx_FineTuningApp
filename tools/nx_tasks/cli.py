"""The commands of `uv run nx`."""

from __future__ import annotations

import argparse
import sys

from .shell import TaskError, say


def main(argv: list[str] | None = None) -> int:
    """Run one command and return its exit code."""
    parser = argparse.ArgumentParser(
        prog="nx", description="Install, run and check Nx FineTuningApp."
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    setup = commands.add_parser("setup", help="install everything the repository needs")
    setup.add_argument(
        "--locked", action="store_true", help="fail when a lockfile is out of date (used on GitHub)"
    )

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

    test = commands.add_parser("test", help="run tests: everything, or only the modules you name")
    test.add_argument("modules", nargs="*", metavar="module")

    commands.add_parser("e2e", help="start the app and test its screens")
    commands.add_parser("client", help="build the TypeScript client from the engine's API")

    migration = commands.add_parser(
        "migration", help="write a migration from the changes in a module's models.py"
    )
    migration.add_argument("module")
    migration.add_argument("message", help='what changes, for example "add a colour to greetings"')

    args = parser.parse_args(argv)
    try:
        return _run(args)
    except TaskError as error:
        say(f"\nnx {args.command}: {error}")
        return 1
    except KeyboardInterrupt:
        return 130


def _run(args: argparse.Namespace) -> int:
    # Imported here so that a mistake in one command never breaks the others.
    if args.command == "setup":
        from .setup import setup

        return setup(locked=args.locked)

    from .setup import ensure_installed

    ensure_installed()
    if args.command == "dev":
        from .dev import dev

        return dev(web=args.web, enable=args.enable, disable=args.disable)
    if args.command == "check":
        from .check import check

        return check(everything=args.all, base=args.base, fix=args.fix)
    if args.command == "test":
        from .check import test

        return test(args.modules)
    if args.command == "e2e":
        from .dev import e2e

        return e2e()
    if args.command == "client":
        from .client import build_client

        build_client()
        return 0
    from .migration import new_migration

    return new_migration(args.module, args.message)


if __name__ == "__main__":
    sys.exit(main())
