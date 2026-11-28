"""File copy/cut/paste through the Wayland clipboard, compatible with file managers.

Offers the formats Nautilus, Nemo, Thunar, and Dolphin read: GNOME's
x-special/gnome-copied-files, KDE's cut marker, and a plain text/uri-list.
"""

from gi.repository import Gdk, Gio, GLib

GNOME = "x-special/gnome-copied-files"
KDE_CUT = "application/x-kde-cutselection"
URI_LIST = "text/uri-list"


def _bytes_provider(mime, data):
    return Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(data))


class FileClipboard:
    def __init__(self, display):
        self._clipboard = display.get_clipboard()

    def set_files(self, paths, cut):
        uris = [Gio.File.new_for_path(path).get_uri() for path in paths]
        providers = [
            _bytes_provider(GNOME, ("cut" if cut else "copy").encode() + b"\n" + "\n".join(uris).encode()),
            _bytes_provider(URI_LIST, ("\r\n".join(uris) + "\r\n").encode()),
            _bytes_provider("text/plain;charset=utf-8", "\n".join(paths).encode()),
        ]
        if cut:
            providers.append(_bytes_provider(KDE_CUT, b"1"))
        self._clipboard.set_content(Gdk.ContentProvider.new_union(providers))

    def set_text(self, text):
        self._clipboard.set(text)

    def has_files(self):
        formats = self._clipboard.get_formats()
        return formats.contain_mime_type(GNOME) or formats.contain_mime_type(URI_LIST)

    def clear(self):
        self._clipboard.set_content(None)

    def read_files(self, callback):
        """callback(paths, cut) with local paths; empty list when nothing usable."""
        formats = self._clipboard.get_formats()
        cut_hint = formats.contain_mime_type(KDE_CUT)
        mimes = [m for m in (GNOME, URI_LIST) if formats.contain_mime_type(m)]
        if not mimes:
            callback([], False)
            return

        def on_read(clipboard, result):
            try:
                stream, mime = clipboard.read_finish(result)
            except GLib.Error:
                callback([], False)
                return
            _read_all(stream, lambda data: self._parse(data, mime, cut_hint, callback))

        self._clipboard.read_async(mimes, GLib.PRIORITY_DEFAULT, None, on_read)

    def _parse(self, data, mime, cut_hint, callback):
        if cut_hint:
            def on_kde(clipboard, result):
                paths, gnome_cut = _paths_from(data, mime)
                try:
                    stream, _mime = clipboard.read_finish(result)
                except GLib.Error:
                    callback(paths, gnome_cut)
                    return
                _read_all(stream, lambda flag: callback(paths, gnome_cut or flag.strip() == b"1"))

            self._clipboard.read_async([KDE_CUT], GLib.PRIORITY_DEFAULT, None, on_kde)
            return
        paths, cut = _paths_from(data, mime)
        callback(paths, cut)


def _paths_from(data, mime):
    text = data.decode("utf-8", "replace")
    lines = [line.strip() for line in text.replace("\r", "").split("\n") if line.strip()]
    cut = False
    if mime == GNOME and lines and lines[0] in ("copy", "cut"):
        cut = lines[0] == "cut"
        lines = lines[1:]
    paths = []
    for line in lines:
        if line.startswith("#"):
            continue
        if line.startswith("file:"):
            path = Gio.File.new_for_uri(line).get_path()
            if path:
                paths.append(path)
        elif line.startswith("/"):
            paths.append(line)
    return paths, cut


def _read_all(stream, done, chunks=None):
    chunks = [] if chunks is None else chunks

    def on_chunk(source, result):
        try:
            data = source.read_bytes_finish(result)
        except GLib.Error:
            done(b"".join(chunks))
            return
        if data.get_size() == 0:
            source.close_async(GLib.PRIORITY_DEFAULT, None, None)
            done(b"".join(chunks))
            return
        chunks.append(data.get_data())
        source.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, on_chunk)

    stream.read_bytes_async(65536, GLib.PRIORITY_DEFAULT, None, on_chunk)
