"""Desktop actions: context menus, opening, clipboard, rename, properties."""

import os
import threading
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from .clipboard import FileClipboard
from .fileops import FileOps, split_ext
from .i18n import t
from .menu import Item, PopupMenu, Submenu
from .model import Thumbnailer

OPEN_WITH_LIMIT = 10
RENDER_ENV = ("GSK_RENDERER", "GDK_DISABLE")


def _human_size(size):
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _dir_usage(path):
    total, count = 0, 0
    for root, dirs, files in os.walk(path, onerror=lambda _e: None):
        count += len(dirs) + len(files)
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                pass
    return count, total


class DesktopController:
    def __init__(self, app, model, emit):
        self.app = app
        self.model = model
        self.emit = emit
        self.view = None
        self.config = None
        self.thumbnailer = Thumbnailer()
        self.fileops = FileOps(lambda message: self.notify(t("op_failed"), message, error=True))
        self.clipboard = FileClipboard(Gdk.Display.get_default())
        self._cut = set()
        self._pending_rename = None
        self._popover = None
        model.connect("changed", self._on_model_changed)

    # ---- wiring -----------------------------------------------------------

    def attach(self, view):
        self.view = view
        if self.config is not None:
            view.set_config(self.config)
            view.sync(self.model.items)

    def set_config(self, config):
        self.config = config
        if self.view is not None:
            self.view.set_config(config)

    def notify(self, title, body="", error=False):
        self.emit(event="notify", title=title, body=body, error=error)

    def _on_model_changed(self, _model):
        if self.view is None:
            return
        self.view.sync(self.model.items)
        self.view.mark_cut(self._cut & self.model.items.keys())
        if self._pending_rename and self._pending_rename in self.view.tiles:
            path, self._pending_rename = self._pending_rename, None
            self.view.set_selection([path], anchor=path)
            GLib.idle_add(self.start_rename, self.model.items[path])

    def refresh(self):
        self.model.reload()

    def request_thumbnail(self, tile):
        item = tile.item
        if not self.config.thumbnails or not self.thumbnailer.can_thumbnail(item):
            tile.clear_texture()
            return
        size = int(self.config.icon_size) * max(1, self.view.get_scale_factor())

        def done(texture):
            if tile.item is not None and tile.item.path == item.path:
                tile.set_texture(texture)

        self.thumbnailer.request(item, size, done)

    def pin(self, items, mode):
        """mode: "cell", "order", or None to unpin."""
        pins = {item.path: self.view.order_index(item.path) if mode == "order" else mode for item in items}
        for path, pin in pins.items():
            self.model.set_pin(path, pin)
        self.view.queue_draw()

    def is_cut(self, path):
        return path in self._cut

    # ---- launching --------------------------------------------------------

    def _launch_context(self):
        context = Gdk.Display.get_default().get_app_launch_context()
        # main.py sets these for the companion only; launched apps pick their own renderer.
        for name in RENDER_ENV:
            context.unsetenv(name)
        return context

    def open_items(self, items):
        for item in items:
            try:
                if item.app_info is not None:
                    item.app_info.launch([], self._launch_context())
                else:
                    Gio.AppInfo.launch_default_for_uri(item.uri, self._launch_context())
            except GLib.Error as error:
                self.notify(t("launch_failed"), f"{item.display_name}: {error.message}", error=True)

    def open_with(self, items, app):
        try:
            app.launch([item.gfile for item in items], self._launch_context())
        except GLib.Error as error:
            self.notify(t("launch_failed"), error.message, error=True)

    def launch_app_with(self, app_item, paths):
        try:
            app_item.app_info.launch([Gio.File.new_for_path(p) for p in paths], self._launch_context())
        except GLib.Error as error:
            self.notify(t("launch_failed"), error.message, error=True)

    def open_terminal(self, directory):
        # The service runs it through noctalia.runInTerminal, which picks the terminal.
        self.emit(event="terminal", dir=directory)

    # ---- file actions -----------------------------------------------------

    def trash(self, items):
        # Reload as soon as the move finishes instead of waiting for the file monitor.
        self.fileops.trash([item.path for item in items], lambda _placed: self.model.reload_soon(20))

    def clip(self, items, cut):
        paths = [item.path for item in items]
        self.clipboard.set_files(paths, cut)
        self._cut = set(paths) if cut else set()
        self.view.mark_cut(set(paths) if cut else set())

    def paste(self, cell, dest=None):
        dest = dest or self.model.directory

        def got(paths, cut):
            if not paths:
                return
            self.transfer(paths, dest, move=cut, place_at=cell)
            if cut:
                self.clipboard.clear()
                self._cut = set()
                self.view.mark_cut(set())

        self.clipboard.read_files(got)

    def transfer(self, paths, dest, move, place_at=None):
        def done(placed):
            if place_at is not None and os.path.abspath(dest) == os.path.abspath(self.model.directory):
                self.view.place_near([os.path.join(dest, name) for name in placed.values()], place_at)
            self.model.reload_soon(50)

        if move:
            self.fileops.move(paths, dest, done)
        else:
            self.fileops.copy(paths, dest, done)

    def new_folder(self, cell):
        name = self.fileops.make_folder(self.model.directory, t("new_folder_name"))
        self._after_create(name, cell)

    def new_file(self, cell, template):
        if template:
            name = os.path.basename(template)
        else:
            name = t("new_file_name")
        name = self.fileops.make_file(self.model.directory, name, template or None)
        self._after_create(name, cell)

    def _after_create(self, name, cell):
        if name is None:
            return
        path = os.path.join(self.model.directory, name)
        if cell is not None:
            self.model.set_cell(path, cell)
        self._pending_rename = path
        self.model.reload()

    def can_rename(self, item):
        # A file listed in extra_paths would drop off the desktop under a new name.
        return item.path not in self.model.sources[1:]

    def start_rename(self, item):
        if not self.can_rename(item):
            return False
        tile = self.view.tiles.get(item.path) if self.view is not None else None
        if tile is None:
            return False
        if self._popover is not None:
            self._popover.popdown()
        popover = Gtk.Popover()
        popover.add_css_class("nd-rename")
        popover.set_has_arrow(False)
        popover.set_position(Gtk.PositionType.BOTTOM)
        entry = Gtk.Entry()
        entry.set_text(item.name)
        popover.set_child(entry)
        popover.set_parent(tile)

        def commit(_entry):
            new_name = entry.get_text().strip()
            popover.popdown()
            if new_name and new_name != item.name:
                old_cell = self.view.placement.get(item.path)
                ok, message = self.fileops.rename(item.path, new_name)
                if not ok:
                    self.notify(t("rename_failed"), message, error=True)
                elif old_cell is not None:
                    self.model.set_cell(os.path.join(os.path.dirname(item.path), new_name), old_cell)
                    self.model.reload_soon(50)

        entry.connect("activate", commit)
        popover.connect("closed", self._on_popover_closed)
        self._popover = popover
        popover.popup()
        entry.grab_focus()
        base, _ext = split_ext(item.name) if not item.is_dir else (item.name, "")
        GLib.idle_add(lambda: entry.select_region(0, len(base)) and False)
        return False

    def show_properties(self, items):
        window = Gtk.Window(title=t("properties"))
        window.set_default_size(420, -1)
        window.set_resizable(False)
        grid = Gtk.Grid(column_spacing=16, row_spacing=8, margin_top=18, margin_bottom=18,
                        margin_start=18, margin_end=18)
        rows = []
        size_label = None
        if len(items) == 1:
            item = items[0]
            rows.append((t("prop_name"), item.display_name))
            rows.append((t("prop_type"), item.type_description))
            if item.is_symlink and item.symlink_target:
                rows.append((t("prop_target"), item.symlink_target))
            rows.append((t("prop_location"), os.path.dirname(item.path)))
            if item.mtime:
                rows.append((t("prop_modified"), time.strftime("%Y-%m-%d %H:%M", time.localtime(item.mtime))))
            if item.is_dir:
                rows.append((t("prop_contents"), None))
            else:
                rows.append((t("prop_size"), f"{_human_size(item.size)} ({item.size:,} B)".replace(",", " ")))
        else:
            rows.append((t("prop_name"), t("items_selected", n=len(items))))
            rows.append((t("prop_location"), self.model.directory))
            rows.append((t("prop_size"), None))
        for index, (key, value) in enumerate(rows):
            key_label = Gtk.Label(label=key, xalign=1)
            key_label.add_css_class("dim-label")
            value_label = Gtk.Label(label=value if value is not None else t("prop_counting"), xalign=0,
                                    selectable=True, wrap=True, max_width_chars=48)
            if value is None:
                size_label = value_label
            grid.attach(key_label, 0, index, 1, 1)
            grid.attach(value_label, 1, index, 1, 1)
        close = Gtk.Button(label=t("close"), halign=Gtk.Align.END, margin_top=8)
        close.connect("clicked", lambda _b: window.close())
        grid.attach(close, 0, len(rows), 2, 1)
        window.set_child(grid)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, keyval, *_a: keyval == Gdk.KEY_Escape and (window.close() or True))
        window.add_controller(keys)
        window.set_application(self.app)
        window.present()

        if size_label is not None:
            def count():
                total_count, total_size = 0, 0
                for item in items:
                    if item.is_dir:
                        n, s = _dir_usage(item.path)
                        total_count += n + (1 if len(items) > 1 else 0)
                        total_size += s
                    else:
                        total_count += 1
                        total_size += item.size
                text = t("prop_items", n=total_count, size=_human_size(total_size))
                GLib.idle_add(lambda: size_label.set_label(text) and False)

            threading.Thread(target=count, daemon=True).start()

    def open_with_other(self, item):
        dialog = Gtk.AppChooserDialog.new_for_content_type(None, Gtk.DialogFlags.MODAL, item.content_type)
        dialog.set_title(t("chooser_title", name=item.display_name))

        def on_response(dlg, response):
            app = dlg.get_app_info() if response == Gtk.ResponseType.OK else None
            dlg.destroy()
            if app is not None:
                self.open_with([item], app)

        dialog.connect("response", on_response)
        dialog.set_application(self.app)
        dialog.present()

    # ---- menus ------------------------------------------------------------

    def _close_popups(self):
        if self._popover is not None:
            self._popover.popdown()

    def _popup(self, sections, x, y):
        self._close_popups()
        menu = PopupMenu(sections, on_closed=self._on_menu_closed)
        self._popover = menu
        menu.popup_at(self.view, x, y)

    def _on_menu_closed(self, menu):
        if self._popover is menu:
            self._popover = None

    def _on_popover_closed(self, popover):
        if self._popover is popover:
            self._popover = None
        GLib.idle_add(popover.unparent)

    def _open_uri(self, uri):
        try:
            Gio.AppInfo.launch_default_for_uri(uri, self._launch_context())
        except GLib.Error as error:
            self.notify(t("launch_failed"), error.message, error=True)

    def _launch_action(self, item, action):
        try:
            item.app_info.launch_action(action, self._launch_context())
        except GLib.Error as error:
            self.notify(t("launch_failed"), error.message, error=True)

    def show_item_menu(self, items, x, y):
        if not items:
            return
        single = items[0] if len(items) == 1 else None
        is_app = single is not None and single.app_info is not None

        first = [Item(t("launch") if is_app else t("open"), lambda: self.open_items(items))]
        if is_app:
            for action in single.app_info.list_actions():
                first.append(Item(single.app_info.get_action_name(action),
                                  lambda action=action: self._launch_action(single, action)))
        elif len({i.content_type for i in items}) == 1:
            first.append(Submenu(t("open_with"), self._open_with_sections(items)))

        clip = [Item(t("cut"), lambda: self.clip(items, cut=True)),
                Item(t("copy"), lambda: self.clip(items, cut=False))]
        if single is not None and single.is_dir:
            clip.append(Item(t("paste"), lambda: self.paste(None, dest=single.path),
                             enabled=self.clipboard.has_files()))

        edit = []
        if single is not None and self.can_rename(single):
            edit.append(Item(t("rename"), lambda: self.start_rename(single)))
        edit.append(Item(t("trash"), lambda: self.trash(items)))

        pin = [Item(t("pin_cell"), lambda: self.pin(items, "cell")),
               Item(t("pin_order"), lambda: self.pin(items, "order"))]
        if any(i.path in self.model.pins for i in items):
            pin.append(Item(t("unpin"), lambda: self.pin(items, None)))

        extra = [Submenu(t("pin"), [pin]),
                 Item(t("copy_path"), lambda: self.clipboard.set_text("\n".join(i.path for i in items)))]
        if single is not None and single.is_dir:
            extra.append(Item(t("open_terminal"), lambda: self.open_terminal(single.path)))
        extra.append(Item(t("properties"), lambda: self.show_properties(items)))
        self._popup([first, clip, edit, extra], x, y)

    def _open_with_sections(self, items):
        content_type = items[0].content_type
        default = Gio.AppInfo.get_default_for_type(content_type, False)
        apps = [default] if default is not None else []
        for app in Gio.AppInfo.get_recommended_for_type(content_type) + Gio.AppInfo.get_all_for_type(content_type):
            if app.get_id() and all(app.get_id() != a.get_id() for a in apps) and app.should_show():
                apps.append(app)
        entries = [Item(app.get_display_name(), lambda app=app: self.open_with(items, app), icon=app.get_icon())
                   for app in apps[:OPEN_WITH_LIMIT]]
        return [entries, [Item(t("other_app"), lambda: self.open_with_other(items[0]))]]

    def _template_sections(self, cell):
        sections = [[Item(t("empty_file"), lambda: self.new_file(cell, ""))]]
        templates_dir = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_TEMPLATES)
        if templates_dir and os.path.isdir(templates_dir) and os.path.abspath(templates_dir) != os.path.expanduser("~"):
            entries = []
            for name in sorted(os.listdir(templates_dir), key=str.casefold):
                path = os.path.join(templates_dir, name)
                if not name.startswith(".") and os.path.isfile(path):
                    entries.append(Item(split_ext(name)[0], lambda path=path: self.new_file(cell, path)))
            sections.append(entries)
        return sections

    def show_background_menu(self, cell, x, y):
        create = [Item(t("new_folder"), lambda: self.new_folder(cell)),
                  Submenu(t("new_document"), self._template_sections(cell))]
        clip = [Item(t("paste"), lambda: self.paste(cell), enabled=self.clipboard.has_files())]
        arrange = [[Item(t("sort_" + mode), lambda mode=mode: self.view.arrange(mode))
                    for mode in ("name", "type", "size", "modified")]]
        view = [Item(t("select_all"), self.view.select_all),
                Submenu(t("sort_by"), arrange),
                Item(t("refresh"), self.refresh)]
        tools = [Item(t("open_terminal"), lambda: self.open_terminal(self.model.directory)),
                 Item(t("open_file_manager"),
                      lambda: self._open_uri(Gio.File.new_for_path(self.model.directory).get_uri()))]
        shell = [Item(t("wallpaper"), lambda: self.emit(event="wallpaper")),
                 Item(t("settings"), lambda: self.emit(event="open-settings"))]
        self._popup([create, clip, view, tools, shell], x, y)
