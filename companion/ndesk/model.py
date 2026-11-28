"""Desktop folder contents, grid positions, and thumbnails."""

import json
import os
import threading
from collections import deque

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject

QUERY_ATTRS = ",".join([
    "standard::name",
    "standard::display-name",
    "standard::icon",
    "standard::content-type",
    "standard::type",
    "standard::size",
    "standard::is-hidden",
    "standard::is-backup",
    "standard::is-symlink",
    "standard::symlink-target",
    "time::modified",
    "thumbnail::path",
    "thumbnail::is-valid",
])

THUMB_MAX_BYTES = 64 * 1024 * 1024


class DesktopItem:
    def __init__(self, directory, info):
        self.name = info.get_name()
        self.path = os.path.join(directory, self.name)
        self.gfile = Gio.File.new_for_path(self.path)
        self.uri = self.gfile.get_uri()
        self.content_type = info.get_content_type() or "application/octet-stream"
        self.is_dir = info.get_file_type() == Gio.FileType.DIRECTORY
        self.size = info.get_size()
        modified = info.get_modification_date_time()
        self.mtime = modified.to_unix() if modified is not None else 0
        self.is_symlink = info.get_is_symlink()
        self.symlink_target = info.get_symlink_target() if self.is_symlink else None
        self.display_name = info.get_display_name() or self.name
        self.gicon = info.get_icon()
        self.thumb_path = None
        if info.get_attribute_boolean("thumbnail::is-valid") or info.has_attribute("thumbnail::path"):
            path = info.get_attribute_byte_string("thumbnail::path")
            if path and os.path.exists(path):
                self.thumb_path = path
        self.app_info = None
        if self.name.endswith(".desktop") and not self.is_dir:
            try:
                app = Gio.DesktopAppInfo.new_from_filename(self.path)
            except TypeError:
                app = None
            if app is not None:
                self.app_info = app
                self.display_name = app.get_display_name() or self.display_name
                if app.get_icon() is not None:
                    self.gicon = app.get_icon()

    @property
    def is_image(self):
        return self.content_type.startswith("image/")

    @property
    def type_description(self):
        if self.app_info is not None:
            return Gio.content_type_get_description("application/x-desktop")
        return Gio.content_type_get_description(self.content_type)

    def sort_key(self, mode):
        name = self.display_name.casefold()
        if mode == "type":
            return (not self.is_dir, self.content_type, name)
        if mode == "size":
            return (not self.is_dir, -self.size, name)
        if mode == "modified":
            return (-self.mtime, name)
        return (not self.is_dir, name)


class Positions:
    """Saved layout by absolute path.

    {"cells": {path: [col, row]}, "pins": {path: "cell" | index}}: a "cell" pin keeps
    the item in its cell when arranging, an index pin keeps its place in the order.
    """

    def __init__(self, data_dir):
        self._path = os.path.join(data_dir, "positions.json")
        try:
            with open(self._path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            data = {}
        if "cells" not in data:
            # Up to 0.2: {folder: {filename: cell}}.
            data = {"cells": {os.path.join(folder, name): cell
                              for folder, cells in data.items() if isinstance(cells, dict)
                              for name, cell in cells.items()}}
        self._data = data
        self.cells = data["cells"]
        self.pins = data.setdefault("pins", {})
        self._save_source = 0

    def rekey(self, old, new):
        for table in (self.cells, self.pins):
            if old in table:
                table[new] = table.pop(old)
        self.save_soon()

    def forget(self, paths):
        for path in paths:
            self.cells.pop(path, None)
            self.pins.pop(path, None)
        self.save_soon()

    def save_soon(self):
        if self._save_source == 0:
            self._save_source = GLib.timeout_add(400, self._save)

    def _save(self):
        self._save_source = 0
        tmp = self._path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(self._data, handle, ensure_ascii=False)
            os.replace(tmp, self._path)
        except OSError:
            pass
        return GLib.SOURCE_REMOVE

    def flush(self):
        if self._save_source:
            GLib.source_remove(self._save_source)
            self._save()


def _under(path, roots):
    return any(path == root or path.startswith(root + os.sep) for root in roots)


class DesktopModel(GObject.Object):
    """Items from the desktop folder plus extra folders (their contents) and single files.

    Items are keyed by absolute path. New files, pastes, and drops go to `directory`.
    """

    __gsignals__ = {
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, data_dir):
        super().__init__()
        self.positions = Positions(data_dir)
        self.directory = None
        self.sources = ()
        self.show_hidden = False
        self.items = {}
        self._monitors = []
        self._reload_source = 0

    @property
    def cells(self):
        return self.positions.cells

    @property
    def pins(self):
        return self.positions.pins

    def set_sources(self, directory, extras, show_hidden):
        sources = (directory, *extras)
        if sources == self.sources and show_hidden == self.show_hidden:
            return
        self.directory = directory
        self.sources = sources
        self.show_hidden = show_hidden
        os.makedirs(directory, exist_ok=True)
        for monitor in self._monitors:
            monitor.cancel()
        self._monitors = []
        for path in sources:
            gfile = Gio.File.new_for_path(path)
            try:
                if os.path.isdir(path):
                    monitor = gfile.monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
                else:
                    # A single file: watch it even while it is missing, so it shows up when created.
                    monitor = gfile.monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, None)
            except GLib.Error:
                continue
            monitor.connect("changed", self._on_monitor)
            self._monitors.append(monitor)
        self.reload()

    def _on_monitor(self, _monitor, gfile, other, event):
        if event == Gio.FileMonitorEvent.RENAMED and other is not None:
            self.positions.rekey(gfile.get_path(), other.get_path())
        if event in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.ATTRIBUTE_CHANGED,
                     Gio.FileMonitorEvent.CREATED, Gio.FileMonitorEvent.DELETED, Gio.FileMonitorEvent.RENAMED,
                     Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.MOVED_OUT, Gio.FileMonitorEvent.CHANGED):
            self.reload_soon()

    def reload_soon(self, delay=150):
        if self._reload_source == 0:
            self._reload_source = GLib.timeout_add(delay, self._reload_timeout)

    def _reload_timeout(self):
        self._reload_source = 0
        self.reload()
        return GLib.SOURCE_REMOVE

    def _read_folder(self, folder, items):
        enumerator = Gio.File.new_for_path(folder).enumerate_children(QUERY_ATTRS, Gio.FileQueryInfoFlags.NONE, None)
        for info in enumerator:
            name = info.get_name()
            if not self.show_hidden and (name.startswith(".") or info.get_is_hidden() or info.get_is_backup()):
                continue
            item = DesktopItem(folder, info)
            items.setdefault(item.path, item)
        enumerator.close(None)

    def reload(self):
        items, unreadable = {}, []
        for path in self.sources:
            try:
                if path == self.directory or os.path.isdir(path):
                    self._read_folder(path, items)
                else:
                    info = Gio.File.new_for_path(path).query_info(QUERY_ATTRS, Gio.FileQueryInfoFlags.NONE, None)
                    items.setdefault(path, DesktopItem(os.path.dirname(path), info))
            except GLib.Error:
                unreadable.append(path)  # unmounted or missing for now: keep its positions
        self.items = items
        stale = [path for path in {*self.cells, *self.pins} if path not in items and not _under(path, unreadable)]
        if stale:
            self.positions.forget(stale)
        self.emit("changed")

    def set_cell(self, path, cell):
        self.cells[path] = [int(cell[0]), int(cell[1])]
        self.positions.save_soon()

    def set_pin(self, path, pin):
        """pin: "cell", an order index, or None to unpin."""
        if pin is None:
            self.pins.pop(path, None)
        else:
            self.pins[path] = pin
        self.positions.save_soon()


class Thumbnailer:
    """Decodes thumbnails on one worker thread that exits when its queue runs dry.

    Tiles keep their own texture, so nothing is cached here.
    """

    def __init__(self):
        self._queue = deque()
        self._lock = threading.Lock()
        self._busy = False

    def can_thumbnail(self, item):
        if item.is_dir or item.app_info is not None:
            return False
        # Videos and documents only show thumbnails a file manager already put in the
        # shared freedesktop cache (~/.cache/thumbnails); images are decoded directly.
        if item.thumb_path:
            return True
        if item.is_image:
            limit = 2 * 1024 * 1024 if item.content_type == "image/svg+xml" else THUMB_MAX_BYTES
            return item.size <= limit
        return False

    def request(self, item, size, callback):
        with self._lock:
            self._queue.append((item, size, callback))
            if self._busy:
                return
            self._busy = True
        threading.Thread(target=self._drain, name="thumb", daemon=True).start()

    def _drain(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._busy = False
                    return
                item, size, callback = self._queue.popleft()
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(item.thumb_path or item.path, size, size, True)
                pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
            except GLib.Error:
                continue
            GLib.idle_add(self._deliver, pixbuf, callback)

    @staticmethod
    def _deliver(pixbuf, callback):
        callback(Gdk.Texture.new_for_pixbuf(pixbuf))
        return GLib.SOURCE_REMOVE
