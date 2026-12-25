# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Window menu (1000-hour recording b61f0a07): Viewport > Single View, Two View -
Horizontal, Two View - Vertical, Four View; New Window; Cascade; Tile Horizontally; Tile
Vertically; Arrange Icons; Close All; then the open windows, numbered, the active one checked.

FreeCAD's own Windows menu (Next, Previous, Tile, Cascade, Windows...) is hidden while this one
is in the menu bar. Off with the WindowMenu parameter.
Two and four views are extra 3D windows of the active document (Std_ViewCreate), tiled in the
window area as halves or quarters; Four View turns them to Front, Top, Right and Isometric like
SolidWorks. (FreeCAD's split viewer shows no document, so it is not used.) Single View closes the
extra windows and goes back to tabs. Tiling and cascading need FreeCAD's document windows as
separate windows, so they switch the window area out of tabs first. With more than one monitor,
Tile Horizontally / Vertically spread the windows over all of them (SolidWorks 2026): the main
window keeps the first share and the rest float on the other monitors (TileAcrossMonitors).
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

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets
from . import i18n, paths, viewpixel

PARAM = "WindowMenu"
NAME = "SWWindowMenu"
TICK = 1000
FOUR = ("viewFront", "viewTop", "viewRight", "viewIsometric")

_watch = None


def enabled():
    return paths.params().GetBool(PARAM, True)


def mdi():
    mw = Gui.getMainWindow()
    return mw.findChild(QtWidgets.QMdiArea) if mw is not None else None


def _windows():
    area = mdi()
    return list(area.subWindowList()) if area is not None else []


def _split_class(sub):
    try:
        return sub.widget().metaObject().className() == "Gui::AbstractSplitView"
    except Exception as _fw_err:
        _fw_log("windowmenu.py:61", _fw_err)
        return False


_VIEWPORT = []          # the 3D views of the last Two / Four View, for Link Views
EXTRA = "swViewportExtra"       # property on the sub-windows Two/Four View added
_was_tabbed = []


def _extra_windows(area):
    return [s for s in area.subWindowList() if s.property(EXTRA)]


def _sub_of_view(area, view):
    """The MDI sub-window holding a Gui view."""
    try:
        w = view.graphicsView() if hasattr(view, "graphicsView") else None
    except Exception:
        w = None
    for sub in area.subWindowList():
        try:
            if w is not None and (sub.widget() is w or sub.widget().isAncestorOf(w)):
                return sub
        except Exception as _fw_err:
            _fw_log("windowmenu.py:85", _fw_err)
            continue
    return area.activeSubWindow()


def _new_view(area):
    """Another 3D window of the active document, as Window > New Window."""
    before = set(area.subWindowList())
    gdoc = Gui.ActiveDocument
    _run("Std_ViewCreate")
    new = [s for s in area.subWindowList() if s not in before]
    sub = new[0] if new else None
    view = gdoc.ActiveView if gdoc is not None else None
    if sub is None and view is not None:
        sub = _sub_of_view(area, view)
    if sub is not None:
        sub.setProperty(EXTRA, True)
    return sub, view


def _room(area):
    """darktitle-1121: the part of the work area a restored window may use: below the CommandManager tabs,
    which sit over the work area's top on the strip, so every title bar stays visible."""
    rect = area.viewport().rect()
    try:
        from . import docbuttons
        top = docbuttons._under_tabs(area)
    except Exception:
        top = 0
    if 0 < top < rect.height() // 2:
        rect.setTop(rect.top() + top)
    return rect


def _layout(area, subs, kind):
    rect = _room(area)                      # darktitle-1121
    n = len(subs)
    for i, sub in enumerate(subs):
        sub.showNormal()
        _fits(sub)                          # tilewin-1127
        if kind == "four":
            w, h = rect.width() // 2, rect.height() // 2
            sub.setGeometry(rect.x() + (i % 2) * w, rect.y() + (i // 2) * h, w, h)
        elif kind == "two-h":
            h = rect.height() // n
            sub.setGeometry(rect.x(), rect.y() + i * h, rect.width(), h)
        else:
            w = rect.width() // n
            sub.setGeometry(rect.x() + i * w, rect.y(), w, rect.height())


def viewport(kind):
    """'single', 'two-h' (one above the other), 'two-v' (side by side) or 'four'."""
    try:
        from . import splitports        # sidebyside-050 r4: viewports inside the one window (off by default)
        done = splitports.viewport(kind)
        if done is not splitports.FALLBACK:
            return done
    except Exception as _fw_err:
        _fw_log("windowmenu.py:splitports", _fw_err)
    area = mdi()
    if Gui.ActiveDocument is None or area is None:
        return None
    active = area.activeSubWindow()
    if kind == "single":
        if active is not None and _split_class(active):
            active.close()
        for sub in _extra_windows(area):
            sub.close()
        LINK.stop()
        _VIEWPORT[:] = []
        if _was_tabbed and _was_tabbed.pop():
            area.setViewMode(QtWidgets.QMdiArea.TabbedView)
        keep = area.activeSubWindow()
        if keep is not None:
            keep.showMaximized()
        return None
    for sub in _extra_windows(area):
        sub.close()                 # Two then Four: start again from the one window
    if not _was_tabbed:
        _was_tabbed.append(area.viewMode() == QtWidgets.QMdiArea.TabbedView)
    _as_windows(area)
    gdoc = Gui.ActiveDocument
    base_view = gdoc.ActiveView
    base = _sub_of_view(area, base_view) or active
    subs, views = [base], [base_view]
    for _ in range(3 if kind == "four" else 1):
        sub, view = _new_view(area)
        if sub is None:
            break
        subs.append(sub)
        views.append(view)
    _layout(area, subs, kind)
    LINK.stop()
    _VIEWPORT[:] = views
    if kind == "four":
        turns = FOUR
        try:
            from . import optionsextras3      # Options > Display > Projection type for four view viewport
            turns = optionsextras3.four_turns()
        except Exception as _fw_err:
            _fw_log("windowmenu.py:161", _fw_err)
        for view, turn in zip(views, turns):
            try:
                getattr(view, turn)()
            except Exception as _fw_err:
                _fw_log("windowmenu.py:166", _fw_err)
    for view in views:
        _fit_later(view)
    try:
        area.setActiveSubWindow(base)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:172", _fw_err)
    return views[-1]


def _fit_later(view):
    def fit():
        try:
            from .cleanopen import view_alive      # rcmenus pkg270: the view may be gone or hidden by now
            if not view_alive(view):
                return
            viewpixel.fit(view)
        except Exception as _fw_err:
            _fw_log("windowmenu.py:181", _fw_err)
    QtCore.QTimer.singleShot(0, fit)


def _as_windows(area):
    if area.viewMode() != QtWidgets.QMdiArea.SubWindowView:
        area.setViewMode(QtWidgets.QMdiArea.SubWindowView)


def _shown(area):
    return [s for s in area.subWindowList() if s.isVisible() and not s.isMinimized()]


def _doc_of_title(title):
    """The document a 3D window's title names ("Draw1 : 1[*]" -> Draw1's document)."""
    label = title.removesuffix("[*]").strip()
    head, sep, number = label.rpartition(" : ")
    if sep and number.isdecimal():
        label = head
    docs = App.listDocuments().values()
    # FreeCAD's MDI view titles double ampersands for Qt's tab mnemonic.
    for doc in docs:
        if doc.Label.replace("&", "&&") == label:
            return doc
    for doc in docs:
        if doc.Label == label or doc.Name == label:
            return doc
    return None


SHEET_SW = "SheetWindowsSW"      # sheetwin r1: SOLIDWORKS' drawing window names and Window menu order (read sheetwindow)
SHEET_KEY = "fwSheetDocPage"     # sheetwin r1: the (document, page) a sheet window was matched to


def sheet_windows_sw():
    try:
        return paths.params().GetBool(SHEET_SW, True)
    except Exception:
        return True


def _remember_sheet(sub=None):
    """sheetwin r1: when a sheet window becomes active, keep which drawing and page it shows (26.3)."""
    try:
        area = mdi()
        sub = sub if sub is not None else (area.activeSubWindow() if area is not None else None)
        if sub is None or not sheet_windows_sw() or sub.property(SHEET_KEY):
            return
        if dead_sheet_open():
            return              # review merge: getPage() on a removed sheet's window crashes (dpage r1)
        w = sub.widget()
        if w is None or "MDIViewPage" not in w.metaObject().className():
            return
        active = App.ActiveDocument
        pname = Gui.activeView().getPage().Name
        page = active.getObject(pname) if active is not None else None
        if page is not None and any(g.metaObject().className() == "TechDrawGui::QGVPage" and g.scene() is not None
                                    and g.scene().objectName() == page.Name
                                    for g in w.findChildren(QtWidgets.QGraphicsView)):
            sub.setProperty(SHEET_KEY, active.Name + "/" + page.Name)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:remember-sheet", _fw_err)


def _watch_sheets(area):
    if area is None or area.property("fwSheetWatch"):
        return
    area.setProperty("fwSheetWatch", True)
    area.subWindowActivated.connect(lambda sub: _remember_sheet(sub))
def live_page_windows(doc):
    """dpage r1: [(page, [scene views])] for the drawing sheets of doc that still exist. Never asks a sheet window
    for its page: MDIViewPage.getPage() on a window whose sheet was just removed (by a macro or the Python console)
    reads freed memory and crashes FreeCAD. Pages are taken from the document instead."""
    import TechDrawGui
    out = []
    for page in list(doc.Objects):
        try:
            if page.TypeId != "TechDraw::DrawPage":
                continue
            scene = _tdscene().scene_for_page(page)
            out.append((page, list(scene.views()) if scene is not None else []))
        except (RuntimeError, AttributeError, ReferenceError):
            continue
    return out


def dead_sheet_open():
    """dpage r1: True while a sheet window is still open whose sheet a macro (or the Python console) already removed.
    Asking such a window for its page (MDIViewPage.getPage()) crashes FreeCAD, so callers skip it until the window
    has closed. A sheet window's objectName is its page's internal Name."""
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
        # FreeCAD 1.1.4 can drop the window from the area first while the document still lists its view
        views = 0
        for name in App.listDocuments():
            gdoc = Gui.getDocument(name)
            if gdoc is not None:
                views += len(gdoc.mdiViewsOfType("TechDrawGui::MDIViewPage"))
        if views > windows:
            return True
    except (RuntimeError, AttributeError, ReferenceError, NameError):
        return True
    return False


def _sheet_page(sub):
    """Match the actual graphics scene. Separate drawings often both show Sheet1."""
    second = _second_sheet(sub)
    if second is not False:
        return second           # sheetnewwin r1: our second window of a sheet keeps its page by name
    widget = sub.widget()
    if widget is None or "MDIViewPage" not in widget.metaObject().className():
        return None
    if dead_sheet_open():
        return None             # dpage r1: a removed sheet's window is still open
    scenes_ok = False
    for name, doc in App.listDocuments().items():
        try:
            for page, views in live_page_windows(doc):
                if views:
                    scenes_ok = True
                if any(sub.isAncestorOf(v) for v in views):
                    return page
        except (RuntimeError, AttributeError, ReferenceError):
            continue  # another drawing can already be closing
    if scenes_ok:
        return None
    return _sheet_page_by_name(sub, widget)


def _sheet_page_by_name(sub, widget):
    """dpage r2: FreeCAD 26.3 cannot hand its sheet scenes to Python (getSceneForPage: "Failed to wrap object").
    A sheet window's objectName is its sheet's internal Name: one open sheet window of that Name in all open
    documents is the answer. Two documents with an open sheet of the same Name: the active window's own page
    (Gui.activeView()) when sub is the active window, else unknown (None, as before)."""
    want = widget.objectName()
    found = []
    for name, doc in App.listDocuments().items():
        try:
            gdoc = Gui.getDocument(name)
            if gdoc is None:
                continue
            for view in gdoc.mdiViewsOfType("TechDrawGui::MDIViewPage"):
                page = view.getPage()       # safe: dead_sheet_open() was False
                if page is not None and page.Name == want:
                    found.append(doc.getObject(page.Name))
        except (RuntimeError, AttributeError, ReferenceError, NameError):
            continue
    found = [p for p in found if p is not None]
    if len(found) == 1:
        return found[0]
    if len(found) > 1 and sheet_windows_sw():
        kept = sub.property(SHEET_KEY)      # sheetwin r1: the drawing and page last seen active in this window
        if kept:
            dname, _s, pname = str(kept).partition("/")
            for page in found:
                if page.Document.Name == dname and page.Name == pname:
                    return page
    if len(found) > 1:
        try:
            area = sub.mdiArea()
            if area is not None and area.activeSubWindow() is sub:
                view = Gui.activeView()
                page = view.getPage() if view is not None and hasattr(view, "getPage") else None
                if page is not None and page.Name == want:
                    return page.Document.getObject(page.Name)
        except (RuntimeError, AttributeError, ReferenceError):
            pass
    return None


def _drawing_model_windows(area, subs):
    """tilewin-1127: {3D window: its sheet window} for drawings. A SolidWorks drawing has only its sheet;
    FreeCAD also opens an empty 3D window for the drawing's document, which Tile and Cascade leave out
    (it goes behind its sheet) so the documents share the area."""
    out = {}
    sheets = []
    for sub in subs:
        try:
            cls = sub.widget().metaObject().className() if sub.widget() is not None else ""
        except Exception:
            cls = ""
        if "MDIViewPage" in cls:
            sheets.append(sub)
    if not sheets:
        return out
    from .sheetopen import only_drawing
    owners = [(sheet, document_of(sheet)) for sheet in sheets]
    for sub in subs:
        try:
            if sub.widget() is None or "View3DInventor" not in sub.widget().metaObject().className():
                continue
            doc = _doc_of_title(sub.windowTitle())
            # (what FreeWorks keeps in a drawing's file is hidden: the parts of an assembly and the assembly itself that
            # views are drawn from, the wire of a section, the shape of a broken view)
            if doc is None or not only_drawing(doc):
                continue
            for sheet, owner in owners:
                if owner is doc:
                    out[sub] = sheet
                    break
        except Exception as _fw_err:
            _fw_log("windowmenu.py:drawing_model", _fw_err)
    return out


def _arranged(area):
    """The windows Tile and Cascade lay out, and the drawings' 3D windows they leave out."""
    subs = _shown(area)
    left_out = _drawing_model_windows(area, subs)
    return [s for s in subs if s not in left_out], left_out


def _behind_sheets(left_out):
    """Each left-out 3D window sits exactly behind its drawing's sheet, out of sight."""
    for sub, sheet in left_out.items():
        try:
            sub.showNormal()
            sub.setGeometry(sheet.geometry())
            sub.stackUnder(sheet)
        except Exception as _fw_err:
            _fw_log("windowmenu.py:behind", _fw_err)


def _overlay_follow():
    """The Task Pane goes to the window area's right edge while windows are tiled (activewin.py)."""
    try:
        from . import activewin
        QtCore.QTimer.singleShot(0, activewin.refresh)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:overlay", _fw_err)


def cascade():
    """SolidWorks' Cascade (the Windows one): every window large, each one title bar lower and to the
    right of the one before, the active window in front. Qt's own cascade leaves them small."""
    # winmenu-1119
    area = mdi()
    if area is None:
        return
    _as_windows(area)
    subs, left_out = _arranged(area)        # tilewin-1127
    if not subs:
        return
    active = area.activeSubWindow()
    if active in left_out:
        active = left_out[active]
    if active in subs:                      # the active window last, so it ends in front
        subs.remove(active)
        subs.append(active)
    rect = _room(area)                      # darktitle-1121
    try:
        step = subs[0].style().pixelMetric(QtWidgets.QStyle.PM_TitleBarHeight, None, subs[0]) + 4
    except Exception:
        step = 26
    step = max(18, step)
    n = len(subs)
    w = max(rect.width() * 2 // 3, rect.width() - step * (n - 1))
    h = max(rect.height() * 2 // 3, rect.height() - step * (n - 1))
    room_x = max(0, rect.width() - w)
    room_y = max(0, rect.height() - h)
    for i, sub in enumerate(subs):
        sub.showNormal()
        x = min(i * step, room_x) if room_x else 0
        y = min(i * step, room_y) if room_y else 0
        sub.setGeometry(rect.x() + x, rect.y() + y, w, h)
        sub.raise_()
    _behind_sheets(left_out)
    if active is not None:
        area.setActiveSubWindow(active)
    _overlay_follow()


ACROSS = "TileAcrossMonitors"


def _screens():
    """The usable area of every monitor, the one holding the main window first."""
    mwin = Gui.getMainWindow()
    screens = list(QtGui.QGuiApplication.screens())
    own = mwin.screen() if mwin is not None and hasattr(mwin, "screen") else None
    if own is None:
        own = QtGui.QGuiApplication.primaryScreen()
    screens.sort(key=lambda s: (s != own, s.geometry().x(), s.geometry().y()))
    return [s.availableGeometry() for s in screens]


def _floating():
    """Document windows that float outside the main window (Window > Undock, or an earlier tile
    over the other monitors)."""
    seen, out = set(), []
    mwin = Gui.getMainWindow()
    pool = list(QtWidgets.QApplication.topLevelWidgets())
    if mwin is not None:
        pool += mwin.findChildren(QtWidgets.QWidget)
    for w in pool:
        try:
            if w.inherits("Gui::MDIView") and w.isWindow() and w.isVisible() and id(w) not in seen:
                seen.add(id(w))
                out.append(w)
        except RuntimeError:
            continue
    return out


def _view_mode(mode):
    """0 dock, 1 undock (Std_ViewDockUndockFullscreen) for the active document window."""
    try:
        Gui.runCommand("Std_ViewDockUndockFullscreen", mode)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: window could not be (un)docked: %s\n" % error)


def _key(w):
    try:
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        return shiboken.getCppPointer(w)[0]
    except Exception:
        return w.windowTitle()


def _undock(area, sub):
    """Float one document window; the floating window found again afresh, as the old Python
    handle goes with the sub-window."""
    before = set(_key(w) for w in _floating())
    mwin = Gui.getMainWindow()
    mwin.activateWindow()           # a floating window may hold the activation
    area.setActiveSubWindow(sub)
    if sub.widget() is not None:
        sub.widget().setFocus()
    QtWidgets.QApplication.processEvents()
    if area.activeSubWindow() is not sub:
        return None
    _view_mode(1)
    QtWidgets.QApplication.processEvents()
    new = [w for w in _floating() if _key(w) not in before]
    return new[0] if new else None


def _dock(area, view):
    """Bring a floating window back into the main window; its new sub-window, or None."""
    before = set(_key(s) for s in area.subWindowList())
    view.activateWindow()
    view.setFocus()
    QtWidgets.QApplication.processEvents()
    if not view.isActiveWindow():
        return None
    _view_mode(0)
    QtWidgets.QApplication.processEvents()
    new = [s for s in area.subWindowList() if _key(s) not in before]
    return new[0] if new else None


def _cells(rect, n, horizontally):
    out = []
    for i in range(n):
        if horizontally:
            h = rect.height() // n
            out.append(QtCore.QRect(rect.x(), rect.y() + i * h, rect.width(), h))
        else:
            w = rect.width() // n
            out.append(QtCore.QRect(rect.x() + i * w, rect.y(), w, rect.height()))
    return out


def _chunks(items, k):
    """items split into k runs in order, the first runs one longer when they do not divide."""
    k = max(1, min(k, len(items)))
    size, extra = divmod(len(items), k)
    out, at = [], 0
    for i in range(k):
        n = size + (1 if i < extra else 0)
        out.append(items[at:at + n])
        at += n
    return out


SMALLEST = (160, 120)       # tilewin-1127: a tiled window may get this small


def _fits(sub, cell=None):
    """FreeCAD's 3D view and sheet ask for at least 400 x 300, so three or four windows tiled on a 1920 x 1080
    screen ran past their cells and over each other (and the work area scrolled). SolidWorks tiles them to the
    cell, so the window is let go smaller. tilemany050: with six or more windows a cell can be smaller still
    (Tile Horizontally gave 100 px rows, the 120 px least made each window run over the next): the least
    size is then the cell itself."""
    try:
        cw, ch = SMALLEST
        if cell is not None:
            cw, ch = max(1, min(cw, cell.width())), max(1, min(ch, cell.height()))
        w = sub.widget()
        if w is not None:
            w.setMinimumSize(*((1, 1) if cell is not None else SMALLEST))
        sub.setMinimumSize(cw, ch)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:fits", _fw_err)


def _tile_in_area(area, subs, horizontally):
    rect = _room(area)                      # darktitle-1121
    for sub, cell in zip(subs, _cells(rect, len(subs), horizontally)):
        sub.showNormal()
        _fits(sub, cell)                    # tilewin-1127, tilemany050
        sub.setGeometry(cell)


def tile(horizontally):
    """Tile Horizontally puts the windows one above the other, full width; Tile Vertically puts
    them side by side, full height (as SolidWorks). With more than one monitor the windows are
    spread over all of them like SolidWorks 2026: the first share stays in the main window, the
    others float on the other monitors, each monitor tiled the same way (TileAcrossMonitors)."""
    area = mdi()
    if area is None:
        return
    _as_windows(area)
    subs, left_out = _arranged(area)        # tilewin-1127
    if area.activeSubWindow() in left_out:
        area.setActiveSubWindow(left_out[area.activeSubWindow()])
    floating = _floating()
    screens = _screens() if paths.params().GetBool(ACROSS, True) else []
    if len(screens) < 2:
        if subs:
            _tile_in_area(area, subs, horizontally)
        _behind_sheets(left_out)
        _overlay_follow()
        return
    windows = subs + floating
    if not windows:
        return
    groups = _chunks(windows, len(screens))
    home = []
    for w in groups[0]:
        if isinstance(w, QtWidgets.QMdiSubWindow):
            home.append(w)
        else:                       # a floating window whose share is the main window comes back
            sub = _dock(area, w)
            if sub is not None:
                home.append(sub)
    if home:
        _tile_in_area(area, home, horizontally)
    for rect, group in zip(screens[1:], groups[1:]):
        tops = []
        for w in group:
            top = _undock(area, w) if isinstance(w, QtWidgets.QMdiSubWindow) else w
            if top is not None:
                tops.append(top)
        for top, cell in zip(tops, _cells(rect, len(tops), horizontally)):
            _place(top, cell)
    _behind_sheets(left_out)
    _overlay_follow()


def _place(top, cell):
    """Size a floating window; again a moment later, as undocking puts the window back where it
    last floated once the event loop runs."""
    def put():
        try:
            if top.isWindow():
                top.showNormal()
                top.setGeometry(cell)
        except RuntimeError as _fw_err:
            _fw_log("windowmenu.py:364", _fw_err)
    put()
    for ms in (50, 300):
        QtCore.QTimer.singleShot(ms, put)


def _bring_up(sub):
    """winrows050: a window picked in the Window list (or Browse Open Documents) comes to the front; a minimized
    one is restored first (SolidWorks), else Qt makes it active and nothing shows."""
    area = mdi()
    if area is None or sub is None:
        return
    try:
        if sub.isMinimized():
            # showNormal() left QMdiArea with NO active window when the others were tiled (cloud check)
            sub.setWindowState(QtCore.Qt.WindowNoState)
            sub.show()
        area.setActiveSubWindow(sub)
        if area.activeSubWindow() is not sub:
            other = next((s for s in area.subWindowList() if s is not sub and s.isVisible() and not s.isMinimized()), None)
            if other is not None:
                area.setActiveSubWindow(other)      # Qt thought it active already: step off it and back
                area.setActiveSubWindow(sub)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:bring-up", _fw_err)


ARRANGE_TEXT = "Minimize a window first. Arrange Icons lines up the minimized windows along the bottom."


def arrange_icons():
    area = mdi()
    if area is None:
        return
    _as_windows(area)
    x = 0
    lined = 0
    for sub in area.subWindowList():
        if sub.isMinimized():
            sub.move(x, area.viewport().height() - sub.height())
            x += sub.width()
            lined += 1
    if not lined:
        _tell("Arrange Icons", ARRANGE_TEXT)       # winrows050: NO DEAD CONTROLS, say what it needs


def document_of(sub):
    """The App document shown in an MDI sub-window, or None (a start page, a browser)."""
    second = _second_sheet(sub)
    if second is not False:
        return second.Document if second is not None else None
    try:
        w = sub.widget()
        if w is not None and "MDIViewPage" in w.metaObject().className():
            page = _sheet_page(sub)
            return page.Document if page is not None else None
        title = (w.windowTitle() if w is not None else "") or sub.windowTitle()
    except Exception:
        return None
    return _doc_of_title(title)


def _sheet_name(sub, title):
    """mbar-1126: a drawing sheet window as SW lists it: "Draw1 - Sheet1", " *" when changed."""
    try:
        w = sub.widget()
        if _second_sheet(sub) is False and (w is None or not any(
                v.metaObject().className() == "TechDrawGui::QGVPage" for v in w.findChildren(QtWidgets.QGraphicsView))):
            return None
        import os
        page = _sheet_page(sub)
        if page is not None:
            doc = page.Document
            name = (os.path.basename(doc.FileName) if doc.FileName else doc.Label) + " - " + page.Label
            if Gui.getDocument(doc.Name).Modified:
                name += " *"
            return name
    except Exception as _fw_err:
        _fw_log("windowmenu.py:sheet-name", _fw_err)
    return None


def window_name(sub, subs=None):
    """SolidWorks' name for a document window: the file name with its extension once saved, else the
    document name; ':2' and on when the document has more than one window; ' *' when changed."""
    title = sub.windowTitle().replace("[*]", "").strip()
    sheet = _sheet_name(sub, title)
    if sheet is not None:
        return sheet        # winlist050: a sheet window is named as a sheet, whatever its title says
    doc = document_of(sub)
    if doc is None:
        return title.replace(" : 1", "")      # mbar-1126
    import os
    name = os.path.basename(doc.FileName) if doc.FileName else doc.Label
    subs = subs if subs is not None else _windows()
    same = [s for s in subs if document_of(s) is doc]
    if len(same) > 1:
        name += ":%d" % (same.index(sub) + 1)
    name += read_only_mark(doc)       # winhelp-1126
    try:
        if Gui.getDocument(doc.Name).Modified:
            name += " *"
    except Exception as _fw_err:
        _fw_log("windowmenu.py:name", _fw_err)
    if sheet_windows_sw():
        try:
            from . import swtitles      # sheetwin r1: SOLIDWORKS lists "1 Sketch1 of Part2 *" while a sketch is edited
            edited = swtitles._in_edit(doc)
            if edited:
                name = "%s of %s" % (edited, name)
        except Exception as _fw_err:
            _fw_log("windowmenu.py:name-edit", _fw_err)
    return name


# winhelp-1126: a read-only document (File > Open > Open Read-only, or read-only on disk), as SolidWorks marks it
READ_ONLY = " [Read-Only]"
SPAN_TEXT = "Connect a second monitor first. Span Displays stretches the window across all of them."
LINK_TEXT = "Split the view first (Window > Viewport > Two View or Four View)."
SHEET_WINDOW_TEXT = ("A drawing sheet opens in one window here. To see it beside a part or assembly, "
                     "use Window > Tile Horizontally or Tile Vertically.")


def read_only_mark(doc):
    try:
        from . import filecmds
        return " " + i18n.tr(READ_ONLY.strip()) if doc is not None and filecmds.is_read_only(doc) else ""
    except Exception as _fw_err:
        _fw_log("windowmenu.py:read-only", _fw_err)
        return ""


def _live_row(act, title, text):
    """NO DEAD CONTROLS: a row that cannot act yet stays live, its status text and its click say what it needs."""
    title, text = i18n.tr(title), i18n.tr(text)
    act.setEnabled(True)
    act.setStatusTip(text)
    try:
        act.triggered.disconnect()
    except Exception:
        pass
    if act.isCheckable():
        act.triggered.connect(lambda checked=False, a=act: a.setChecked(not checked))   # nothing turned on
    act.triggered.connect(lambda checked=False: _tell(title, text))


def _tell(title, text):
    try:
        from . import menunotready
        menunotready.tell(title, text)
        return
    except Exception as _fw_err:
        _fw_log("windowmenu.py:tell", _fw_err)
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 8000)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:tell-status", _fw_err)


def _run(command):
    try:
        Gui.runCommand(command, 0)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s did not run: %s\n" % (command, error))


def _action(menu, source):
    act = menu.addAction(i18n.tr(source))
    act.setProperty("swSourceLabel", source)
    return act


def fill(menu):
    for old in menu.findChildren(QtWidgets.QMenu):
        old.deleteLater()           # last time's Viewport submenu
    menu.clear()
    has_doc = Gui.ActiveDocument is not None
    try:
        from . import uiextras
        span = uiextras.add_span_action(menu)
        if span is not None:
            span.setText(i18n.tr("Span Displays"))
            span.setProperty("swSourceLabel", "Span Displays")
        if span is not None and not span.isEnabled():
            _live_row(span, "Span Displays", SPAN_TEXT)     # winhelp-1126: one monitor: live, says what it needs
        menu.addSeparator()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Span Displays not added: %s\n" % error)
    ports = QtWidgets.QMenu(i18n.tr("Viewport"), menu)    # parented, so Python does not delete it
    ports.menuAction().setProperty("swSourceLabel", "Viewport")
    try:
        from . import swmenus
        on_sheet = swmenus.drawing_in_front()       # SolidWorks' drawing Window menu has no Viewport
    except Exception:
        on_sheet = False
    if not on_sheet and has_doc:
        menu.addMenu(ports)
    for text, kind in (("Single View", "single"), ("Two View - Horizontal", "two-h"),
                       ("Two View - Vertical", "two-v"), ("Four View", "four")):
        act = _action(ports, text)
        act.setEnabled(has_doc)
        act.triggered.connect(lambda checked=False, k=kind: viewport(k))
    act = _action(ports, "Link Views")
    act.setCheckable(True)
    act.setChecked(LINK.on)
    if LINK.on or _split_viewers() is not None:     # two or four views to link
        act.triggered.connect(lambda checked=False: LINK.toggle())
    else:
        _live_row(act, "Link Views", LINK_TEXT)     # winhelp-1126: SolidWorks lists it with one view too
    if has_doc:
        act = _action(menu, "New Window")
        if on_sheet and _sheetnewwin().on():
            # sheetnewwin r1 (read sheetwindow): SOLIDWORKS opens a second window of the sheet
            act.triggered.connect(lambda checked=False: _sheetnewwin().new_window())
        elif on_sheet:
            # winnew050: FreeCAD shows a drawing's sheet in one window; Std_ViewCreate made an empty 3D window
            _live_row(act, "New Window", SHEET_WINDOW_TEXT)
        else:
            act.triggered.connect(lambda: _run("Std_ViewCreate"))
    subs = _windows()
    for text, slot in (("Cascade", cascade), ("Tile Horizontally", lambda: tile(True)),
                       ("Tile Vertically", lambda: tile(False)), ("Arrange Icons", arrange_icons)):
        if not subs:
            continue
        act = _action(menu, text)
        act.triggered.connect(slot)
    if subs:
        act = _action(menu, "Close All")
        act.triggered.connect(_close_all)
    sw_order = sheet_windows_sw()

    def browse_row():
        act = _action(menu, "Browse Open Documents...")
        act.setShortcut(QtGui.QKeySequence("Ctrl+Tab"))      # shown only; the key is the command's (keys.py)
        act.setShortcutContext(QtCore.Qt.WidgetShortcut)
        act.triggered.connect(browse_open_documents)
        return act

    if App.listDocuments() and not sw_order:
        browse_row()
    try:
        from . import swmenus                   # SolidWorks' pictures beside New Window ... Close All (rcmenus pkg192)
        for a in menu.actions():
            pic = None if a.isSeparator() or not a.icon().isNull() else swmenus._menu_icon(swmenus._source_label(a))
            if pic is not None:
                a.setIcon(pic)
    except Exception as _fw_err:
        App.Console.PrintLog("FreeWorks: Window menu pictures: %s\n" % _fw_err)
    if subs:
        menu.addSeparator()
        area = mdi()
        current = area.activeSubWindow() if area is not None else None
        try:
            # winlist050: a drawing is listed once, as its sheet (SolidWorks); its empty 3D window is left out,
            # as Tile and Cascade leave it out; picking the drawing while that window is active ticks the sheet
            behind = _drawing_model_windows(area, subs) if area is not None else {}
        except Exception as _fw_err:
            _fw_log("windowmenu.py:list", _fw_err)
            behind = {}
        if current in behind:
            current = behind[current]
        subs = [s for s in subs if s not in behind]
        for i, sub in enumerate(subs):
            title = window_name(sub, subs)
            act = menu.addAction("&%d %s" % (i + 1, title.replace("&", "&&")))
            act.setCheckable(True)
            act.setChecked(sub is current)
            act.setStatusTip(i18n.tr("Makes this window the active one."))
            act.triggered.connect(lambda checked=False, s=sub: _bring_up(s))
            if sw_order:
                act.setProperty("swSourceLabel", "")      # a window, not a menu entry Customize Menu lists
    if sw_order:
        # sheetwin r1 (read sheetwindow 2): ... Close All, the windows, Browse Open Documents..., Customize Menu
        try:
            if App.listDocuments():
                act = browse_row()
                from . import swmenus
                pic = swmenus._menu_icon("Browse Open Documents...")
                if pic is not None:
                    act.setIcon(pic)
            if has_doc:
                from . import swmenus
                swmenus._add_customize_menu(menu, "Window")
                swmenus._customized(menu, "Window")
        except Exception as _fw_err:
            _fw_log("windowmenu.py:sw-order", _fw_err)
    try:
        from . import rcaccel
        rcaccel.decorate_bar(menu)      # SolidWorks' access letters, as the other menu-bar menus (job 80)
    except Exception as _fw_err:
        App.Console.PrintLog("FreeCAD: Window menu letters: %s\n" % _fw_err)


# ------------------------------------------------------------------ Link Views
def _split_viewers(sub=None):
    """The viewers of the active document's viewport windows (Two / Four View), or None."""
    views = [v for v in _VIEWPORT if _alive_view(v)]
    _VIEWPORT[:] = views
    if len(views) < 2:
        return None
    try:
        doc = Gui.ActiveDocument
        if doc is None or any(v.getViewer() is None for v in views):
            return None
        return [v.getViewer() for v in views]
    except Exception:
        return None


def _alive_view(view):
    try:
        view.getCameraNode()
        return True
    except Exception:
        return False


def _safe_viewer(view, i):
    try:
        return view.getViewer(i)
    except Exception:
        return None


def _camera_state(cam):
    return (tuple(cam.orientation.getValue().getValue()), tuple(cam.position.getValue().getValue()),
            cam.focalDistance.getValue(),
            cam.height.getValue() if hasattr(cam, "height") else cam.heightAngle.getValue())


class _Link:
    """Link Views: turning, zooming or moving one view of a split view does the same in the
    others, as SolidWorks' linked viewports (the four-view directions keep their own turn)."""

    def __init__(self):
        self.timer = None
        self.viewers = []
        self.last = []

    @property
    def on(self):
        return self.timer is not None

    def toggle(self):
        if self.on:
            self.stop()
        else:
            self.start()

    def start(self, viewers=None):
        viewers = viewers or _split_viewers()
        if not viewers:
            return False
        self.viewers = viewers
        self.last = [self._state(v) for v in viewers]
        self.timer = QtCore.QTimer()
        self.timer.setInterval(60)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        return True

    def stop(self):
        if self.timer is not None:
            self.timer.stop()
        self.timer = None
        self.viewers = []

    def _state(self, viewer):
        try:
            return _camera_state(viewer.getSoRenderManager().getCamera())
        except Exception:
            return None

    def tick(self):
        try:
            states = [self._state(v) for v in self.viewers]
        except Exception:
            self.stop()
            return
        if any(s is None for s in states):
            self.stop()
            return
        moved = [i for i, (a, b) in enumerate(zip(states, self.last)) if a != b]
        if moved:
            self.follow(moved[0], states)
        self.last = [self._state(v) for v in self.viewers]

    def follow(self, i, states):
        """The others take viewer i's zoom and pan; they keep their own direction."""
        from pivy import coin
        src = self.viewers[i].getSoRenderManager().getCamera()
        old = self.last[i]
        shift = None
        if old is not None and len(self.viewers) > 2:
            # the point viewer i looks at moved: the model moves the same way in the others (on a
            # view looking along that move it does not show), as SolidWorks' linked viewports pan together
            def aim(q, p, f):
                d = q.multVec(coin.SbVec3f(0, 0, -1))
                return [p[n] + d[n] * f for n in range(3)]
            a = aim(coin.SbRotation(*old[0]), old[1], old[2])
            b = aim(src.orientation.getValue(), src.position.getValue().getValue(), src.focalDistance.getValue())
            shift = [b[n] - a[n] for n in range(3)]
        for k, v in enumerate(self.viewers):
            if k == i:
                continue
            cam = v.getSoRenderManager().getCamera()
            if hasattr(cam, "height") and hasattr(src, "height") and old is not None and old[3]:
                cam.height.setValue(cam.height.getValue() * src.height.getValue() / old[3])
            if shift is not None and max(abs(x) for x in shift) > 1e-9:
                p = cam.position.getValue()
                cam.position.setValue(p[0] + shift[0], p[1] + shift[1], p[2] + shift[2])
            if old is not None:
                dq = coin.SbRotation(*old[0]).inverse() * src.orientation.getValue()
                if len(self.viewers) <= 2:
                    # two views look the same way: they turn together too
                    cam.orientation.setValue(cam.orientation.getValue() * dq)
                    cam.position.setValue(src.position.getValue())
                    cam.focalDistance.setValue(src.focalDistance.getValue())


LINK = _Link()


# ------------------------------------------------------------------ Browse Open Documents
THUMB = QtCore.QSize(160, 120)


def _sheet_thumbnail(sub, ratio):
    """The sheet in this window, small on its white paper; None for any other window. The scene is only drawn (4 ms):
    drawexport's own picture hides marks first and takes 0.4 s, too long for a box that opens on a key."""
    try:
        page = _sheet_page(sub)
        scene = _tdscene().scene_for_page(page) if page is not None else None
        if scene is None:
            return None
        from . import drawexport
        w, h = drawexport._size(page)
        k = min(THUMB.width() / w, THUMB.height() / h) * ratio
        size = QtCore.QSize(max(1, int(w * k)), max(1, int(h * k)))
        big = QtGui.QImage(size * 2, QtGui.QImage.Format_RGB32)
        big.fill(QtCore.Qt.white)
        painter = QtGui.QPainter(big)
        scene.render(painter, QtCore.QRectF(big.rect()),
                     QtCore.QRectF(drawexport.D.to_scene(0, h), drawexport.D.to_scene(w, 0)))
        painter.setCompositionMode(QtGui.QPainter.CompositionMode_Multiply)
        for _ in range(3):              # thin lines are nearly white at this size: darker, white stays white
            painter.drawImage(0, 0, big.copy())
        painter.end()
        small = QtGui.QPixmap.fromImage(big.scaled(size, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation))
        pix = QtGui.QPixmap(int(THUMB.width() * ratio), int(THUMB.height() * ratio))
        pix.fill(QtCore.Qt.transparent)
        painter = QtGui.QPainter(pix)
        painter.drawPixmap((pix.width() - small.width()) // 2, (pix.height() - small.height()) // 2, small)
        painter.end()
        pix.setDevicePixelRatio(ratio)
        return pix
    except Exception as _fw_err:
        _fw_log("windowmenu.py:sheet-thumb", _fw_err)
        return None


def _thumbnail(doc, sub=None):
    """A picture of the sheet in the window sub (without sub: of the document's first sheet), else of the document's
    3D view (rendered off screen at the screen's scale), or the drawn document icon when there is neither."""
    try:
        ratio = max(1.0, QtWidgets.QApplication.primaryScreen().devicePixelRatio())
    except Exception:
        ratio = 1.0
    for window in [sub] if sub is not None else [s for s in _windows() if document_of(s) is doc]:
        sheet = _sheet_thumbnail(window, ratio)     # a drawing's 3D view is empty
        if sheet is not None:
            return sheet
    try:
        gdoc = Gui.getDocument(doc.Name)
        views = gdoc.mdiViewsOfType("Gui::View3DInventor") if gdoc is not None else []
        if views:
            import tempfile, os
            path = os.path.join(tempfile.gettempdir(), "fw_browse_thumb_%d.png" % os.getpid())    # one file per session, written over (pkg321)
            from . import viewpicture
            viewpicture.save(views[0], path, int(THUMB.width() * ratio), int(THUMB.height() * ratio), "Current")
            pix = QtGui.QPixmap(path)
            if not pix.isNull():
                pix.setDevicePixelRatio(ratio)
                return pix
    except Exception as _fw_err:
        _fw_log("windowmenu.py:thumb", _fw_err)
    pix = QtGui.QPixmap(int(THUMB.width() * ratio), int(THUMB.height() * ratio))
    pix.setDevicePixelRatio(ratio)
    pix.fill(QtGui.QColor("#ffffff"))
    p = QtGui.QPainter(pix)
    QtGui.QIcon(":/icons/Document.svg").paint(p, QtCore.QRect(THUMB.width() // 2 - 24, THUMB.height() // 2 - 24, 48, 48))
    p.end()
    return pix


class BrowseDocuments(QtWidgets.QDialog):
    """SolidWorks' Browse Open Documents (Ctrl+Tab): a picture of every open document with its name.
    Held Ctrl: Tab steps to the next one (Shift+Tab back) and letting Ctrl go brings the picked one to
    the front, the next document picked to start with. Opened from the Window menu: a click picks one.
    Esc leaves everything as it was."""
    # winmenu-1119

    def __init__(self, from_key=None):
        super().__init__(Gui.getMainWindow(), QtCore.Qt.Dialog | QtCore.Qt.FramelessWindowHint)
        self.setWindowTitle(i18n.tr("Browse Open Documents"))
        self.setObjectName("SWBrowseOpenDocuments")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        head = QtWidgets.QLabel(i18n.tr("Browse Open Documents"))
        head.setObjectName("SWBrowseOpenTitle")
        f = head.font()
        f.setBold(True)
        head.setFont(f)
        lay.addWidget(head)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SWBrowseOpenList")
        self.list.setViewMode(QtWidgets.QListView.IconMode)
        self.list.setIconSize(THUMB)
        self.list.setGridSize(QtCore.QSize(THUMB.width() + 24, THUMB.height() + 40))
        self.list.setMovement(QtWidgets.QListView.Static)
        self.list.setResizeMode(QtWidgets.QListView.Adjust)
        self.list.setWrapping(True)
        self.list.setUniformItemSizes(True)
        self.list.setWordWrap(True)
        self.list.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.list.setFocusPolicy(QtCore.Qt.NoFocus)          # the box keeps the keys (Tab, Ctrl)
        self.setStyleSheet("QDialog#SWBrowseOpenDocuments { border: 1px solid palette(mid); }")
        import os
        # not the hidden helper documents (a Fillet preview keeps one): picked, one came up as an empty part
        docs = [d for d in App.listDocuments().values() if not getattr(d, "Temporary", False)]
        self._subs = {}
        rows_by_window = _browse_windows()
        if rows_by_window:
            # sheetnewwin r2 (read sheetwindow 7): SOLIDWORKS shows one picture per document WINDOW, named as the
            # Window list names it ("Draw1 - Sheet1 *" twice for a drawing with a second window)
            docs = rows_by_window
            active = mdi().activeSubWindow() if mdi() is not None else None
            for i, (sub, doc) in enumerate(rows_by_window):
                item = QtWidgets.QListWidgetItem(QtGui.QIcon(_thumbnail(doc, sub)), window_name(sub))
                item.setToolTip(doc.FileName or i18n.tr("(not saved)"))
                item.setData(QtCore.Qt.UserRole, doc.Name)
                item.setData(QtCore.Qt.UserRole + 1, i)
                self._subs[i] = sub
                self.list.addItem(item)
                if sub is active:
                    self.list.setCurrentItem(item)
        for doc in ([] if rows_by_window else docs):
            name = os.path.basename(doc.FileName) if doc.FileName else doc.Label
            try:
                if Gui.getDocument(doc.Name).Modified:
                    name += " *"
            except Exception as _fw_err:
                _fw_log("windowmenu.py:browse", _fw_err)
            item = QtWidgets.QListWidgetItem(QtGui.QIcon(_thumbnail(doc)), name)
            item.setToolTip(doc.FileName or i18n.tr("(not saved)"))
            item.setData(QtCore.Qt.UserRole, doc.Name)
            self.list.addItem(item)
            if App.ActiveDocument is doc:
                self.list.setCurrentItem(item)
        if from_key is None:
            from_key = bool(QtWidgets.QApplication.queryKeyboardModifiers() & QtCore.Qt.ControlModifier)
        self.from_key = from_key
        if from_key and self.list.count() > 1:           # Ctrl+Tab: the next document is picked first
            self.list.setCurrentRow((self.list.currentRow() + 1) % self.list.count())
        self.list.itemClicked.connect(lambda _i: self.accept())
        self.list.itemActivated.connect(lambda _i: self.accept())
        lay.addWidget(self.list, 1)
        cols = max(1, min(len(docs), 5))
        rows = (len(docs) + cols - 1) // cols
        grid = self.list.gridSize()
        bar = self.list.style().pixelMetric(QtWidgets.QStyle.PM_ScrollBarExtent) if rows > 3 else 0
        self.list.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        if not bar:
            self.list.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.list.setFixedSize(cols * grid.width() + 2 * self.list.frameWidth() + bar + 8,
                               min(3, rows) * grid.height() + 2 * self.list.frameWidth() + 8)
        self.adjustSize()
        mw = Gui.getMainWindow()
        if mw is not None:
            self.move(mw.geometry().center() - self.rect().center())

    def step(self, by):
        n = self.list.count()
        if n:
            self.list.setCurrentRow((self.list.currentRow() + by) % n)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (QtCore.Qt.Key_Tab, QtCore.Qt.Key_Backtab):
            self.step(-1 if key == QtCore.Qt.Key_Backtab or event.modifiers() & QtCore.Qt.ShiftModifier else 1)
            return
        if key in (QtCore.Qt.Key_Right, QtCore.Qt.Key_Down):
            self.step(1)
            return
        if key in (QtCore.Qt.Key_Left, QtCore.Qt.Key_Up):
            self.step(-1)
            return
        if key in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            self.accept()
            return
        super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == QtCore.Qt.Key_Control and self.from_key:
            self.accept()               # letting Ctrl go picks the document, as Windows and SolidWorks
            return
        super().keyReleaseEvent(event)

    def accept(self):
        item = self.list.currentItem()
        if item is not None:
            sub = self._subs.get(item.data(QtCore.Qt.UserRole + 1)) if getattr(self, "_subs", None) else None
            if sub is not None and _alive_sub(sub):
                _bring_up(sub)              # sheetnewwin r2: the very window picked
                try:
                    doc = document_of(sub)
                    if doc is not None:
                        Gui.setActiveDocument(doc.Name)
                        if mdi() is not None and mdi().activeSubWindow() is not sub:
                            mdi().setActiveSubWindow(sub)
                except Exception as _fw_err:
                    _fw_log("windowmenu.py:browse-window", _fw_err)
            else:
                show_document(item.data(QtCore.Qt.UserRole))
        super().accept()


def show_document(name):
    gdoc = Gui.getDocument(name) if name in App.listDocuments() else None
    if gdoc is None:
        return
    area = mdi()
    subs = _windows()
    try:
        # winbrowse050: a drawing's empty 3D window comes before its sheet; bring the sheet up instead
        behind = _drawing_model_windows(area, subs) if area is not None else {}
        subs = [s for s in subs if s not in behind]
    except Exception as _fw_err:
        _fw_log("windowmenu.py:browse-sheet", _fw_err)
    for sub in subs:
        try:
            if document_of(sub) is App.getDocument(name):
                _bring_up(sub)          # winrows050: a minimized one is restored
                break
        except Exception as _fw_err:
            _fw_log("windowmenu.py:622", _fw_err)
    try:
        Gui.ActiveDocument = gdoc
        App.setActiveDocument(name)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:627", _fw_err)


def browse_open_documents(from_key=None):
    box = BrowseDocuments(from_key)
    box.exec_()
    return box


class BrowseOpenDocumentsCommand:
    """SolidWorks' Browse Open Documents (Ctrl+Tab), a FreeCAD command so the key can be its."""

    def GetResources(self):
        # MERGE-CHECK: frozen and live both changed this block; kept frozen (live text in swstylemerge050 README)
        return {"MenuText": i18n.tr("Browse Open Documents..."), "ToolTip": i18n.tr("Picks one of the open documents (Ctrl+Tab)"),
                "Accel": "Ctrl+Tab", "CmdType": "ForEdit"}

    def IsActive(self):
        return bool(App.listDocuments())

    def Activated(self):
        browse_open_documents(True)


COMMAND = "SWStyle_BrowseOpenDocuments"


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, BrowseOpenDocumentsCommand())


def _ours(bar):
    for action in bar.actions():
        menu = action.menu()
        if menu is not None and menu.objectName() == NAME:
            return action
    return None


def _hook():
    try:
        mw = Gui.getMainWindow()
        bar = mw.menuBar()
        native = [a for a in bar.actions() if a.menu() is not None and a.menu().objectName() == "&Windows"]
        mine = _ours(bar)
        if not enabled():
            if mine is not None:
                bar.removeAction(mine)
            for a in native:
                a.setVisible(True)
            return
        if _sheetnewwin().on():
            _sheetnewwin().install(mdi())   # sheetnewwin r1: a second sheet window in front = its drawing active
        if sheet_windows_sw():
            _watch_sheets(mdi())        # sheetwin r1
            _remember_sheet()
        if not native:
            return
        for a in native:
            a.setVisible(False)
        if mine is None:
            menu = None
            try:
                from . import swmenus       # the one a workbench change took out of the bar goes back in
                menu = swmenus._left_out(bar, NAME)
            except Exception as _fw_err:
                _fw_log("windowmenu.py:spare", _fw_err)
            if menu is None:
                menu = QtWidgets.QMenu(native[0].menu().title(), bar)
                menu.setObjectName(NAME)
                menu.aboutToShow.connect(lambda m=menu: fill(m))
            bar.insertMenu(native[0], menu)
        else:
            menu = mine.menu()
        title = native[0].menu().title()
        # Preserve FreeWorks' singular English Window and the host's local mnemonic elsewhere.
        if Gui.getLocale() == "English":
            title = "&Window"
        if menu.title() != title:
            menu.setTitle(title)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Window menu not added: %s\n" % error)


def _close_all():
    try:
        from . import closeprompt
        closeprompt.close_all()
    except Exception:
        _run("Std_CloseAllWindows")


def install():
    global _watch
    if _watch is not None:
        return
    _watch = QtCore.QTimer()
    _watch.setInterval(TICK)
    _watch.timeout.connect(_hook)
    _watch.start()
    try:
        register()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Browse Open Documents command: %s\n" % error)
    _hook()


def remove():
    global _watch
    if _watch is not None:
        _watch.stop()
    _watch = None


def _tdscene():
    """tdscene r1: TechDraw's sheet scene, with the FreeCAD 26.3 fallback (getSceneForPage fails to wrap there)."""
    from . import tdscene
    return tdscene


def _sheetnewwin():
    """sheetnewwin r1: Window > New Window on a drawing sheet."""
    from . import sheetnewwin
    return sheetnewwin


def _second_sheet(sub):
    """sheetnewwin r1: False when sub is not one of our second sheet windows, else its page (None when gone)."""
    try:
        m = _sheetnewwin()
        if not m.is_second(sub):
            return False
        return m.page_of(sub)
    except Exception as _fw_err:
        _fw_log("windowmenu.py:second-sheet", _fw_err)
        return False


def _alive_sub(sub):
    try:
        sub.objectName()
        return sub in _windows()
    except RuntimeError:
        return False


def _has_window(doc):
    """False for a document that is only loaded, as the parts of an open assembly are."""
    gdoc = Gui.getDocument(doc.Name)
    return any(gdoc.mdiViewsOfType(kind) for kind in ("Gui::View3DInventor", "TechDrawGui::MDIViewPage"))


def _browse_windows():
    """sheetnewwin r2: [(window, document)] for Browse Open Documents, one per document window, in the Window list's
    order; a drawing's empty 3D window behind its sheet is left out, and so is a part that is only loaded for its
    assembly (picking it opened a new window). [] when the switch is off (one per document)."""
    try:
        if not _sheetnewwin().browse_by_window():
            return []
        area = mdi()
        subs = _windows()
        behind = _drawing_model_windows(area, subs) if area is not None else {}
        out = []
        for sub in subs:
            if sub in behind:
                continue
            doc = document_of(sub)
            if doc is not None:
                out.append((sub, doc))
        shown = {d.Name for _s, d in out}
        if any(name not in shown and not getattr(d, "Temporary", False) and _has_window(d)
               for name, d in App.listDocuments().items()):
            return []           # a window whose document was not found: keep the one-per-document list
        return out
    except Exception as _fw_err:
        _fw_log("windowmenu.py:browse-windows", _fw_err)
        return []
