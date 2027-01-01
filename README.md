<div align="center">

<img src="assets/logo.svg" width="88" alt="">

# cc-attic

**Find what you no longer use in Claude Code, and clear it out safely.**

[![Tests](https://github.com/Atanusaha143/cc-attic/actions/workflows/ci.yml/badge.svg)](https://github.com/Atanusaha143/cc-attic/actions/workflows/ci.yml)
![Python 3.11 or newer](https://img.shields.io/badge/python-3.11%2B-3b82c4)
![macOS and Linux](https://img.shields.io/badge/macOS%20%7C%20Linux-555)
[![MIT license](https://img.shields.io/badge/license-MIT-555)](LICENSE)

[Install](#install) · [What it finds](#what-it-finds) · [How it decides](#how-it-decides-what-is-unused) · [Keys](#keys) · [Safety](#safe-by-design)

<picture>
  <source media="(prefers-color-scheme: light)" srcset="assets/demo-light.gif">
  <img src="assets/demo-dark.gif" alt="Looking through the suggestions, picking an old project, a skill and two old plans, and moving them to the Trash">
</picture>

</div>

Skills you tried once. Plugins that add thousands of tokens to every session. Projects from an idea last spring. They pile
up in different folders, and it's hard to remember what is still in use.

cc-attic puts all of it in one list and answers three questions about each thing:

- **When did I last use it?** From your chats, prompts, hooks, git and terminal history, each with its date.
- **What does it cost me?** Space on disk, and tokens in every session.
- **Can I remove it safely?** What goes along, what else needs it, and whether it may be your only copy.

Then you pick, and it goes to your computer's own Trash. Changed your mind? Press <kbd>u</kbd>.

## Install

On macOS or Linux, with [Homebrew](https://brew.sh):

```sh
brew install Atanusaha143/tap/cc-attic
cca
```

Or with [uv](https://docs.astral.sh/uv/getting-started/installation/):

```sh
uv tool install git+https://github.com/Atanusaha143/cc-attic
cca
```

`cca` is short for `cc-attic`. Update it with `brew upgrade cc-attic` or `uv tool upgrade cc-attic`.

<details>
<summary><b>Try it first with made-up data</b></summary>

<br>

This makes a home folder with made-up things in it, so nothing of yours is touched:

```sh
git clone https://github.com/Atanusaha143/cc-attic
cd cc-attic
uv run python -m tests.fakehome ~/attic-demo
uv run cca --home ~/attic-demo
```

When you are done, `rm -r ~/attic-demo` removes it.

</details>

## What it finds

| Kind | What you see |
| --- | --- |
| **Skills, agents, commands** | yours and those of your projects, with the tokens they add to every session |
| **Plugins** | every place they are installed, and marketplaces nothing is installed from |
| **MCP servers** | and the connectors of your claude.ai account |
| **Projects** | the ones you used with Claude Code, with the chats, specs, plans and tool output inside them |
| **Claude Code's own data** | old versions, pasted text, background jobs, and chats of projects that are gone |

You don't have to remove a whole project. Open it with <kbd>enter</kbd>, and pick single files. It lists specs, plans
and designs, documents that Claude wrote, and every other Markdown file that git doesn't have:

<picture>
  <source media="(prefers-color-scheme: light)" srcset="assets/project-light.png">
  <img src="assets/project-dark.png" alt="A project with its specs and plans. Five look unused, and two are picked">
</picture>

## How it decides what is unused

Something is as old as its **newest** sign of use. It's suggested only when that is older than the limit.

| Kind | What counts as use | Limit |
| --- | --- | ---: |
| **Skills, agents, commands** | started or typed as `/name`, its files opened, a hook that runs it, or the program it is named after used in your terminal | 90&nbsp;days |
| **Plugins** | any of its skills, agents, commands or servers used | 30&nbsp;days |
| **MCP servers** | called by Claude | 30&nbsp;days |
| **Projects** | a changed file, a commit, a chat, opened from another chat or in your terminal | 180&nbsp;days |
| **Specs, plans, documents** | changed, opened by Claude, or named in your terminal | 90&nbsp;days |

- **Nothing is ever picked for you.** A suggestion is only a suggestion, and the box on the right shows the reason.
- **When the records don't go back far enough, it says so** and suggests nothing.
- A plugin that adds more than 1,000 tokens to every session is also suggested when you used it only once or twice.
- Some things are leftovers in any case: an old version of Claude Code, a marketplace nothing is installed from, or the
  chats of a project that is gone.
- It can't see everything. Reading a file in an editor, for example, leaves no sign. Press <kbd>k</kbd> on what you want
  to keep, and it's never suggested again.

Every limit can be changed: `cca set skill-days 60`. `cca settings` shows all of them.

## Keys

| Key | | Key | |
| --- | --- | --- | --- |
| <kbd>↑</kbd> <kbd>↓</kbd> | move | <kbd>t</kbd> | move what you picked to the Trash |
| <kbd>←</kbd> <kbd>→</kbd> | to the shelves, and back to the list | <kbd>u</kbd> | undo the last move |
| <kbd>space</kbd> | pick | <kbd>z</kbd> | open the Trash: restore, or delete now |
| <kbd>enter</kbd> | open a project or a plugin | <kbd>k</kbd> | keep it, so it's never suggested |
| <kbd>/</kbd> | search | <kbd>o</kbd> | turn a plugin off or on |
| <kbd>s</kbd> | sort | <kbd>?</kbd> | all other keys |

Prefer plain text? `cca report -s` prints the suggestions, and `cca report --json` gives you all of it for a script.

Three sets of colours: `cca set colours slate`, `lamp` or `paper`.

## Safe by design

- **It asks first**, shows everything that goes along, and starts on Cancel.
- **It warns you about what may be your only copy**, and lists that first. That is work that isn't on a remote, files
  that git ignores or doesn't know, and skills without a known source.
- **Your computer deletes files, not cc-attic.** They wait in the Mac Trash, or the Trash of your Linux desktop, until
  that is emptied. Until then <kbd>r</kbd> puts them back where they were, and never overwrites anything.
- **It stays on your computer.** It sends nothing anywhere and doesn't run in the background. Only the `claude` command
  may use the network, for example to install a plugin again.
- **It never touches** Claude's memory, your settings, `CLAUDE.md` files, credentials, hooks or key bindings. It only
  reads git, and never changes a repository.

<details>
<summary><b>More about the Trash</b></summary>

<br>

- Files are moved, never copied, so that frees no space until they are deleted.
- On a Mac that happens after 30 days when "Remove items from the Trash after 30 days" is on in Finder's settings.
  Otherwise they stay until the Trash is emptied.
- On a Mac, Put Back in Finder works too, but only for one file or folder at a time: a project comes back without its
  chats.
- Deleting something from cc-attic's list deletes only that. Everything else in your Trash stays.
- Plugins and MCP servers are removed and brought back with the `claude` command. A plugin may come back in a newer
  version, and you may have to sign in to a server again. cc-attic keeps their settings itself for 30 days, and forgets
  them the next time you open it after that. `cca set trash-days 90` changes that, and `0` turns it off. Data that a
  plugin saved goes to the Trash like any other file.

</details>

<details>
<summary><b>What stays, and why</b></summary>

<br>

- Files that belong to a git repository stay, unless you move the whole project.
- A project stays when something else needs it, such as an MCP server that runs from it, settings that are linked from
  it, or another git worktree.
- A worktree has to be removed with git, or with the app that made it. cc-attic shows you the command.
- Its own files are in `~/.cc-attic`, readable only by you. They can include the settings of MCP servers you removed,
  with their passwords.

</details>

<details>
<summary><b>Remove cc-attic</b></summary>

<br>

Open the app and press <kbd>z</kbd> first. Restore the plugins and MCP servers you still want, because that isn't
possible afterwards. If an older version left files there that cc-attic "keeps itself", restore those too: the last
command deletes them for good. All other files are in your computer's Trash and stay there. Then:

```sh
uv tool uninstall cc-attic
rm -r ~/.cc-attic     # your marks and notes, and what the app itself still keeps
```

</details>

## Development

```sh
uv run pytest         # every test runs in a made-up home, never in yours
uv run ruff check
```

Built with [Textual](https://textual.textualize.io). The tests run on macOS and Linux, with Python 3.11 and 3.14.

## License

[MIT](LICENSE). Not made by or affiliated with Anthropic.
