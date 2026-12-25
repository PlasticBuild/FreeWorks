# SPDX-License-Identifier: LGPL-2.1-or-later
"""advcallout-050: the Advanced Hole's Hole Callout, with SolidWorks' Customize callout.

SolidWorks' Advanced Hole has a Hole Callout group: the callout a drawing's Hole Callout shows is built from one
string per element, and "Customize callout" lets them be put in the order the hole is made ("manufacturing
order may differ from the flyout order"): Move Up / Move Down, a double-click on a string to edit it with
the Callout Variables, a modified string marked with an asterisk, right-click "Restore Default String" for
one, and "Default callout" to remove every change (SolidWorks blog, "Advanced Hole Functionality for
SOLIDWORKS 2017"). FreeWorks' Advanced Hole had no callout of its own: a drawing's Hole Callout on it showed
only the diameter and depth of the one cylinder it was placed on.

With this on:
- a drawing's Hole Callout placed on an Advanced Hole shows the hole's callout: one line per element, near side
  first, the far side's lines starting "FAR SIDE", "nX" in front when the hole has several positions, e.g.
      4X ⌴ ⌀11.00 ↧ 6.50
      ⌀6.60 THRU
  (the Hole Wizard's callouts are untouched: this only answers for an Advanced Hole);
- the Advanced Hole page has a Hole Callout group: "Customize Callout..." opens the Customize Callout dialog
  (the strings in order, Move Up / Move Down, double-click or Edit to change a string with the variables
  <MOD-CBORE> <MOD-CSK> <MOD-DIAM> <DIA> <MOD-DEPTH> <DEPTH> <ANGLE> <THRU>, a "*" on a changed string,
  right-click Restore Default String); "Default Callout" (shown only when something is changed) puts the
  default strings and order back;
- the order and the changed strings are kept on the feature (AdvCalloutStrings, hidden), so they are saved
  with the part; an element taken out drops its string, a new one comes in at the end with its default.

- a tapped element from a standard names its size ("M6x1.0 ↧ 12.00, ⌀5.00 TAP DRILL");
- a depth that an end condition works out (Up To Next, Up To Surface...) is the depth of the hole the callout is
  on; "nX" then counts the holes that are as deep.

On by default (off: neither the group nor the callout): User parameter:BaseApp/Preferences/Mod/FreeWorks/
AdvancedHoleCallout (bool; read at start-up for the drawings, on the next page for the group).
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

PARAM = "AdvancedHoleCallout"
PROP = "AdvCalloutStrings"
KIND = "AdvancedHole"                 # simplefeature SWStyleKind of the Advanced Hole
VARIABLES = (("<MOD-CBORE>", "Counterbore symbol ⌴"), ("<MOD-CSK>", "Countersink symbol ⌵"),
             ("<MOD-DIAM>", "Diameter symbol ⌀"), ("<DIA>", "Element diameter"), ("<SIZE>", "Standard size"),
             ("<MOD-DEPTH>", "Depth symbol ↧"), ("<DEPTH>", "Element depth"),
             ("<ANGLE>", "Countersink angle"), ("<THRU>", "THRU (a through element)"))
SYMBOLS = {"<MOD-CBORE>": "⌴", "<MOD-CSK>": "⌵", "<MOD-DIAM>": "⌀", "<MOD-DEPTH>": "↧"}
DEFAULTS = {"counterbore": "<MOD-CBORE> <MOD-DIAM><DIA> <MOD-DEPTH> <DEPTH>",
            "countersink": "<MOD-CSK> <MOD-DIAM><DIA> X <ANGLE>",
            "straight": "<MOD-DIAM><DIA> <MOD-DEPTH> <DEPTH>",
            "tap": "<MOD-DIAM><DIA> TAP DRILL <MOD-DEPTH> <DEPTH>",
            "tapered": "<MOD-DIAM><DIA> TAPERED <MOD-DEPTH> <DEPTH>",
            "pipe": "<MOD-DIAM><DIA> TAPERED <MOD-DEPTH> <DEPTH>",
            "cone": "<MOD-DIAM><DIA> TAPERED <MOD-DEPTH> <DEPTH>"}
THREADED = "<SIZE> <MOD-DEPTH> <DEPTH>, <MOD-DIAM><DIA> TAP DRILL"        # a tap from a standard names its thread
FAR = "FAR SIDE "


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


def _ah():
    from . import advancedhole
    return advancedhole


def _tr(text):
    try:
        from .i18n import tr
        return tr(text)
    except Exception:
        return text


# ---------------------------------------------------------------- the strings
def elements(obj, at=0):
    """[(kind, diameter, amount, far, standard size)] in flyout order: the near side, then the far side; the
    depths are those of the hole at position number at."""
    from . import advends
    near, far = advends.stacks(obj)
    rows = [(r, False) for r in near] + [(r, True) for r in far]
    kept = advends.kept_depths(obj, len(rows)) if advends.special(obj, near, far) else []
    depths = kept[at] if 0 <= at < len(kept) else [r["amount"] for r, _far in rows]
    return [(_ah().kind_of(r), r["diameter"], r["amount"] if r["type"] == "Countersink" else depth, side,
             r["size"] if r["standard"] else "") for (r, side), depth in zip(rows, depths)]


def default_string(element):
    kind, _d, amount, far, size = element
    s = THREADED if kind == "tap" and size else DEFAULTS.get(kind, DEFAULTS["straight"])
    if kind != "countersink" and amount is None:
        s = s.replace("<MOD-DEPTH> <DEPTH>", "<THRU>")
    return (FAR + s) if far else s


def _stored(obj):
    out = []
    for item in list(getattr(obj, PROP, []) or []):
        i, _tab, template = str(item).partition("\t")
        try:
            out.append((int(i), template))
        except ValueError:
            continue
    return out


def strings(obj):
    """[(element index, template, changed)] in callout order: the kept order and strings, elements taken out
    dropped, new ones at the end with their defaults."""
    els = elements(obj)
    seen, out = set(), []
    for i, template in _stored(obj):
        if 0 <= i < len(els) and i not in seen:
            seen.add(i)
            d = default_string(els[i])
            t = template or d
            out.append((i, t, t != d))
    for i, e in enumerate(els):
        if i not in seen:
            out.append((i, default_string(e), False))
    return out


def customized(obj):
    return any(changed for _i, _t, changed in strings(obj)) or [i for i, _t, _c in strings(obj)] != \
        list(range(len(elements(obj))))


def moved(obj, old, new):
    """The page put an element in, took one out or changed the order: each string stays with its element.
    old and new name the elements in flyout order."""
    stored = _stored(obj)
    if stored and old != new:
        kept = [(new.index(old[i]), t) for i, t in stored if i < len(old) and old[i] in new]
        setattr(obj, PROP, ["%d\t%s" % row for row in kept])


def keep(obj, rows):
    """Store [(element index, template)] on the feature (empty: the defaults). A string that is its element's
    default is kept as such, so it still follows the element."""
    if PROP not in obj.PropertiesList:
        obj.addProperty("App::PropertyStringList", PROP, "Advanced Hole", "Hole Callout strings in callout order")
        try:
            obj.setPropertyStatus(PROP, "Hidden")
        except Exception as _fw_err:
            _fw_log("advcallout.py:hidden", _fw_err)
    els = elements(obj)
    setattr(obj, PROP, ["%d\t%s" % (i, "" if t == default_string(els[i]) else t) for i, t in rows])


def _number(v, digits, factor=1.):
    from . import pmlength
    return pmlength._shown(float(v) / factor, digits, converted=factor != 1.)


def render(template, element, digits=2, factor=1.):
    """The text of a string; factor: millimetres per unit of the drawing (or part) it is shown in."""
    kind, diameter, amount, _far, size = element
    t = template
    if amount is None and kind != "countersink":
        t = t.replace("<MOD-DEPTH> <DEPTH>", "<THRU>")
    for k, v in SYMBOLS.items():
        t = t.replace(k, v)
    t = t.replace("<DIA>", _number(diameter, digits, factor)).replace("<SIZE>", size)
    if kind == "countersink":
        t = t.replace("<ANGLE>", "%g°" % (amount if amount is not None else 90.0)).replace("<DEPTH>", "")
    else:
        t = t.replace("<DEPTH>", "THRU" if amount is None else _number(amount, digits, factor)).replace("<ANGLE>", "")
    t = t.replace("<THRU>", "THRU")
    return " ".join(t.split())


def positions(obj):
    """The hole centres in the body's coordinates ([] before the face is picked)."""
    try:
        from . import simplefeature as sf
        got = sf.elements(obj, "Face")
        return _ah()._points(obj, got[0][1]) if got else []
    except Exception as _fw_err:
        _fw_log("advcallout.py:positions", _fw_err)
        return []


def count(obj, at=0):
    """How many holes this callout is for: the positions as deep as the one at, with their copies by patterns and mirrors."""
    from . import advends, drawannot
    spots = positions(obj)
    try:
        near, far = advends.stacks(obj)
        kept = advends.kept_depths(obj, len(near) + len(far)) if advends.special(obj, near, far) else []
        if len(kept) == len(spots):
            key = lambda depths: [None if d is None else round(d, 4) for d in depths]
            spots = [p for p, depths in zip(spots, kept) if key(depths) == key(kept[at if at < len(kept) else 0])]
    except Exception as _fw_err:
        _fw_log("advcallout.py:count", _fw_err)
    return drawannot.hole_count(obj, spots)


def lines(obj, digits=2, factor=1., at=0):
    els = elements(obj, at)
    out = [render(t, els[i], digits, factor) for i, t, _c in strings(obj)]
    n = count(obj, at)
    if out and n > 1:
        out[0] = "%dX %s" % (n, out[0])
    return out


def text(obj, digits=2, factor=1., at=0):
    got = lines(obj, digits, factor, at)
    return "\n".join(got) if got else None


# ---------------------------------------------------------------- the drawings
def find(view, at, way, radius, DA):
    """(the Advanced Hole that cuts that radius on the line through at along way in the document, its position
    number), else None. A copy in a pattern or mirror is that hole. DA: drawannot."""
    from . import patterns
    for source, o, frames in DA._hole_features(view):
        if getattr(o, "SWStyleKind", "") != KIND:
            continue
        hit = DA._hole_on(view, at, way, radius, holes=[(o, frames, DA._hole_copies(source, o, patterns))])
        if hit is None:
            continue
        at, way = hit[1]
        aside = []
        for i, p in enumerate(positions(o)):
            gap = p - at
            aside.append(((gap - way * gap.dot(way)).Length, i))
        return o, (min(aside)[1] if aside else 0)
    return None


def _found_text(view, at, way, radius, digits, DA):
    found = find(view, at, way, radius, DA)
    if found is None:
        return None
    options = {} if digits is None else dict(factor=DA._drawing_factor(view.Document), digits=digits)
    return text(found[0], at=found[1], **options)


def patch_drawings():
    """drawannot.wizard_callout answers for an Advanced Hole too (the Hole Wizard's answer comes first)."""
    try:
        from . import drawannot
    except Exception as _fw_err:
        _fw_log("advcallout.py:drawannot", _fw_err)
        return False
    if getattr(drawannot.wizard_callout, "_fw_advcallout", False):
        return True
    original = drawannot.wizard_callout

    def wizard_callout(view, centre, radius, digits=None, **kwargs):
        got = original(view, centre, radius, digits, **kwargs)
        if got or not enabled():
            return got
        try:
            t = _found_text(view, *drawannot._hole_axis(view, centre), radius, digits, drawannot)
        except Exception as _fw_err:
            _fw_log("advcallout.py:callout", _fw_err)
            t = None
        return t.replace("%", "%%") if t else got

    def side(view, at, way, radius, digits):
        return _found_text(view, at, way, radius, digits, drawannot) if enabled() else None

    def owner(view, centre, radius):
        return find(view, *drawannot._hole_axis(view, centre), radius, drawannot) if enabled() else None

    drawannot.SIDE_CALLOUTS.append(side)
    drawannot.HOLE_OWNERS.append(owner)
    wizard_callout._fw_advcallout = True
    wizard_callout.__doc__ = original.__doc__
    drawannot.wizard_callout = wizard_callout
    return True


def extend(spec):
    """advancedhole.register: the drawings answer for an Advanced Hole (switch on)."""
    if not enabled():
        return False
    return patch_drawings()


# ---------------------------------------------------------------- the page
def install(panel):
    """advancedhole.Panel.__init__: the Hole Callout group last on the page (switch on)."""
    if not enabled():
        return None
    from PySide import QtWidgets
    box = QtWidgets.QWidget()
    box.setWindowTitle(_tr("Hole Callout"))
    box.setObjectName("SWAdvancedHole_CalloutBox")
    lay = QtWidgets.QVBoxLayout(box)
    custom = QtWidgets.QPushButton(_tr("Customize Callout..."), box)
    custom.setObjectName("SWAdvancedHole_CustomizeCallout")
    custom.setToolTip(_tr("Put the callout's strings in the order the hole is made, and change them"))
    custom.clicked.connect(lambda _c=False: customize(panel))
    default = QtWidgets.QPushButton(_tr("Default Callout"), box)
    default.setObjectName("SWAdvancedHole_DefaultCallout")
    default.setToolTip(_tr("Remove every change to the callout"))
    default.clicked.connect(lambda _c=False: restore_all(panel))
    lay.addWidget(custom)
    lay.addWidget(default)
    panel.callout_buttons = (custom, default)
    boxes = panel.form if isinstance(panel.form, list) else [panel.form]
    panel.form = list(boxes) + [box]
    sync(panel)
    return box


def sync(panel):
    try:
        panel.callout_buttons[1].setVisible(customized(panel.obj))     # nothing to undo: no button
    except Exception as _fw_err:
        _fw_log("advcallout.py:sync", _fw_err)


def restore_all(panel):
    keep(panel.obj, [])
    sync(panel)


def customize(panel, run=True):
    dlg = CalloutDialog(panel.obj)
    if not run:
        return dlg
    from PySide import QtWidgets
    if dlg.exec() == QtWidgets.QDialog.Accepted:
        dlg.apply()
    sync(panel)
    return dlg


def _dialog_base():
    from PySide import QtWidgets
    return QtWidgets.QDialog


class CalloutDialog(_dialog_base()):
    """SolidWorks' Customize Callout: the strings in callout order."""

    def __init__(self, obj, parent=None):
        from PySide import QtCore, QtWidgets
        super().__init__(parent)
        self.obj = obj
        self.setWindowTitle(_tr("Customize Callout"))
        self.setObjectName("SWAdvancedHole_CalloutDialog")
        self.els = elements(obj)
        from . import pmlength
        self.unit = dict(digits=pmlength._places(obj.Document, "length", None), factor=pmlength.unit(obj.Document)[1])
        self.rows = [[i, t] for i, t, _c in strings(obj)]
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(_tr("Callout String")))
        self.list = QtWidgets.QListWidget(self)
        self.list.setObjectName("SWAdvancedHole_CalloutStrings")
        self.list.itemDoubleClicked.connect(lambda _it: self.edit())
        self.list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        lay.addWidget(self.list)
        row = QtWidgets.QHBoxLayout()
        self.buttons = {}
        for key, label in (("up", "Move Up"), ("down", "Move Down"), ("edit", "Edit..."),
                           ("restore", "Restore Default String")):
            b = QtWidgets.QPushButton(_tr(label), self)
            b.setObjectName("SWAdvancedHole_Callout_" + key)
            b.clicked.connect(lambda _c=False, k=key: {"up": self.up, "down": self.down, "edit": self.edit,
                                                        "restore": self.restore}[k]())
            self.buttons[key] = b
            row.addWidget(b)
        lay.addLayout(row)
        lay.addWidget(QtWidgets.QLabel(_tr("Callout Variables: ") +
                                       ", ".join("%s %s" % (k, _tr(v)) for k, v in VARIABLES)))
        self.preview = QtWidgets.QLabel(self)
        self.preview.setObjectName("SWAdvancedHole_CalloutPreview")
        lay.addWidget(self.preview)
        box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        self.list.currentRowChanged.connect(lambda _r: self._buttons())
        self.fill(0)

    def changed(self, k):
        i, t = self.rows[k]
        return t != default_string(self.els[i])

    def fill(self, current=None):
        cur = self.list.currentRow() if current is None else current
        self.list.blockSignals(True)
        self.list.clear()
        for k, (i, t) in enumerate(self.rows):
            self.list.addItem(("* " if self.changed(k) else "") + t)
        self.list.blockSignals(False)
        if self.rows:
            self.list.setCurrentRow(max(0, min(cur, len(self.rows) - 1)))
        self._buttons()
        self.preview.setText("\n".join(render(t, self.els[i], **self.unit) for i, t in self.rows))

    def _buttons(self):
        r = self.list.currentRow()
        n = len(self.rows)
        # no dead controls: a button that cannot act here is hidden
        self.buttons["up"].setVisible(r > 0)
        self.buttons["down"].setVisible(0 <= r < n - 1)
        self.buttons["edit"].setVisible(0 <= r < n)
        self.buttons["restore"].setVisible(0 <= r < n and self.changed(r))

    def _move(self, by):
        r = self.list.currentRow()
        j = r + by
        if 0 <= r < len(self.rows) and 0 <= j < len(self.rows):
            self.rows[r], self.rows[j] = self.rows[j], self.rows[r]
            self.fill(j)

    def up(self):
        self._move(-1)

    def down(self):
        self._move(1)

    def set_string(self, k, template):
        if 0 <= k < len(self.rows):
            i = self.rows[k][0]
            self.rows[k][1] = template.strip() or default_string(self.els[i])
            self.fill(k)

    def edit(self, template=None):
        k = self.list.currentRow()
        if not (0 <= k < len(self.rows)):
            return
        if template is None:
            from PySide import QtWidgets
            template, ok = QtWidgets.QInputDialog.getText(self, _tr("Callout String"),
                                                          _tr("String (variables as listed below the list):"),
                                                          text=self.rows[k][1])
            if not ok:
                return
        self.set_string(k, template)

    def restore(self):
        k = self.list.currentRow()
        if 0 <= k < len(self.rows):
            self.set_string(k, default_string(self.els[self.rows[k][0]]))

    def _menu(self, pos):
        from PySide import QtWidgets
        k = self.list.currentRow()
        if not (0 <= k < len(self.rows)) or not self.changed(k):
            return
        m = QtWidgets.QMenu(self)
        m.addAction(_tr("Restore Default String"), self.restore)
        m.exec(self.list.viewport().mapToGlobal(pos))

    def apply(self):
        """OK: the order and strings onto the feature (all defaults in flyout order: nothing kept)."""
        plain = [i for i, _t in self.rows] == list(range(len(self.els))) and \
            not any(self.changed(k) for k in range(len(self.rows)))
        keep(self.obj, [] if plain else [(i, t) for i, t in self.rows])
