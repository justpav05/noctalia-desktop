"""The desktop surface: a grid of icon tiles with selection, rubber band, and DnD.

DesktopView lays tiles out itself (no Gtk.Grid) because positions are sparse
and user-owned. It handles all pointer input in one place, hit-testing tiles
by their allocated rectangles, and leaves file actions to the controller.
"""

from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk, Pango

from .theme import FADE_OUT_MS, RADIUS_LG, RADIUS_XL

DRAG_ACTIONS = Gdk.DragAction.COPY | Gdk.DragAction.MOVE | Gdk.DragAction.LINK


def _rgba(spec, alpha=1.0):
    color = Gdk.RGBA()
    if not spec or not color.parse(spec):
        color.parse("#8ab4f8")
    color.alpha = alpha
    return color


class _ProbeItem:
    """A name long enough to fill every label line, for measuring the cell height."""

    display_name = " ".join(["Wg"] * 64)
    gicon = None
    is_symlink = False


class Tile(Gtk.Box):
    __gtype_name__ = "NDTile"

    def __init__(self, item, config):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.add_css_class("nd-tile")
        self.set_valign(Gtk.Align.START)
        # A label never paints outside its tile; an expanded tile is allocated its full height.
        self.set_overflow(Gtk.Overflow.HIDDEN)
        self.item = None
        self._icon_size = 0
        self._texture = None
        self._icon = Gtk.Image()
        self._icon.set_halign(Gtk.Align.CENTER)
        self.append(self._icon)
        self._label = Gtk.Label()
        self._label.add_css_class("nd-label")
        self._label.set_wrap(True)
        self._label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self._label.set_ellipsize(Pango.EllipsizeMode.END)
        self._label.set_justify(Gtk.Justification.CENTER)
        self._label.set_xalign(0.5)
        # Wrap at the tile width rather than the label's own (tiny) natural width.
        self._label.set_max_width_chars(1)
        self._label.set_width_chars(1)
        self._label.set_halign(Gtk.Align.FILL)
        attrs = Pango.AttrList()
        attrs.insert(Pango.attr_insert_hyphens_new(False))
        self._label.set_attributes(attrs)
        self.append(self._label)
        self._lines = 2
        self.selected = False
        self.expanded = False
        self.update(item, config)

    def update(self, item, config):
        same_icon = (self.item is not None and item.gicon is not None and self.item.gicon is not None
                     and item.gicon.equal(self.item.gicon))
        changed_icon = not same_icon or int(config.icon_size) != self._icon_size
        self.item = item
        self._lines = max(1, int(config.label_lines))
        self._label.set_text(item.display_name)
        self._apply_lines()
        self.set_tooltip_text(item.display_name)
        if changed_icon:
            self._icon_size = int(config.icon_size)
            if self._texture is None:
                self._show_icon()
            self._icon.set_pixel_size(self._icon_size)
        if item.is_symlink:
            self.add_css_class("link")
        else:
            self.remove_css_class("link")

    def _show_icon(self):
        gicon = self.item.gicon or Gio.ThemedIcon.new("text-x-generic")
        self._icon.set_from_gicon(gicon)
        self._icon.set_pixel_size(self._icon_size)

    def set_texture(self, texture):
        # GtkImage fits a paintable into pixel_size, so thumbnails match icon size exactly.
        self._texture = texture
        self._icon.set_from_paintable(texture)
        self._icon.set_pixel_size(self._icon_size)

    def clear_texture(self):
        if self._texture is not None:
            self._texture = None
            self._show_icon()

    def set_selected(self, selected, expanded=False):
        expanded = selected and expanded
        if selected == self.selected and expanded == self.expanded:
            return
        self.selected = selected
        self.expanded = expanded
        if selected:
            self.add_css_class("selected")
        else:
            self.remove_css_class("selected")
        self._apply_lines()

    def _apply_lines(self):
        # A lone selected tile shows its full name; ellipsizing would cap it at one line.
        self._label.set_ellipsize(Pango.EllipsizeMode.NONE if self.expanded else Pango.EllipsizeMode.END)
        self._label.set_lines(-1 if self.expanded else self._lines)

    def set_flag(self, css_class, on):
        if on:
            self.add_css_class(css_class)
        else:
            self.remove_css_class(css_class)


class DesktopView(Gtk.Widget):
    __gtype_name__ = "NDDesktopView"

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.add_css_class("nd-view")
        self.set_focusable(True)
        self.set_focus_on_click(True)
        self.set_hexpand(True)
        self.set_vexpand(True)

        self.config = None
        self.tiles = {}
        self.placement = {}
        self.selection = set()
        self.anchor = None
        self._rects = {}
        self._size = (0, 0)
        self._cell = (100, 100)
        self._grid = (1, 1)
        self._band = None
        self._band_alpha = 1.0
        self._band_fade = None
        self._band_base = set()
        self._band_origin = None
        self._drag_names = None
        self._drag_anchor = None
        self._drop_cell = None
        self._drop_tile = None
        self._press = None

        click = Gtk.GestureClick(button=0)
        click.connect("pressed", self._on_pressed)
        click.connect("released", self._on_released)
        self.add_controller(click)

        band = Gtk.GestureDrag(button=Gdk.BUTTON_PRIMARY)
        band.connect("drag-begin", self._on_band_begin)
        band.connect("drag-update", self._on_band_update)
        band.connect("drag-end", self._on_band_end)
        self.add_controller(band)

        source = Gtk.DragSource(actions=DRAG_ACTIONS)
        source.connect("prepare", self._on_drag_prepare)
        source.connect("drag-begin", self._on_drag_begin)
        source.connect("drag-end", self._on_drag_end)
        source.connect("drag-cancel", lambda *_a: False)
        self.add_controller(source)

        target = Gtk.DropTarget.new(Gdk.FileList, DRAG_ACTIONS)
        target.connect("enter", self._on_drop_motion)
        target.connect("motion", self._on_drop_motion)
        target.connect("leave", self._on_drop_leave)
        target.connect("drop", self._on_drop)
        self.add_controller(target)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key)
        self.add_controller(keys)

    # ---- model sync -------------------------------------------------------

    def set_config(self, config):
        self.config = config
        for tile in self.tiles.values():
            tile.update(tile.item, config)
        self._cell = self._measure_cell()
        self.relayout()

    def _measure_cell(self):
        """Cell size from a real tile, so the height follows the font, scale, and CSS."""
        width = self.config.cell_width_px
        height = int(self.config.cell_height)
        if not height:
            probe = Tile(_ProbeItem, self.config)
            probe.set_parent(self)
            _min, natural, _mb, _nb = probe.measure(Gtk.Orientation.VERTICAL, width - 8)
            probe.unparent()
            height = natural + 4  # tiles sit 2 px inside their cell, top and bottom
        return width, height

    def sync(self, items):
        for name in list(self.tiles):
            if name not in items:
                self.tiles.pop(name).unparent()
                self.selection.discard(name)
        for name, item in items.items():
            tile = self.tiles.get(name)
            previous = tile.item if tile is not None else None
            if tile is None:
                tile = Tile(item, self.config)
                tile.set_parent(self)
                self.tiles[name] = tile
            else:
                tile.update(item, self.config)
            if previous is None or previous.mtime != item.mtime or previous.size != item.size:
                self.controller.request_thumbnail(tile)
            tile.set_selected(name in self.selection, expanded=len(self.selection) == 1)
        if self.anchor not in self.tiles:
            self.anchor = None
        self.relayout()

    def destroy_tiles(self):
        for tile in self.tiles.values():
            tile.unparent()
        self.tiles.clear()

    # ---- geometry ---------------------------------------------------------

    @property
    def cell_size(self):
        return self._cell

    @property
    def margin(self):
        return int(self.config.margin)

    def _grid_dims(self, width, height):
        cw, ch = self.cell_size
        cols = max(1, (width - 2 * self.margin) // cw)
        rows = max(1, (height - 2 * self.margin) // ch)
        return int(cols), int(rows)

    def cell_at(self, x, y):
        cw, ch = self.cell_size
        cols, rows = self._grid
        col = int((x - self.margin) // cw)
        row = int((y - self.margin) // ch)
        return (min(max(col, 0), cols - 1), min(max(row, 0), rows - 1))

    def cell_origin(self, cell):
        cw, ch = self.cell_size
        return self.margin + cell[0] * cw, self.margin + cell[1] * ch

    def tile_at(self, x, y, exclude=()):
        ordered = sorted(self._rects.items(), key=lambda kv: not self.tiles[kv[0]].selected)
        for name, (rx, ry, rw, rh) in ordered:
            if name in exclude:
                continue
            if rx <= x < rx + rw and ry <= y < ry + rh:
                return name
        return None

    def _fill_order(self):
        cols, rows = self._grid
        for col in range(cols):
            for row in range(rows):
                yield (col, row)

    def relayout(self):
        """Assign cells: saved cells first, then free cells in column-major order."""
        if self.config is None:
            return
        width, height = self._size
        if width <= 0 or height <= 0:
            self.queue_allocate()
            return
        self._grid = self._grid_dims(width, height)
        cols, rows = self._grid
        cells = self.controller.model.cells
        placement, occupied = {}, set()
        for name in sorted(self.tiles):
            saved = cells.get(name)
            if saved is None:
                continue
            cell = (int(saved[0]), int(saved[1]))
            if cell[0] < cols and cell[1] < rows and cell not in occupied:
                placement[name] = cell
                occupied.add(cell)
        free = (cell for cell in self._fill_order() if cell not in occupied)
        last = (cols - 1, rows - 1)
        pending = [n for n in self.tiles if n not in placement]
        pending.sort(key=lambda n: self.tiles[n].item.sort_key("name"))
        for name in pending:
            cell = next(free, None)
            if cell is None:
                placement[name] = last
                continue
            occupied.add(cell)
            placement[name] = cell
            # Remember auto-placed items so later additions do not reshuffle them.
            if cells.get(name) is None:
                self.controller.model.set_cell(name, cell)
        self.placement = placement
        # Removed tiles leave no child to repaint their area, so redraw explicitly.
        self.queue_allocate()
        self.queue_draw()

    def arrange(self, mode):
        """Sort into fill order. Items pinned to a cell stay; items pinned to an index keep it."""
        model = self.controller.model
        fixed = {n: tuple(model.cells[n]) for n in self.tiles if model.pins.get(n) == "cell" and n in model.cells}
        indexed = sorted((n for n in self.tiles if isinstance(model.pins.get(n), int)), key=model.pins.get)
        order = sorted((n for n in self.tiles if n not in fixed and n not in indexed),
                       key=lambda n: self.tiles[n].item.sort_key(mode))
        for name in indexed:
            order.insert(min(model.pins[name], len(order)), name)
        model.cells.clear()
        model.cells.update({n: list(c) for n, c in fixed.items()})
        free = (cell for cell in self._fill_order() if cell not in fixed.values())
        for name, cell in zip(order, free):
            model.cells[name] = list(cell)
        model.positions.save_soon()
        self.relayout()

    def order_index(self, name):
        """An item's place in fill order, not counting items pinned to a cell."""
        pins = self.controller.model.pins
        rows = self._grid[1]
        ranked = sorted((n for n in self.placement if pins.get(n) != "cell" or n == name),
                        key=lambda n: self.placement[n][0] * rows + self.placement[n][1])
        return ranked.index(name) if name in ranked else 0

    def place_near(self, names, cell):
        """Give new or moved items cells near `cell`, keeping their order."""
        occupied = {c for n, c in self.placement.items() if n not in names}
        for name in names:
            target = self._nearest_free(cell, occupied)
            occupied.add(target)
            self.controller.model.set_cell(name, target)
        self.relayout()

    def _nearest_free(self, cell, occupied):
        cols, rows = self._grid
        best, best_dist = None, None
        for candidate in self._fill_order():
            if candidate in occupied:
                continue
            dist = (candidate[0] - cell[0]) ** 2 + (candidate[1] - cell[1]) ** 2
            if best_dist is None or dist < best_dist or (dist == best_dist and candidate < best):
                best, best_dist = candidate, dist
        return best if best is not None else (min(cell[0], cols - 1), min(cell[1], rows - 1))

    def plan_move(self, names, anchor, drop_cell):
        """Cells a group would land on if `anchor` were dropped on drop_cell."""
        cols, rows = self._grid
        start = self.placement.get(anchor, drop_cell)
        dc, dr = drop_cell[0] - start[0], drop_cell[1] - start[1]
        moving = set(names)
        occupied = {c for n, c in self.placement.items() if n not in moving}
        order = [anchor] + sorted((n for n in names if n != anchor and n in self.placement),
                                  key=lambda n: abs(self.placement[n][0] - start[0]) + abs(self.placement[n][1] - start[1]))
        plan = {}
        for name in order:
            if name not in self.placement:
                continue
            col, row = self.placement[name]
            target = (min(max(col + dc, 0), cols - 1), min(max(row + dr, 0), rows - 1))
            if target in occupied:
                target = self._nearest_free(target, occupied)
            occupied.add(target)
            plan[name] = target
        return plan

    def move_items(self, names, anchor, drop_cell):
        """Shift a group of items so `anchor` lands on drop_cell, snapping collisions."""
        plan = self.plan_move(names, anchor, drop_cell)
        if all(self.placement.get(n) == c for n, c in plan.items()):
            return
        for name, cell in plan.items():
            self.controller.model.set_cell(name, cell)
        self.relayout()
        # A manual move of an order-pinned item pins it to its new place in the order.
        pins = self.controller.model.pins
        for name in plan:
            if isinstance(pins.get(name), int):
                self.controller.model.set_pin(name, self.order_index(name))

    # ---- GtkWidget vfuncs -------------------------------------------------

    def do_measure(self, orientation, for_size):
        return 0, 0, -1, -1

    def do_size_allocate(self, width, height, baseline):
        if (width, height) != self._size:
            self._size = (width, height)
            self.relayout()
        if self.config is None:
            return
        cw, ch = self.cell_size
        rects = {}
        for name, tile in self.tiles.items():
            cell = self.placement.get(name)
            if cell is None:
                tile.set_child_visible(False)
                continue
            tile.set_child_visible(True)
            x, y = self.cell_origin(cell)
            tile_h = ch
            if tile.expanded:
                _min, natural, _mb, _nb = tile.measure(Gtk.Orientation.VERTICAL, cw - 8)
                tile_h = max(ch - 4, natural)
            else:
                tile_h = ch - 4
            transform = Gsk.Transform.new().translate(Graphene.Point().init(x + 4, y + 2))
            tile.allocate(cw - 8, tile_h, -1, transform)
            rects[name] = (x + 4, y + 2, cw - 8, tile_h)
        self._rects = rects

    def _accent(self, alpha):
        colors = self.config.colors if self.config is not None else None
        if colors and colors.get("primary"):
            return _rgba(colors["primary"], alpha)
        found, color = self.get_style_context().lookup_color("accent_bg_color")
        if found:
            color.alpha = alpha
            return color
        return _rgba(None, alpha)

    def _radius(self, base, w=None, h=None):
        value = base * self.config.radius_scale
        if w is not None:
            value = min(value, w / 2, h / 2)
        return max(0.0, value)

    def _drop_cells(self):
        if self._drop_cell is None:
            return []
        if self._drag_names:
            # An internal drag previews where every dragged item would land.
            return list(self.plan_move(self._drag_names, self._drag_anchor, self._drop_cell).values())
        return [self._drop_cell]

    def do_snapshot(self, snapshot):
        cw, ch = self.cell_size
        for cell in self._drop_cells():
            x, y = self.cell_origin(cell)
            rect = Graphene.Rect().init(x + 4, y + 2, cw - 8, ch - 4)
            rounded = Gsk.RoundedRect()
            rounded.init_from_rect(rect, self._radius(RADIUS_XL))
            snapshot.push_rounded_clip(rounded)
            snapshot.append_color(self._accent(0.18), rect)
            snapshot.pop()
            border = self._accent(0.7)
            snapshot.append_border(rounded, [1.5] * 4, [border] * 4)
        unselected = [t for t in self.tiles.values() if not t.selected]
        selected = [t for t in self.tiles.values() if t.selected]
        for tile in unselected + selected:
            self.snapshot_child(tile, snapshot)
        self._snapshot_pins(snapshot)
        if self._band is not None:
            x, y, w, h = self._band
            alpha = self._band_alpha
            rect = Graphene.Rect().init(x, y, w, h)
            rounded = Gsk.RoundedRect()
            rounded.init_from_rect(rect, self._radius(RADIUS_LG, w, h))
            snapshot.push_rounded_clip(rounded)
            snapshot.append_color(self._accent(0.18 * alpha), rect)
            snapshot.pop()
            border = self._accent(0.85 * alpha)
            snapshot.append_border(rounded, [1] * 4, [border] * 4)

    def _snapshot_pins(self, snapshot):
        """A dot marks items pinned in place, a ring items pinned in the sort order."""
        color = self._accent(0.9)
        for name, pin in self.controller.model.pins.items():
            rect = self._rects.get(name)
            if rect is None:
                continue
            rx, ry, rw, _rh = rect
            bounds = Graphene.Rect().init(rx + rw - 12, ry + 5, 7, 7)
            dot = Gsk.RoundedRect()
            dot.init_from_rect(bounds, 3.5)
            if pin == "cell":
                snapshot.push_rounded_clip(dot)
                snapshot.append_color(color, bounds)
                snapshot.pop()
            else:
                snapshot.append_border(dot, [1.5] * 4, [color] * 4)

    # ---- selection --------------------------------------------------------

    def set_selection(self, names, anchor=None):
        self.selection = set(n for n in names if n in self.tiles)
        for name, tile in self.tiles.items():
            tile.set_selected(name in self.selection, expanded=len(self.selection) == 1)
        if anchor is not None:
            self.anchor = anchor
        self.queue_allocate()
        self.queue_draw()

    def select_all(self):
        self.set_selection(self.tiles.keys())

    def selected_items(self):
        return [self.tiles[n].item for n in self.selection if n in self.tiles]

    def _select_range(self, name):
        if self.anchor not in self.placement or name not in self.placement:
            self.set_selection([name], anchor=name)
            return
        (c1, r1), (c2, r2) = self.placement[self.anchor], self.placement[name]
        lo_c, hi_c = sorted((c1, c2))
        lo_r, hi_r = sorted((r1, r2))
        names = [n for n, (c, r) in self.placement.items() if lo_c <= c <= hi_c and lo_r <= r <= hi_r]
        self.set_selection(names)

    def mark_cut(self, names):
        for name, tile in self.tiles.items():
            tile.set_flag("cut", name in names)

    # ---- pointer ----------------------------------------------------------

    def _on_pressed(self, gesture, n_press, x, y):
        button = gesture.get_current_button()
        state = gesture.get_current_event_state()
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        self.grab_focus()
        name = self.tile_at(x, y)
        self._press = None
        if button == Gdk.BUTTON_PRIMARY:
            if name is None:
                if not ctrl and not shift:
                    self.set_selection([])
                return
            if ctrl:
                names = set(self.selection)
                names.symmetric_difference_update({name})
                self.set_selection(names, anchor=name)
            elif shift:
                self._select_range(name)
            elif name not in self.selection:
                self.set_selection([name], anchor=name)
            else:
                self.anchor = name
            if n_press == 2 and self.config.open_with == "double" and not ctrl and not shift:
                self.controller.open_items(self.selected_items())
            elif n_press == 1 and not ctrl and not shift:
                self._press = name
        elif button == Gdk.BUTTON_SECONDARY:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            if name is not None:
                if name not in self.selection:
                    self.set_selection([name], anchor=name)
                self.controller.show_item_menu(self.selected_items(), x, y)
            else:
                if not ctrl:
                    self.set_selection([])
                self.controller.show_background_menu(self.cell_at(x, y), x, y)

    def _on_released(self, gesture, n_press, x, y):
        if gesture.get_current_button() != Gdk.BUTTON_PRIMARY:
            return
        name, self._press = self._press, None
        if name is None:
            return
        if self.config.open_with == "single" and n_press == 1 and self.tile_at(x, y) == name:
            self.set_selection([name], anchor=name)
            self.controller.open_items([self.tiles[name].item])
        elif len(self.selection) > 1 and n_press == 1 and self.tile_at(x, y) == name:
            # A plain click on one item of a multi-selection narrows it, like file managers do.
            self.set_selection([name], anchor=name)

    def _on_band_begin(self, gesture, x, y):
        if self.tile_at(x, y) is not None:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
            return
        state = gesture.get_current_event_state()
        additive = bool(state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.SHIFT_MASK))
        self._band_base = set(self.selection) if additive else set()
        self._band_origin = (x, y)

    def _on_band_update(self, _gesture, dx, dy):
        if self._band_origin is None:
            return
        ox, oy = self._band_origin
        x, y = min(ox, ox + dx), min(oy, oy + dy)
        w, h = abs(dx), abs(dy)
        if w < 3 and h < 3 and (self._band is None or self._band_fade is not None):
            return
        self._stop_band_fade()
        self._band = (x, y, w, h)
        hits = {name for name, (rx, ry, rw, rh) in self._rects.items()
                if rx < x + w and rx + rw > x and ry < y + h and ry + rh > y}
        self.set_selection(self._band_base | hits)

    def _on_band_end(self, _gesture, _dx, _dy):
        self._band_origin = None
        if self._band is not None and self._band_fade is None:
            self._band_fade = [self.add_tick_callback(self._band_fade_tick), None]
            # Frame ticks stop while the surface is not drawn; never leave a band behind.
            GLib.timeout_add(FADE_OUT_MS * 3, self._band_fade_timeout, self._band_fade)

    def _band_fade_timeout(self, fade):
        if self._band_fade is fade:
            self._stop_band_fade()
            self._band = None
            self.queue_draw()
        return GLib.SOURCE_REMOVE

    def _band_fade_tick(self, _widget, clock):
        now = clock.get_frame_time()
        if self._band_fade[1] is None:
            self._band_fade[1] = now
        progress = (now - self._band_fade[1]) / (FADE_OUT_MS * 1000)
        if progress >= 1:
            self._band_fade = None
            self._band = None
            self._band_alpha = 1.0
            self.queue_draw()
            return GLib.SOURCE_REMOVE
        self._band_alpha = (1 - progress) ** 2
        self.queue_draw()
        return GLib.SOURCE_CONTINUE

    def _stop_band_fade(self):
        if self._band_fade is not None:
            self.remove_tick_callback(self._band_fade[0])
            self._band_fade = None
        self._band_alpha = 1.0

    # ---- drag source ------------------------------------------------------

    def _on_drag_prepare(self, _source, x, y):
        name = self.tile_at(x, y)
        if name is None:
            return None
        if name not in self.selection:
            self.set_selection([name], anchor=name)
        self._press = None
        names = [n for n in self.selection if n in self.tiles]
        self._drag_names = names
        self._drag_anchor = name
        self._drag_pointer = (x, y)
        files = [self.tiles[n].item.gfile for n in names]
        uris = "".join(f.get_uri() + "\r\n" for f in files)
        value = GObject.Value(Gdk.FileList)
        value.set_boxed(Gdk.FileList.new_from_list(files))
        return Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_value(value),
            Gdk.ContentProvider.new_for_bytes("text/uri-list", GLib.Bytes.new(uris.encode())),
        ])

    def _group_icon(self, names):
        """One drag icon with every dragged tile at its place relative to the others."""
        names = [n for n in names if n in self._rects and n in self.tiles]
        names.sort(key=lambda n: n == self._drag_anchor)  # anchor drawn last, on top
        # Draw each tile at its paintable's own size: forcing the cell rect onto it
        # rescales the widget and squeezes the icon.
        parts = []
        for name in names:
            paintable = Gtk.WidgetPaintable.new(self.tiles[name])
            rx, ry, _rw, _rh = self._rects[name]
            parts.append((paintable, rx, ry, paintable.get_intrinsic_width(), paintable.get_intrinsic_height()))
        x0 = min(p[1] for p in parts)
        y0 = min(p[2] for p in parts)
        x1 = max(p[1] + p[3] for p in parts)
        y1 = max(p[2] + p[4] for p in parts)
        snapshot = Gtk.Snapshot()
        for paintable, rx, ry, pw, ph in parts:
            snapshot.save()
            snapshot.translate(Graphene.Point().init(rx - x0, ry - y0))
            paintable.snapshot(snapshot, pw, ph)
            snapshot.restore()
        paintable = snapshot.to_paintable(Graphene.Size().init(x1 - x0, y1 - y0))
        return paintable, x0, y0

    def _on_drag_begin(self, source, _drag):
        if self._drag_names:
            # Capture the icon before the originals dim, so the ghost stays opaque.
            paintable, x0, y0 = self._group_icon(self._drag_names)
            px, py = self._drag_pointer
            source.set_icon(paintable, int(px - x0), int(py - y0))
        for name in self._drag_names or ():
            self.tiles[name].set_flag("cut", True)

    def _on_drag_end(self, _source, _drag, _delete_data):
        for name in self._drag_names or ():
            if name in self.tiles:
                self.tiles[name].set_flag("cut", self.controller.is_cut(name))
        self._drag_names = None
        self._drag_anchor = None
        self._clear_drop()

    # ---- drop target ------------------------------------------------------

    def _drop_kind(self, x, y):
        exclude = self._drag_names or ()
        name = self.tile_at(x, y, exclude=exclude)
        if name is not None:
            item = self.tiles[name].item
            if item.is_dir or item.app_info is not None:
                return name, None
        return None, self.cell_at(x, y)

    def _clear_drop(self):
        if self._drop_tile is not None and self._drop_tile in self.tiles:
            self.tiles[self._drop_tile].set_flag("drop-target", False)
        self._drop_tile = None
        self._drop_cell = None
        self.queue_draw()

    def _on_drop_motion(self, target, x, y):
        name, cell = self._drop_kind(x, y)
        if name != self._drop_tile or cell != self._drop_cell:
            self._clear_drop()
            self._drop_tile, self._drop_cell = name, cell
            if name is not None:
                self.tiles[name].set_flag("drop-target", True)
            self.queue_draw()
        if self._drag_names is not None:
            if name is not None and self.tiles[name].item.app_info is not None:
                return Gdk.DragAction.COPY
            return Gdk.DragAction.MOVE
        state = target.get_current_event_state()
        if state & Gdk.ModifierType.SHIFT_MASK:
            return Gdk.DragAction.MOVE
        return Gdk.DragAction.COPY

    def _on_drop_leave(self, _target):
        self._clear_drop()

    def _on_drop(self, target, value, x, y):
        name, cell = self._drop_kind(x, y)
        self._clear_drop()
        paths = [f.get_path() for f in value.get_files() if f.get_path()]
        if not paths:
            return False
        drop = target.get_current_drop()
        action = Gdk.DragAction.COPY
        if drop is not None:
            actions = drop.get_actions()
            if actions & Gdk.DragAction.MOVE and not actions & Gdk.DragAction.COPY:
                action = Gdk.DragAction.MOVE
        state = target.get_current_event_state()
        if state & Gdk.ModifierType.SHIFT_MASK:
            action = Gdk.DragAction.MOVE
        internal = self._drag_names is not None
        if name is not None:
            item = self.tiles[name].item
            if item.app_info is not None:
                self.controller.launch_app_with(item, paths)
            else:
                move = internal or action == Gdk.DragAction.MOVE
                self.controller.transfer(paths, item.path, move=move)
            return True
        if internal:
            self.move_items(self._drag_names, self._drag_anchor, cell)
            return True
        self.controller.transfer(paths, self.controller.model.directory,
                                 move=action == Gdk.DragAction.MOVE, place_at=cell)
        return True

    # ---- keyboard ---------------------------------------------------------

    def _on_key(self, _controller, keyval, _keycode, state):
        ctrl = bool(state & Gdk.ModifierType.CONTROL_MASK)
        shift = bool(state & Gdk.ModifierType.SHIFT_MASK)
        key = Gdk.keyval_name(Gdk.keyval_to_lower(keyval)) or ""
        items = self.selected_items()
        if key in ("Return", "KP_Enter") and items:
            self.controller.open_items(items)
        elif key == "Delete" and items:
            self.controller.trash(items)
        elif key == "F2" and len(items) == 1:
            self.controller.start_rename(items[0])
        elif key == "F5":
            self.controller.refresh()
        elif key == "Escape":
            self.set_selection([])
        elif ctrl and key == "a":
            self.select_all()
        elif ctrl and key == "c" and items:
            self.controller.clip(items, cut=False)
        elif ctrl and key == "x" and items:
            self.controller.clip(items, cut=True)
        elif ctrl and key == "v":
            self.controller.paste(None)
        elif ctrl and shift and key == "n":
            self.controller.new_folder(None)
        elif (key == "Menu" or (shift and key == "F10")) and self.anchor in self._rects:
            rx, ry, rw, rh = self._rects[self.anchor]
            self.controller.show_item_menu(items, rx + rw / 2, ry + rh / 2)
        elif key in ("Left", "Right", "Up", "Down"):
            self._move_focus(key, shift)
        else:
            return False
        return True

    def _move_focus(self, key, extend):
        if not self.placement:
            return
        start = self.placement.get(self.anchor)
        if start is None:
            first = min(self.placement, key=lambda n: (self.placement[n][0], self.placement[n][1]))
            self.set_selection([first], anchor=first)
            return
        dx, dy = {"Left": (-1, 0), "Right": (1, 0), "Up": (0, -1), "Down": (0, 1)}[key]
        best, best_score = None, None
        for name, (col, row) in self.placement.items():
            vx, vy = col - start[0], row - start[1]
            along = vx * dx + vy * dy
            if along <= 0:
                continue
            across = abs(vx * dy) + abs(vy * dx)
            score = along + across * 2
            if best_score is None or score < best_score:
                best, best_score = name, score
        if best is None:
            return
        if extend:
            self.set_selection(self.selection | {best}, anchor=best)
        else:
            self.set_selection([best], anchor=best)
