"""The command line."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

from cc_attic import __version__
from cc_attic.claude_cli import ClaudeCli
from cc_attic.env import Env
from cc_attic.files import Unreadable
from cc_attic.inventory import fill, scan
from cc_attic.report import KINDS, render
from cc_attic.settings import SETTINGS, find, parse
from cc_attic.store import Store


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cc-attic",
        description="See everything you have built up around Claude Code, and clear out what you no longer need. "
        "Without a command it opens the app.",
    )
    p.add_argument("--version", action="store_true", help="show the version and stop")
    p.add_argument("--home", type=Path, metavar="PATH", help="use another home folder, for trying things out")
    commands = p.add_subparsers(dest="command", title="commands")
    report = commands.add_parser(
        "report",
        help="print the list and change nothing",
        description="Prints the same list as the app. Changes nothing.",
    )
    report.add_argument("--json", action="store_true", help="print JSON")
    report.add_argument(
        "-t", "--type", choices=[str(k) for k in KINDS], metavar="TYPE", help=f"only one of: {', '.join(KINDS)}"
    )
    report.add_argument("-s", "--suggested", action="store_true", help="only what is probably no longer needed")
    report.add_argument("--include-prompts", action="store_true", help="also show text taken from your own requests")
    settings = commands.add_parser(
        "settings",
        aliases=["set"],
        help="show or change the settings",
        description="Shows every setting. Give a name and a value to change one, or `default` to go back.",
    )
    settings.add_argument("name", nargs="?", help="the setting, such as project-days")
    settings.add_argument("value", nargs=argparse.REMAINDER, help="its new value, or `default`")
    return p


def _settings(env: Env, name: str | None, words: list[str]) -> int:
    store, file = Store(env), f"{env.short(env.attic_dir)}/settings.json"
    try:
        chosen = [find(name)] if name else list(SETTINGS)
        if words:
            setting = chosen[0]
            old, new = store.settings[setting.key], parse(setting, words, env.home)
            store.set(setting.key, new)
            print(f"{setting.name}: {setting.text(old)} -> {setting.text(new)}")
            return 0
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    except Unreadable:
        print(f"{file} can't be read. Repair or delete it first", file=sys.stderr)
        return 2
    if store.period_unknown:
        print(f"{file} can't be read. Until that's repaired, the Trash deletes nothing by itself", file=sys.stderr)
    for setting in chosen:
        value = store.settings[setting.key]
        note = f" (default {setting.text(setting.default)})" if value != setting.default else ""
        print(f"  {setting.name:<16} {setting.text(value):>6}  {setting.what}{note}")
    if not name:
        print("\nChange one:  cc-attic settings project-days 90")
        print("Go back:     cc-attic settings project-days default")
    return 0


def _report(env: Env, args: argparse.Namespace) -> int:
    store = Store(env)
    inv = scan(env, store, datetime.now(UTC))
    fill(inv, env, store, ClaudeCli(env), lambda item: None, lambda: False)
    text = render(
        inv, env, as_json=args.json, kind=args.type, suggested=args.suggested, include_prompts=args.include_prompts
    )
    print(text)
    if args.json:
        for error in inv.errors:
            print(error, file=sys.stderr)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.version:
        print(f"cc-attic {__version__}")
        return 0
    env = Env.detect(args.home.absolute() if args.home else None)
    if args.command == "report":
        return _report(env, args)
    if args.command in ("settings", "set"):
        return _settings(env, args.name, args.value)
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("The app needs a terminal. To print the list instead, use: cc-attic report", file=sys.stderr)
        return 2
    from cc_attic.tui.app import start  # the report shouldn't wait for this to load

    return start(env)


def run() -> None:
    try:
        code = main()
        sys.stdout.flush()
    except BrokenPipeError:  # the reader, such as `head`, stopped early
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        code = 0
    except KeyboardInterrupt:
        code = 130
    sys.exit(code)
