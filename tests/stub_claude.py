"""Stand-in for the `claude` command. Copies the behaviour of Claude Code 2.1.358 that cc-attic relies on."""

import json
import os
import shutil
import sys
from pathlib import Path

HOME = Path(os.environ["HOME"])
CFG = Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude"))
CLAUDE_JSON = HOME / ".claude.json" if "CLAUDE_CONFIG_DIR" not in os.environ else CFG / ".claude.json"
STATE = HOME / ".stub.json"
CWD = os.getcwd()


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def option(args, *names, default=None):
    for name in names:
        if name in args:
            return args[args.index(name) + 1]
    return default


def settings_file(scope):
    return {
        "user": CFG / "settings.json",
        "project": Path(CWD) / ".claude/settings.json",
        "local": Path(CWD) / ".claude/settings.local.json",
    }[scope]


def set_enabled(plugin, scope, value):
    path = settings_file(scope)
    data = load(path, {})
    enabled = data.setdefault("enabledPlugins", {})
    if value is None:
        enabled.pop(plugin, None)
        if not path.exists():
            return
    else:
        enabled[plugin] = value
    save(path, data)


def plugin_command(args, state):
    installed = CFG / "plugins/installed_plugins.json"
    data = load(installed, {"version": 2, "plugins": {}})
    verb = args[0]
    scope = option(args, "--scope", "-s", default="user")
    names = [a for i, a in enumerate(args[1:], 1) if not a.startswith("-") and args[i - 1] not in ("--scope", "-s")]
    if verb == "list":
        rows = [{"id": pid, "enabled": True, **row} for pid, rows in data["plugins"].items() for row in rows]
        print(json.dumps(rows + state.get("extra", [])))
        return
    if verb == "marketplace":
        known = CFG / "plugins/known_marketplaces.json"
        markets = load(known, {})
        if names[0] == "remove":
            if markets.pop(names[1], None) is None:
                fail(f"Marketplace {names[1]} not found")
            data["plugins"] = {k: v for k, v in data["plugins"].items() if not k.endswith("@" + names[1])}
            save(installed, data)
        else:
            markets[names[1].split("/")[-1]] = {"source": {"source": "github", "repo": names[1]}}
        save(known, markets)
        return
    plugin = names[0]
    here = [
        r
        for r in data["plugins"].get(plugin, [])
        if r["scope"] == scope and (scope == "user" or r.get("projectPath") == CWD)
    ]
    if verb == "details":
        rows = data["plugins"].get(plugin, [])
        if any(r["scope"] == "user" or r.get("projectPath") == CWD for r in rows):
            tokens = state["tokens"].get(plugin, 0)
            print(f"{plugin}\n\nProjected token cost\n  Always-on:   ~{tokens:,} tok   added to every session")
    elif verb == "uninstall":
        if not here:
            fail(f'Plugin "{plugin}" is not installed in {scope} scope')
        data["plugins"][plugin].remove(here[0])
        if not data["plugins"][plugin]:
            del data["plugins"][plugin]
        save(installed, data)
        set_enabled(plugin, scope, None)
        if "--keep-data" not in args:
            shutil.rmtree(CFG / "plugins/data" / plugin.replace("@", "-"), ignore_errors=True)
    elif verb == "install":
        row = {
            "scope": scope,
            "installPath": str(CFG / "plugins/cache" / plugin),
            "version": "9.9.9",
            "installedAt": "2026-12-31T00:00:00.000Z",
        }
        if scope != "user":
            row["projectPath"] = CWD
        data["plugins"].setdefault(plugin, []).append(row)
        save(installed, data)
        set_enabled(plugin, scope, True)
    elif verb in ("enable", "disable"):
        set_enabled(plugin, scope, verb == "enable")
    else:
        fail(f"unknown command {verb}")


def mcp_command(args, state):
    data = load(CLAUDE_JSON, {})
    scope = option(args, "--scope", "-s", default="local")
    servers = (
        data.setdefault("mcpServers", {})
        if scope == "user"
        else (data.setdefault("projects", {}).setdefault(CWD, {}).setdefault("mcpServers", {}))
    )
    if args[0] == "remove":
        if servers.pop(args[1], None) is None:
            fail(f"No {scope} MCP server named {args[1]}")
    elif args[0] == "add-json":
        config = json.loads(STDIN if args[2] == "-" else args[2]) | state.get("adds", {})
        config.pop(state.get("loses"), None)
        servers[args[1]] = config
    else:
        fail(f"unknown command {args[0]}")
    save(CLAUDE_JSON, data)


STDIN = "" if sys.stdin is None or sys.stdin.isatty() else sys.stdin.read()
with (HOME / "claude-calls.jsonl").open("a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "cwd": CWD, "stdin": STDIN}) + "\n")
state = load(STATE, {"tokens": {}, "extra": []})
if state.get("fail"):
    fail(state["fail"])
if not state.get("pretend"):
    if sys.argv[1] == "plugin":
        plugin_command(sys.argv[2:], state)
    elif sys.argv[1] == "mcp":
        mcp_command(sys.argv[2:], state)
