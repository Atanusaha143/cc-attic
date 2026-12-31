"""Moves things, puts them back, and turns plugins off, one after the other and away from the screen's own thread."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial
from typing import TYPE_CHECKING

from rich.text import Text
from textual.notifications import SeverityLevel

from cc_attic.facts import full_name, plural
from cc_attic.files import clean
from cc_attic.inventory import Inventory
from cc_attic.model import Item
from cc_attic.outcome import Outcome
from cc_attic.plugin_ops import PluginOps
from cc_attic.removal import Looked, check, move_all
from cc_attic.store import Store
from cc_attic.trash import Entry, Refused, Trash
from cc_attic.tui.confirm import AskDialog, ConfirmDialog
from cc_attic.tui.dialogs import TextDialog
from cc_attic.tui.trash_screen import DELETE, KEEP, RESTORE, SOON, ExpiredDialog
from cc_attic.words import days_left, size_text

if TYPE_CHECKING:
    from cc_attic.tui.app import AtticApp

Done = Callable[[], None]


class Mover:
    def __init__(self, app: AtticApp) -> None:
        self.app = app
        self.store: Store = app.store
        self.trash = Trash(app.env, app.store, app.now)
        self.ops = PluginOps(app.env, app.cli, self.trash, app.store)
        self.busy = ""  # what is being done right now
        self.count = len(self.trash.entries())
        self._last: list[Entry] = []  # what u puts back

    @property
    def can_undo(self) -> bool:
        return bool(self._last)

    # one thing at a time

    def allowed(self) -> bool:
        if self.app.read_only:
            self.app.notify(self.app.read_only, title="Nothing can be changed here", severity="warning")
        elif self.busy:
            self.app.notify("Wait a moment.", title=f"Still {self.busy}")
        return not self.app.read_only and not self.busy

    def start(self, busy: str, work: Callable[[], None], done: Done = lambda: None) -> None:
        self.busy = busy
        self.app.main.say_moving()

        def run() -> None:
            try:
                self.safely(work)
            finally:
                self.app.call_from_thread(self._stopped, done)

        self.app.run_worker(run, thread=True, group="moving")

    def safely(self, work: Callable[[], None]) -> None:
        """Does it, and reports what nobody expected without its text, which may hold the password of a server."""
        try:
            work()
        except Exception as error:
            self._say("That didn't work", f"Something unexpected went wrong ({type(error).__name__}).", problem=True)

    def _stopped(self, done: Done) -> None:
        self.busy = ""
        self.count = len(self.trash.entries())
        self.app.main.say_moving()
        done()

    # moving

    def ask(self, items: Sequence[Item], inv: Inventory, done: Done) -> None:
        """Asks about all of these, then moves what the user agreed to."""
        if not self.allowed():
            return
        if not items:
            self.app.notify("Press space on something to pick it.", title="Nothing is picked")
            return
        ids, looked = {i.id for i in items}, Looked(self.app.env, inv)

        def decided(chosen: list[Item] | None) -> None:
            if chosen and self.allowed():
                self.start("moving", partial(self._move, chosen, inv, done))

        look = partial(check, inv=inv, env=self.app.env, store=self.store, together=ids, looked=looked)
        self.app.push_screen(ConfirmDialog(items, look, self.store.settings["trash_days"]), decided)

    def _move(self, chosen: list[Item], inv: Inventory, done: Done) -> None:
        outcomes = move_all(chosen, inv, self.app.env, self.store, self.trash, self.ops)
        self.app.call_from_thread(self._moved, outcomes, done)

    def _moved(self, outcomes: list[Outcome], done: Done) -> None:
        gone = [o for o in outcomes if not o.error]
        entries = {o.entry.id: o.entry for o in gone if o.entry}
        self._last = list(entries.values()) or self._last
        self.app.main.drop({o.item.id for o in gone})
        done()
        moved, records = [o for o in gone if o.entry], [o for o in gone if not o.entry]
        if moved:
            size = sum(o.item.size or 0 for o in moved)
            self.app.notify(
                f"{size_text(size)}. Press u to undo.", title=f"Moved {plural(len(moved), 'thing')} to the Trash"
            )
        if records:
            self.app.notify(
                "They were in folders that no longer exist.", title=f"Cleaned up {plural(len(records), 'record')}"
            )
        if failed := [o for o in outcomes if o.error]:
            p, text = self.app.palette, Text()
            text.append(f"{plural(len(failed), 'thing')} stayed\n", f"bold {p.fg}")
            for outcome in failed:
                text.append(f"\n{clean(full_name(outcome.item))}\n", p.fg)
                text.append(f"  {clean(outcome.error or '', 400)}\n", p.dim)
            self.app.push_screen(TextDialog(text))

    # what is in the Trash

    def tidy(self) -> None:
        """When the app opens: puts right what was interrupted, before anything else looks at the files."""
        for text in self.trash.recover() + self.ops.recover():
            self.app.call_from_thread(partial(self.app.notify, text, title="From last time", markup=False, timeout=12))

    def expire(self) -> None:
        """When the app opens: deletes what has expired, and asks about what may be an only copy."""
        if self.app.read_only:
            return
        now, ask = self.trash.due()
        soon = [e for e in self.trash.entries() if e.expires and 0 < days_left(e.expires, self.app.now()) <= SOON]
        if soon and self.store.settings["trash_days"]:
            verb = "is" if len(soon) == 1 else "are"
            self.app.notify(
                "Press z to look.", title=f"{plural(len(soon), 'thing')} in the Trash {verb} deleted within {SOON} days"
            )
        if now:
            self.start("deleting what expired", partial(self._delete, now, lambda: None, "expired thing"))
        if ask:
            self.app.push_screen(ExpiredDialog(ask, self._about), lambda answers: self._answered(ask, answers or {}))

    def _about(self, entry: Entry) -> tuple[Text, Text]:
        p = self.app.palette
        where = self.app.env.short(entry.items[0].src) if entry.items else ""
        size = f"  {size_text(entry.size)}"
        return Text.assemble((clean(entry.title), f"bold {p.fg}"), (size, p.dim)), Text(clean(where), p.dim)

    def _answered(self, asked: Sequence[Entry], answers: dict[str, str]) -> None:
        def chosen(answer: str) -> list[Entry]:
            return [e for e in asked if answers.get(e.id) == answer]

        def then_delete() -> None:
            if delete := chosen(DELETE):
                many = delete[0].title if len(delete) == 1 else f"{len(delete)} things"
                self.ask_delete(delete, f"Delete {many} for good?", lambda: None)

        def work() -> None:
            for entry in chosen(KEEP):
                self._try(partial(self.trash.extend, entry.id), entry)
            back = [e for e in chosen(RESTORE) if self._try(partial(self.put_back, e), e)]
            if back:
                self._say(f"{plural(len(back), 'thing')} restored", ", ".join(e.title for e in back[:3]))
                self.app.call_from_thread(self.app.look_again)

        if chosen(KEEP) or chosen(RESTORE):
            self.start("sorting the Trash", work, then_delete)
        else:
            then_delete()

    def _say(self, title: str, text: str, problem: bool = False) -> None:
        """Shows a message, from another thread."""
        severity: SeverityLevel = "warning" if problem else "information"
        self.app.call_from_thread(partial(self.app.notify, text, title=title, severity=severity, markup=False))

    def _try(self, what: Callable[[], object], entry: Entry) -> bool:
        try:
            what()
        except Refused as error:
            self._say(f"{entry.title} is still in the Trash", str(error), problem=True)
            return False
        return True

    def restore(self, entry: Entry, stored: Sequence[str] | None, done: Done) -> None:
        def work() -> None:
            try:
                said = self.put_back(entry, stored)
            except Refused as error:
                self._say(f"{entry.title} is still in the Trash", str(error), problem=True)
            else:
                names = [i.src.name for i in entry.items if stored is not None and i.stored in stored]
                self._say(f"{clean(names[0]) if names else entry.title} is back", said)
                self.app.call_from_thread(self.app.look_again)

        self.start("putting it back", work, done)

    def extend(self, entry: Entry, done: Done) -> None:
        def work() -> None:
            if self._try(partial(self.trash.extend, entry.id), entry):
                text = "It stays until you delete it." if entry.expires is None else "It stays 30 days longer."
                self._say(entry.title, text)

        self.start("adding time", work, done)

    def ask_delete(self, entries: Sequence[Entry], title: str, done: Done) -> None:
        """Deleting an only copy takes more than a key: the user types the word."""
        copies = [e.title for e in entries if e.only_copy]
        size = size_text(sum(e.size for e in entries))
        lines = [f"This frees {size} and can't be undone."]
        if copies:
            lines += ["", "These may be the only copy:" if len(copies) > 1 else "This may be the only copy:"]
            lines += [f"  {clean(name)}" for name in copies[:10]]
            lines += [f"  and {len(copies) - 10} more"] if len(copies) > 10 else []

        def decided(yes: bool | None) -> None:
            if yes and self.allowed():
                self.start("deleting", partial(self._delete, entries, done, "thing"))

        self.app.push_screen(AskDialog(title, lines, "Delete", "delete" if copies else ""), decided)

    def _delete(self, entries: Sequence[Entry], done: Done, what: str) -> None:
        freed, count = 0, 0
        for entry in entries:
            try:
                freed += self.trash.delete(entry.id)
                count += 1
            except Refused as error:
                self._say(f"{entry.title} is still in the Trash", str(error), problem=True)
        if count:
            self._say(f"Deleted {plural(count, what)}", f"Freed {size_text(freed)}.")
        self.app.call_from_thread(done)

    # putting back

    def undo(self, done: Done) -> None:
        if not self.allowed():
            return
        if not self._last:
            self.app.notify("What you moved earlier is in the Trash.", title="Nothing to undo")
            return
        entries, self._last = self._last, []
        self.start("putting it back", partial(self._undo, entries, done))

    def put_back(self, entry: Entry, stored: Sequence[str] | None = None) -> str:
        """Restores one entry, or some of its files, and says anything the user should know. Raises Refused."""
        if entry.action:
            return self.ops.restore(entry)
        wanted = [i.src for i in entry.items if stored is None or i.stored in stored]
        back = self.trash.restore(entry.id, stored)
        other = [new for new, old in zip(back, wanted, strict=True) if new != old]
        return "".join(f"{clean(p.name)} was put next to what is there now. " for p in other)

    def _undo(self, entries: list[Entry], done: Done) -> None:
        said, failed = [], []
        for entry in entries:
            try:
                said.append(self.put_back(entry))
            except Refused as error:
                failed.append(f"{entry.title}: {error}")
        self.app.call_from_thread(self._undone, len(entries) - len(failed), said, failed, done)

    def _undone(self, count: int, said: list[str], failed: list[str], done: Done) -> None:
        if count:
            self.app.notify(" ".join(s for s in said if s), title=f"Put {plural(count, 'thing')} back", markup=False)
        for text in failed:
            self.app.notify(text, title="Still in the Trash", severity="warning", markup=False)
        self.app.look_again()
        done()

    # plugins off and on

    def turn(self, item: Item, name: str) -> None:
        if not self.allowed():
            return
        on = item.state == "off"
        lines = [*self.ops.before_turning(item, on), "It takes effect in new sessions. Nothing is removed."]

        def decided(yes: bool | None) -> None:
            if yes and self.allowed():
                self.start("asking claude", partial(self._turn, item, on))

        self.app.push_screen(
            AskDialog(f"Turn {'on' if on else 'off'} {name}?", lines, f"Turn {'on' if on else 'off'}"), decided
        )

    def _turn(self, item: Item, on: bool) -> None:
        try:
            said, state = self.ops.turn(item, on), "on" if on else "off"
        except Refused as error:
            self.app.call_from_thread(
                partial(self.app.notify, str(error), title="Nothing changed", severity="warning", markup=False)
            )
            return
        self.app.call_from_thread(self.app.main.turned, item, state)
        self.app.call_from_thread(partial(self.app.notify, said, markup=False))
