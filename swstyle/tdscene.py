# SPDX-License-Identifier: LGPL-2.1-or-later
"""tdscene r1: the scene of a TechDraw sheet's open window, on FreeCAD 26.3 too.

FreeCAD 26.3's TechDrawGui.getSceneForPage(page) raises "Failed to wrap object" (1.1.4 returns the scene). FreeWorks
asked it in 12 places (sheet tabs, show_page, export, detail, reference highlight, Document Properties, drawmaint,
PM parts, drawings, Window menu), so on 26.3 a drawing had no sheet tabs and those places quietly did nothing.

scene_for_page asks TechDraw first. When that fails, it looks at the open sheet views (TechDraw's QGVPage): their
scene is named after the page (page.Name). Two open drawings can both have a page of that name ("Sheet1"), so a view
is tied to its drawing when its window is the active one (Gui.activeView().getPage() of the active document, the
same the user sees); until then a view counts when it is the only one of that name left unclaimed. A sheet
window is never asked for its page while a removed sheet's window is still open (dpage r1 crash). No event filter, no timer: the active window is read on each call.

Switch: User parameter:BaseApp/Preferences/Mod/FreeWorks/TDSceneFallback (bool, default True). Off = TechDraw's
answer only (26.3: the error, as before).
"""

import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

PARAM = "TDSceneFallback"
KEY = "fwTDPage"            # on a QGVPage view: "<document name>/<page name>" once known
_CACHE = [0.0, []]          # (time, views) for 0.25 s: callers loop over every page each sheet tick


def on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


def _is_sheet_view(w):
    try:
        return w.metaObject().className() == "TechDrawGui::QGVPage"
    except (RuntimeError, AttributeError):
        return False


def _alive(w):
    try:
        w.objectName()
        return True
    except (RuntimeError, AttributeError):
        return False


def sheet_views():
    """Every open TechDraw sheet view: in the main window and in undocked or floating windows."""
    now = time.monotonic()
    if now - _CACHE[0] < 0.25:
        views = [v for v in _CACHE[1] if _alive(v)]
        if len(views) == len(_CACHE[1]):
            return views
    views = []
    mw = Gui.getMainWindow()
    tops = [mw] + [t for t in QtWidgets.QApplication.topLevelWidgets()
                   if t is not mw and isinstance(t, QtWidgets.QMainWindow)]
    for top in tops:
        try:
            for v in top.findChildren(QtWidgets.QGraphicsView):
                if _is_sheet_view(v) and v not in views:
                    views.append(v)
        except RuntimeError:
            continue
    _CACHE[0], _CACHE[1] = now, views
    return views


def _key(doc_name, page_name):
    return "%s/%s" % (doc_name, page_name)


def remember_active():
    """Tie the active sheet window's view to its drawing and page."""
    if dead_sheet_open():
        return
    try:
        gdoc = Gui.ActiveDocument
        view = Gui.activeView()
        if gdoc is None or view is None or not hasattr(view, "getPage"):
            return
        page = view.getPage()
        doc_name, page_name = gdoc.Document.Name, page.Name
    except Exception:
        return
    holders = []
    try:
        area = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        sub = area.activeSubWindow() if area is not None else None
        if sub is not None and sub.widget() is not None:
            holders.append(sub.widget())
    except RuntimeError:
        pass
    win = QtWidgets.QApplication.activeWindow()
    if win is not None and win is not Gui.getMainWindow():
        holders.append(win)             # an undocked sheet window
    for holder in holders:
        try:
            for v in holder.findChildren(QtWidgets.QGraphicsView):
                sc = v.scene() if _is_sheet_view(v) else None
                if sc is not None and sc.objectName() == page_name:
                    v.setProperty(KEY, _key(doc_name, page_name))
                    return
        except RuntimeError:
            continue


def dead_sheet_open():
    """True while a sheet window is still open whose sheet a macro (or the Python console) already removed. Asking
    such a window for its page (MDIViewPage.getPage()) reads freed memory and crashes FreeCAD (dpage r1), so nothing
    here asks any window for its page then. A sheet window's objectName is its page's Name. Same rule as the
    stack's windowmenu.dead_sheet_open (dpage r1)."""
    try:
        live = set()
        for doc in App.listDocuments().values():
            for o in doc.Objects:
                if o.TypeId == "TechDraw::DrawPage":
                    live.add(o.Name)
        mw = Gui.getMainWindow()
        area = mw.findChild(QtWidgets.QMdiArea) if mw is not None else None
        windows = 0
        for sub in (area.subWindowList() if area is not None else []):
            w = sub.widget()
            if w is not None and "MDIViewPage" in w.metaObject().className():
                windows += 1
                if w.objectName() not in live:
                    return True
        views = 0           # FreeCAD 1.1.4 can drop the window from the area first while the document still lists it
        for name in App.listDocuments():
            gdoc = Gui.getDocument(name)
            if gdoc is not None:
                views += len(gdoc.mdiViewsOfType("TechDrawGui::MDIViewPage"))
        if views > windows:
            return True
    except (RuntimeError, AttributeError, ReferenceError, NameError):
        return True
    return False


def _named(v, name):
    try:
        sc = v.scene()
        return sc is not None and sc.objectName() == name
    except RuntimeError:
        return False


def _open_in(page_name):
    """The drawing of every open window of a sheet of that name. Only after dead_sheet_open() said no: it asks them."""
    out = []
    for name in App.listDocuments():
        gdoc = Gui.getDocument(name)
        pages = [v.getPage() for v in gdoc.mdiViewsOfType("TechDrawGui::MDIViewPage")] if gdoc is not None else []
        out += [name for p in pages if p is not None and p.Name == page_name]
    return out


def find_scene(page):
    """The fallback alone: page's scene from the open sheet views, or None."""
    try:
        doc_name, page_name = page.Document.Name, page.Name
    except Exception:
        return None
    if dead_sheet_open():
        return None         # a removed sheet's window is still open: its view and scene may already be freed
    windows = _open_in(page_name)
    if doc_name not in windows:
        return None         # else the one unclaimed Sheet1 of another drawing was taken for it
    if sum(1 for v in sheet_views() if _named(v, page_name)) < len(windows):
        _CACHE[0] = 0.0     # a window opened just now is not among the views yet
    remember_active()
    want = _key(doc_name, page_name)
    loose, taken = [], 0
    for v in sheet_views():
        try:
            sc = v.scene()
            if sc is None or sc.objectName() != page_name:
                continue
            got = v.property(KEY)
        except RuntimeError:
            continue
        if got == want:
            return sc
        if not got:
            loose.append((v, sc))
        else:
            taken += 1
    # one view of that name left unclaimed and every other one already placed: it is this one (no getPage asked)
    if len(loose) == 1 and taken >= sum(1 for v in sheet_views() if _named(v, page_name)) - 1:
        v, sc = loose[0]
        try:
            v.setProperty(KEY, want)
        except RuntimeError:
            pass
        return sc
    return None


def scene_for_page(page):
    """TechDrawGui.getSceneForPage(page), with the fallback when TechDraw cannot hand the scene to Python."""
    import TechDrawGui
    try:
        return TechDrawGui.getSceneForPage(page)
    except Exception:
        if not on():
            raise
    return find_scene(page)
