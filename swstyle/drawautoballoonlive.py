# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: while the Auto Balloon PropertyManager is open, its balloons on the views picked so far follow its
settings. Change Balloon Layout (Top / Bottom / Left / Right / Square / Circular), Ignore multiple instances,
Insert magnetic line(s), Leader attachment, Style, Size, Balloon text, Lower text or the Item Numbers rows, and
those balloons are laid out and drawn again at once; OK keeps them, Cancel takes them all back (one undo step).

Before this, a view was ballooned at its pick with the settings of that moment: a setting changed afterwards
did nothing to those balloons (it only acted on the next view picked), so the settings rows looked dead once a
view was done.

Off by default until the PC check passes: Preferences parameter "AutoBalloonLive" (Mod/FreeWorks/Drawings) = True.

Only what this PM made is drawn again: balloons that were on the view before it opened stay as they are
(SolidWorks' Auto Balloon on a ballooned view adds only what has none, and so does the redo here).
"""

import FreeCAD as App
from PySide import QtCore

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "AutoBalloonLive"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def _alive(o):
    try:
        return o is not None and o.Document is not None and o.Document.getObject(o.Name) is o
    except Exception:
        return False


def redo(pn):
    """Each view this PM ballooned, ballooned again with its settings now. Returns how many views."""
    views = list(getattr(pn, "_fw_views", {}).items())
    if not views:
        return 0
    doc = pn.doc
    n = 0
    for name, objs in views:
        view = doc.getObject(name)
        gone = set()
        for o in objs:
            if _alive(o):
                gone.add(o.Name)
                try:
                    doc.removeObject(o.Name)
                except Exception as error:
                    _fw_log("drawautoballoonlive remove", error)
        pn.made[:] = [o for o in pn.made if _alive(o) and o.Name not in gone]
        pn._fw_views.pop(name, None)
        pn.done.discard(name)
        if view is None:
            continue
        pn.balloon(view)
        n += 1
    doc.recompute()
    return n


def _connect(pn):
    state = {"pending": False}

    def changed():
        state["pending"] = False
        try:
            if redo(pn):
                pn.say("Balloons laid out again with these settings. Click another view, or OK.")
        except Exception as error:
            pn.say("The balloons could not be laid out again with these settings: %s" % error)

    def later(*_):
        if not state["pending"] and getattr(pn, "_fw_views", None):
            state["pending"] = True
            QtCore.QTimer.singleShot(0, changed)

    pn.layout.currentTextChanged.connect(later)
    for w in (pn.shape, pn.size, pn.text, pn.lower_kind):
        w.currentTextChanged.connect(later)
    for w in (pn.ignore, pn.magnetic, pn.keep_numbers, pn.sequential):
        w.toggled.connect(later)
    pn.attach.buttonClicked.connect(later)
    pn.user.valueChanged.connect(later)
    pn.start.valueChanged.connect(later)
    pn.step.valueChanged.connect(later)
    for w in (pn.custom, pn.lower_custom):
        w.editingFinished.connect(later)


def install(cls):
    """Wraps AutoBalloonPanel.build() and balloon() (drawannot calls this when it loads)."""
    if getattr(cls, "_fw_live", False):
        return
    build0, balloon0 = cls.build, cls.balloon

    def build(self, _build0=build0):
        self._fw_views = {}
        out = _build0(self)
        if enabled():
            try:
                _connect(self)
            except Exception as error:
                _fw_log("drawautoballoonlive connect", error)
        return out

    def balloon(self, view, _balloon0=balloon0):
        n = len(self.made)
        out = _balloon0(self, view)
        try:
            views = self.__dict__.setdefault("_fw_views", {})
            if len(self.made) > n:
                views[view.Name] = list(self.made[n:])
        except Exception as error:
            _fw_log("drawautoballoonlive keep", error)
        return out
    cls.build, cls.balloon = build, balloon
    cls._fw_live = True
