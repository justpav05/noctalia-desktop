"""Application: the layer-shell window, config/command watching, lifecycle."""

import fcntl
import json
import os
import signal
import sys
import time

from gi.repository import Gdk, Gio, GLib, Gtk
from gi.repository import Gtk4LayerShell as LayerShell

from .config import Config
from .controller import DesktopController
from .i18n import set_strings
from .model import DesktopModel
from .theme import ThemeManager
from .view import DesktopView

NAMESPACE = "noctalia-desktop"


def emit(**message):
    try:
        print(json.dumps(message, ensure_ascii=False), flush=True)
    except (BrokenPipeError, OSError):
        # The service is gone (Noctalia exited); nobody is left to draw for.
        os._exit(0)


class DesktopApp(Gtk.Application):
    def __init__(self, data_dir):
        super().__init__(application_id="dev.whyoolw.NoctaliaDesktop",
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.data_dir = data_dir
        self.config_path = os.path.join(data_dir, "config.json")
        self.command_path = os.path.join(data_dir, "command.json")
        self.started_ms = int(time.time() * 1000)
        self.config = None
        self.window = None
        self.view = None
        self._monitor_connector = None
        self._layer = None
        self._last_command = None
        self._parent = os.getppid()

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()
        self.theme = ThemeManager()
        self.model = DesktopModel(self.data_dir)
        self.controller = DesktopController(self, self.model, emit)

        self._dir_monitor = Gio.File.new_for_path(self.data_dir).monitor_directory(Gio.FileMonitorFlags.NONE, None)
        self._dir_monitor.connect("changed", self._on_data_changed)
        monitors = Gdk.Display.get_default().get_monitors()
        monitors.connect("items-changed", lambda *_a: self._ensure_window())
        GLib.timeout_add_seconds(2, self._check_parent)
        for signum in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signum, self._quit)

        self._load_config()
        self._read_command(initial=True)
        emit(event="ready", desktop=self.model.directory)

    def do_activate(self):
        pass

    def do_shutdown(self):
        self.model.positions.flush()
        Gtk.Application.do_shutdown(self)

    def _quit(self):
        self.model.positions.flush()
        self.quit()
        return GLib.SOURCE_REMOVE

    def _check_parent(self):
        if os.getppid() != self._parent:
            self._quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    # ---- config & commands -------------------------------------------------

    def _on_data_changed(self, _monitor, gfile, _other, event):
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED,
                         Gio.FileMonitorEvent.RENAMED, Gio.FileMonitorEvent.MOVED_IN):
            return
        name = gfile.get_basename()
        if name == "config.json":
            self._load_config()
        elif name == "command.json":
            self._read_command()

    def _load_config(self):
        config = Config.load(self.config_path)
        previous = self.config
        self.config = config
        set_strings(config.strings)
        self.theme.apply(config)
        self.model.set_sources(config.desktop_path, config.extra_sources, bool(config.show_hidden))
        self.controller.set_config(config)
        if previous is not None and previous.layout_key() != config.layout_key() and self.view is not None:
            self.view.sync(self.model.items)
        self._ensure_window()

    def _read_command(self, initial=False):
        try:
            with open(self.command_path, encoding="utf-8") as handle:
                command = json.load(handle)
        except (OSError, ValueError):
            return
        key = (command.get("seq"), command.get("at"))
        if key == self._last_command:
            return
        self._last_command = key
        if initial or (command.get("at") or 0) < self.started_ms:
            return
        name, arg = command.get("cmd"), command.get("arg")
        if name == "refresh":
            self.model.reload()
        elif name == "arrange" and self.view is not None:
            self.view.arrange(arg or "name")
        elif name == "quit":
            self._quit()

    # ---- window -----------------------------------------------------------

    def _pick_monitor(self):
        monitors = list(Gdk.Display.get_default().get_monitors())
        if not monitors:
            return None
        wanted = (self.config.monitor or "").strip()
        for monitor in monitors:
            if wanted and monitor.get_connector() == wanted:
                return monitor
        return monitors[0]

    def _ensure_window(self):
        if self.config is None:
            return
        monitor = self._pick_monitor()
        if monitor is None:
            return
        connector = monitor.get_connector()
        layer = self.config.layer
        if self.window is not None and (connector != self._monitor_connector or layer != self._layer):
            self._destroy_window()
        if self.window is None:
            self._create_window(monitor)
            self._monitor_connector = connector
            self._layer = layer
        self.window.set_visible(self.config.visible)

    def _create_window(self, monitor):
        window = Gtk.ApplicationWindow(application=self)
        window.add_css_class("nd-root")
        window.set_title("Desktop")
        LayerShell.init_for_window(window)
        LayerShell.set_namespace(window, NAMESPACE)
        LayerShell.set_layer(window, LayerShell.Layer.BACKGROUND if self.config.layer == "background"
                             else LayerShell.Layer.BOTTOM)
        for edge in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.LEFT, LayerShell.Edge.RIGHT):
            LayerShell.set_anchor(window, edge, True)
        LayerShell.set_exclusive_zone(window, 0)
        LayerShell.set_keyboard_mode(window, LayerShell.KeyboardMode.ON_DEMAND)
        LayerShell.set_monitor(window, monitor)
        view = DesktopView(self.controller)
        view.set_config(self.config)
        window.set_child(view)
        self.window = window
        self.view = view
        self.controller.attach(view)
        window.present()
        view.grab_focus()

    def _destroy_window(self):
        if self.view is not None:
            self.view.destroy_tiles()
        if self.window is not None:
            self.window.destroy()
        self.window = None
        self.view = None


def run(data_dir):
    os.makedirs(data_dir, exist_ok=True)
    lock = open(os.path.join(data_dir, "companion.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        emit(event="log", message="another desktop companion is already running")
        return 0
    Gtk.init()
    if not LayerShell.is_supported():
        emit(event="fatal", code="unsupported")
        return 1
    app = DesktopApp(data_dir)
    try:
        return app.run([sys.argv[0]])
    except Exception as error:
        emit(event="log", message=f"crashed: {type(error).__name__}: {error}")
        raise
