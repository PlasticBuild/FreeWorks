# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' status bar says the part is rebuilding, and (2026) that Esc interrupts it
(1000-hour recordings, batch 4; Engine Cover 2026). FreeCAD rebuilds without a word; here the message shows as a
recompute starts and goes when it ends. The status bar is painted straight away, because no events
run during a recompute. Off with RebuildStatus.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import time
import FreeCAD as App
import FreeCADGui as Gui

PAINT_GAP = 0.25        # s: one synchronous status-bar paint per quarter second at most
FEW = 40                # objects: a new or small document's first rebuild is not painted for (a
                        # 300-part assembly build made 20 parts, each forcing a 50 ms paint)
SLOW = 0.3              # s: a document whose last rebuild took less is not painted for (the message
                        # would be gone before anyone saw it; an assembly build runs hundreds of these)

from . import paths

PARAM = "RebuildStatus"
TEXT = "Rebuilding, Please wait ..."
PREVIEW_TEXT = "Press <ESC> to cancel Preview"     # SolidWorks, while a PropertyManager preview builds
PREVIEW = [False]                                   # set by the page whose preview is building (filletpm)
ESC_TEXT = "Rebuilding, press Esc to stop it ..."   # SolidWorks 2026 names the key that interrupts
                        # the rebuild (Engine Cover 2026); FreeCAD's own "Allow aborting
                        # recomputation" option makes Esc ask "Abort the operation?" and stops it


def rebuild_text():
    """The rebuild message: it names Esc only while FreeCAD lets Esc stop a rebuild."""
    try:
        if App.ParamGet("User parameter:BaseApp/Preferences/Document").GetBool("CanAbortRecompute", True):
            return ESC_TEXT
    except Exception as _fw_err:
        _fw_log("rebuildstatus.py:46", _fw_err)
    return TEXT

_observer = None
NAMES_FEATURE = "RebuildNamesFeature"
NEXT_GAP = 0.25         # s: the feature in the message changes at most this often


def feature_text(text, obj, number, count):
    """The message with the feature that is being built: "Rebuilding Fillet3 (12 of 45), press Esc to stop it ..."."""
    label = obj.Label if len(obj.Label) <= 40 else obj.Label[:38] + "..."
    return "Rebuilding %s (%d of %d)" % (label, number, count) + text[len("Rebuilding"):]


QUIET_QUICK = "RebuildMessageQuietWhenQuick"


def quiet_quick():
    """speed053d switch (Mod/FreeWorks RebuildMessageQuietWhenQuick, default on): no message for quick rebuilds."""
    try:
        return paths.params().GetBool(QUIET_QUICK, True)
    except Exception:
        return True


def enabled():
    return paths.params().GetBool(PARAM, True)


def _bar():
    mw = Gui.getMainWindow()
    return mw.statusBar() if mw is not None else None


def _safe_to_paint(doc, bar):
    """A synchronous repaint is only done for a rebuild of the document in front, with the window
    up: a recompute that runs while a document closes (or before the window shows) repainted
    widgets being torn down and crashed FreeCAD (sweep 2026-11-05)."""
    try:
        if not bar.isVisible():
            return False
        gdoc = Gui.ActiveDocument
        if gdoc is None or gdoc.Document is not doc:
            return False
        return doc.Name in App.listDocuments()
    except Exception:
        return False


def _in_front(doc):
    """The document the user is looking at (or no GUI document at all, as in a check)."""
    try:
        gdoc = Gui.ActiveDocument
        return gdoc is None or gdoc.Document is doc
    except Exception:
        return True


NO_FORCED_PAINT = "RebuildMessageNoForcedPaint"


def _paint_waits():
    """speed-053r switch (Mod/FreeWorks RebuildMessageNoForcedPaint, default on). bar.repaint() made Qt paint every
    dirty part of the window at once, the 3D view included (the window is composed as one when it holds an OpenGL
    widget): 30-250 ms per slow rebuild in the cloud. While FreeCAD lets Esc stop a rebuild (CanAbortRecompute, its
    default) the rebuild runs events now and then, and the message paints with them; with that option off nothing
    paints until the rebuild ends, so the forced paint stays."""
    try:
        if not paths.params().GetBool(NO_FORCED_PAINT, True):
            return False
        return App.ParamGet("User parameter:BaseApp/Preferences/Document").GetBool("CanAbortRecompute", True)
    except Exception:
        return False


def _steps(doc, first):
    """The names of what this rebuild builds from first on, in FreeCAD's order: what is touched, and what hangs on it. Not planes
    and axes, folders or the body itself."""
    todo = {first.Name}
    for obj in doc.Objects:
        if obj is first or "Touched" in obj.State:
            todo.add(obj.Name)
            todo.update(o.Name for o in obj.InListRecursive)
    return [o.Name for o in App.getDependentObjects(doc.Objects, 1) if o.Name in todo and o.isDerivedFrom("Part::Feature")
            and not o.isDerivedFrom("Part::BodyBase") and not o.isDerivedFrom("Part::Datum")]


def _ours(text):
    return text in (TEXT, ESC_TEXT, PREVIEW_TEXT) or text.startswith("Rebuilding ") and text.endswith(" ...")


class _Observer:
    def __init__(self):
        self.shown = []         # for checks: each message shown
        self._last_paint = 0.0  # time.monotonic() of the last synchronous repaint
        self.skipped = 0        # for checks: repaints coalesced away
        self._started = {}      # document name -> time.monotonic() its rebuild began
        self._took = {}         # document name -> how long its last rebuild took
        self._showing = False   # the message is up (only then is it cleared)
        self._line = None       # the features of the rebuild that is shown, in FreeCAD's order: (document name, names, places)
        self._named = 0.0       # time.monotonic() of the last change of the feature in the message
        self._done = 0.0        # time.monotonic() of the last finished feature
        self._said = 0.0        # time.monotonic() when the message was last put into the status bar
        self._each = {}         # (document name, feature) -> how long it took the last time

    def slotBeforeRecomputeDocument(self, doc):
        if not enabled():
            return
        try:
            name = doc.Name
            now = time.monotonic()
            self._started[name] = now
            if not _in_front(doc):
                self.skipped += 1       # a document in the background (a component an assembly
                return                  # build loads): no message (0.8 s in the pkg179 profile)
            bar = _bar()
            if bar is None:
                return
            first = SLOW if len(doc.Objects) > FEW else 0.0     # never rebuilt yet: slow only when it is big
            if self._took.get(name, first) < SLOW and quiet_quick():
                # speed053d: a rebuild that is known to be quick gets no message. Qt paints the status bar at once on
                # showMessage and again on clearMessage (6-8 ms each here, twice per rebuild: closing a sketch for a
                # feature rebuilds twice, a PM preview on every change), for a line that showed for a frame or two
                self.skipped += 1
                self._late(name)      # r2 (review R1): this one may turn out slow after all
                return
            text = PREVIEW_TEXT if PREVIEW[0] else rebuild_text()
            self._showing = True
            self._say(bar, text)
            self._watch()
            if self._took.get(name, first) < SLOW:
                self.skipped += 1       # its rebuilds are quick: the message shows, no forced paint
            elif now - self._last_paint < PAINT_GAP:
                self.skipped += 1       # a page open recomputes twice: paint once
            elif _paint_waits():
                self.skipped += 1       # speed-053r: FreeCAD's abortable rebuild pumps events, the message paints then
            elif _safe_to_paint(doc, bar):
                bar.repaint()           # painted now: no events run during the rebuild
                self._last_paint = now
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:120", _fw_err)

    def slotRecomputedObject(self, obj):
        """One feature is done: the message names the next one. FreeCAD lets the window paint right after this call. A long
        rebuild said only that it runs; now it shows where it is, and which feature takes long. Switch RebuildNamesFeature."""
        now, began = time.monotonic(), self._done
        self._done = now
        if not self._showing or PREVIEW[0]:
            return
        try:
            doc = obj.Document
            name = doc.Name
            if name not in self._started or not _in_front(doc) or not paths.params().GetBool(NAMES_FEATURE, True):
                return
            self._each[name, obj.Name] = now - max(began, self._started[name])
            if self._line is None or self._line[0] != name:
                names = _steps(doc, obj)
                self._line = name, names, {n: i for i, n in enumerate(names)}
            _doc, names, places = self._line
            after = {o.Name for o in obj.InList}
            for i in range(places.get(obj.Name, -1) + 1, len(names)):
                ahead = doc.getObject(names[i])
                if ahead is not None and (names[i] in after or "Touched" in ahead.State):
                    break
            else:
                return
            # a quick one right after another isn't named, one that took long the last time always is
            known = self._each.get((name, names[i]))
            if now - self._named < NEXT_GAP and (known < SLOW if known is not None else ahead.isDerivedFrom("Sketcher::SketchObject")):
                return
            bar = _bar()
            if bar is None or bar.currentMessage() and not _ours(bar.currentMessage()):
                return
            self._named = now
            self._say(bar, feature_text(rebuild_text(), ahead, i + 1, len(names)))
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:feature", _fw_err)

    def _say(self, bar, text):
        """The message, and again when FreeCAD empties the status bar after each boolean inside the rebuild."""
        if getattr(self, "_heard", None) is not bar:
            self._heard = bar
            bar.messageChanged.connect(self._emptied)
        self._text = text
        self._said = time.monotonic()
        bar.showMessage(text)
        self.shown.append(text)

    def _emptied(self, text):
        """FreeCAD emptied the bar. Each time the message shows, the window paints and its waiting events run, and a sheet metal
        part empties the bar a hundred times in a rebuild, which took a third longer. So it comes back NEXT_GAP later at most."""
        if text or not self._showing or not getattr(self, "_text", None):
            return
        try:
            wait = NEXT_GAP - (time.monotonic() - self._said)
            if wait <= 0:
                self._again()
                return
            from PySide import QtCore
            t = getattr(self, "_again_timer", None)
            if t is None:
                t = self._again_timer = QtCore.QTimer()
                t.setSingleShot(True)
                t.timeout.connect(self._again)
            if not t.isActive():
                t.start(int(wait * 1000) + 1)       # FreeCAD lets events through while it builds, to catch Esc
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:emptied", _fw_err)

    def _again(self):
        try:
            if self._showing and getattr(self, "_text", None) and not self._heard.currentMessage():
                self._said = time.monotonic()
                self._heard.showMessage(self._text)
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:again", _fw_err)

    def _late(self, name):
        """speed053d r2: a rebuild skipped as quick that is still running after SLOW seconds gets the message then.
        FreeCAD's abortable rebuild lets events through now and then (to catch Esc), so the timer fires mid-rebuild
        only when it really runs long; a quick one ends first and stops the timer."""
        try:
            from PySide import QtCore
            t = getattr(self, "_late_timer", None)
            if t is None:
                t = self._late_timer = QtCore.QTimer()
                t.setSingleShot(True)
                t.setInterval(int(SLOW * 1000))
                t.timeout.connect(self._late_show)
            self._late_name = name
            t.start()
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:late", _fw_err)

    def _late_show(self):
        try:
            name = getattr(self, "_late_name", None)
            if name is None or name not in self._started or self._showing:
                return
            doc = App.listDocuments().get(name)
            if doc is None or not getattr(doc, "Recomputing", True):
                return          # ended without the recomputed signal (stopped with Esc): nothing to say
            bar = _bar()
            if bar is None:
                return
            text = PREVIEW_TEXT if PREVIEW[0] else rebuild_text()
            self._showing = True
            self._say(bar, text)
            self._watch()
            self.late = getattr(self, "late", 0) + 1     # for checks
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:late show", _fw_err)

    def _late_stop(self):
        t = getattr(self, "_late_timer", None)
        if t is not None:
            try:
                t.stop()
            except Exception:
                pass

    def slotRecomputedDocument(self, doc):
        # 053f (review D1): an inner document (a component rebuilt inside an assembly rebuild) that ends first
        # must not stop the outer document's late message
        if getattr(doc, "Name", None) == getattr(self, "_late_name", None):
            self._late_stop()
        try:
            began = self._started.pop(doc.Name, None)
            if began is not None:
                self._took[doc.Name] = time.monotonic() - began
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:128", _fw_err)
        if not self._showing:
            return
        self._clear()

    def _clear(self):
        try:
            bar = _bar()
            self._showing = False
            self._line = self._text = None
            if bar is not None and _ours(bar.currentMessage()):
                bar.clearMessage()
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:137", _fw_err)
        self._watch_stop()

    def _watch(self):
        """053f (review D2): Esc can stop a rebuild without the "recomputed" signal; the message then stayed up
        until the next rebuild. While it is up, a 0.5 s check clears it once no document is rebuilding."""
        try:
            from PySide import QtCore
            t = getattr(self, "_watch_timer", None)
            if t is None:
                t = self._watch_timer = QtCore.QTimer()
                t.setInterval(500)
                t.timeout.connect(self._watch_tick)
            if not t.isActive():
                t.start()
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:watch", _fw_err)

    def _watch_stop(self):
        t = getattr(self, "_watch_timer", None)
        if t is not None:
            try:
                t.stop()
            except Exception:
                pass

    def _watch_tick(self):
        try:
            if not self._showing:
                self._watch_stop()
                return
            docs = App.listDocuments()
            for name in list(self._started):
                doc = docs.get(name)
                if doc is not None and getattr(doc, "Recomputing", False):
                    return              # still rebuilding: keep the message
                self._started.pop(name, None)     # ended without the signal
            self.aborted = getattr(self, "aborted", 0) + 1    # for checks
            self._clear()
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:watch tick", _fw_err)

    def slotDeletedDocument(self, doc):
        try:
            self._took.pop(doc.Name, None)
            self._started.pop(doc.Name, None)
            for key in [k for k in self._each if k[0] == doc.Name]:
                self._each.pop(key)
        except Exception as _fw_err:
            _fw_log("rebuildstatus.py:144", _fw_err)


def observer():
    return _observer


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
