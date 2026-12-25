# SPDX-License-Identifier: LGPL-2.1-or-later
"""A file whose features end FreeCAD while they are being rebuilt opens the next time without them.

FreeCAD's kernel can crash on a shape, and Python cannot catch that: FreeCAD is gone, with everything that is open in
it, and the file would do the same again at every try. So a small note is written before the features of a file are
rebuilt and taken away afterwards. A note that is still there when no FreeCAD is rebuilding that file means that
FreeCAD closed in between: the file then opens as an imported body, and the open notice says why. The note counts for
this file as it is now and this version of FreeWorks; a copy, a changed file or an update tries the features again.

No notes in console runs and in scripted check runs, which are stopped from outside (see optionsextras2._check_run).
Switch OpenGuard (Mod/FreeWorks, on) or FW_OPEN_GUARD=0/1.
"""
import hashlib
import json
import os

import FreeCAD as App

FOLDER = "FreeWorks-opening"


def _enabled():
    flag = os.environ.get("FW_OPEN_GUARD")
    if flag in ("0", "1"):
        return flag == "1"
    if not App.GuiUp:
        return False
    from swstyle.optionsextras2 import _check_run
    return (App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("OpenGuard", True)
            and not _check_run())


def note_path(path):
    """Where the note for this file is. The name says nothing about the file."""
    from . import rebuild_api
    now, code = os.stat(path), os.stat(rebuild_api.__file__)
    key = "|".join(str(x) for x in (os.path.normcase(os.path.abspath(path)), now.st_size, now.st_mtime_ns,
                                    code.st_size, code.st_mtime_ns))
    return os.path.join(App.getUserAppDataDir(), FOLDER, hashlib.sha256(key.encode("utf-8")).hexdigest()[:32] + ".json")


class Rebuilding:
    """with Rebuilding(path, wanted) as guard: ... guard.closed is True when FreeCAD did not live through the last
    rebuild of this file; then no new note is written and the old one stays."""

    def __init__(self, path, wanted=True):
        self.closed = False
        self.note = None
        try:
            if wanted and _enabled():
                self._begin(note_path(path))
        except Exception as error:              # never a reason not to open the file
            App.Console.PrintLog("open guard: %s\n" % error)

    def _begin(self, note):
        from swstyle.optionsextras2 import _created, process_alive
        if os.path.exists(note):
            try:
                with open(note, encoding="utf-8") as handle:
                    data = json.load(handle)
            except ValueError:
                data = {}                       # FreeCAD closed while it was written
            self.closed = not process_alive(data.get("pid"), data.get("created", 0))
            return                              # still there and alive: another FreeCAD is opening the same file
        os.makedirs(os.path.dirname(note), exist_ok=True)
        with open(note, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "created": _created()}, handle)
        self.note = note

    def end(self):
        """The rebuild is over (built, given up or failed with an error): the note goes."""
        note, self.note = self.note, None
        if note:
            try:
                os.remove(note)
                os.rmdir(os.path.dirname(note))             # only when it is empty
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.end()
        return False


def notice(name):
    return ("%s opened as an imported body without its features, because FreeCAD closed while it was rebuilding them "
            "the last time. The body has the saved shape, and you can add new features to it. To try the features "
            "again, open a copy of the file under another name." % name)
