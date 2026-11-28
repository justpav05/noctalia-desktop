# Desktop

Classic desktop icons for Noctalia: the contents of `~/Desktop` on a grid below your windows.

- Files, folders, and `.desktop` launchers, with thumbnails for images and videos
- Drag icons around the grid; positions are remembered
- Drag files in from (and out to) file managers; drop onto a folder to move, onto a launcher to open with it
- Rubber-band selection, Ctrl/Shift click
- Right-click menus on icons (open, open with, cut/copy, rename, trash, copy path, properties) and on empty space (new folder/document, paste, arrange, terminal here, wallpaper, settings)
- Keyboard: Enter, Delete, F2, F5, Ctrl+A/C/X/V, Ctrl+Shift+N, arrows, Menu
- Follows Noctalia's palette, dark mode, corner roundness, and language

## Installation

Needs Noctalia v5 (plugin API 31 or newer) on a Wayland compositor with layer-shell support (niri, Hyprland, Sway, ...).

1. Install the dependencies (Arch):

   ```sh
   sudo pacman -S python-gobject gtk4 gtk4-layer-shell
   ```

2. Copy the `desktop` folder into Noctalia's local plugin directory:

   ```sh
   mkdir -p ~/.local/share/noctalia/plugins
   cp -r desktop ~/.local/share/noctalia/plugins/desktop
   ```

3. Enable the plugin:

   ```sh
   noctalia msg config-reload
   noctalia msg plugins enable whyoolw/desktop
   ```

Icons from `~/Desktop` appear after a few seconds. Settings live under **Settings → Plugins → Desktop** (the gear icon). To get the show/hide tile, add **Desktop** to the control-center shortcuts.

To uninstall:

```sh
noctalia msg plugins disable whyoolw/desktop
rm -r ~/.local/share/noctalia/plugins/desktop
```

## Why a companion process

Noctalia's plugin UI cannot put a full-screen surface below windows with drag and drop, a rubber band, or pointer-anchored menus. The desktop itself is a small GTK 4 + gtk4-layer-shell program in `companion/`. The plugin's service starts and restarts it and passes settings through `config.json` in the plugin data directory.

## IPC

```sh
noctalia msg plugin whyoolw/desktop:service all toggle    # also: show, hide
noctalia msg plugin whyoolw/desktop:service all arrange name   # name, type, size, modified
noctalia msg plugin whyoolw/desktop:service all refresh
noctalia msg plugin whyoolw/desktop:service all restart
```

A control-center tile (`Desktop`) shows and hides the icons.
