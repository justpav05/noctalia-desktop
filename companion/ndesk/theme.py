"""CSS for the desktop, built from Noctalia's palette and corner roundness.

Colors come from noctalia.getColor (plugin API 31); when a role is missing, the
CSS falls back to the GTK theme's named colors. Radii follow Noctalia's own scale (3/6/9/12 px times [shell].corner_radius_scale).
"""

from gi.repository import Gdk, Gtk

FALLBACK = {
    "primary": "@accent_bg_color",
    "on_primary": "@accent_fg_color",
    "surface": "@window_bg_color",
    "on_surface": "@window_fg_color",
    "surface_variant": "@popover_bg_color",
    "outline": "@borders",
}


def _color(colors, role, alpha=None):
    value = (colors or {}).get(role) or FALLBACK.get(role, "@window_fg_color")
    if alpha is None:
        return value
    return f"alpha({value}, {alpha})"


RADIUS_SM, RADIUS_MD, RADIUS_LG, RADIUS_XL = 3.0, 6.0, 9.0, 12.0
FADE_OUT_MS = 220
FADE_IN_MS = 70


def radius(config, base):
    return round(base * config.radius_scale, 1)


def build_css(config):
    c = config.colors
    css = f"""
window.nd-root, window.nd-root > * {{
  background: transparent;
}}
.nd-view:focus-visible, .nd-view:drop(active) {{
  outline: none;
  box-shadow: none;
  background: none;
}}
.nd-tile {{
  border-radius: {radius(config, RADIUS_XL)}px;
  padding: 6px 4px 4px 4px;
  border: 1px solid transparent;
  transition: background-color {FADE_OUT_MS}ms ease-out, border-color {FADE_OUT_MS}ms ease-out,
              opacity {FADE_OUT_MS}ms ease-out;
}}
.nd-tile:hover {{
  background-color: alpha(white, 0.10);
  transition-duration: {FADE_IN_MS}ms;
}}
.nd-tile.selected {{
  background-color: {_color(c, "primary", 0.32)};
  border-color: {_color(c, "primary", 0.75)};
  transition-duration: {FADE_IN_MS}ms;
}}
.nd-tile.cut {{
  opacity: 0.5;
}}
.nd-tile.drop-target {{
  background-color: {_color(c, "primary", 0.45)};
  border-color: {_color(c, "primary")};
  transition-duration: {FADE_IN_MS}ms;
}}
.nd-tile image, .nd-tile picture {{
  -gtk-icon-shadow: 0 1px 3px alpha(black, 0.45);
}}
.nd-label {{
  font-weight: 500;
  font-size: 0.92em;
  padding: 1px 4px;
  border-radius: {radius(config, RADIUS_MD)}px;
  transition: background-color {FADE_OUT_MS}ms ease-out, color {FADE_OUT_MS}ms ease-out;
}}
"""
    if config.label_style == "chip":
        css += f"""
.nd-label {{
  color: {_color(c, "on_surface")};
  background: {_color(c, "surface", 0.72)};
}}
.nd-tile.selected .nd-label {{
  color: {_color(c, "on_primary")};
  background: {_color(c, "primary")};
}}
"""
    else:
        css += """
.nd-label {
  color: white;
  text-shadow: 0 1px 2px alpha(black, 0.9), 0 0 5px alpha(black, 0.6);
}
"""
    css += f"""
popover.nd-menu > contents, popover.nd-rename > contents {{
  background: {_color(c, "surface")};
  color: {_color(c, "on_surface")};
  box-shadow: 0 0 0 1px {_color(c, "outline", 0.6)}, 0 4px 14px alpha(black, 0.35);
  border-radius: {radius(config, RADIUS_XL)}px;
  padding: 6px;
}}
.nd-menu-box {{
  min-width: 200px;
}}
button.nd-menu-item {{
  color: {_color(c, "on_surface")};
  border-radius: {radius(config, RADIUS_MD)}px;
  min-height: 30px;
  padding: 0 10px;
  font-weight: normal;
}}
button.nd-menu-item:hover, button.nd-menu-item:focus-visible {{
  background: {_color(c, "primary", 0.18)};
}}
button.nd-menu-item:disabled {{
  color: {_color(c, "on_surface", 0.4)};
}}
popover.nd-menu separator {{
  background: {_color(c, "outline", 0.5)};
  margin: 4px 6px;
}}
popover.nd-rename entry {{
  min-width: 220px;
  border-radius: {radius(config, RADIUS_MD)}px;
}}
popover.nd-rename entry:focus-within {{
  outline-color: {_color(c, "primary", 0.6)};
}}
"""
    return css


class ThemeManager:
    def __init__(self):
        self._provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), self._provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        self._last = None

    def apply(self, config):
        settings = Gtk.Settings.get_default()
        if settings is not None:
            if settings.find_property("gtk-interface-color-scheme") is not None:
                scheme = Gtk.InterfaceColorScheme.DARK if config.dark else Gtk.InterfaceColorScheme.LIGHT
                settings.set_property("gtk-interface-color-scheme", scheme)
            else:
                settings.set_property("gtk-application-prefer-dark-theme", config.dark)
        css = build_css(config)
        if css != self._last:
            self._provider.load_from_string(css)
            self._last = css
