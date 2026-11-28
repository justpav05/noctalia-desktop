"""Companion configuration, written by the Luau service into config.json."""

import json
import os
import re

from gi.repository import GLib

DEFAULTS = {
    "desktop_dir": "",
    "extra_paths": [],
    "monitor": "",
    "icon_size": 56,
    "cell_width": 0,
    "cell_height": 0,
    "margin": 16,
    "label_lines": 2,
    "label_style": "shadow",
    "open_with": "double",
    "show_hidden": False,
    "thumbnails": True,
    "layer": "bottom",
    "renderer": "cpu",
}

VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")


def _user_dirs():
    """XDG_*_DIR from user-dirs.dirs: they are rarely in the environment."""
    home = os.path.expanduser("~")
    dirs = {}
    try:
        with open(os.path.join(GLib.get_user_config_dir(), "user-dirs.dirs"), encoding="utf-8") as handle:
            for line in handle:
                name, sep, value = line.strip().partition("=")
                if sep and name.startswith("XDG_"):
                    dirs[name] = value.strip('"').replace("$HOME", home)
    except OSError:
        pass
    return dirs


def _expand(path):
    """~, $VAR and ${VAR}; XDG user dirs come from user-dirs.dirs unless the environment sets them.

    None when the result is not absolute (relative path, unknown variable).
    """
    lookup = {**_user_dirs(), **os.environ}
    path = os.path.expanduser(VARIABLE.sub(lambda m: lookup.get(m.group(1) or m.group(2), m.group(0)), path.strip()))
    return os.path.normpath(path) if os.path.isabs(path) and "$" not in path else None


class Config:
    def __init__(self, raw=None):
        raw = raw or {}
        settings = dict(DEFAULTS)
        for key, value in (raw.get("settings") or {}).items():
            if key in DEFAULTS and value is not None:
                settings[key] = value
        self.settings = settings
        self.colors = raw.get("colors") or None
        try:
            self.radius_scale = max(0.0, float(raw.get("radius_scale", 1.0)))
        except (TypeError, ValueError):
            self.radius_scale = 1.0
        self.dark = bool(raw.get("dark", True))
        self.visible = raw.get("visible", True) is not False
        self.strings = raw.get("strings") or {}

    @classmethod
    def load(cls, path):
        try:
            with open(path, encoding="utf-8") as handle:
                return cls(json.load(handle))
        except (OSError, ValueError):
            return cls()

    def __getattr__(self, name):
        settings = self.__dict__.get("settings")
        if settings is not None and name in settings:
            return settings[name]
        raise AttributeError(name)

    @property
    def desktop_path(self):
        path = (self.settings["desktop_dir"] or "").strip()
        if path and _expand(path):
            return _expand(path)
        xdg = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DESKTOP)
        if xdg and os.path.abspath(xdg) != os.path.expanduser("~"):
            return xdg
        return os.path.expanduser("~/Desktop")

    @property
    def cell_width_px(self):
        return int(self.cell_width) or max(int(self.icon_size) + 48, 100)

    @property
    def extra_sources(self):
        """Extra folders (contents shown) and single files, in settings order, deduplicated."""
        raw = self.settings["extra_paths"]
        seen, out = {self.desktop_path}, []
        for entry in raw if isinstance(raw, list) else ():
            if isinstance(entry, str) and entry.strip():
                path = _expand(entry)
                if path and path not in seen:
                    seen.add(path)
                    out.append(path)
        return out

    def layout_key(self):
        """Settings that change grid geometry or item lists; others only restyle."""
        s = self.settings
        return (s["desktop_dir"], tuple(self.extra_sources), s["icon_size"], s["cell_width"], s["cell_height"],
                s["margin"], s["label_lines"], s["show_hidden"], s["thumbnails"])
