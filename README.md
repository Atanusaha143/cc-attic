# cc-attic

See everything you have built up around Claude Code in one place, and clear out what you no longer need.

If you try a lot of skills, plugins, MCP servers and small projects, they pile up in different places, and it's hard to
remember what is still in use. cc-attic lists all of it, shows when each thing was last used and what it costs, and
suggests what looks like a leftover. What you choose goes to a Trash, and you can put it back for 30 days.

![The list of suggestions, with the reasons on the right](assets/cc-attic.png)

## Install

You need Python 3.11 or newer, on macOS or Linux.

```sh
git clone https://github.com/Atanusaha143/cc-attic
cd cc-attic
uv tool install .
```

Then run `cca`, or `cc-attic`, which is the same command.

To try it without touching anything of yours, make a home folder with made-up things in it:

```sh
uv run python -m tests.fakehome /tmp/attic-demo
cca --home /tmp/attic-demo
```

## What it finds

- **Skills, agents and commands**, yours and those of your projects, with what they add to every session
- **Plugins**, with every place they are installed, and marketplaces nothing is installed from
- **MCP servers** and claude.ai connectors
- **Projects** you have used with Claude Code, with the chats, specs, plans and tool output inside them
- **Claude Code's own data**: old versions, pasted text, background jobs, and chats of projects that are gone

## How it decides what is unused

Something is suggested only when *every* sign of use that cc-attic can see is older than the limit: your chats, the
prompts you typed, files that were read, hooks, git, and the programs in your terminal history. The details show each
sign with its date. Nothing is ever picked for you.

It can't see everything. Reading a file in an editor, for example, leaves no sign. Press `k` on anything you want to
keep, and it's never suggested again.

## Keys

| Key | |
| --- | --- |
| `space` | pick something, or everything in a group |
| `enter` | open a project or a plugin and pick single things inside |
| `t` | move what you picked to the Trash. It shows everything first, and Cancel is preselected |
| `u` | undo the last move |
| `z` | open the Trash: restore, delete now, or keep longer |
| `k` | keep it, so it's never suggested |
| `o` | turn a plugin off or on. In a project: show only what looks unused |
| `/` | search |
| `?` | all other keys |

Without the app:

```sh
cca report -s     # print what is suggested
cca settings      # see and change the settings, such as the number of days
```

## The Trash

- Things are renamed into `~/.cc-attic/trash`, never copied. That frees no space until they are deleted.
- After 30 days they are deleted the next time you open the app. `cca settings trash-days 90` changes that, and `0` turns
  it off.
- **What may be the only copy is never deleted without asking.** That is work that isn't on a remote, files that git
  ignores or doesn't know, and skills without a known source.
- It also asks when Claude Code wasn't used in the days before something expires, because the clock may be wrong.
- If the settings file can't be read, nothing is deleted by itself.
- Restoring never overwrites anything.
- Plugins and MCP servers are removed and brought back with the `claude` command. A plugin may come back in a newer
  version, and you may have to sign in to a server again.

## What it never touches

Claude's memory, your settings, `CLAUDE.md` files, credentials, hooks, key bindings, and anything that belongs to a
git repository, unless you move that whole project. A project stays when something else needs it, such as an MCP
server that runs from it, settings that are linked from it, or another git worktree. It only reads git and never
changes a repository, so a worktree has to be removed with git or the app that made it. It never runs in the
background and sends nothing anywhere. Only the `claude` command may use the network, for example to install a plugin
again.

Its own files are in `~/.cc-attic`, readable only by you. The Trash can hold the settings of MCP servers you removed,
including their passwords.

## Remove cc-attic

Restore what you still want from the Trash first. Then:

```sh
uv tool uninstall cc-attic
rm -r ~/.cc-attic     # this also deletes everything in the Trash for good
```

## License

MIT. Not made by or affiliated with Anthropic.
