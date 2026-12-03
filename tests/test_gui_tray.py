"""gui.tray's dbusmenu against a stand-in for PyGObject and a fake bus: what a bar is sent, not GTK."""

import importlib
import sys
import types
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import pytest

import readers_digest.gui


class GLibError(Exception):
    message = "no such file"


class Variant(NamedTuple):
    """GLib.Variant, kept as the pair it was made of."""

    signature: str
    unpacked: object


@pytest.fixture
def tray(monkeypatch):
    """readers_digest.gui.tray, imported over a stand-in `gi` whose Variant is a (signature, value) pair."""
    glib = types.SimpleNamespace(Error=GLibError, Variant=Variant,
                                 markup_escape_text=lambda s: s, idle_add=lambda f, *a: f(*a), SOURCE_REMOVE=False)

    def no_icon(*_):
        raise GLibError

    gdkpixbuf = types.SimpleNamespace(Pixbuf=types.SimpleNamespace(new_from_file_at_size=no_icon))
    repository = types.ModuleType("gi.repository")
    repository.GLib, repository.Gio, repository.GdkPixbuf = glib, mock.MagicMock(), gdkpixbuf
    gi = types.ModuleType("gi")
    gi.require_version = lambda *_: None
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    # Later tests must find tray as it was before: not imported over this stand-in.
    module = sys.modules.pop("readers_digest.gui.tray", None)
    attr = getattr(readers_digest.gui, "tray", None)
    yield importlib.import_module("readers_digest.gui.tray")
    sys.modules.pop("readers_digest.gui.tray", None)
    if hasattr(readers_digest.gui, "tray"):
        delattr(readers_digest.gui, "tray")
    if module is not None:
        sys.modules["readers_digest.gui.tray"] = module
    if attr is not None:
        readers_digest.gui.tray = attr


class Bus:
    """A session-bus connection that keeps the signals sent on it as (path, interface, name, args)."""

    def __init__(self):
        self.signals = []

    def register_object(self, *_):
        return 1

    def emit_signal(self, _dest, path, iface, name, args):
        self.signals.append((path, iface, name, args))


class Invocation:
    """A D-Bus method call's invocation, keeping what the method returned."""

    def return_value(self, value):
        self.returned = value


def layout(tray, t, bus):
    """What GetLayout answers: (revision, the labels of the root's children, None for a separator)."""
    inv = Invocation()
    t._menu_call(bus, "", tray.MENU_PATH, "", "GetLayout", None, inv)
    _sig, (revision, (_root, _props, children)) = inv.returned
    return revision, [props.get("label", (None, None))[1] for _sig, (_i, props, _c) in children]


def test_a_menu_whose_entries_change_tells_the_bar_to_fetch_it_again(tray):
    bus, clicked = Bus(), []
    t = tray.Tray(bus, "app", "Toil Digest", "icon", Path("/nonexistent"), activate=lambda: None,
                  menu=[("Open", lambda: None), (None, None), ("Quit", lambda: None)])
    first = layout(tray, t, bus)
    t.set_menu([("Open", lambda: None), (None, None), ("Quit", lambda: None)])
    assert bus.signals == [] and layout(tray, t, bus) == first
    t.set_menu([("Open", lambda: None), ("Log in to Teams", lambda: clicked.append(1)), (None, None),
                ("Quit", lambda: None)])
    revision = first[0] + 1
    assert bus.signals == [(tray.MENU_PATH, "com.canonical.dbusmenu", "LayoutUpdated", ("(ui)", (revision, 0)))]
    assert layout(tray, t, bus) == (revision, ["Open", "Log in to Teams", None, "Quit"])
    t._click(2)
    assert clicked == [1]
