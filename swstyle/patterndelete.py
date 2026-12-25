# SPDX-License-Identifier: LGPL-2.1-or-later
"""A picked face, edge or vertex of a pattern's or mirror's copy stands for that pattern or mirror, as in SolidWorks: Edit
Feature, Rollback, Suppress and Delete are about it. Its name leads back to the original, which was taken before.

Pattern Deletion: Delete with copies picked asks whether those copies go or the whole pattern. A copy goes into the
pattern's Instances to Skip, where it can be brought back. A patterned plane, axis or point is such a copy too: taken out
by itself, it came back at the next rebuild.
Switch Mod/FreeWorks PatternCopyPicks (on)."""
import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtWidgets

_FW_SEEN = set()
_last = None            # (document, feature, element, shape, name of the copier): one click asks several times
NEAR = 24               # the copies looked at more closely: those whose middle is nearest to the pick


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def is_on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PatternCopyPicks", True)


def _lies_on(shape, kind, points):
    """Whether one of the points is on an element of that kind (Face, Edge or Vertex) of the shape."""
    probes = [(p, Part.Vertex(p)) for p in points]
    for e in {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind]:
        box = e.BoundBox
        box.enlarge(1e-4)
        if any(box.isInside(p) and e.distToShape(probe)[0] < 1e-4 for p, probe in probes):
            return True
    return False


def copier_of(obj, element):
    """The pattern or mirror whose copy a picked face, edge or vertex is on; None for the original's own and all others.
    It goes by the place: back to the first feature that has the element there."""
    global _last
    from . import contextbar, patterns
    kind = element.rstrip("0123456789")
    if not is_on() or kind not in ("Face", "Edge", "Vertex") or not contextbar._solid_feature(obj):
        return None
    try:
        if not any(patterns.is_copier(f) for f in _before(obj)):
            return None
        shape, asked = obj.Shape, (obj.Document.Name, obj.Name, element)
        if _last is None or _last[:3] != asked or not _last[3].isSame(shape):
            points, found = contextbar._samples(shape.getElement(element)), None
            for at in [f for f in _before(obj) if patterns.is_copier(f)] if points else ():
                base = at.BaseFeature           # only the copiers are asked: a part has many steps, and each answer takes time
                if not contextbar._solid_feature(base) or base.Shape.isNull() or not _lies_on(base.Shape, kind, points):
                    found = at if _lies_on(at.Shape, kind, points) else None        # None: a step after it made the element
                    break
            _last = asked + (shape, found.Name if found is not None else "")
        return obj.Document.getObject(_last[4]) if _last[4] else None
    except Exception as error:
        _fw_log("patterndelete.py:copier", error)
    return None


def _before(obj):
    """obj and the features before it, last first."""
    from . import contextbar
    seen = set()
    while contextbar._solid_feature(obj) and obj.Name not in seen:
        seen.add(obj.Name)
        yield obj
        obj = obj.BaseFeature


STOCK = {"PartDesign::LinearPattern": False, "PartDesign::PolarPattern": True}      # type: is it circular


def _own(feature):
    return "Skip" in feature.PropertiesList and bool(getattr(feature, "SWStyleKind", ""))


def takes(feature):
    """Whether single copies of this pattern can be skipped."""
    return _own(feature) or (feature.TypeId in STOCK and "SuppressedIndices" in feature.PropertiesList)


def copies(feature):
    """[((i, j), Placement)] of the copies the pattern has now, numbered as in Instances to Skip."""
    from . import patterns
    if _own(feature):
        return patterns.places(feature)
    from . import drawcopyplaces
    return [(tuple(int(n) for n in (name + ",1").split(",")[:2]), App.Placement(m))
            for name, m in drawcopyplaces._stock_places(feature).items()]


def _seeds(feature):
    from . import patterns
    base = feature.BaseFeature.Shape if feature.BaseFeature is not None else Part.Shape()
    if _own(feature):
        return [s for s, _cut in patterns._seeds(feature, base)] + list(patterns._bodies(feature, base) or ())
    return [s for s, _cut in patterns._seeds_in(feature)]


def copy_of(feature, element):
    """The number (i, j) of the copy that a face, edge or vertex made by this pattern is on; None when it can't be told."""
    from . import contextbar
    rows = copies(feature)
    seeds = [s for s in _seeds(feature) if not s.isNull()]
    if not rows or not seeds:
        return None
    points = [element.Point] if isinstance(element, Part.Vertex) else contextbar._samples(element)
    if not points:
        return None
    middle = sum((s.BoundBox.Center for s in seeds), App.Vector()) * (1.0 / len(seeds))
    skin = Part.Compound([f for s in seeds for f in s.Faces])           # (in a solid every point inside is at distance 0)
    back = [(key, move, (move.multVec(middle) - points[0]).Length) for key, move in rows]
    best = None
    for key, move, away in sorted(back, key=lambda row: row[2])[:NEAR]:
        there = move.inverse()
        off = max(skin.distToShape(Part.Vertex(there.multVec(p)))[0] for p in points)
        if best is None or off < best[0] - 1e-6:        # copies that overlap: the one whose middle is nearer
            best = off, key
    return best[1]


def _selected():
    """(object, last part of the name) of every pick; None with a pick in another file."""
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in [s for s in sel.SubElementNames if s] or [""]:
            obj = (sel.Object.getSubObjectList(sub) or [sel.Object])[-1]
            if obj.Document is not sel.Object.Document:
                return None
            out.append((obj, sub.split(".")[-1]))
    return out


def picked_datums():
    """{pattern: {copies}} when every pick, in the tree or the view, is a plane, axis or point that a pattern or mirror
    made, else {}. A mirror has no numbers: an empty set."""
    from . import refpattern
    out = {}
    for obj, _last in _selected() or ():
        maker = refpattern.pattern_of(obj)
        if maker is None:
            return {}
        keys = out.setdefault(maker, set())
        if takes(maker):
            seed = obj.Document.getObject(getattr(obj, refpattern.KEY).split("|")[0])
            keys.update([key for key, move in copies(maker) if obj.Placement.isSame(move.multiply(seed.Placement), 1e-6)][:1])
    return out


def picked():
    """{pattern: {copies}} when every pick is on a pattern's copy, else {}."""
    from . import fmtree
    if fmtree.history_row() or fmtree.highlighted_feature(Gui.Selection.getSelectionEx()):
        return {}               # a row of the tree is the whole pattern
    out = {}
    for obj, last in _selected() or ():
        if not last:
            return {}
        maker = copier_of(obj, last)
        if maker is None or not takes(maker):
            return {}
        key = copy_of(maker, obj.Shape.getElement(last))
        if key is None:
            return {}
        out.setdefault(maker, set()).add(key)
    return out


class PatternDeletion(QtWidgets.QDialog):
    CANCEL, COPIES, WHOLE = 0, 1, 2

    def __init__(self, rows, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.answer = self.CANCEL
        self.setWindowTitle("Pattern Deletion")
        self.setObjectName("SWPatternDeletion")
        row = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        self.copies = QtWidgets.QRadioButton("Delete pattern instances")
        self.copies.setObjectName("SWPatternDeletionInstances")
        self.copies.setToolTip("They go into Instances to Skip of the pattern, where they can be brought back")
        self.copies.setChecked(True)
        left.addWidget(self.copies)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SWPatternDeletionList")
        self.list.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.list.setMinimumWidth(240)
        for feature, keys in rows.items():
            for key in sorted(keys):
                self.list.addItem("%s (%d,%d)" % ((feature.Label,) + key))
        self.list.setMaximumHeight(max(3, min(self.list.count(), 8)) * (self.list.sizeHintForRow(0) + 1) + 6)
        left.addWidget(self.list)
        self.whole = QtWidgets.QRadioButton("Delete pattern features" if len(rows) > 1 else "Delete pattern feature")
        self.whole.setObjectName("SWPatternDeletionFeature")
        left.addWidget(self.whole)
        left.addStretch(1)
        row.addLayout(left)
        right = QtWidgets.QVBoxLayout()
        for name, text, act in (("OK", "OK", self._ok), ("Cancel", "Cancel", self.reject), ("Help", "&Help", self._help)):
            b = QtWidgets.QPushButton(text)
            b.setObjectName("SWPatternDeletion" + name)
            b.clicked.connect(act)
            b.setAutoDefault(name == "OK")
            b.setDefault(name == "OK")
            right.addWidget(b)
        right.addStretch(1)
        row.addLayout(right)
        self.copies.toggled.connect(self.list.setVisible)

    def _ok(self, *_):
        self.answer = self.COPIES if self.copies.isChecked() else self.WHOLE
        self.accept()

    def _help(self, *_):
        QtWidgets.QMessageBox.information(
            self, "Pattern Deletion",
            "Delete pattern instances takes the copies you picked out of the pattern. They are listed under Instances to Skip on "
            "the pattern's page, where you can bring them back.\n\nDelete pattern feature deletes the pattern with all its copies.")


def skip(rows):
    """Takes the copies out of their patterns, as one Undo step. The text of what went wrong, or None."""
    from . import editguard, patternpm, patterns
    for feature in rows:
        if editguard.why_not(feature):          # frozen: the copies would go later, at the first rebuild after Unfreeze
            return editguard.why_not(feature)
    doc = next(iter(rows)).Document
    doc.openTransaction("Delete Pattern Instances")
    done = False
    try:
        for feature, keys in rows.items():
            if _own(feature):
                feature.Skip = patterns.format_skip(patterns.parse_skip(feature.Skip or "") | keys)
            else:
                circular = STOCK[feature.TypeId]
                patternpm.write_native_skip(feature, patternpm.read_native_skip(feature, circular) | keys, circular)
        doc.recompute()
        bad = [f for f in rows if "Invalid" in f.State]
        if bad:
            return "%s cannot be rebuilt without %s." % (bad[0].Label, "these instances" if len(rows[bad[0]]) > 1 else "this instance")
        done = True
        return None
    finally:
        if done:
            doc.commitTransaction()
        else:
            doc.abortTransaction()
            doc.recompute()


def handle():
    """True when the picks were copies of patterns and the question was asked."""
    if not is_on() or Gui.ActiveDocument.getInEdit() is not None or Gui.Control.activeDialog():
        return False
    try:
        datums = picked_datums()
        rows = datums or picked()
        if not rows or any(not keys or len(keys) >= len(copies(f)) for f, keys in rows.items()):
            if datums:
                from . import confirmdelete
                return confirmdelete.delete_features(list(datums))
            return False                # nothing of the pattern would be left: the usual question about the feature
    except Exception as error:
        _fw_log("patterndelete.py:picked", error)
        return False
    dialog = PatternDeletion(rows)
    dialog.exec()
    if dialog.answer == PatternDeletion.CANCEL:
        return True
    if dialog.answer == PatternDeletion.WHOLE:
        from . import confirmdelete
        return confirmdelete.delete_features(list(rows))
    Gui.Selection.clearSelection()
    wrong = skip(rows)
    if wrong:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Pattern Deletion", wrong)
    return True
