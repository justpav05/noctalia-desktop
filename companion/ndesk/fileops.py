"""File operations run on a worker thread; results come back on the main loop."""

import os
import threading

from gi.repository import Gio, GLib


def split_ext(name):
    if name.startswith(".") and name.count(".") == 1:
        return name, ""
    for double in (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst"):
        if name.endswith(double):
            return name[: -len(double)], double
    base, ext = os.path.splitext(name)
    return base, ext


def unique_name(directory, name):
    if not os.path.lexists(os.path.join(directory, name)):
        return name
    base, ext = split_ext(name)
    counter = 2
    while True:
        candidate = f"{base} ({counter}){ext}"
        if not os.path.lexists(os.path.join(directory, candidate)):
            return candidate
        counter += 1


def _copy_recursive(source, dest):
    info = source.query_info("standard::type", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
    if info.get_file_type() == Gio.FileType.DIRECTORY:
        dest.make_directory(None)
        enumerator = source.enumerate_children("standard::name", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        for child in enumerator:
            name = child.get_name()
            _copy_recursive(source.get_child(name), dest.get_child(name))
        enumerator.close(None)
    else:
        source.copy(dest, Gio.FileCopyFlags.NOFOLLOW_SYMLINKS | Gio.FileCopyFlags.ALL_METADATA, None, None, None)


def _delete_recursive(gfile):
    info = gfile.query_info("standard::type", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
    if info.get_file_type() == Gio.FileType.DIRECTORY:
        enumerator = gfile.enumerate_children("standard::name", Gio.FileQueryInfoFlags.NOFOLLOW_SYMLINKS, None)
        for child in enumerator:
            _delete_recursive(gfile.get_child(child.get_name()))
        enumerator.close(None)
    gfile.delete(None)


def _transfer(paths, dest_dir, move):
    """Copy or move paths into dest_dir. Returns ({source_path: new_name}, [errors])."""
    placed, errors = {}, []
    for path in paths:
        source = Gio.File.new_for_path(path)
        name = os.path.basename(path.rstrip("/"))
        if move and os.path.dirname(os.path.abspath(path)) == os.path.abspath(dest_dir):
            continue
        if os.path.abspath(dest_dir).startswith(os.path.abspath(path) + os.sep) or os.path.abspath(dest_dir) == os.path.abspath(path):
            errors.append(f"{name}: cannot move a folder into itself")
            continue
        target_name = unique_name(dest_dir, name)
        dest = Gio.File.new_for_path(os.path.join(dest_dir, target_name))
        try:
            if move:
                try:
                    source.move(dest, Gio.FileMoveFlags.NOFOLLOW_SYMLINKS | Gio.FileMoveFlags.ALL_METADATA,
                                None, None, None)
                except GLib.Error as error:
                    if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.WOULD_RECURSE):
                        raise
                    _copy_recursive(source, dest)
                    _delete_recursive(source)
            else:
                _copy_recursive(source, dest)
            placed[path] = target_name
        except GLib.Error as error:
            errors.append(f"{name}: {error.message}")
    return placed, errors


class FileOps:
    def __init__(self, on_error):
        self._on_error = on_error

    def _run(self, work, done=None):
        def target():
            try:
                result = work()
            except Exception as error:  # report anything unexpected instead of dying silently
                result = ({}, [str(error)])
            GLib.idle_add(self._finish, result, done)

        threading.Thread(target=target, daemon=True).start()

    def _finish(self, result, done):
        placed, errors = result
        if errors:
            self._on_error("\n".join(errors[:6]))
        if done is not None:
            done(placed)
        return GLib.SOURCE_REMOVE

    def copy(self, paths, dest_dir, done=None):
        self._run(lambda: _transfer(list(paths), dest_dir, move=False), done)

    def move(self, paths, dest_dir, done=None):
        self._run(lambda: _transfer(list(paths), dest_dir, move=True), done)

    def trash(self, paths, done=None):
        def work():
            errors = []
            for path in paths:
                try:
                    Gio.File.new_for_path(path).trash(None)
                except GLib.Error as error:
                    errors.append(f"{os.path.basename(path)}: {error.message}")
            return {}, errors

        self._run(work, done)

    def make_folder(self, directory, name):
        name = unique_name(directory, name)
        try:
            Gio.File.new_for_path(os.path.join(directory, name)).make_directory(None)
        except GLib.Error as error:
            self._on_error(error.message)
            return None
        return name

    def make_file(self, directory, name, template=None):
        name = unique_name(directory, name)
        dest = Gio.File.new_for_path(os.path.join(directory, name))
        try:
            if template:
                Gio.File.new_for_path(template).copy(dest, Gio.FileCopyFlags.NONE, None, None, None)
            else:
                dest.create(Gio.FileCreateFlags.NONE, None).close(None)
        except GLib.Error as error:
            self._on_error(error.message)
            return None
        return name

    def rename(self, path, new_name):
        if not new_name or "/" in new_name or new_name in (".", ".."):
            return False, "invalid name"
        try:
            Gio.File.new_for_path(path).set_display_name(new_name, None)
        except GLib.Error as error:
            return False, error.message
        return True, None
