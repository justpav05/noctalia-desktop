"""A small popup menu built from plain widgets.

GtkPopoverMenu sizes its scrolled page one row short on layer-shell parents
(the last item disappears), so menus are built here from a Gtk.Popover with a
column of flat buttons. Submenus open to the side on hover or click.

Spec: a list of sections; a section is a list of entries:
  Item(label, callback, enabled=True, icon=None)
  Submenu(label, sections)
"""

from gi.repository import Gdk, GLib, Gtk


class Item:
    def __init__(self, label, callback, enabled=True, icon=None):
        self.label = label
        self.callback = callback
        self.enabled = enabled
        self.icon = icon


class Submenu:
    def __init__(self, label, sections):
        self.label = label
        self.sections = [s for s in sections if s]


class PopupMenu:
    def __init__(self, sections, on_closed=None):
        self._sections = [s for s in sections if s]
        self._on_closed = on_closed
        self._root = None
        self._open_child = None
        self._hover_source = 0

    def popup_at(self, parent, x, y):
        self._root = self._build(self._sections, parent, root=True)
        rect = _rect(int(x), int(y))
        self._root.set_pointing_to(rect)
        self._root.set_position(Gtk.PositionType.BOTTOM)
        self._root.set_halign(Gtk.Align.START)
        self._root.popup()
        return self._root

    def popdown(self):
        if self._root is not None:
            self._root.popdown()

    def _build(self, sections, parent, root=False):
        popover = Gtk.Popover()
        popover.add_css_class("nd-menu")
        popover.set_has_arrow(False)
        popover.set_parent(parent)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.add_css_class("nd-menu-box")
        for index, section in enumerate(sections):
            if index > 0:
                box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            for entry in section:
                box.append(self._entry_widget(entry, popover))
        popover.set_child(box)
        if root:
            popover.connect("closed", self._on_root_closed)
        else:
            popover.connect("closed", lambda p: GLib.idle_add(p.unparent))
        return popover

    def _entry_widget(self, entry, popover):
        button = Gtk.Button()
        button.add_css_class("flat")
        button.add_css_class("nd-menu-item")
        row = Gtk.Box(spacing=10)
        if getattr(entry, "icon", None) is not None:
            image = Gtk.Image.new_from_gicon(entry.icon)
            image.set_pixel_size(16)
            row.append(image)
        label = Gtk.Label(label=entry.label, xalign=0, hexpand=True)
        row.append(label)
        if isinstance(entry, Submenu):
            arrow = Gtk.Image.new_from_icon_name("go-next-symbolic")
            arrow.add_css_class("dim-label")
            row.append(arrow)
            button.connect("clicked", lambda b: self._open_submenu(entry, b))
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", lambda *_a: self._hover_submenu(entry, button))
            motion.connect("leave", lambda *_a: self._cancel_hover())
            button.add_controller(motion)
        else:
            button.set_sensitive(entry.enabled)
            button.connect("clicked", lambda _b: self._activate(entry))
            motion = Gtk.EventControllerMotion()
            motion.connect("enter", lambda *_a: self._close_child_if_sibling(popover))
            button.add_controller(motion)
        button.set_child(row)
        return button

    def _activate(self, entry):
        self.popdown()
        # Run after the menu is gone so dialogs and popovers can take focus.
        GLib.idle_add(lambda: entry.callback() and False)

    def _hover_submenu(self, entry, button):
        self._cancel_hover()
        self._hover_source = GLib.timeout_add(180, self._hover_fire, entry, button)

    def _hover_fire(self, entry, button):
        self._hover_source = 0
        self._open_submenu(entry, button)
        return GLib.SOURCE_REMOVE

    def _cancel_hover(self):
        if self._hover_source:
            GLib.source_remove(self._hover_source)
            self._hover_source = 0

    def _close_child_if_sibling(self, popover):
        if self._open_child is not None and self._open_child[0].get_parent() is not None:
            child, owner = self._open_child
            if owner.get_ancestor(Gtk.Popover) is popover:
                child.popdown()
                self._open_child = None

    def _open_submenu(self, entry, button):
        if self._open_child is not None:
            child, owner = self._open_child
            if owner is button and child.get_visible():
                return
            child.popdown()
        child = self._build(entry.sections, button)
        child.set_position(Gtk.PositionType.RIGHT)
        child.set_valign(Gtk.Align.START)
        child.set_autohide(False)
        self._open_child = (child, button)
        child.popup()

    def _on_root_closed(self, popover):
        self._cancel_hover()
        if self._open_child is not None:
            self._open_child[0].popdown()
            self._open_child = None
        GLib.idle_add(popover.unparent)
        if self._on_closed is not None:
            self._on_closed(self)


def _rect(x, y):
    rect = Gdk.Rectangle()
    rect.x, rect.y, rect.width, rect.height = x, y, 1, 1
    return rect
