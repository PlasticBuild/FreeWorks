# SPDX-License-Identifier: LGPL-2.1-or-later
"""macOS: the Welcome dialog dressed as the main window is.

The same three things the main window got: content under a transparent title bar, the tabs as one
capsule (a segmented control, here in the middle of the title bar), and each section on a rounded
island a shade off the background instead of framed boxes and rules.

Only dressing: the dialog's widgets, names and behaviour stay as welcome.py builds them, so the
other platforms and the check scripts see the same dialog.
"""
import sys

from PySide import QtCore, QtGui, QtWidgets

from . import macwindow, style

Qt = QtCore.Qt

MARGIN = 18             # px from the dialog's edge to the islands
GAP = 12                # px between sections
RADIUS = 9              # the islands' corner radius, as the ribbon's
TITLE_ROW = 40          # px, the title bar's height until the real one is known (unified compact)
SEGMENT_H = 26          # px, the capsule's height
SEGMENT_PAD = 16        # px of room left and right of a tab's text


def wanted():
    return sys.platform == "darwin" and macwindow.wanted()


def _island():
    """The islands' fill, as the ribbon's: a faint lighter shade on dark, a faint darker one on light."""
    return "rgba(255, 255, 255, 16)" if style.dark() else "rgba(0, 0, 0, 12)"


def _hover():
    return "rgba(255, 255, 255, 26)" if style.dark() else "rgba(0, 0, 0, 20)"


def _pressed():
    return "rgba(255, 255, 255, 40)" if style.dark() else "rgba(0, 0, 0, 32)"


def qss():
    """The dialog's own sheet: no frames, rounded islands, rounded buttons."""
    return (
        "QTabWidget#SWWelcomeTabs::pane { border: none; background: transparent; }"
        "\n#SWWelcome QScrollArea, #SWWelcome QScrollArea > QWidget > QWidget { background: transparent; }"
        "\n#SWWelcome QListWidget, #SWWelcome QTextBrowser {"
        " background: %(island)s; border: none; border-radius: %(r)dpx; padding: 6px; }"
        "\n#SWWelcome QListWidget::item { border-radius: 6px; padding: 2px; }"
        "\n#SWWelcome QListWidget::item:hover { background: %(hover)s; }"
        "\n#SWWelcome QGroupBox { background: %(island)s; border: none; border-radius: %(r)dpx;"
        " margin-top: 0px; padding: 26px 8px 8px 8px; font-weight: bold; }"
        "\n#SWWelcome QGroupBox::title { subcontrol-origin: padding; subcontrol-position: top left;"
        " left: 12px; top: 8px; }"
        "\n#SWWelcome QGroupBox QListWidget { background: transparent; padding: 0px; }"
        "\n#SWWelcome QGroupBox QWidget { font-weight: normal; }"
        "\n#SWWelcome QPushButton { background: %(hover)s; border: none; border-radius: 6px;"
        " padding: 4px 14px; min-height: 16px; }"
        "\n#SWWelcome QPushButton:hover { background: %(pressed)s; }"
        "\n#SWWelcome QToolButton { border: none; border-radius: 8px; padding: 5px 8px; background: transparent; }"
        "\n#SWWelcome QToolButton:hover { background: %(hover)s; }"
        "\n#SWWelcome QToolButton:pressed { background: %(pressed)s; }"
        % {"island": _island(), "hover": _hover(), "pressed": _pressed(), "r": RADIUS})


class Segments(QtWidgets.QWidget):
    """The dialog's tabs as one capsule: the current one a lighter pill inside it, as the ribbon's tab capsule."""

    picked = QtCore.Signal(int)

    def __init__(self, titles, parent=None):
        super().__init__(parent)
        self.setObjectName("SWWelcomeSegments")
        self.titles = list(titles)
        self.current = 0
        self._hover = -1
        self.setMouseTracking(True)
        self.setFixedHeight(SEGMENT_H)
        self.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Fixed)

    def _spans(self):
        metrics = QtGui.QFontMetrics(self.font())
        x, spans = 0, []
        for title in self.titles:
            w = metrics.horizontalAdvance(title) + 2 * SEGMENT_PAD
            spans.append((x, x + w))
            x += w
        return spans

    def sizeHint(self):
        spans = self._spans()
        return QtCore.QSize(spans[-1][1] if spans else 0, SEGMENT_H)

    minimumSizeHint = sizeHint

    def set_current(self, index):
        if index != self.current:
            self.current = index
            self.update()

    def _at(self, x):
        for i, (a, b) in enumerate(self._spans()):
            if a <= x < b:
                return i
        return -1

    def mouseMoveEvent(self, event):
        i = self._at(event.position().x())
        if i != self._hover:
            self._hover = i
            self.update()

    def leaveEvent(self, event):
        self._hover = -1
        self.update()

    def mousePressEvent(self, event):
        i = self._at(event.position().x())
        if event.button() == Qt.LeftButton and i >= 0:
            self.picked.emit(i)

    def paintEvent(self, event):
        dark = style.dark()
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        body = QtCore.QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = min(body.height() / 2.0, float(RADIUS))
        p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 34) if dark else QtGui.QColor(0, 0, 0, 40), 1.0))
        p.setBrush(QtGui.QColor(58, 58, 60, 235) if dark else QtGui.QColor(244, 244, 246, 240))
        p.drawRoundedRect(body, radius, radius)
        p.setPen(Qt.NoPen)
        spans = self._spans()
        for i, (a, b) in enumerate(spans):
            if i != self.current and i != self._hover:
                continue
            pill = QtCore.QRectF(a + 2.5, body.top() + 2.5, (b - a) - 5.0, body.height() - 5.0)
            if i == self.current:
                p.setBrush(QtGui.QColor(255, 255, 255, 58) if dark else QtGui.QColor(255, 255, 255, 255))
            else:
                p.setBrush(QtGui.QColor(255, 255, 255, 22) if dark else QtGui.QColor(0, 0, 0, 16))
            p.drawRoundedRect(pill, max(2.0, radius - 2.5), max(2.0, radius - 2.5))
        text = self.palette().color(QtGui.QPalette.WindowText)
        dim = QtGui.QColor(text)
        dim.setAlpha(170)
        for i, (a, b) in enumerate(spans):
            p.setPen(text if i == self.current else dim)
            p.drawText(QtCore.QRectF(a, 0, b - a, self.height()), Qt.AlignCenter, self.titles[i])
        p.end()


class _TitleRow(QtWidgets.QWidget):
    """The strip under the transparent title bar: the capsule in its middle; the rest of it moves the window,
    as a title bar does."""

    def __init__(self, segments, parent=None):
        super().__init__(parent)
        self.setObjectName("SWWelcomeTitleRow")
        self.setFixedHeight(TITLE_ROW)
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        row.addWidget(segments, 0, Qt.AlignVCenter)
        row.addStretch(1)

    def mousePressEvent(self, event):
        handle = self.window().windowHandle()
        if event.button() == Qt.LeftButton and handle is not None:
            handle.startSystemMove()


def dress(box):
    """Called at the end of WelcomeDialog.__init__: the tab bar becomes the capsule in the title row, the frames
    and rules go, the sections become islands."""
    if not wanted():
        return False
    tabs = box.tabs
    tabs.tabBar().hide()
    tabs.setDocumentMode(True)
    segments = Segments([tabs.tabText(i) for i in range(tabs.count())], box)
    segments.picked.connect(tabs.setCurrentIndex)
    tabs.currentChanged.connect(segments.set_current)
    box.mac_segments = segments
    box.mac_title_row = _TitleRow(segments, box)
    lay = box.layout()
    lay.insertWidget(0, box.mac_title_row)
    lay.setContentsMargins(MARGIN, 0, MARGIN, MARGIN - 4)
    lay.setSpacing(GAP)
    for page in (tabs.widget(i) for i in range(tabs.count())):
        if page.layout() is not None:       # every page starts at the same edge as the rows above and below it
            page.layout().setContentsMargins(0, 0, 0, 0)
        for inner in [page] + page.findChildren(QtWidgets.QWidget):
            inner_lay = inner.layout()
            if isinstance(inner_lay, QtWidgets.QVBoxLayout) and inner.objectName().startswith("SWWelcome"):
                inner_lay.setSpacing(GAP - 2)
    # rules between sections: the islands' own edges separate them
    for line in box.findChildren(QtWidgets.QFrame):
        if type(line) is QtWidgets.QFrame and line.frameShape() in (QtWidgets.QFrame.HLine, QtWidgets.QFrame.VLine):
            line.hide()
    # a long path ends in "..." in its middle: a Mac list has no scroll bar along its bottom
    for view in box.findChildren(QtWidgets.QListWidget):
        if view.viewMode() == QtWidgets.QListView.ListMode:
            view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            view.setTextElideMode(Qt.ElideMiddle)
    box.setStyleSheet(qss())

    def restyle(*_):        # a theme picked in the dialog's own Setup box: the islands' shade follows it
        from .widgets import alive
        if alive(box):
            box.setStyleSheet(qss())
            segments.update()

    style.signals.theme_changed.connect(restyle)
    box.destroyed.connect(lambda *_: style.signals.theme_changed.disconnect(restyle))
    return True


def title_bar(box):
    """Called once the dialog is shown (its NSWindow exists by then): its content runs under a transparent
    title bar, and the title row takes that bar's real height, so the capsule lines up with the traffic lights."""
    if not wanted() or getattr(box, "mac_title_row", None) is None:
        return False
    height = macwindow.dialog_title_bar(box)
    if height > 0:
        box.mac_title_row.setFixedHeight(height)
    return height > 0


def paint_island(widget):
    """A widget that fills its own background (the tip strip) draws the island instead. True when drawn."""
    if not wanted():
        return False
    p = QtGui.QPainter(widget)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(Qt.NoPen)
    p.setBrush(QtGui.QColor(255, 255, 255, 16) if style.dark() else QtGui.QColor(0, 0, 0, 12))
    p.drawRoundedRect(QtCore.QRectF(widget.rect()), RADIUS, RADIUS)
    p.end()
    return True
