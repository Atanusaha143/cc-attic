# cc-attic

See everything you have built up around Claude Code in one place, and clear out what you no longer need.

If you try a lot of skills, plugins, MCP servers and small projects, they pile up in different places, and it's hard
to remember what is still in use. cc-attic lists all of it, shows when each thing was last used and what it costs, and
suggests what looks like a leftover. What you choose goes to your computer's own Trash, and you can put it back until
that is emptied.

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
| `←` `→` | go to the shelves on the left, and back to the list. `↑` `↓` move in both |
| `space` | pick something, or everything in a group |
| `enter` | open a project or a plugin and pick single things inside |
| `t` | move what you picked to the Trash. It shows everything first, and Cancel is preselected |
| `u` | undo the last move |
| `z` | open the Trash: restore, or delete now |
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

- Files and folders go to the Mac Trash, or to the Trash of your Linux desktop. They are moved, never copied, so that
  frees no space until they are deleted.
- **Your computer deletes files, not cc-attic.** On a Mac that happens after 30 days when "Remove items from the Trash
  after 30 days" is on in Finder's settings. Otherwise they stay until the Trash is emptied.
- Until then, `r` puts something back where it was. It never overwrites anything. On a Mac, Put Back in Finder works
  too, but only for one file or folder at a time: a project comes back without its chats.
- **What may be the only copy gets a question of its own before it's moved,** because the Trash doesn't ask before
  it's emptied. That is work that isn't on a remote, files that git ignores or doesn't know, and skills without a
  known source.
- Deleting something from cc-attic's list deletes only that. Everything else in your Trash stays.
- Plugins and MCP servers are removed and brought back with the `claude` command. A plugin may come back in a newer
  version, and you may have to sign in to a server again. cc-attic keeps their settings itself for 30 days, and
  forgets them the next time you open it after that. `cca settings trash-days 90` changes that, and `0` turns it off.
  Data that a plugin saved goes to the Trash like any other file.

## What it never touches

Claude's memory, your settings, `CLAUDE.md` files, credentials, hooks, key bindings, and anything that belongs to a
git repository, unless you move that whole project. A project stays when something else needs it, such as an MCP
server that runs from it, settings that are linked from it, or another git worktree. It only reads git and never
changes a repository, so a worktree has to be removed with git or the app that made it. It never runs in the
background and sends nothing anywhere. Only the `claude` command may use the network, for example to install a plugin
again.

Its own files are in `~/.cc-attic`, readable only by you. They can include the settings of MCP servers you removed, with
their passwords.

## Remove cc-attic

Open the app and press `z` first. Restore the plugins and MCP servers you still want, because that isn't possible
afterwards. If an older version left files there that cc-attic "keeps itself", restore those too: the last command
deletes them for good. All other files are in your computer's Trash and stay there. Then:

```sh
uv tool uninstall cc-attic
rm -r ~/.cc-attic     # your marks and notes, and what the app itself still keeps
```

## License

MIT. Not made by or affiliated with Anthropic.
