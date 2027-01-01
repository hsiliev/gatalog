"""Run the real window in a temporary HOME. Only the dialogs that wait for a person are replaced."""
import os
import sys
import tempfile
import time

HOME = tempfile.mkdtemp()
os.environ["GDK_DEBUG"] = "no-portals"      # file dialogs must not open on the real desktop
for _var in ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "GATALOG_CONFIG"):
    os.environ[_var] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from gatalog import app as application  # noqa: E402
from gatalog import dialogs, drives  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

REAL = {name: getattr(dialogs, name) for name in dir(dialogs) if not name.startswith("_")}
APP = application.App()
APP.register(None)
drives.list_drives = lambda: []


class Answers:
    """Stands in for the person: each dialog takes the next prepared answer and records what it was asked."""

    def __init__(self):
        self.asked, self.queue = [], []
        self.asked_details = []

    def _next(self, kind, asked, then):
        self.asked.append((kind, asked))
        answer = self.queue.pop(0) if self.queue else None
        if answer is not None:
            then(answer)

    def install(self):
        def alert(_parent, message, detail, _buttons, _cancel, then):
            self.asked_details.append(detail)
            self._next("alert", message, then)
        dialogs.alert = alert
        dialogs.error = lambda _p, message: self.asked.append(("error", str(message)))
        dialogs.open_files = lambda _p, title, _n, _pat, then: self._next("open", title, then)
        dialogs.save_file = lambda _p, title, folder, name, then: self._next("save", (folder, name), then)
        dialogs.select_folder = lambda _p, title, then: self._next("folder", title, then)
        dialogs.ask_text = lambda _p, title, _pr, default, _a, then: self._next("text", default, then)
        dialogs.properties = lambda _p, props: self.asked.append(("properties", props))
        dialogs.preferences = lambda _p, _prefs: self.asked.append(("preferences", None))


def pump(until=lambda: False, seconds=0.3):
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        context.iteration(False)
        time.sleep(0.002)


def window(*catalogs):
    """A fresh window (no remembered catalogs) with the given catalog files open, and its stand-in person."""
    prefs = os.path.join(HOME, "preferences.json")
    if os.path.exists(prefs):
        os.remove(prefs)
    answers = Answers()
    answers.install()
    win = application.Window(APP)
    win.present()
    for path in catalogs:
        win.open_catalog(path)
    pump()
    return win, answers


def widgets(root, kind):
    if isinstance(root, kind):
        yield root
    child = root.get_first_child()
    while child is not None:
        yield from widgets(child, kind)
        child = child.get_next_sibling()


def labels(root):
    return [w.get_text() for w in widgets(root, Gtk.Label) if w.get_mapped()]


def run(namespace):
    for name, test in list(namespace.items()):
        if name.startswith("test_"):
            test()
            for w in list(Gtk.Window.list_toplevels()):
                w.destroy()
            print("ok", name)
    print("OK")
