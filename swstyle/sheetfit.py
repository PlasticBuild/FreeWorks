# SPDX-License-Identifier: LGPL-2.1-or-later
"""A drawing that was opened shows its whole sheet, as in SolidWorks, and a sheet stays in place when its window changes size.

When the window of a sheet changes size, TechDraw keeps the point under the mouse in place. Before the mouse was moved over
the sheet that point is the sheet's lower left corner: FreeCAD fits the sheet when it opens it, then FreeWorks' panels make
the window smaller, and the corner jumped to the mouse, with the rest of the sheet, or all of it, outside the window.

So a sheet's window keeps its middle. An opened drawing's sheet is fitted once more when the panels are there, and again
when its window changes size in the next seconds, until the user zooms or clicks in it. The drawing's other sheets are
fitted when they first come to the front."""
from PySide import QtCore, QtWidgets

from . import drawings

SECONDS = 4.0
FITTED = "fw_sheet_fitted"          # a property of the sheet's window: it was fitted and then looked at
ZOOM = "fw_sheet_zoom"              # the zoom it had behind another window, when a watch ended
BY_THE_USER = (QtCore.QEvent.Wheel, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick)
_WATCHED = []


class _Opened(drawings._FitWhileOpening):
    def __init__(self, page):
        view = drawings.page_view(page)
        for other in list(self.LIVE):           # one for each window: two took each other's fit for the user's zoom
            if isinstance(other, _Opened) and other.view is view:
                other.zoom = None               # (it doesn't say whether the sheet was seen: this one will)
                other.stop()
        super().__init__(page, SECONDS)
        self.zoom = None
        self.fitting = False

    def fit(self):
        from . import sheetopen
        if self.view is None or sheetopen._front() is not self.page:    # (behind another one a window gets small)
            return False
        self.fitting = True                     # what comes in meanwhile is not the user
        try:
            drawings.fit_page(self.page)
            self.zoom = self.view.transform().m11()
        finally:
            self.fitting = False
        return True

    def stop(self):
        """The sheet counts as seen when it is in front now or the user zoomed in it. One that only came up for a moment while
        the drawing opened does not: it is fitted and watched when it comes to the front."""
        from . import sheetopen, teardown
        view = self.view
        if self.zoom is not None and teardown.alive(view) and (
                sheetopen._front() is self.page or self.zoom != view.transform().m11() and not self.fitted()):
            view.setProperty(FITTED, True)
        elif self.zoom is not None and teardown.alive(view):
            view.setProperty(ZOOM, self.zoom)
        if self.zoom is not None:
            _note_the_others(self.page)
        super().stop()

    def fitted(self):
        """The sheet just fills the window: another fit of the program changed the zoom, not the user."""
        return _fills(self.page, self.view)

    def eventFilter(self, obj, event):
        try:
            if isinstance(event, QtCore.QEvent) and self.view is not None:
                if event.type() == QtCore.QEvent.Resize:
                    QtCore.QTimer.singleShot(0, self.fit)
                elif event.type() in BY_THE_USER:
                    self.stop()
                elif not self.fitting and self.zoom != self.view.transform().m11():
                    if self.fitted():
                        self.zoom = self.view.transform().m11()
                    else:
                        self.stop()
        except Exception as error:
            drawings._fw_log("sheetfit.py:resize", error)
        return False


def _fills(page, view):
    width, height = drawings.sheet_size(page)
    zoom, port = view.transform().m11() * 10, view.viewport()
    return .9 < max(width * zoom / port.width(), height * zoom / port.height()) < 1.1


def _note_the_others(page):
    """The zoom of the drawing's sheets that never were in front: with another one later, the user zoomed there."""
    try:
        pages = page.Document.findObjects("TechDraw::DrawPage")
    except ReferenceError:                      # the drawing was closed, or the sheet deleted, meanwhile
        return
    for other in pages:
        view = drawings.page_view(other) if other is not page else None
        if view is not None and not view.property(FITTED) and view.property(ZOOM) is None:
            view.setProperty(ZOOM, view.transform().m11())


def _fit(page):
    seen = _Opened(page)
    if seen.view is None:
        return False
    seen.view.setResizeAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
    done = seen.fit()
    if not done:                                    # in front for a moment only, while the drawing opens
        seen.stop()
    return done


def _came_to_front():
    """A sheet whose window is in front for the first time (the second sheet of a drawing that was opened) is fitted."""
    from . import sheetopen, teardown
    if teardown.closing():
        return
    try:
        page = sheetopen._front()
        view = drawings.page_view(page) if page is not None and not page.Document.Restoring else None
        if view is not None and not view.property(FITTED):
            zoom = view.property(ZOOM)          # (the wheel zooms the sheet of a window that is not in front, too)
            if zoom is not None and abs(zoom - view.transform().m11()) > 1e-9 and not _fills(page, view):
                view.setProperty(FITTED, True)
            else:
                _fit(page)
    except Exception as error:
        drawings._fw_log("sheetfit.py:front", error)


def _watch():
    if not _WATCHED:
        _WATCHED.append(True)
        drawings._mdi_area().subWindowActivated.connect(lambda _sub: QtCore.QTimer.singleShot(0, _came_to_front))


def opened(gui):
    """gui is the document in front, just opened. None when no sheet is in front, else whether it was fitted."""
    from . import sheetopen, teardown
    page = sheetopen._front()
    if page is None or page.Document is not gui.Document or teardown.closing():
        return None
    _watch()
    return _fit(page)
