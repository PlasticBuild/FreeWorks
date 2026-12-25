# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Formatting toolbar while a note is made or edited, and the Note PM's full list of border styles.

Formatting toolbar (a small floating bar over the drawing while the Note PropertyManager is open, as SolidWorks shows
it beside the note being typed): Font, Font height (mm), Bold, Italic, Underline, Strikethrough, Left / Center /
Right Align, Numbering, Bullets, Stack, Add Symbol and Layer. Each button is the same setting as the PM's own control
(Font... / Font height / alignment / Layer), so the bar and the PM always agree: a change in either shows in the
other and on the note at once. Bullets puts "• " before the lines picked in the note text (again: takes it off).
Stack (Diagonal) writes a stacked fraction, upper over lower with the slash between, as the note's text: the digits
raised and lowered (1/2 -> ¹⁄₂), anything else as upper⁄lower.

Border: besides None, Circular, Box, Triangle, Hexagon and Diamond, the Note PM's Border lists SolidWorks' Pentagon,
Flag - Five Sided, Flag - Triangle, Underline and Square.

Before this the note's formatting was only in the PM (Font..., the alignment buttons, the text box's right-click for
Numbering), there was no Bullets or Stack, and the Border list stopped at six shapes.

On by default. Switch: Preferences parameter "NoteFormattingToolbar" (Mod/FreeWorks/Drawings) =
True, read when FreeCAD starts. install() (drawannot calls it when it loads) wraps NotePanel.build, accept and
reject, and drawannot._frame, and adds the borders to drawannot.NOTE_BORDERS.

The toolbar applies to the whole note (as the PM's Font... does): FreeCAD's notes keep one format per note, not one
per character, so a part of the text picked is not formatted on its own.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "NoteFormattingToolbar"
MORE_BORDERS = ("Pentagon", "Flag - Five Sided", "Flag - Triangle", "Underline", "Square")
BULLET = "• "
SUP = dict(zip("0123456789+-=()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿ"))
SUB = dict(zip("0123456789+-=()", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎"))
FRACTION_SLASH = "⁄"
STROKE = 0.35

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


# --------------------------------------------------------------------------- text helpers
def stack_text(upper, lower):
    """A diagonal stacked fraction as text: raised and lowered digits when they all have one, else upper⁄lower."""
    upper, lower = str(upper).strip(), str(lower).strip()
    if upper and lower and all(c in SUP for c in upper) and all(c in SUB for c in lower):
        return "".join(SUP[c] for c in upper) + FRACTION_SLASH + "".join(SUB[c] for c in lower)
    return "%s%s%s" % (upper, FRACTION_SLASH, lower)


def toggle_bullets(lines, a, b):
    """lines a..b bulleted ("• "), or the bullets taken off when they all have one."""
    lines = list(lines)
    if all(lines[i].startswith(BULLET) for i in range(a, b + 1)):
        for i in range(a, b + 1):
            lines[i] = lines[i][len(BULLET):]
    else:
        for i in range(a, b + 1):
            if not lines[i].startswith(BULLET):
                lines[i] = BULLET + lines[i]
    return lines


# --------------------------------------------------------------------------- borders
def frame(shape, w, h, pad=1.5, stroke=STROKE):
    """SVG of the added border shapes round a w x h box centred on 0, 0 (SVG y down); "" for any other shape."""
    a, b = w / 2.0 + pad, h / 2.0 + pad
    poly = '<polygon points="%s" fill="none" stroke="#000" stroke-width="%g"/>'

    def pts(ps):
        return " ".join("%g,%g" % (round(x, 4) + 0.0, round(y, 4) + 0.0) for x, y in ps)
    if shape == "Pentagon":
        r = max(a, b) * 1.25
        return poly % (pts([(r * math.cos(math.radians(-90 + 72 * k)), r * math.sin(math.radians(-90 + 72 * k)))
                            for k in range(5)]), stroke)
    if shape == "Flag - Five Sided":
        return poly % (pts([(-a, -b), (a, -b), (a + b, 0), (a, b), (-a, b)]), stroke)
    if shape == "Flag - Triangle":
        return poly % (pts([(-a, -2 * b), (-a, 2 * b), (a + 2 * b, 0)]), stroke)
    if shape == "Underline":
        return '<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>' % (-a, b, a, b, stroke)
    if shape == "Square":
        s = max(a, b)
        return '<rect x="%g" y="%g" width="%g" height="%g" fill="none" stroke="#000" stroke-width="%g"/>' % (
            -s, -s, 2 * s, 2 * s, stroke)
    return ""


# --------------------------------------------------------------------------- the toolbar
def _alive(w):
    try:
        w.objectName()
        return True
    except (RuntimeError, AttributeError):
        return False


def _toolbar_class():
    from PySide import QtCore, QtGui, QtWidgets

    class FormattingToolbar(QtWidgets.QFrame):
        """SolidWorks' Formatting toolbar for the note in the Note PM (panel)."""

        def __init__(self, panel, parent=None):
            import FreeCADGui as Gui
            super().__init__(parent or Gui.getMainWindow(), QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint)
            self.panel = panel
            self.setObjectName("SWNoteFormattingToolbar")
            self.setWindowTitle("Formatting")
            self.setFrameShape(QtWidgets.QFrame.StyledPanel)
            lay = QtWidgets.QHBoxLayout(self)
            lay.setContentsMargins(4, 2, 4, 2)
            lay.setSpacing(2)
            self.family = QtWidgets.QFontComboBox(self)
            self.family.setObjectName("SWFmtFont")
            self.family.setMaximumWidth(150)
            self.height_box = QtWidgets.QDoubleSpinBox(self)
            self.height_box.setObjectName("SWFmtHeight")
            self.height_box.setRange(0.5, 100)
            self.height_box.setDecimals(2)
            self.height_box.setSuffix("mm")
            lay.addWidget(self.family)
            lay.addWidget(self.height_box)
            self.buttons = {}
            for key, text, tip in (("bold", "B", "Bold"), ("italic", "I", "Italic"), ("underline", "U", "Underline"),
                                   ("strike", "S", "Strikethrough")):
                lay.addWidget(self._button(key, text, tip, True))
            f = self.buttons["bold"].font()
            f.setBold(True)
            self.buttons["bold"].setFont(f)
            f = self.buttons["italic"].font()
            f.setItalic(True)
            self.buttons["italic"].setFont(f)
            f = self.buttons["underline"].font()
            f.setUnderline(True)
            self.buttons["underline"].setFont(f)
            f = self.buttons["strike"].font()
            f.setStrikeOut(True)
            self.buttons["strike"].setFont(f)
            for key, text, tip in (("Left", "≡L", "Left Align"), ("Center", "≡C", "Center Align"),
                                   ("Right", "≡R", "Right Align")):
                lay.addWidget(self._button("align" + key, text, tip, True))
            for key, text, tip in (("numbering", "1.", "Numbering"), ("bullets", "•", "Bullets"),
                                   ("stack", "½", "Stack"), ("symbol", "⌀", "Add Symbol")):
                lay.addWidget(self._button(key, text, tip, False))
            self.layer = QtWidgets.QComboBox(self)
            self.layer.setObjectName("SWFmtLayer")
            self.layer.setToolTip("Layer")
            lay.addWidget(self.layer)
            self._busy = False
            self.sync()
            self.family.currentFontChanged.connect(lambda f: self.apply_font(f.family()))
            self.height_box.valueChanged.connect(lambda v: self.apply_height(v))
            for key in ("bold", "italic", "underline", "strike"):
                self.buttons[key].toggled.connect(lambda _on, k=key: self.apply_font())
            for key in ("Left", "Center", "Right"):
                self.buttons["align" + key].clicked.connect(lambda _c=False, k=key: self.apply_align(k))
            self.buttons["numbering"].clicked.connect(lambda *_: self.numbering())
            self.buttons["bullets"].clicked.connect(lambda *_: self.bullets())
            self.buttons["stack"].clicked.connect(lambda *_: self.stack())
            self.buttons["symbol"].clicked.connect(lambda *_: self.panel.add_symbol())
            self.layer.activated.connect(lambda i: self.apply_layer(i))
            self.timer = QtCore.QTimer(self)
            self.timer.setInterval(400)
            self.timer.timeout.connect(self._watch)
            self.timer.start()

        def _button(self, key, text, tip, checkable):
            from PySide import QtWidgets as W
            b = W.QToolButton(self)
            b.setObjectName("SWFmt" + key[0].upper() + key[1:])
            b.setText(text)
            b.setToolTip(tip)
            b.setCheckable(checkable)
            b.setAutoRaise(True)
            self.buttons[key] = b
            return b

        # --- the PM's state shown
        def state(self):
            """What the PM shows now (the bar follows it when it changes there)."""
            p = self.panel
            combo = getattr(p, "layer", None)
            more = repr(sorted((getattr(p, "font_more", None) or {}).items()))
            return (p.doc_font.isChecked(), p.font_family.text(), more, float(p.font_size.value()), p.align.checkedId(),
                    (combo.count(), combo.currentIndex()) if combo is not None else None)

        def sync(self):
            p = self.panel
            self._sig = self.state()
            self._busy = True
            try:
                own = getattr(p, "doc_font", None) is not None and not p.doc_font.isChecked()
                fam = (p.font_family.text() if own else "osifont") or "osifont"
                self.family.setCurrentFont(QtGui.QFont(fam.split(",")[0].strip()))
                self.height_box.setValue(float(p.font_size.value()))
                more = (getattr(p, "font_more", None) or {}) if own else {}
                style = more.get("style", "") or ""
                for key, on in (("bold", "Bold" in style), ("italic", "Italic" in style),
                                ("underline", bool(more.get("underline"))), ("strike", bool(more.get("strike")))):
                    self.buttons[key].setChecked(on)
                b = p.align.checkedButton()
                for key in ("Left", "Center", "Right"):
                    self.buttons["align" + key].setChecked(b is not None and b.text() == key)
                combo = getattr(p, "layer", None)
                self.layer.clear()
                if combo is not None:
                    self.layer.addItems([combo.itemText(i) for i in range(combo.count())])
                    self.layer.setCurrentIndex(combo.currentIndex())
            finally:
                self._busy = False

        # --- the toolbar's changes, through the PM's own controls
        def apply_font(self, family=None):
            """Bold / Italic / Underline / Strikethrough, or the font picked in the bar (family): the PM's own font
            (Use document font off) takes them, as Font... would."""
            if self._busy:
                return
            p = self.panel
            style = ("Bold " if self.buttons["bold"].isChecked() else "") + \
                ("Italic" if self.buttons["italic"].isChecked() else "")
            more = dict(getattr(p, "font_more", None) or {})
            more.update(style=style.strip() or "Regular", strike=self.buttons["strike"].isChecked(),
                        underline=self.buttons["underline"].isChecked())
            more.setdefault("space", 0.0)
            p.font_more = more
            if family:
                p.font_family.setText(family)
            if p.doc_font.isChecked():
                p.doc_font.setChecked(False)       # its toggled() redraws the note
            else:
                p.retext()

        def apply_height(self, v):
            if not self._busy:
                self.panel.font_size.setValue(float(v))

        def apply_align(self, key):
            for b in self.panel.align.buttons():
                if b.text() == key:
                    b.setChecked(True)
            self.panel.retext()
            self.sync()

        def apply_layer(self, i):
            combo = getattr(self.panel, "layer", None)
            if combo is None or self._busy:
                return
            combo.setCurrentIndex(i)
            combo.activated.emit(i)

        def numbering(self):
            from . import drawannot as DA
            DA.note_numbering(self.panel.text, "toggle")

        def bullets(self):
            from . import drawannot as DA
            edit = self.panel.text
            lines = DA._lines(edit)
            a, b = DA._block_range(edit)
            DA._set_lines(edit, toggle_bullets(lines, a, b), b)

        def stack(self):
            got = ask_stack(self)
            if got:
                self.panel.text.insertPlainText(stack_text(*got))

        def _watch(self):
            if not _alive(getattr(self.panel, "text", None)):
                self.timer.stop()
                self.close()
                self.deleteLater()
                return
            try:
                if self.state() != self._sig:
                    self.sync()
            except Exception as error:
                _fw_log("drawnoteformat sync", error)
    return FormattingToolbar


ASK = {}           # tests: "stack": (upper, lower) answered at once


def ask_stack(parent=None):
    """SolidWorks' Stack Note: Upper, Lower (Diagonal style). (upper, lower) or None."""
    if "stack" in ASK:
        return ASK.pop("stack")
    from PySide import QtWidgets
    dlg = QtWidgets.QDialog(parent)
    dlg.setObjectName("SWStackNote")
    dlg.setWindowTitle("Stack Note")
    lay = QtWidgets.QFormLayout(dlg)
    up, low = QtWidgets.QLineEdit(dlg), QtWidgets.QLineEdit(dlg)
    up.setObjectName("SWStackUpper")
    low.setObjectName("SWStackLower")
    lay.addRow("Upper:", up)
    lay.addRow("Lower:", low)
    lay.addRow(QtWidgets.QLabel("Style: Diagonal", dlg))
    bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, dlg)
    bb.accepted.connect(dlg.accept)
    bb.rejected.connect(dlg.reject)
    lay.addRow(bb)
    if dlg.exec_() != QtWidgets.QDialog.Accepted or not (up.text().strip() and low.text().strip()):
        return None
    return up.text(), low.text()


def show_toolbar(panel):
    """The Formatting toolbar for panel, over the active view's top left corner."""
    import FreeCADGui as Gui
    old = getattr(panel, "_fw_format_bar", None)
    if old is not None and _alive(old):
        return old
    bar = _toolbar_class()(panel)
    try:
        mw = Gui.getMainWindow()
        area = mw.centralWidget()
        at = area.mapToGlobal(area.rect().topLeft()) if area is not None else mw.mapToGlobal(mw.rect().topLeft())
        bar.move(at.x() + 40, at.y() + 40)
    except Exception as error:
        _fw_log("drawnoteformat place", error)
    bar.show()
    panel._fw_format_bar = bar
    return bar


def close_toolbar(panel):
    bar = getattr(panel, "_fw_format_bar", None)
    if bar is not None and _alive(bar):
        bar.timer.stop()
        bar.close()
        bar.deleteLater()
    panel._fw_format_bar = None


# --------------------------------------------------------------------------- into drawannot
def install(DA):
    if not enabled() or getattr(DA, "_fw_note_format", False):
        return
    DA.NOTE_BORDERS = tuple(DA.NOTE_BORDERS) + tuple(b for b in MORE_BORDERS if b not in DA.NOTE_BORDERS)
    frame0 = DA._frame

    def _frame(shape, w, h, pad=1.5, _frame0=frame0):
        if shape in MORE_BORDERS:
            return frame(shape, w, h, pad, getattr(DA, "STROKE", STROKE))
        return _frame0(shape, w, h, pad)
    DA._frame = _frame
    P = DA.NotePanel
    build0, accept0, reject0, load0 = P.build, P.accept, P.reject, P.load_format

    def build(self, _build0=build0):
        out = _build0(self)
        try:
            show_toolbar(self)
        except Exception as error:
            _fw_log("drawnoteformat toolbar", error)
        return out

    def accept(self, _accept0=accept0):
        out = _accept0(self)
        close_toolbar(self)
        return out

    def reject(self, _reject0=reject0):
        out = _reject0(self)
        close_toolbar(self)
        return out

    def load_format(self, *a, _load0=load0, **kw):
        out = _load0(self, *a, **kw)
        bar = getattr(self, "_fw_format_bar", None)
        if bar is not None and _alive(bar):
            bar.sync()                              # a note opened for editing: its format shows at once
        return out
    P.build, P.accept, P.reject, P.load_format = build, accept, reject, load_format
    DA._fw_note_format = True
