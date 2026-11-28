#!/usr/bin/env python3
"""Desktop companion entry point.

gtk4-layer-shell turns GTK windows into layer surfaces by interposing a few
libwayland-client functions, so it has to be in the global symbol scope before
GTK pulls in libwayland-client. Loading it with RTLD_GLOBAL before `gi` imports
GTK does that in-process (no LD_PRELOAD, no re-exec). The GTK renderer
variables are set at the same point; launched apps do not inherit them
(controller._launch_context).
"""

import ctypes
import ctypes.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LAYER_SHELL_LIBS = ("/usr/lib/libgtk4-layer-shell.so.0", "/usr/lib64/libgtk4-layer-shell.so.0")

# GTK renderer per the "renderer" setting. GTK picks it once at startup, so the
# service restarts the companion when the setting changes. A grid of icons
# redraws rarely and in small regions, so "cpu" (cairo) keeps the GPU driver
# stack out of the process; "gl" skips the Vulkan loader and its extra drivers.
# GSK_RENDERER / GDK_DISABLE set by the user win.
DEFAULT_RENDERER = "cpu"
RENDERERS = {
    "cpu": {"GSK_RENDERER": "cairo", "GDK_DISABLE": "gl,vulkan,dmabuf"},
    "gl": {"GSK_RENDERER": "ngl", "GDK_DISABLE": "vulkan"},
    "vulkan": {"GSK_RENDERER": "vulkan"},
}

# GObject introspection namespaces; Gtk4LayerShell ships with gtk4-layer-shell.
REQUIRED = {"Gtk": "4.0", "Gdk": "4.0", "Gsk": "4.0", "Graphene": "1.0",
            "Pango": "1.0", "GdkPixbuf": "2.0", "Gtk4LayerShell": "1.0"}


def emit(**message):
    print(json.dumps(message, ensure_ascii=False), flush=True)


def load_layer_shell():
    """Load gtk4-layer-shell globally ahead of GTK; False when it is missing."""
    paths = [p for p in LAYER_SHELL_LIBS if os.path.exists(p)] or [ctypes.util.find_library("gtk4-layer-shell")]
    for path in filter(None, paths):
        try:
            ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
            return True
        except OSError:
            pass
    return False


def configured_renderer(data_dir):
    try:
        with open(os.path.join(data_dir, "config.json"), encoding="utf-8") as handle:
            value = json.load(handle)["settings"]["renderer"]
    except (OSError, ValueError, KeyError, TypeError):
        value = None
    return value if value in RENDERERS else DEFAULT_RENDERER


def main():
    if len(sys.argv) != 3 or sys.argv[1] != "--data-dir":
        print("usage: main.py --data-dir DIR", file=sys.stderr)
        return 2

    if not load_layer_shell():
        emit(event="fatal", code="missing-layer-shell")
        return 1
    data_dir = os.path.abspath(os.path.expanduser(sys.argv[2]))
    for name, value in RENDERERS[configured_renderer(data_dir)].items():
        os.environ.setdefault(name, value)

    namespace = "gi"
    try:
        import gi

        for namespace, version in REQUIRED.items():
            gi.require_version(namespace, version)
    except (ImportError, ValueError) as error:
        code = "missing-layer-shell" if namespace == "Gtk4LayerShell" else "missing-gtk"
        emit(event="fatal", code=code, detail=str(error))
        return 1

    sys.path.insert(0, HERE)
    from ndesk.app import run

    return run(data_dir)


if __name__ == "__main__":
    sys.exit(main())
