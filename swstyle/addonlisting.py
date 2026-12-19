# SPDX-License-Identifier: LGPL-2.1-or-later
"""Optional: list the add-on in FreeCAD's Addon Manager (GitHub #21). Off by default.

FreeCAD's Addon Manager shows only the addons of its online catalog and the entries of
Preferences > Addon Manager > Custom repositories. FreeWorks is in neither, so a copy unpacked into
Mod/FreeWorks does not appear there.

Nothing here runs at start-up. Only when the user asks for it (Tools > Add-Ins... > Show in Addon
Manager..., then confirms) is one line added to Custom repositories:
    https://github.com/PlasticBuild/FreeWorks main
Existing entries are kept in their order; nothing is added when an entry for a repository named
FreeWorks is already there (ours in any spelling, or a fork). The exact line added is remembered
(Mod/FreeWorks AddonManagerEntry) so Remove from Addon Manager... takes out that line and nothing
else. Declining or closing the question changes no setting.
Release rule: the entry follows the main branch, so main may only move at a release (docs/INSTALL.md).
"""
import os

import FreeCAD as App

REPO_URL = "https://github.com/PlasticBuild/FreeWorks"
BRANCH = "main"
LINE = "%s %s" % (REPO_URL, BRANCH)
ADDONS = "User parameter:BaseApp/Preferences/Addons"
KEY = "CustomRepositories"
RECORD = "AddonManagerEntry"        # the exact line FreeWorks added, "" when none
FOLDER = "FreeWorks"

ABSENT, OURS, OTHER, ELSEWHERE = "absent", "ours", "other", "elsewhere"


def _params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def _addons():
    return App.ParamGet(ADDONS)


def _same(a, b):
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except Exception:
        return False


def addon_folder():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def in_user_mod(folder=None):
    """True when the running copy is <user data>/Mod/FreeWorks, the folder the Addon Manager manages."""
    folder = folder or addon_folder()
    mod = os.path.join(App.getUserAppDataDir(), "Mod")
    return os.path.basename(os.path.normpath(folder)) == FOLDER and _same(os.path.dirname(os.path.normpath(folder)), mod)


def _url_of(line):
    url = line.strip().split(" ")[0].strip().rstrip("/")
    if url.lower().endswith(".git"):
        url = url[:-4]
    return url.lower()


def listed(text):
    """True when an entry already gives the Addon Manager an addon named FreeWorks: ours in any spelling, or another
    repository whose last URL part is FreeWorks (a fork). The Addon Manager names a custom addon after that last part
    and ignores a second one of the same name, so ours is never added then."""
    for line in text.split("\n"):
        url = _url_of(line)
        if url and (url == REPO_URL.lower() or url.split("/")[-1] == FOLDER.lower()):
            return True
    return False


def _lines(text):
    return text.split("\n") if text else []


def state():
    """OURS: the line FreeWorks added is there. OTHER: another FreeWorks entry is there (user's own or a fork).
    ELSEWHERE: this copy does not run from the profile's Mod/FreeWorks. ABSENT: can be added. Reads only."""
    text = _addons().GetString(KEY, "")
    rec = _params().GetString(RECORD, "")
    if rec and rec in _lines(text):
        return OURS
    if listed(text):
        return OTHER
    if not in_user_mod():
        return ELSEWHERE
    return ABSENT


def add():
    """After the user agreed: appends LINE. Returns True when added. Writes nothing unless state() is ABSENT."""
    if state() != ABSENT:
        return False
    addons = _addons()
    lines = [line for line in _lines(addons.GetString(KEY, "")) if line.strip()]
    lines.append(LINE)
    addons.SetString(KEY, "\n".join(lines))
    _params().SetString(RECORD, LINE)
    App.Console.PrintLog("FreeCAD: interface add-on added to the Addon Manager's Custom repositories\n")
    return True


def remove():
    """Undo: removes the one line FreeWorks added (only that exact line, once), keeps every other entry and its
    order, and forgets the record. Returns True when a line was removed."""
    p = _params()
    rec = p.GetString(RECORD, "")
    if not rec:
        return False
    addons = _addons()
    lines = _lines(addons.GetString(KEY, ""))
    removed = False
    if rec in lines:
        lines.remove(rec)
        removed = True
        text = "\n".join(lines)
        if text.strip():
            addons.SetString(KEY, text)
        else:
            addons.RemString(KEY)
    p.RemString(RECORD)
    return removed


# ------------------------------------------------------------------ the question (GUI)
ADD_TEXT = ("Show this add-on in FreeCAD's Addon Manager?\n\n"
            "This adds one line to Addon Manager > Preferences > Custom repositories:\n\n%s\n\n"
            "The Addon Manager then lists the add-on as installed, with Disable, Update and Uninstall. Its Update "
            "installs the version on that repository's main branch. Your other entries are kept. You can take the "
            "line out again here with Remove from Addon Manager." % LINE)
REMOVE_TEXT = ("Remove the add-on from FreeCAD's Addon Manager?\n\n"
               "This takes out only the line the add-on added to Custom repositories:\n\n%s\n\n"
               "Your other entries are kept. The add-on itself stays installed and active." % LINE)


def button_text():
    return "Remove from Addon Manager..." if state() == OURS else "Show in Addon Manager..."


def _box(parent, title, text, ok_label=None):
    from PySide import QtWidgets
    msg = QtWidgets.QMessageBox(parent)
    msg.setObjectName("FWAddonListing")
    msg.setWindowTitle(title)
    msg.setText(text)
    msg.setIcon(QtWidgets.QMessageBox.Question if ok_label else QtWidgets.QMessageBox.Information)
    if ok_label:
        ok = msg.addButton(ok_label, QtWidgets.QMessageBox.AcceptRole)
        cancel = msg.addButton("Cancel", QtWidgets.QMessageBox.RejectRole)
        msg.setDefaultButton(cancel)
        msg.setEscapeButton(cancel)
    else:
        ok = msg.addButton("OK", QtWidgets.QMessageBox.AcceptRole)
    msg.exec_()
    return ok_label is not None and msg.clickedButton() is ok


def run(parent=None):
    """The button: asks first; only an explicit Add / Remove changes a setting."""
    s = state()
    title = "Addon Manager"
    if s == OURS:
        if _box(parent, title, REMOVE_TEXT, "Remove"):
            remove()
    elif s == OTHER:
        _box(parent, title, "Custom repositories already has an entry for a repository named FreeWorks, so the "
             "Addon Manager can already list it. Nothing was changed.\n\nTo change it, open Addon Manager > "
             "Preferences > Custom repositories.")
    elif s == ELSEWHERE:
        _box(parent, title, "This copy of the add-on does not run from your profile's Mod/FreeWorks folder, which "
             "is the only place the Addon Manager manages. Nothing was changed.\n\nInstall the add-on into %s "
             "to use this." % os.path.join(App.getUserAppDataDir(), "Mod", FOLDER))
    else:
        if _box(parent, title, ADD_TEXT, "Add to Addon Manager"):
            add()
    return state()
