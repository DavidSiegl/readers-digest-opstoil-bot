"""The desktop window: the digest as pages of rows, with Sync and Review buttons, and a tray icon.

Started by `readers-digest gui` (cli.gui). Sync and review run as
readers-digest subprocesses, one at a time, so the window never blocks on
mail, Teams or the model, and a crash in either does not take it down.

Reads the state db as `show` does and opens no port: nothing but this
process can press its buttons. Its tray icon (tray.py) is on the session
bus, which only this user's processes can reach.
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from importlib.resources import as_file, files
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from readers_digest import ARCHIVE, EXIT_FAILED, EXIT_OK, __version__, failure_line  # noqa: E402
from readers_digest import config as config_  # noqa: E402
from readers_digest.config import Config, ConfigError  # noqa: E402
from readers_digest.digest import collect, midnight, previous_working_day  # noqa: E402
from readers_digest.gui import code_stamp, model  # noqa: E402
from readers_digest.gui.tray import Tray  # noqa: E402
from readers_digest.rules import Action  # noqa: E402
from readers_digest.store import Store, default_path  # noqa: E402

# Reverse-DNS id of the application, after the GitHub account the repository lives under. The .desktop
# file in contrib/desktop is named after it, and its StartupWMClass and README's `cp` line repeat it:
# change all four together.
APP_ID = "io.github.DavidSiegl.ToilDigest"
ICON_NAME = "readers-digest"
APP_NAME = "Toil Digest"
# The project's own name, README.md's title; the window goes by APP_NAME.
FULL_NAME = "A Reader's Digest Opstoil Bot"
# The timer may sync in the background; the db is cheap to read again.
RELOAD_S = 60
# xdg-email's exit status when it found no tool to compose mail with (xdg-email(1), EXIT CODES).
XDG_NO_TOOL = 3
# Seconds `gui --check` may take before a restart is given up: it imports GTK.
CHECK_S = 30
# A toast shows one line; a longer error is cut to this many characters.
TOAST_WIDTH = 200

CSS = b"""
.badge { padding: 1px 8px; border-radius: 999px; background: alpha(currentColor, 0.1); font-size: smaller; }
.badge.warn { background: alpha(@warning_bg_color, 0.35); }
.detail { font-size: smaller; }
"""


@dataclass(frozen=True)
class Options:
    """What the window was started with."""

    # The config file, read again at every reload: the store refolds every
    # ticket whenever it is opened with other rules than the last opener's,
    # so a window holding the rules it started with would undo each rule
    # change the timer's runs pick up.
    config: Path
    db: Path
    # The command line that runs readers-digest, with the global options: [python, -m, readers_digest, --config, …].
    cli: list[str]
    # The directory holding the icons, ICON_NAME.svg and the tray's attention one, as files GTK can read.
    icons: Path


@dataclass(frozen=True)
class _Command:
    """A readers-digest run waiting its turn (Window.run_cli)."""

    # What toasts and the spinner call it; two commands with the same name do the same thing.
    what: str
    args: list[str]
    # The output's last line says what happened, and the success toast shows it.
    say_last: bool


class Window(Adw.ApplicationWindow):
    """The main window: the digest's pages, the Review page, and the Sync and Review buttons.

    Closing it hides it while a tray shows the icon, and quits otherwise.
    """

    def __init__(self, app: "App", opts: Options):
        super().__init__(application=app, title=APP_NAME, default_width=960, default_height=760)
        self.opts = opts
        # The config as last read; a reload that cannot read it keeps this one and shows nothing new.
        self.cfg: Config = config_.load(opts.config)
        # The readers-digest command running now, by its name (_Command.what); None when none is.
        self.running: str | None = None
        # Commands asked for while another ran, started in turn as each ends.
        # Never non-empty while running is None. In memory only: a quit drops them.
        self.queued: list[_Command] = []
        # What needs the reader (View.actions), and what of it they have seen:
        # all of it, whenever the window had the focus. The rest lights the
        # tray icon's dot. In memory only, so after a restart everything
        # open counts as new once.
        self.actions: frozenset[str] = frozenset()
        self.seen: frozenset[str] = frozenset()
        # The last reload's digest in a line or two (model.summary), for the tray's tooltip.
        self.summary = ""
        # The package's files (code_stamp): code_started as they were when
        # this process loaded them, or as the last install a restart was
        # tried for; code_seen as the last tick found them. An install
        # replaces them under the window, which keeps running the old code
        # until it restarts.
        self.code_started = self.code_seen = code_stamp()

        self.stack = Adw.ViewStack()
        self.toasts = Adw.ToastOverlay()
        self.banner = Adw.Banner(use_markup=False)
        # The banner's button shows only while View.teams_login (reload).
        self.banner.connect("button-clicked", lambda _b: self.log_in_to_teams())
        self.footer = Gtk.Label(xalign=0, css_classes=["dim-label", "caption"], wrap=True,
                                margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)
        self.review_view = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                                        wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12, bottom_margin=12,
                                        left_margin=12, right_margin=12)

        header = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        self.spinner = Gtk.Spinner()
        self.sync_button = Gtk.Button(label="Sync", tooltip_text="Read new mail and chats (readers-digest sync)")
        self.sync_button.connect("clicked", lambda _b: self.run_cli("sync", ["sync"], say_last=True))
        self.review_button = Gtk.Button(label="Review",
                                        tooltip_text="Tag new mail and chats (readers-digest review): this sends "
                                                     "their text to the configured review command")
        self.review_button.set_sensitive(self.cfg.review.command is not None)
        self.review_button.connect("clicked", lambda _b: self.run_cli("review", ["review", "--quiet"]))
        reload = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Read the db again (Ctrl+R)")
        reload.connect("clicked", lambda _b: self.reload())
        logo = Gtk.Button(child=Gtk.Image(icon_name=ICON_NAME, pixel_size=24), css_classes=["flat"],
                          tooltip_text=f"About {APP_NAME}")
        logo.connect("clicked", lambda _b: self.about())
        header.pack_start(logo)
        header.pack_start(self.sync_button)
        header.pack_start(self.review_button)
        header.pack_start(self.spinner)
        header.pack_end(reload)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.banner)
        body.append(self.stack)
        self.stack.set_vexpand(True)
        body.append(Gtk.Separator())
        body.append(self.footer)
        self.toasts.set_child(body)

        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        self.set_content(view)

        self.connect("close-request", self._close)
        self.connect("notify::is-active", lambda *_: self._focused())

        action = Gio.SimpleAction(name="reload")
        action.connect("activate", lambda *_: self.reload())
        self.add_action(action)

        # The digest's pages, added by the first reload that reads the db;
        # _show_page keeps the Review page after them.
        self.pages: dict[str, Gtk.ScrolledWindow] = {}
        self.review_page = Gtk.ScrolledWindow(child=self.review_view, vexpand=True)
        self.stack.add_titled_with_icon(self.review_page, "review", "Review", "document-edit-symbolic")
        # What each page last showed, and the rows and folded groups the
        # reader has open (_keep_open): a reload must not close them.
        self.shown: dict[str, model.Page] = {}
        self.expanded: set[str] = set()
        self.reload()
        GLib.timeout_add_seconds(RELOAD_S, self._tick)

    def _close(self, _win: Gtk.Window) -> bool:
        # Into the tray while a bar shows it; quit otherwise, or the window
        # would be gone with nothing left to bring it back.
        tray = self.get_application().tray
        if tray is None or not tray.registered:
            return False
        self.set_visible(False)
        return True

    def _tick(self) -> bool:
        # Not in the middle of a run: its reload follows when it ends, and a
        # restart would lose its result.
        if self.running is None:
            # Restart once an install has replaced the code and then left it
            # alone for a tick, so a half-written package is never started.
            # The old code would refuse a db the new one upgraded.
            # A package that stays unreadable (None) has moved, as a
            # reinstall on another Python does: gui finds it again. A zip
            # archive is followed only at its path: one moved or deleted
            # fails the restart's check, and a toast says so.
            code = code_stamp()
            if code != self.code_started and code == self.code_seen:
                self.code_started = code  # one try per install; a failed one waits for the next
                self.get_application().restart()
            self.code_seen = code
            self.reload()
        return GLib.SOURCE_CONTINUE

    def reload(self) -> None:
        """Read the state db and review.md again and show what changed."""
        now = datetime.now().astimezone()
        try:
            self.cfg = config_.load(self.opts.config)
        except ConfigError as e:
            self.toast(f"cannot read the config: {failure_line(e)}")
            return
        self._busy(self.running)  # [review] command may have come or gone
        try:
            with Store(self.opts.db, self.cfg.rules) as s:
                d = collect(s, self.cfg, previous_working_day(now), now)
        except Exception as e:  # noqa: BLE001 - shown, and the window stays usable
            self.toast(f"cannot read {self.opts.db}: {failure_line(e)}")
            return
        v = model.build(d)
        self.set_title(f"{APP_NAME} · {v.title}")
        self.banner.set_title(" — ".join(v.banners))
        self.banner.set_revealed(bool(v.banners))
        self.banner.set_button_label("Log in to Teams" if v.teams_login else None)
        app = self.get_application()
        if app.tray is not None:
            app.tray.set_menu(app.tray_menu(v.teams_login))
        self.footer.set_label(v.footer)
        for page in v.pages:
            self._show_page(page)
        # A page the config no longer asks for, such as Teams turned off.
        for name in self.pages.keys() - {page.name for page in v.pages}:
            self.stack.remove(self.pages.pop(name))
            self.shown.pop(name, None)
        review = self._show_review()
        # A new review is news. hash() differs between runs, but `seen` does
        # not outlive the process either.
        self.actions = v.actions | ({f"review {hash(review)}"} if review is not None else set())
        self.summary = model.summary(v)
        self._mark()

    def _focused(self) -> None:
        # The timer may have synced since the last reload: read the db again
        # when the window gets the focus, so what is looked at is current.
        if self.is_active() and self.running is None:
            self.reload()
        else:
            self._mark()

    def _mark(self) -> None:
        if self.is_active():
            self.seen = self.actions
        tray = self.get_application().tray
        if tray is None:
            return
        new = bool(self.actions - self.seen)
        tray.set_attention(new)
        tray.set_tooltip(self.summary + ("\nNew since you last looked" if new else ""))

    def _show_page(self, page: model.Page) -> None:
        # Built anew only if it changed: new widgets would drop a text
        # selection the reader is making.
        if self.shown.get(page.name) == page:
            return
        self.shown[page.name] = page
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=12, margin_bottom=24,
                      margin_start=12, margin_end=12)
        for g in page.groups:
            box.append(_group(g, self, f"{page.name}\0{g.title}"))
        clamp = Adw.Clamp(child=box, maximum_size=1100)
        scroll = self.pages.get(page.name)
        if scroll is None:
            scroll = self.pages[page.name] = Gtk.ScrolledWindow(child=clamp, vexpand=True)
            # A stack lists its pages in the order they were added.
            visible = self.stack.get_visible_child_name()
            self.stack.remove(self.review_page)
            self.stack.add_titled_with_icon(scroll, page.name, page.title, page.icon)
            self.stack.add_titled_with_icon(self.review_page, "review", "Review", "document-edit-symbolic")
            # Stay where the reader was, unless this is the first digest page:
            # then the digest is shown rather than the Review page.
            if visible is not None and len(self.pages) > 1:
                self.stack.set_visible_child_name(visible)
        else:
            # Keep the reader's place across a reload.
            adj = scroll.get_vadjustment()
            pos = adj.get_value()
            scroll.set_child(clamp)
            GLib.idle_add(_restore, adj, pos)
        sp = self.stack.get_page(scroll)
        sp.set_badge_number(page.count)
        sp.set_needs_attention(page.name in ("mail", "teams") and page.count > 0)

    def _show_review(self) -> str | None:
        """Show review.md; returns its text, or None when there is none to read."""
        p = self.opts.db.parent / "review.md"
        review = None
        try:
            text = review = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ("No review yet. Press Review to have the model tag the new mail and chats."
                    if self.cfg.review.command else "Review is off: set [review] command in the config.")
        except OSError as e:
            text = f"cannot read {p}: {e}"
        buf = self.review_view.get_buffer()
        if buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False) != text:
            buf.set_text(text)
        return review

    def run_cli(self, what: str, args: list[str], say_last: bool = False) -> None:
        """Run readers-digest `args` in the background once the commands before it have ended; a toast says how it went.

        One command runs at a time; one asked for while another runs waits
        its turn, and runs whether those before it succeed or fail. One named
        `what` that is queued already moves to the end of the queue, so that
        it runs after the commands asked for since (log_in_to_teams' sync
        must follow its login); one asked for while it runs is queued to run
        again, as what it reads may have changed since it started.
        say_last: on success, the toast shows the output's last line.
        """
        waiting = [c for c in self.queued if c.what != what]
        moved = len(waiting) < len(self.queued)
        self.queued = [*waiting, _Command(what, args, say_last)]
        if self.running:
            before = ", ".join([self.running, *(c.what for c in waiting)])
            self.toast(f"{what} {'moved to the end of the queue' if moved else 'queued'}: it runs after {before}")
            self._busy(self.running)
            return
        self._next()

    def log_in_to_teams(self) -> None:
        """Queue teams-login, which opens Microsoft's sign-in in a browser window, then a sync (run_cli).

        The sync runs even when the login fails; its banner then says why.
        """
        self.run_cli("teams-login", ["teams-login"])
        self.run_cli("sync", ["sync"], say_last=True)

    def _next(self) -> None:
        # Start the first queued command that can start; one that cannot is
        # dropped with its toast, and the next one tried.
        while self.queued and self.running is None:
            c = self.queued.pop(0)
            try:
                proc = Gio.Subprocess.new([*self.opts.cli, *c.args],
                                          Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_MERGE)
            except GLib.Error as e:
                self.toast(f"cannot start {c.what}: {e.message}")
                continue
            self._busy(c.what)
            proc.communicate_utf8_async(None, None, self._done, c)

    def _done(self, proc: Gio.Subprocess, result: Gio.AsyncResult, c: _Command) -> None:
        try:
            _ok, out, _err = proc.communicate_utf8_finish(result)
        except GLib.Error as e:
            out = e.message
        self._busy(None)
        lines = [line for line in (out or "").splitlines() if line.strip()]
        if proc.get_successful():
            self.toast(f"{c.what} done" + (f": {lines[-1]}" if c.say_last and lines else ""))
        else:
            # The tool's own error lines start with its name.
            errors = [line for line in lines if line.startswith("readers-digest: ")]
            last = (errors or lines)[-1] if lines else f"exit {proc.get_exit_status()}"
            self.toast(f"{c.what} failed: {last[:TOAST_WIDTH]}", timeout=0)
        self.reload()
        self._next()

    def _busy(self, what: str | None) -> None:
        self.running = what
        self.sync_button.set_sensitive(what is None)
        self.review_button.set_sensitive(what is None and self.cfg.review.command is not None)
        self.spinner.set_spinning(what is not None)
        then = f"; then {', '.join(c.what for c in self.queued)}" if self.queued else ""
        self.spinner.set_tooltip_text(f"{what} running{then}" if what else None)

    def toast(self, text: str, timeout: int = 4) -> None:
        """Show `text` as a toast for `timeout` seconds, 0 until closed."""
        # Markup off before the text is set: it may be a command's output (_plain says why).
        t = Adw.Toast(timeout=timeout)
        t.set_use_markup(False)
        t.set_title(text)
        self.toasts.add_toast(t)

    def snooze(self, ticket: str, until: datetime | None) -> None:
        """Snooze Row.ticket `ticket` until `until`, None for good, by running readers-digest snooze (run_cli)."""
        self.run_cli(*model.snooze_command(ticket, until), say_last=True)

    def unsnooze(self, ticket: str) -> None:
        """End the snooze of Row.ticket `ticket` by running readers-digest unsnooze (run_cli)."""
        self.run_cli(*model.unsnooze_command(ticket), say_last=True)

    def copy(self, text: str, what: str) -> None:
        """Put `text` on the clipboard and toast "copied <what>"."""
        Gdk.Display.get_default().get_clipboard().set(text)
        self.toast(f"copied {what}")

    def about(self) -> None:
        """Show the About dialog."""
        Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=ICON_NAME,
            version=__version__,
            developer_name="David Siegl",
            copyright="© 2026 David Siegl",  # as LICENSE says
            license_type=Gtk.License.MIT_X11,
            website="https://github.com/DavidSiegl/readers-digest-opstoil-bot",
            comments=f"{FULL_NAME}: your open tickets, new mail and unread Teams chats, read without changing a thing. "
                     "Review sends new mail and chats to the command the config names.",
        ).present(self)

    def open_link(self, uri: str) -> None:
        """Open `uri` with the reader's handler for it: a web page in the browser, a mailto: URI in the mail client.

        Returns at once; a toast says so if nothing opened it.
        """
        self._launch(uri, lambda: self.toast("Nothing could open the link"))

    def _launch(self, uri: str, failed: Callable[[], None]) -> None:
        """Hand `uri` to its handler without waiting, calling `failed()` if none opened it."""
        def done(launcher: Gtk.UriLauncher, res: Gio.AsyncResult) -> None:
            try:
                launcher.launch_finish(res)
            except GLib.Error:
                failed()

        Gtk.UriLauncher(uri=uri).launch(self, None, done)

    def write_reply(self, reply: model.Reply, text: str) -> None:
        """Open a new message to `reply.to`, titled `reply.subject`, with the plain text `text` as its body, in the
        reader's mail client, for the reader to send from there.

        Returns at once. If no mail client opened it, `text` goes on the clipboard and a toast says so, so the
        reader's edit is not lost; the clipboard may be set long after, as below.
        """
        uri = model.reply_uri(reply, text)

        def lost() -> None:
            self.copy(text, "the reply: no mail client opened it")

        # xdg-email knows mail clients' own ways in (Thunderbird's -compose); when it finds no tool at all, the
        # URI's handler gets a try. It may run the client in the foreground and exit with the client's status,
        # perhaps hours later, so any other failure only saves the text: trying again could open a second message.
        try:
            proc = Gio.Subprocess.new(["xdg-email", uri], Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self._launch(uri, lost)
            return

        def done(p: Gio.Subprocess, res: Gio.AsyncResult) -> None:
            try:
                p.wait_finish(res)
            except GLib.Error:
                lost()
                return
            if p.get_if_exited() and p.get_exit_status() == XDG_NO_TOOL:
                self._launch(uri, lost)
            elif not p.get_successful():
                lost()

        proc.wait_async(None, done)


def _restore(adj: Gtk.Adjustment, pos: float) -> bool:
    adj.set_value(pos)
    return GLib.SOURCE_REMOVE


def _keep_open(widget: Gtk.Expander | Adw.ExpanderRow, key: str, win: Window) -> None:
    """Open `widget` if the reader had it open before the last rebuild, and note when they open or close it.

    `key` names it across rebuilds: the page, the group's title, the row's key.
    """
    widget.set_expanded(key in win.expanded)

    def changed(w, _param) -> None:
        if w.get_expanded():
            win.expanded.add(key)
        else:
            win.expanded.discard(key)

    widget.connect("notify::expanded", changed)


def _group(g: model.Group, win: Window, key: str) -> Gtk.Widget:
    """A heading and a boxed list. Titles are plain labels: they may hold mail text."""
    rows = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, css_classes=["boxed-list"])
    if not g.rows:
        rows.append(_plain(Adw.ActionRow(css_classes=["dim-label"]), "None"))
    for r in g.rows:
        rows.append(_row(r, win, f"{key}\0{r.key or r.title}"))
    heading = Gtk.Label(label=f"{g.title} ({len(g.rows)})", xalign=0, css_classes=["heading"],
                        margin_top=12, margin_bottom=6, use_markup=False)
    if not g.folded:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(heading)
        box.append(rows)
        return box
    folded = Gtk.Expander(label_widget=heading, child=rows)
    _keep_open(folded, key, win)
    return folded


def _plain(row: Adw.PreferencesRow, title: str, subtitle: str = "") -> Adw.PreferencesRow:
    """Set the row's text as plain text.

    Markup has to be off before the text is set: a row built with title=…,
    use_markup=False parses the title as markup first, and mail text with an
    `&` or `<` in it is then dropped or misread.
    """
    row.set_use_markup(False)
    row.set_title(title)
    if subtitle:
        row.set_subtitle(subtitle)
    return row


def _row(r: model.Row, win: Window, key: str) -> Gtk.Widget:
    if r.details:
        row = _plain(Adw.ExpanderRow(), r.title, r.subtitle)
        _keep_open(row, key, win)
        for d in r.details:
            row.add_row(_plain(Adw.ActionRow(title_lines=0, title_selectable=True, css_classes=["detail"]), d))
    else:
        row = _plain(Adw.ActionRow(subtitle_lines=2), r.title, r.subtitle)
    add = row.add_suffix
    if r.warn:
        row.add_css_class("warning")
    for b in r.badges:
        add(Gtk.Label(label=b.text, use_markup=False, valign=Gtk.Align.CENTER,
                      css_classes=["badge", "warn"] if b.warn else ["badge"]))
    if r.draft:
        add(_draft_button(r.draft, r.reply, win))
    if r.link:
        add(_button("adw-external-link-symbolic", "Open", partial(win.open_link, r.link)))
    if r.actions:
        add(_actions_button(r.actions, win))
    if r.ticket is not None and r.snoozed:
        add(_button("edit-undo-symbolic", "Unsnooze: list it again", partial(win.unsnooze, r.ticket)))
    elif r.ticket is not None:
        add(_snooze_button(r.ticket, win))
    return row


def _button(icon: str, tooltip: str, clicked: Callable[[], None]) -> Gtk.Button:
    """A flat icon button at the end of a row that calls `clicked()` when pressed."""
    btn = Gtk.Button(icon_name=icon, valign=Gtk.Align.CENTER, css_classes=["flat"], tooltip_text=tooltip)
    btn.connect("clicked", lambda _b: clicked())
    return btn


def _choice(label: str, clicked: Callable[[], None]) -> Gtk.Button:
    """A flat button labelled `label` in a popover, calling `clicked()` when pressed."""
    btn = Gtk.Button(label=label, css_classes=["flat"])
    btn.connect("clicked", lambda _b: clicked())
    return btn


def _draft_button(draft: str, reply: model.Reply | None, win: Window) -> Gtk.Button:
    """The button for a row's `draft`: one that opens it for editing when it has a `reply`, else one that copies it."""
    if reply:
        return _button("mail-reply-sender-symbolic", "Reply: edit the model's draft, then open it in your mail client",
                       partial(_reply_dialog, reply, draft, win))
    return _button("edit-paste-symbolic", "Copy the model's reply draft, to paste where you answer",
                   partial(win.copy, draft, "the draft"))


def _reply_dialog(reply: model.Reply, draft: str, win: Window) -> None:
    """Show `draft` for editing, with buttons that copy the edited text or hand it to win.write_reply."""
    # A text buffer holds plain text, so mail text in the draft is never read as markup.
    editor = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12, bottom_margin=12, left_margin=12,
                          right_margin=12)
    editor.get_buffer().set_text(draft)
    dialog = Adw.Dialog(content_width=640, content_height=480)
    dialog.set_title(f"{reply.subject} → {reply.to}")

    def edited() -> str:
        buf = editor.get_buffer()
        return buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)

    def send() -> None:
        win.write_reply(reply, edited())
        dialog.close()

    bar = Gtk.Box(spacing=6, halign=Gtk.Align.END, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
    copy_btn = Gtk.Button(label="Copy")
    copy_btn.connect("clicked", lambda _b: win.copy(edited(), "the reply"))
    send_btn = Gtk.Button(label="Open in mail client", css_classes=["suggested-action"])
    send_btn.connect("clicked", lambda _b: send())
    bar.append(copy_btn)
    bar.append(send_btn)
    view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=editor, vexpand=True))
    view.add_top_bar(Adw.HeaderBar())
    view.add_bottom_bar(bar)
    dialog.set_child(view)
    dialog.present(win)


def _actions_button(actions: tuple[Action, ...], win: Window) -> Gtk.MenuButton:
    """A button whose popover lists `actions` by label, each opening its page in the browser."""
    popover = Gtk.Popover()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6, margin_start=6,
                  margin_end=6)

    def open_page(url: str) -> None:
        popover.popdown()
        win.open_link(url)

    for a in actions:
        box.append(_choice(a.label, partial(open_page, a.url)))
    popover.set_child(box)
    return Gtk.MenuButton(icon_name="view-more-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                          tooltip_text="Do something in the ticket system: opens its page", popover=popover)


def _snooze_button(ticket: str, win: Window) -> Gtk.MenuButton:
    """A button whose popover snoozes Row.ticket `ticket`: model.snooze_choices, or until a day picked on a calendar.

    A choice's day is worked out when it is pressed, so a popover left open
    past midnight still snoozes until the right tomorrow.
    """
    popover = Gtk.Popover()
    button = Gtk.MenuButton(icon_name="alarm-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                            tooltip_text="Snooze: leave it out until a day, or until its state changes",
                            popover=popover)

    def snooze(until: datetime | None) -> None:
        popover.popdown()
        win.snooze(ticket, until)

    def choose(i: int) -> None:
        snooze(model.snooze_choices(datetime.now().astimezone())[i][1])

    def fill(_button: Gtk.MenuButton) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6,
                      margin_start=6, margin_end=6)
        for i, (label, _until) in enumerate(model.snooze_choices(datetime.now().astimezone())):
            box.append(_choice(label, partial(choose, i)))
        # Rebuilt on each open, so it starts on the day after the one it opens on.
        calendar = Gtk.Calendar()
        tomorrow = date.today() + timedelta(days=1)
        calendar.select_day(GLib.DateTime.new_local(tomorrow.year, tomorrow.month, tomorrow.day, 0, 0, 0))
        box.append(calendar)
        picked = Gtk.Button(label="Until the day picked")

        def on_picked(_b) -> None:
            d = calendar.get_date()
            day = date(d.get_year(), d.get_month(), d.get_day_of_month())
            # The command refuses a snooze that has ended already.
            if day <= date.today():
                win.toast("Pick a day after today")
                return
            snooze(midnight(day))

        picked.connect("clicked", on_picked)
        box.append(picked)
        popover.set_child(box)

    button.set_create_popup_func(fill)
    return button


class App(Adw.Application):
    """The application: one window, kept while hidden in the tray, and the tray icon.

    A second start raises the running window instead of opening another.
    """

    def __init__(self, opts: Options, hidden: bool = False):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.opts = opts
        # Only the first activation can start hidden; a later one raises the window.
        self.hidden = hidden
        # The tray icon; None without a session bus.
        self.tray: Tray | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        display = Gdk.Display.get_default()
        Gtk.IconTheme.get_for_display(display).add_search_path(str(self.opts.icons))
        Gtk.Window.set_default_icon_name(ICON_NAME)
        css = Gtk.CssProvider()
        css.load_from_data(CSS, -1)
        Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        quit_ = Gio.SimpleAction(name="quit")
        quit_.connect("activate", lambda *_: self.quit())
        self.add_action(quit_)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("win.reload", ["<Control>r", "F5"])
        conn = self.get_dbus_connection()
        if conn is not None:
            self.tray = Tray(conn, APP_ID, APP_NAME, ICON_NAME, self.opts.icons, activate=self.activate,
                             menu=self.tray_menu(teams_login=False))

    def tray_menu(self, teams_login: bool) -> list[tuple[str | None, Callable[[], None] | None]]:
        """The tray's menu, as Tray takes it; `teams_login` adds "Log in to Teams" (View.teams_login)."""
        return [
            ("Open", self.activate),
            ("Sync", lambda: self._window().run_cli("sync", ["sync"], say_last=True)),
            *([("Log in to Teams", lambda: self._window().log_in_to_teams())] if teams_login else []),
            (None, None),
            ("Quit", self.quit),
        ]

    def do_shutdown(self) -> None:
        if self.tray is not None:
            self.tray.close()
        Adw.Application.do_shutdown(self)

    def do_activate(self) -> None:
        # A second `readers-digest gui`, and a click on the tray icon, raise
        # the window. Started --hidden (at login), the window is built, since
        # it keeps the tray icon's dot and tooltip current, but not shown.
        win = self._window()
        if self.hidden:
            self.hidden = False
            return
        win.present()

    def restart(self) -> None:
        """Replace this process with the window the code now installed draws, shown or hidden as it is now.

        Goes through the CLI's `gui`, which finds the package wherever the
        install put it, or a zip archive where the last one was. When `gui --check` fails (a config that does not
        load, an install that does not import), this window stays and a
        toast says why. Blocks for as long as that check runs.
        """
        win = self.get_active_window()
        hidden = win is None or not win.get_visible()
        argv = [*self.opts.cli, "gui", *(["--hidden"] if hidden else [])]

        def say(why: str) -> None:
            if win is not None:
                win.toast(f"not restarting into the new install: {why}", timeout=0)

        try:
            p = subprocess.run([*argv, "--check"], capture_output=True, text=True, timeout=CHECK_S)
        except (OSError, subprocess.TimeoutExpired) as e:
            return say(failure_line(e))
        if p.returncode != 0:
            detail = (p.stderr or p.stdout).strip().splitlines()
            return say(detail[-1] if detail else f"gui --check exited {p.returncode}")
        if self.tray is not None:
            self.tray.close()
            self.tray = None
        try:
            os.execv(argv[0], argv)
        except OSError as e:
            say(f"{failure_line(e)} (the tray icon is gone until the window restarts)")

    def _window(self) -> Window:
        # Hidden in the tray, the window still exists: closing only hides it.
        return self.get_active_window() or Window(self, self.opts)


def main(argv: list[str] | None = None) -> int:
    """Run the window until it quits, with the options in `argv` (default: sys.argv[1:]); returns an exit status.

    A config that cannot be loaded is reported on stderr and returns EXIT_FAILED.
    With --check, returns EXIT_OK once the window's code and the config have loaded.
    """
    p = argparse.ArgumentParser(prog="readers-digest gui")
    p.add_argument("--cli-python", required=True, help="the Python that runs readers-digest for sync and review")
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--db", type=Path, default=None)
    p.add_argument("--hidden", action="store_true", help="start in the tray, without opening the window")
    p.add_argument("--check", action="store_true", help="exit 0 once the window could start")
    args = p.parse_args(argv)
    path = args.config or config_.default_path()
    try:
        config_.load(path)  # to fail here, on stderr, rather than in the window
    except ConfigError as e:
        print(f"readers-digest: {e}", file=sys.stderr)
        return EXIT_FAILED
    if args.check:
        return EXIT_OK
    cli = [args.cli_python, "-m", "readers_digest"]
    cli += ["--config", str(args.config)] if args.config else []
    cli += ["--db", str(args.db)] if args.db else []
    # Run from a zip archive, the icons are copied out for the window's
    # lifetime, and left behind by a restart or a kill.
    with ExitStack() as stack:
        try:
            icons = stack.enter_context(as_file(files(__package__) / "icons"))
        except OSError as e:
            print(f"readers-digest: cannot copy the icons out of {ARCHIVE}: {e}", file=sys.stderr)
            return EXIT_FAILED
        opts = Options(path, args.db or default_path(), cli, icons)
        # GApplication must not see our own options.
        return App(opts, args.hidden).run([sys.argv[0]])
