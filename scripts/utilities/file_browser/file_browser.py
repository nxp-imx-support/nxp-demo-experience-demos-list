#!/usr/bin/env python3

"""
Copyright 2026 NXP

SPDX-License-Identifier: BSD-3-Clause

A very simple read-only file browser for GoPoint.
Usage: file_browser.py [start_directory]
"""

import os
import sys
import time

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk as gtk

PREVIEW_BYTES = 4096


def human_size(size):
    """Format a byte count for display"""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return "%d %s" % (size, unit) if unit == "B" else "%.1f %s" % (size, unit)
        size /= 1024.0
    return "%.1f TB" % size


class FileBrowser(gtk.Window):
    """Main window of the file browser"""

    def __init__(self, start):
        super().__init__(title="File Browser")
        self.set_default_size(800, 480)
        self.connect("destroy", gtk.main_quit)

        self.cwd = start
        self.show_hidden = False

        box = gtk.Box(orientation=gtk.Orientation.VERTICAL, spacing=4)
        self.add(box)

        # Toolbar
        bar = gtk.Box(spacing=4)
        for label, cb in (
            ("Up", self.on_up),
            ("Home", self.on_home),
            ("Refresh", lambda _b: self.load(self.cwd)),
        ):
            btn = gtk.Button(label=label)
            btn.connect("clicked", cb)
            bar.pack_start(btn, False, False, 0)
        self.path_entry = gtk.Entry()
        self.path_entry.connect("activate", self.on_path_entered)
        bar.pack_start(self.path_entry, True, True, 0)
        hidden = gtk.CheckButton(label="Hidden")
        hidden.connect("toggled", self.on_hidden_toggled)
        bar.pack_start(hidden, False, False, 0)
        box.pack_start(bar, False, False, 4)

        # File list: icon, name, size, modified, is_dir
        self.store = gtk.ListStore(str, str, str, str, bool)
        self.view = gtk.TreeView(model=self.store)
        self.view.connect("row-activated", self.on_row_activated)
        icon_col = gtk.TreeViewColumn("", gtk.CellRendererPixbuf(), icon_name=0)
        self.view.append_column(icon_col)
        for idx, title in ((1, "Name"), (2, "Size"), (3, "Modified")):
            col = gtk.TreeViewColumn(title, gtk.CellRendererText(), text=idx)
            col.set_resizable(True)
            col.set_expand(idx == 1)
            self.view.append_column(col)
        scroll = gtk.ScrolledWindow()
        scroll.add(self.view)
        box.pack_start(scroll, True, True, 0)

        self.status = gtk.Label(xalign=0)
        box.pack_start(self.status, False, False, 4)

        self.load(self.cwd)

    def load(self, path):
        """Fill the list with the contents of path"""
        try:
            names = os.listdir(path)
        except OSError as err:
            self.status.set_text("Error: %s" % err.strerror)
            return
        self.cwd = os.path.realpath(path)
        self.path_entry.set_text(self.cwd)
        self.store.clear()

        entries = []
        for name in names:
            if not self.show_hidden and name.startswith("."):
                continue
            full = os.path.join(self.cwd, name)
            try:
                st = os.stat(full)
                is_dir = os.path.isdir(full)
                size = "" if is_dir else human_size(st.st_size)
                mtime = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
            except OSError:
                is_dir, size, mtime = False, "?", "?"
            entries.append((not is_dir, name.lower(), name, size, mtime, is_dir))
        entries.sort()
        for _, _, name, size, mtime, is_dir in entries:
            icon = "folder" if is_dir else "text-x-generic"
            self.store.append([icon, name, size, mtime, is_dir])
        self.status.set_text("%d items" % len(entries))

    def on_up(self, _btn):
        self.load(os.path.dirname(self.cwd))

    def on_home(self, _btn):
        self.load(os.path.expanduser("~"))

    def on_path_entered(self, entry):
        self.load(entry.get_text())

    def on_hidden_toggled(self, btn):
        self.show_hidden = btn.get_active()
        self.load(self.cwd)

    def on_row_activated(self, _view, path, _col):
        row = self.store[path]
        full = os.path.join(self.cwd, row[1])
        if row[4]:
            self.load(full)
        else:
            self.preview(full)

    def preview(self, full):
        """Show the start of a file in a dialog"""
        try:
            with open(full, "rb") as handle:
                data = handle.read(PREVIEW_BYTES)
            if b"\0" in data:
                text = "Binary file, %s" % human_size(os.path.getsize(full))
            else:
                text = data.decode("utf-8", errors="replace")
        except OSError as err:
            self.status.set_text("Error: %s" % err.strerror)
            return
        dialog = gtk.Dialog(title=os.path.basename(full), transient_for=self)
        dialog.set_default_size(600, 400)
        dialog.add_button("Close", gtk.ResponseType.CLOSE)
        view = gtk.TextView()
        view.set_editable(False)
        view.set_monospace(True)
        view.get_buffer().set_text(text)
        scroll = gtk.ScrolledWindow()
        scroll.add(view)
        dialog.get_content_area().pack_start(scroll, True, True, 0)
        dialog.show_all()
        dialog.run()
        dialog.destroy()


def main():
    start = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~")
    if not os.path.isdir(start):
        start = "/"
    win = FileBrowser(start)
    win.show_all()
    gtk.main()


if __name__ == "__main__":
    main()
