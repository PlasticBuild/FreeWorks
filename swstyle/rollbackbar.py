# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' rollback bar in the FeatureManager tree.

SolidWorks draws a blue bar across the FeatureManager tree under the last feature. Drag it up
with the hand pointer and the part rolls back: the features under the bar turn grey and drop
out of the model, and a new feature goes in at the bar. A right-click on the bar offers Roll
Forward, Roll to Previous and Roll to End, and Rollback on a feature's pop-up toolbar puts the
bar just above that feature.

PartDesign has the same idea in a body's Tip: the body's shape is the Tip's, and a new feature
goes in right after the Tip. So the bar is drawn over FreeCAD's own tree, for each body open
in it, just above the first solid feature after the Tip, and moving the bar moves the Tip the
way FreeCAD's Set Tip does: the new Tip shown, the old one hidden and the part rebuilt, in one
Undo step. The bar can also move above the first feature. Features below the bar have
no selectable faces in the current solid. Not while a feature or a sketch is
being edited.

Grey text means rolled back, as in SolidWorks. FreeCAD greys the whole row of anything
hidden, and a body hides every feature but its Tip, so the features above the bar would look
rolled back too. So in a body the text of every row above the bar is drawn as usual and the
text under the bar grey, whatever is shown. Icons stay FreeCAD's: a hidden sketch or plane
keeps its grey icon (SolidWorks fades the icon of a hidden one too), only a feature's own icon
is drawn as usual above the bar (that a body shows one feature at a time is FreeCAD's own
business) and grey under it. Rows with an error, a rebuild due or suppressed keep FreeCAD's
look and marks. FreeCAD's own look comes back when the bar is turned off.

A click on the bar picks it (it is drawn darker); then Up and Down move it one feature at a time,
each a rebuild of its own (SolidWorks' arrow key navigation of the rollback bar). Escape or a click
anywhere else lets go of it.

A body opens in the tree the first time it shows up, as SolidWorks always lists a part's
features. Mod/FreeWorks RollbackBar false turns all of this off.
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

from . import paths, sketchstatus, treefolders
from .widgets import alive

Qt = QtCore.Qt

PARAM = "RollbackBar"
# our SolidWorks 2024 picture at 200 %: 5 px of #368EC4 over 1 px of #23129D, across the tree
LIGHT = QtGui.QColor(54, 142, 196)
DARK = QtGui.QColor(35, 18, 157)
LIGHT_PX, DARK_PX = 2.5, 0.5     # logical pixels
GRAB = 4                         # px from the bar's middle where the hand pointer takes it
TICK = 250                       # ms between looks at the tree and the bodies' Tips
BODY = "PartDesign::Body"
MENU = (("RollForward", "Roll Forward"), ("RollToPrevious", "Roll to Previous"), ("RollToEnd", "Roll to End"),
        ("DeleteBelow", "Delete Features Below Rollback"))   # SolidWorks 2025


TREE_ENTRIES = (("DocumentProperties", "Document Properties..."), ("TreeItems", "Hide/Show Tree Items..."),
                ("Collapse", "Collapse Items"), ("Customize", "Customize Menu"))
MENU_KIND = "rollback"


def _tree_entries_on():
    """Switch: Mod/FreeWorks RollbackMenuTreeEntries (default on). Off = only the roll entries."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("RollbackMenuTreeEntries", True)
    except Exception:
        return True


def _hidden_entries():
    try:
        from . import fmmenu
        return fmmenu.hidden_entries(MENU_KIND)
    except Exception:
        return set()


def _tree_entry(name, view):
    """The tree entries of the bar's menu run after the menu has closed (their dialogs are modal)."""
    def run():
        try:
            from . import fmmenu
            if name == "DocumentProperties":
                fmmenu._document_properties()
            elif name == "TreeItems":
                fmmenu.tree_items()
            elif name == "Collapse":
                fmmenu.collapse(view if view is not None and alive(view) else None)
            elif name == "Customize":
                rows = [(k, t) for k, t in MENU + TREE_ENTRIES if k != "Customize"]
                fmmenu._run_dialog(fmmenu.CustomizeDialog(MENU_KIND, rows), lambda box: box.apply())
        except Exception as error:
            _fw_log("rollbackbar.py:tree entry " + name, error)
    QtCore.QTimer.singleShot(0, run)


def _role(value):
    return getattr(value, "value", value)


LOOK_ROLES = {_role(Qt.ForegroundRole), _role(Qt.DecorationRole)}


def enabled():
    return paths.params().GetBool(PARAM, True)


# --------------------------------------------------------------------------- bodies and Tips
def arrow_keys():
    """Options > FeatureManager > Arrow key navigation (on, as in SolidWorks)."""
    try:
        from . import optionspages
        return optionspages.stored("Fixed", "Arrow key navigation", False)
    except Exception:
        return True


def _derived(obj, type_name):
    try:
        return obj.isDerivedFrom(type_name)
    except Exception:
        return False


def solid_features(body):
    """The body's solid features in order, as PartDesign's Body::isSolidFeature counts them:
    PartDesign features that are not datums and not the steps inside a MultiTransform."""
    group = list(body.Group)
    inner = set()
    for obj in group:
        if _derived(obj, "PartDesign::MultiTransform"):
            for step in getattr(obj, "Transformations", None) or []:
                inner.add(step.Name)
    return [obj for obj in group if _derived(obj, "PartDesign::Feature") and not _derived(obj, "Part::Datum")
            and not _derived(obj, "App::DatumElement") and obj.Name not in inner]


def body_of(obj):
    """The PartDesign body a feature is in, or None."""
    try:
        for parent in obj.InList:
            if parent.TypeId == BODY and parent.hasObject(obj):
                return parent
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:115", _fw_err)
    return None


def editing():
    """A feature dialog or a sketch is open: SolidWorks does not roll back then either."""
    try:
        if Gui.Control.activeDialog():
            return True
        doc = Gui.ActiveDocument
        return doc is not None and doc.getInEdit() is not None
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:128", _fw_err)
        return False


def tip_before(body, feature):
    """The Tip that puts the bar just above a solid feature: the solid feature before it. Above the
    first one: the object right before it in the body (its sketch), so the whole part rolls back as
    in SolidWorks and a new feature still goes in at the bar; None when there is nothing before it
    (a Tip of None would send a new feature to the end of the body), where the bar does not go."""
    solids = solid_features(body)
    names = [obj.Name for obj in solids]
    if feature.Name not in names:
        return None
    k = names.index(feature.Name)
    if k > 0:
        return solids[k - 1]
    # above the first feature: no Tip. A sketch as the Tip put the Body itself in error ("Linked
    # object is not a PartDesign feature", a red mark and a What's Wrong row SolidWorks never
    # shows); a new feature still goes in at the bar (_NewAboveFirst)
    return None


LAST_BOX = []        # the Delete Features Below Rollback question (checks answer it)


T_FROZEN = "The rollback bar cannot go above the Freeze bar: move the Freeze bar up first."


def above_freeze(body, tip):
    """True when the bar under tip (None: above the first feature) would roll back a frozen feature:
    SolidWorks stops the rollback bar at the Freeze bar."""
    try:
        from . import freezebar
        if not freezebar.enabled():
            return False
        group = [o for o in body.Group]
        names = [o.Name for o in group]
        start = names.index(tip.Name) + 1 if tip is not None and tip.Name in names else 0
        return any(freezebar.frozen(o) for o in group[start:])
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:above_freeze", _fw_err)
        return False


def rolled_back(body):
    """True when a solid feature is under the bar (after the body's Tip)."""
    solids = solid_features(body)
    tip = body.Tip
    if tip is None:
        return bool(solids)
    names = [o.Name for o in solids]
    return tip.Name in names and names.index(tip.Name) < len(names) - 1


HIDDEN = "SWRolledBackHidden"      # the body's items the bar hid (shown again when they come above it)


def hide_below(body):
    """SolidWorks hides everything under the rollback bar (sketches, planes and features alike) and
    shows it again on roll forward. FreeCAD's Tip only decides the body's shape: a sketch under the
    bar stayed on screen (owner 11-22). The items hidden here are kept on the body, so a part saved
    rolled back still shows them again when it is rolled forward after reopening."""
    try:
        below = {o.Name for o in Rolls.below(body)}
        tip = body.Tip
        if HIDDEN not in body.PropertiesList:
            body.addProperty("App::PropertyStringList", HIDDEN, "Rollback",
                             "Items hidden because they are under the rollback bar")
            body.setPropertyStatus(HIDDEN, ["Hidden", "NoRecompute"])
        hidden = list(getattr(body, HIDDEN) or [])
        keep = []
        for obj in body.Group:
            if obj.TypeId == "App::Origin" or (tip is not None and obj.Name == tip.Name):
                continue
            if obj.Name in below:
                if obj.Name in hidden:
                    keep.append(obj.Name)
                elif obj.Visibility:
                    obj.Visibility = False
                    keep.append(obj.Name)
            elif obj.Name in hidden:
                obj.Visibility = True
        if keep != hidden:
            setattr(body, HIDDEN, keep)
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:hide_below", _fw_err)


def _say(text):
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 5000)
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:say", _fw_err)


class Rolls:
    """Moves Tips and remembers each body's last position, for Roll to Previous."""

    def __init__(self):
        self.previous = {}       # (document name, body name) -> name of the Tip before the last move, "" for none
        self.count = 0           # moves, for checks
        self.after = []          # called with the body after each move (the bar redraws at once)
        self.errors = set()      # bodies Stop and Repair rolled back (stoprepair.py): the bar's tooltip says so

    @staticmethod
    def key(body):
        return (body.Document.Name, body.Name)

    def roll(self, body, tip, label="Rollback"):
        """Makes tip the body's Tip as FreeCAD's Set Tip does: shown, the old Tip hidden and the
        part rebuilt, in one Undo step (so Undo also puts the body's shape back)."""
        old = body.Tip
        if tip is old or (tip is not None and old is not None and tip.Name == old.Name):
            return False
        if above_freeze(body, tip):
            _say(T_FROZEN)
            return False
        doc = body.Document
        was = set(self.below(body))
        doc.openTransaction(label)
        try:
            body.Tip = tip
            if tip is not None:
                tip.Visibility = True
            if old is not None:
                old.Visibility = False
            hide_below(body)
            for obj in was.symmetric_difference(self.below(body)):
                if getattr(obj, "FwTaken", ()):
                    from . import surfacefeatures
                    surfacefeatures.switched(obj)       # a Thicken's surface is a surface body again before it
            doc.recompute()
        except Exception as error:
            doc.abortTransaction()
            App.Console.PrintError("FreeCAD: rollback: %s\n" % error)
            return False
        doc.commitTransaction()
        # A face pick left on a hidden step draws a phantom cut on the
        # restored stock. Drop only picks invalidated by this move.
        try:
            selected = Gui.Selection.getSelection(doc.Name)
            if selected:
                below = set(self.below(body))
                for obj in selected:
                    if obj in below or (obj == old and not obj.Visibility):
                        Gui.Selection.removeSelection(obj)
                Gui.Selection.clearPreselection()
        except Exception as error:
            _fw_log("rollbackbar.py:stale pick", error)
        self.previous[self.key(body)] = old.Name if old is not None else ""
        self.errors.discard(self.key(body))
        self.count += 1
        for call in list(self.after):
            try:
                call(body)
            except Exception as _fw_err:
                _fw_log("rollbackbar.py:191", _fw_err)
        return True

    def back_to(self, feature):
        """Rollback on a feature: the bar just above it."""
        body = body_of(feature)
        if body is None or feature.Name not in [obj.Name for obj in solid_features(body)]:
            return False
        before = tip_before(body, feature)
        if before is None:          # nothing above the first feature: no Tip, new features go in on top
            _watch_new()
        return self.roll(body, before)

    def forward(self, body):
        solids = solid_features(body)
        names = [obj.Name for obj in solids]
        tip = body.Tip
        k = names.index(tip.Name) + 1 if tip is not None and tip.Name in names else 0
        return k < len(solids) and self.roll(body, solids[k], "Roll Forward")

    def to_end(self, body):
        solids = solid_features(body)
        return bool(solids) and self.roll(body, solids[-1], "Roll to End")

    def previous_tip(self, body):
        name = self.previous.get(self.key(body))
        if name is None:
            return False, None   # never moved
        if name == "":
            return body.Tip is not None, None     # it was above the first feature
        obj = body.Document.getObject(name)
        tip = body.Tip
        if obj is None or not body.hasObject(obj) or (tip is not None and tip.Name == obj.Name):
            return False, None
        if above_freeze(body, obj):
            return False, None      # behind the Freeze bar now: no Roll to Previous that would refuse
        return True, obj

    def to_previous(self, body):
        ok, tip = self.previous_tip(body)
        return ok and self.roll(body, tip, "Roll to Previous")

    def can(self, body):
        """Which of the bar's menu entries apply."""
        solids = solid_features(body)
        at_end = not solids or body.Tip is solids[-1] or (body.Tip is not None and body.Tip.Name == solids[-1].Name)
        return {"RollForward": not at_end, "RollToEnd": not at_end, "RollToPrevious": self.previous_tip(body)[0],
                "DeleteBelow": bool(self.below(body))}

    @staticmethod
    def below(body):
        """The body's items under the bar (after its Tip): features, their sketches and planes. None
        while the bar is at the end: a new sketch not used yet sits after the Tip in FreeCAD."""
        group = list(body.Group)
        tip = body.Tip
        if not rolled_back(body):
            return []
        if tip is None:
            return [o for o in group if o.TypeId != "App::Origin"]
        names = [o.Name for o in group]
        if tip.Name not in names:
            return []
        return group[names.index(tip.Name) + 1:]

    def delete_below(self, body, ask=True):
        """SolidWorks 2025: deletes every feature under the rollback bar, as one Undo step. The bar
        stays where it is, now at the end."""
        items = self.below(body)
        if not items:
            return False
        if ask and App.GuiUp:
            box = QtWidgets.QMessageBox(Gui.getMainWindow())
            box.setObjectName("SWDeleteBelowRollback")
            box.setWindowTitle("Delete Features Below Rollback")
            box.setIcon(QtWidgets.QMessageBox.Warning)
            box.setText("Delete the %d item%s below the rollback bar?" % (len(items), "" if len(items) == 1 else "s"))
            box.setDetailedText("\n".join(o.Label for o in items))
            box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
            box.setDefaultButton(QtWidgets.QMessageBox.No)
            LAST_BOX[:] = [box]
            if box.exec() != QtWidgets.QMessageBox.Yes:
                return False
        doc = body.Document
        tip = body.Tip
        doc.openTransaction("Delete Features Below Rollback")
        try:
            from . import confirmdelete
            confirmdelete.remove(items)
            body.Tip = tip if tip is not None and doc.getObject(tip.Name) is not None else body.Tip
            doc.recompute()
        except Exception as error:
            doc.abortTransaction()
            App.Console.PrintError("FreeCAD: delete below rollback: %s\n" % error)
            return False
        doc.commitTransaction()
        self.previous.pop(self.key(body), None)
        self.count += 1
        for call in list(self.after):
            try:
                call(body)
            except Exception as _fw_err:
                _fw_log("rollbackbar.py:287", _fw_err)
        return True


ROLLS = Rolls()


class _NewAboveFirst:
    """Rolled back above a first feature that has nothing before it the body has no Tip, and FreeCAD
    would add a new feature at the end, under the rolled back ones. SolidWorks puts it at the bar:
    the new object moves to the top of the body's history."""

    def slotCreatedObject(self, obj):
        doc = obj.Document
        empty = [b.Name for b in doc.findObjects("PartDesign::Body") if b.TypeId == "PartDesign::Body" and b.Tip is None
                 and ROLLS.previous.get(ROLLS.key(b)) is not None]
        if empty:           # FreeCAD makes a new solid feature the Tip before this runs again
            QtCore.QTimer.singleShot(0, lambda name=obj.Name, d=doc.Name: _to_top(d, name, empty))


def _to_top(doc_name, name, empty=()):
    try:
        doc = App.getDocument(doc_name)
        obj = doc.getObject(name)
        body = body_of(obj) if obj is not None else None
        if body is None or body.Name not in empty or (body.Tip is not None and body.Tip.Name != obj.Name):
            return
        group = list(body.Group)
        solids = [o for o in solid_features(body) if o.Name != obj.Name]
        if not solids or group[-1].Name != obj.Name:
            return
        names = [o.Name for o in group]
        top = names.index(solids[0].Name)
        profile = getattr(solids[0], "Profile", None)
        if profile and profile[0] is not None and profile[0].Name in names:
            top = min(top, names.index(profile[0].Name))   # the first feature keeps its sketch
            sketch = getattr(profile[0], "Sketch", None)   # through its Selected Contours object
            if sketch is not None and getattr(sketch, "Name", None) in names:
                top = min(top, names.index(sketch.Name))
        group.pop()
        group.insert(top, obj)
        body.Group = group
        if _is_solid(obj):
            body.Tip = obj
    except Exception as error:
        App.Console.PrintLog("FreeCAD rollback: %s\n" % error)


_WATCH = []


def _watch_new():
    if not _WATCH:
        _WATCH.append(_NewAboveFirst())
        App.addDocumentObserver(_WATCH[0])


def can_roll_back(feature):
    """Rollback for a feature picked in the tree: any solid feature of the body, the first one too
    (SolidWorks rolls back above the first feature: only the origin and planes stay)."""
    if not enabled() or editing():
        return False
    body = body_of(feature)
    if body is None or body.Tip is None:
        return False
    solids = solid_features(body)
    names = [obj.Name for obj in solids]
    if feature.Name not in names:
        return False
    before = tip_before(body, feature)
    if above_freeze(body, before):
        return False                # frozen: the rollback bar stops at the Freeze bar (SolidWorks)
    return before is None or before.Name != body.Tip.Name


def roll_back_to(feature):
    return ROLLS.back_to(feature)


def step_back_feature():
    """Rollback with nothing picked: the feature the bar is under now (the body's Tip), so the bar
    goes up one feature, as one drag step of SolidWorks' bar. None when the bar is at the top."""
    if Gui.Selection.getSelection():
        return None
    body = None
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:370", _fw_err)
    if body is None and App.ActiveDocument is not None:
        bodies = [o for o in App.ActiveDocument.Objects if o.TypeId == "PartDesign::Body"]
        body = bodies[0] if len(bodies) == 1 else None
    tip = getattr(body, "Tip", None)
    return tip if tip is not None and can_roll_back(tip) else None


def mark_error_roll(body):
    """The bar of this body was rolled back to a feature with an error (Stop and Repair)."""
    if body is not None:
        ROLLS.errors.add(Rolls.key(body))


def bar_tip(body):
    """The bar's tooltip: SolidWorks explains it only after Stop and Repair rolled the part back."""
    if body is not None and Rolls.key(body) in ROLLS.errors:
        from .stoprepair import ROLLBACK_TIP
        return ROLLBACK_TIP
    return ""


# --------------------------------------------------------------------------- the tree
class Layout:
    """One body as the tree shows it: where its bar goes and where it may be dropped."""
    __slots__ = ("doc", "body", "bar_y", "end_y", "gaps")

    def __init__(self, doc, body, bar_y, end_y, gaps):
        self.doc, self.body = doc, body
        self.bar_y = bar_y       # viewport y of the bar's top edge
        self.end_y = end_y       # just below the body's last row
        self.gaps = gaps         # [(y, Tip)] where the bar may go

    def key(self):
        return (self.doc.Name, self.body.Name)


def _shown(tree, index):
    rect = tree.visualRect(index)
    return rect if rect.isValid() and rect.height() > 0 else None


def _bottom(tree, index):
    """Bottom of a row and of whatever is open under it."""
    rect = _shown(tree, index)
    bottom = rect.bottom() if rect is not None else -1
    if tree.isExpanded(index):
        model = tree.model()
        for row in range(model.rowCount(index) - 1, -1, -1):
            child = model.index(row, 0, index)
            if _shown(tree, child) is not None:
                return max(bottom, _bottom(tree, child))
    return bottom


def _recomputing():
    """A document is being rebuilt."""
    try:
        from . import asmgen
        if asmgen._busy:
            return True
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:432", _fw_err)
    try:
        # FreeCAD 1.1 documents have no State: their Recomputing flag says it
        return any(getattr(doc, "Recomputing", False) for doc in App.listDocuments().values())
    except Exception:
        return False


def body_rows(tree, every=False):
    """(document, body, model index) for each body row in the tree whose document is open; with
    every, also the ones inside folded rows. The SolidWorks-ordered tree (fmtree) knows its own."""
    own = getattr(tree, "fm_body_rows", None)
    if own is not None:
        return own(every)
    model = tree.model()
    docs = {}
    for doc in App.listDocuments().values():
        docs.setdefault(doc.Label, doc)
    out = []

    def walk(parent, doc, bodies, depth):
        for row in range(model.rowCount(parent)):
            index = model.index(row, 0, parent)
            body = bodies.get(index.data(Qt.DisplayRole))
            if body is not None:
                out.append((doc, body, index))
            elif depth < 8 and (every or tree.isExpanded(index)):
                walk(index, doc, bodies, depth + 1)

    for row in range(model.rowCount()):
        index = model.index(row, 0)
        doc = docs.get(index.data(Qt.DisplayRole))
        if doc is None or not (every or tree.isExpanded(index)):
            continue
        bodies = {obj.Label: obj for obj in doc.Objects if obj.TypeId == BODY}
        if bodies:
            walk(index, doc, bodies, 0)
    return out


def _by_label(body):
    """The body's objects (its features, its Origin and the Origin's planes) by label, the tree
    showing labels; the same label twice is taken in order."""
    objs = list(body.Group)
    origin = getattr(body, "Origin", None)
    if origin is not None:
        objs.append(origin)
        objs.extend(getattr(origin, "OriginFeatures", None) or [])
    out = {}
    for obj in objs:
        out.setdefault(obj.Label, []).append(obj)
    return out


def _same(by_label, text):
    """The objects a row's text names: the text as it is, else without the sketch state the style
    puts first ("(-) Sketch1")."""
    return by_label.get(text or "") or by_label.get(sketchstatus.label_of(text))


def _named(names, text):
    return names.get(text) if text in names else names.get(sketchstatus.label_of(text))


def body_children(tree, body, index):
    """(model index, object or None, rolled back) for each row right under a body's row, in
    order. Rolled back: from the first solid feature after the Tip on."""
    model = tree.model()
    by_label = _by_label(body)
    solid = {obj.Name for obj in solid_features(body)}
    order = {obj.Name: k for k, obj in enumerate(body.Group)}
    tip = body.Tip
    tip_at = order.get(tip.Name, -1) if tip is not None else -1
    rolled = rolled_back(body)
    out, back = [], False
    folder_labels = {f.Label: f for f in treefolders.folders(body.Document)}
    rows = []                    # (model index, the folder row it sits in or None)
    for row in range(model.rowCount(index)):
        child = model.index(row, 0, index)
        rows.append((child, None))
        text = child.data(Qt.DisplayRole)
        if text in folder_labels:
            # a SolidWorks folder: the bar also goes between the features inside it
            rows.extend((model.index(k, 0, child), child) for k in range(model.rowCount(child)))
    objs = []
    for child, _in in rows:
        text = child.data(Qt.DisplayRole)
        same = _same(by_label, text)
        objs.append(same.pop(0) if same else folder_labels.get(text))
    for k, (child, _in) in enumerate(rows):
        obj = objs[k]
        if obj is not None and order.get(obj.Name, -1) > tip_at and obj.TypeId != "App::Origin" \
                and (obj.Name in solid or (_in is None and rolled)):
            back = True         # any item after the Tip (a sketch or plane under the bar too)
        elif not back and obj is not None and treefolders.is_folder(obj):
            # a folder whose features are all rolled back is rolled back too: SolidWorks greys it and
            # the bar goes above it, right after the last live feature
            inside = [objs[j] for j in range(k + 1, len(rows)) if rows[j][1] == child
                      and objs[j] is not None and objs[j].Name in solid]
            if inside and all(order.get(o.Name, -1) > tip_at for o in inside):
                back = True
        out.append((child, obj, back))
    return out


def folder_back(folder):
    """A folder of a body whose features are all rolled back: SolidWorks greys its row too."""
    try:
        if not enabled():
            return False
        inside = treefolders.items(folder)
        body = body_of(inside[0]) if inside else None
        if body is None or body.Tip is None:
            return False
        solid = {obj.Name for obj in solid_features(body)}
        order = {obj.Name: k for k, obj in enumerate(body.Group)}
        tip_at = order.get(body.Tip.Name, -1)
        inside = [o for o in inside if o.Name in solid]
        return bool(inside) and all(order.get(o.Name, -1) > tip_at for o in inside)
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:folder-back", _fw_err)
        return False


def folders_to_open(tree, body, index):
    """The folded folders of the body the bar has to go into: a live feature and a rolled-back one
    in the same folder (SolidWorks opens it, the bar then sits between them)."""
    out, seen = [], {}
    for child, obj, back in body_children(tree, body, index):
        parent = child.parent()
        if parent != index:
            seen.setdefault((parent.row(), parent.internalId()), [parent, set()])[1].add(back)
    for parent, backs in seen.values():
        if backs == {True, False} and not tree.isExpanded(parent):
            out.append(parent)
    return out


def layout(tree, doc, body, index):
    """Where the body's bar goes, or None while the body is folded or out of sight."""
    if not tree.isExpanded(index) or _shown(tree, index) is None:
        return None
    solids = solid_features(body)
    solid_names = [obj.Name for obj in solids]
    rows = []                    # (object or None, rolled back, top, bottom with what is open under it)
    for child, obj, back in body_children(tree, body, index):
        rect = _shown(tree, child)
        if rect is not None:
            rows.append((obj, back, rect.top(), _bottom(tree, child)))
    mine = [row for row in rows if row[0] is not None] or rows    # not rows after the body's (fmtree)
    end_y = (mine[-1][3] if mine else _shown(tree, index).bottom()) + 1
    if rows and not any(row[1] for row in rows) and rows[-1][0] is None:
        end_y = max(end_y, rows[-1][3] + 1)         # surfaceorder-1127: surface features sit in the tree too; the bar at the end goes below them
    bar_y = next((top for obj, back, top, bottom in rows if back), end_y)
    gaps, first = [], True
    order = {o.Name: k for k, o in enumerate(body.Group)}
    for obj, back, top, bottom in rows:
        if obj is not None and treefolders.is_folder(obj):
            inside = [o for o in treefolders.items(obj) if o.Name in solid_names]
            if inside:
                # above a folder: the Tip is the feature before its first one
                k = min(solid_names.index(o.Name) for o in inside)
                gaps.append((top, solids[k - 1] if k > 0 else None))
                first = False
            continue
        if obj is None:
            continue
        if obj.Name not in solid_names:
            # a sketch or plane row of its own: the bar may go above it too (SolidWorks), the Tip is
            # the last solid feature before it
            k = order.get(obj.Name)
            if k is not None and obj.TypeId != "App::Origin":
                before = [o for o in solids if order[o.Name] < k]
                gaps.append((top, before[-1] if before else None))
            continue
        if first:
            gaps.append((top, None))        # above the first feature: SolidWorks lets the bar go there
        else:
            gaps.append((top, solids[solid_names.index(obj.Name) - 1]))
        first = False
    gaps.append((end_y, solids[-1] if solids else None))
    return Layout(doc, body, bar_y, end_y, gaps)


def layouts(tree):
    """The bars of the tree's bodies (paint and tick ask in the same pass: kept until the event
    loop runs, keyed on what moves them)."""
    from . import tickcache
    try:
        first = tree.model().index(0, 0)
        anchor = tree.visualRect(first).top() if first.isValid() else 0
        # rows a filter hid (setHidden on the items: no model signal) move the bar too
        key = ("rollback layouts", id(tree), _MOVES.get(id(tree), 0), tree.viewport().width(),
               tuple((d.Name, b.Name, getattr(b.Tip, "Name", None), len(b.Group), _hidden_rows(tree, i))
                     for d, b, i in body_rows(tree)))
    except Exception:
        return _layouts(tree)
    # scrolling only shifts the rows: a layout is moved, not made again, until the tree's rows
    # change (expand, collapse, rows added, moved or removed, a reset)
    held = _HELD.get(id(tree))
    if held is not None and held[0] == key:
        was, lays = held[1], held[2]
    else:
        was, lays = tickcache.get(key, lambda: (anchor, _layouts(tree)))
        _watch_rows(tree)
        _HELD[id(tree)] = (key, was, lays)
    if was == anchor:
        return lays
    d = anchor - was
    return [Layout(l.doc, l.body, l.bar_y + d, l.end_y + d, [(y + d, f) for y, f in l.gaps]) for l in lays]


def _hidden_rows(tree, index):
    """Which rows under a body row are hidden now (the tree filter hides rows without telling the model)."""
    model = tree.model()
    return tuple(r for r in range(model.rowCount(index)) if tree.isRowHidden(r, index))


_HELD = {}          # id(tree) -> (key, anchor y, layouts)
_WATCHED = {}
_MOVES = {}         # id(tree) -> how often its rows moved: a layout made before that is never taken again


def _forget_layouts(tree_id):
    _HELD.pop(tree_id, None)
    _MOVES[tree_id] = _MOVES.get(tree_id, 0) + 1


def _watch_rows(tree):
    """Drops the held layout whenever the tree's rows move."""
    model = tree.model()
    tid = id(tree)
    if _WATCHED.get(tid) is model:
        return
    _WATCHED[tid] = model
    drop = lambda *a, t=tid: _forget_layouts(t)
    for sig in (tree.expanded, tree.collapsed, model.rowsInserted, model.rowsRemoved, model.rowsMoved,
                model.layoutChanged, model.modelReset):
        try:
            sig.connect(drop)
        except Exception as _fw_err:
            _fw_log("rollbackbar.py:606", _fw_err)
    try:
        tree.destroyed.connect(lambda *a, t=tid: (_HELD.pop(t, None), _WATCHED.pop(t, None), _MOVES.pop(t, None)))
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:610", _fw_err)


def _layouts(tree):
    out = []
    for doc, body, index in body_rows(tree):
        try:
            lay = layout(tree, doc, body, index)
        except Exception:
            lay = None
        if lay is not None:
            out.append(lay)
    return out


def _descendants(model, index, depth=0):
    for row in range(model.rowCount(index)):
        child = model.index(row, 0, index)
        yield child
        if depth < 6:
            yield from _descendants(model, child, depth + 1)


def _plain(obj):
    """No error, no rebuild due and not suppressed: FreeCAD's row then has no marks on its icon."""
    try:
        if obj.ViewObject is None or not obj.isValid() or getattr(obj, "Suppressed", False):
            return False
        state = obj.State
        return "Touched" not in state and "Invalid" not in state and "Error" not in state
    except Exception:
        return False


def _is_solid(obj):
    return (_derived(obj, "PartDesign::Feature") and not _derived(obj, "Part::Datum")
            and not _derived(obj, "App::DatumElement"))


def _object(key):
    doc = App.listDocuments().get(key[0]) if key else None
    return doc.getObject(key[1]) if doc is not None else None


def _fg(index):
    value = index.data(Qt.ForegroundRole)
    if isinstance(value, QtGui.QBrush):
        return value.color()
    return value if isinstance(value, QtGui.QColor) else None


_MARKS = {}


def _mark(name, dpr):
    """One of FreeCAD's small marks on a tree icon, 10 px as FreeCAD draws them."""
    key = (name, dpr)
    if key not in _MARKS and name == "overlay_recompute":
        try:
            from . import treerebuild       # treerebuild-050: SolidWorks' rebuild symbol (off by default)
            own = treerebuild.mark_pixmap(dpr)
            if own is not None:
                _MARKS[key] = own
        except Exception as _fw_err:
            _fw_log("rollbackbar.py:treerebuild", _fw_err)
    if key not in _MARKS:
        pixmap = None
        try:
            from PySide6.QtSvg import QSvgRenderer
            renderer = QSvgRenderer(":/icons/%s.svg" % name)
            if renderer.isValid():
                pixmap = QtGui.QPixmap(QtCore.QSize(10, 10) * dpr)
                pixmap.setDevicePixelRatio(dpr)
                pixmap.fill(Qt.transparent)
                painter = QtGui.QPainter(pixmap)
                renderer.render(painter, QtCore.QRectF(0, 0, 10, 10))
                painter.end()
        except Exception:
            pixmap = None
        if pixmap is None:
            try:
                pixmap = Gui.getIcon(name).pixmap(10, 10)
            except Exception:
                pixmap = QtGui.QPixmap()
        _MARKS[key] = pixmap
    return _MARKS[key]


def _marks(obj, body):
    """The marks FreeCAD draws in colour on top of a greyed icon (Tree.cpp): a sketch's 'not fully
    constrained'. Not the Tip's green arrow: SolidWorks puts no mark on the last feature, the
    rollback bar alone shows where the model ends."""
    out = []
    if obj.TypeId == "Sketcher::SketchObject" and not getattr(obj, "FullyConstrained", True):
        out.append("Sketcher_NotFullyConstrained")
    return out


def _is_tip(obj, body):
    tip = getattr(body, "Tip", None)
    return tip is not None and obj is not None and tip.Name == obj.Name


def _status_mark(obj):
    """The mark FreeCAD puts at the top right of a row's icon for its state (Tree.cpp testStatus):
    an error, or a rebuild due. None for a feature that is up to date."""
    try:
        state = obj.State
        if "Invalid" in state or "Error" in state or not obj.isValid():
            return "overlay_error"
        if "Touched" in state or getattr(obj, "MustExecute", False):
            return "overlay_recompute"
    except Exception as _fw_err:
        _fw_log("rollbackbar.py:712", _fw_err)
    return None


def row_icon(tree, obj, body, grey, quiet=False):
    """The icon FreeCAD gives a row of the object, shown (grey False) or hidden (grey True), with
    the same pixmap for the Disabled mode: FreeCAD paints a hidden object's row disabled. With
    FreeCAD's own marks: an error or a rebuild due at the top right, the Tip's and a sketch's at
    the bottom right. So a row keeps the same picture in every state, and only the marks change."""
    size = tree.iconSize()
    side = size.width() if size.isValid() and size.width() > 0 else \
        tree.style().pixelMetric(QtWidgets.QStyle.PM_SmallIconSize)
    source = obj.ViewObject.Icon
    if source is None or source.isNull():
        return None
    dpr = tree.devicePixelRatioF()
    marks = [_mark(name, dpr) for name in _marks(obj, body)]
    status = _status_mark(obj)
    if quiet and status == "overlay_recompute":
        # asmpkg347: SolidWorks puts no rebuild mark on a feature under the rollback bar or suppressed.
        # The rollback hold (rollbackhold) leaves those touched on purpose: they rebuild when the bar moves down.
        status = None
    status = _mark(status, dpr) if status else None
    mode = QtGui.QIcon.Disabled if grey else QtGui.QIcon.Normal
    icon = QtGui.QIcon()
    for state in (QtGui.QIcon.Off, QtGui.QIcon.On):
        pixmap = source.pixmap(side, side, mode, state)
        if pixmap.isNull():
            continue
        if marks or status is not None:
            painter = QtGui.QPainter(pixmap)
            if status is not None and not status.isNull():
                painter.drawPixmap(side - 10, 0, 10, 10, status)              # top right, as FreeCAD puts it
            for mark in marks:
                if not mark.isNull():
                    painter.drawPixmap(side - 10, side - 10, 10, 10, mark)    # bottom right, as FreeCAD puts them
            painter.end()
        icon.addPixmap(pixmap, QtGui.QIcon.Normal, state)
        icon.addPixmap(pixmap, QtGui.QIcon.Disabled, state)
    return icon


def _icon_key(index):
    """What tells one icon of a row from another (FreeCAD's rewritten one from the one set here)."""
    try:
        value = index.data(Qt.DecorationRole)
        return value.cacheKey() if isinstance(value, (QtGui.QIcon, QtGui.QPixmap)) else None
    except Exception:
        return None


def _usable(obj):
    try:
        return obj.ViewObject is not None
    except Exception:
        return False


class Overlay(QtWidgets.QWidget):
    """Paints the bars over the tree's viewport. A sibling of the viewport, not a child: the tree
    scrolls its viewport's children along with the rows."""

    def __init__(self, owner, tree):
        super().__init__(tree)
        self.owner = owner
        self.tree = tree
        self.setObjectName("SWRollbackBar")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.NoFocus)
        self.place()
        self.show()
        self.raise_()

    def place(self):
        viewport = self.tree.viewport()
        if self.geometry() != viewport.geometry():
            self.setGeometry(viewport.geometry())
        self.raise_()

    def paintEvent(self, event):
        try:
            shown = self.owner.shown(self.tree)
        except Exception:
            return
        if not shown:
            return
        painter = QtGui.QPainter(self)
        dpr = self.devicePixelRatioF()
        light = max(2, round(LIGHT_PX * dpr)) / dpr
        dark = max(1, round(DARK_PX * dpr)) / dpr
        width = self.width()
        picked = set(self.owner.picked_ys(self.tree))
        for bar_y in shown:
            if bar_y in picked:
                # the picked bar: dark all through, with a dotted edge as a picked row has
                painter.fillRect(QtCore.QRectF(0, bar_y - 0.5, width, light + dark + 1), DARK)
                pen = QtGui.QPen(LIGHT, 1, Qt.DotLine)
                painter.setPen(pen)
                painter.drawRect(QtCore.QRectF(0.5, bar_y - 1.5, width - 1, light + dark + 3))
                continue
            painter.fillRect(QtCore.QRectF(0, bar_y, width, light), LIGHT)
            painter.fillRect(QtCore.QRectF(0, bar_y + light, width, dark), DARK)
        painter.end()


class RollbackBar(QtCore.QObject):
    """The bars on FreeCAD's tree in the left pane, wherever that tree is shown (also while the
    flyout feature tree has it)."""

    def __init__(self, shell):
        super().__init__(shell.window)
        self.shell = shell
        self.tree = None
        self.overlay = None
        self.drag = None             # (body key, gaps, preview (y, Tip)) while the bar is dragged
        self.menu = None             # the bar's right-click menu while it is up
        self._menu_body = None
        self._right = None           # body key of a right-press on a bar
        self.picked = None           # body key of the bar a click picked (Up / Down move it)
        self._cursor = False         # the hand pointer is set on the viewport
        self._sig = None
        self._opened = []            # persistent indexes of bodies already opened (or seen open)
        self._changed = {}           # row (internal id) -> (document name, object name) whose look this set
        self._applying = False
        self._looks_due = False
        self.drags = 0               # for checks
        ROLLS.after.append(self._rolled)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(TICK)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.tick()

    # ------------------------------------------------------------ the tree
    def _find_tree(self):
        """The tree the bars go on: the SolidWorks-ordered one (fmtree) over FreeCAD's tree when it
        is up, else FreeCAD's."""
        pane = getattr(self.shell, "left_pane", None)
        tree = pane.tree_widget() if pane is not None and alive(pane) else None
        if tree is None and self.tree is not None and alive(self.tree):
            tree = self.source
        manager = getattr(self.shell, "feature_manager", None)
        view = getattr(manager, "view", None)
        if tree is not None and view is not None and alive(view) and view.tree is tree:
            return view
        return tree

    @property
    def source(self):
        """FreeCAD's tree, whose rows get the grey looks (the ordered tree shows them from there)."""
        return getattr(self.tree, "tree", self.tree)

    def _signals(self, tree):
        model = getattr(tree, "tree", tree).model()
        return ((tree.verticalScrollBar().valueChanged, self._repaint), (tree.expanded, self._repaint),
                (tree.collapsed, self._repaint), (model.dataChanged, self._data_changed),
                (model.rowsInserted, self._rows_inserted))

    def attach(self, tree):
        if tree is self.tree and self.overlay is not None and alive(self.overlay):
            self.overlay.place()
            return
        self.detach()
        self.tree = tree
        self.overlay = Overlay(self, tree)
        tree.installEventFilter(self)
        tree.viewport().installEventFilter(self)
        for signal, slot in self._signals(tree):
            signal.connect(slot)

    def detach(self):
        tree, overlay = self.tree, self.overlay
        self.drag = None
        self._close_menu()
        if tree is not None and alive(tree):
            self._set_cursor(tree.viewport(), False)
            tree.removeEventFilter(self)
            tree.viewport().removeEventFilter(self)
            for signal, slot in self._signals(tree):
                try:
                    signal.disconnect(slot)
                except Exception as _fw_err:
                    _fw_log("rollbackbar.py:892", _fw_err)
        self._restore_looks()
        self.tree = self.overlay = None
        if overlay is not None and alive(overlay):
            overlay.hide()
            overlay.setParent(None)
            overlay.deleteLater()
        self._sig = None

    def _repaint(self, *args):
        if self.overlay is not None and alive(self.overlay):
            self.overlay.update()

    def tick(self):
        if not enabled():
            self.detach()
            return
        try:
            from . import docgen
            if docgen.interacting():
                return          # not during a drag or a zoom in the view: the next tick catches up
        except Exception as _fw_err:
            _fw_log("rollbackbar.py:interacting", _fw_err)
        if _recomputing():
            self._looks_last = None      # one full pass when the rebuild ends
            return
        tree = self._find_tree()
        if tree is None or not alive(tree):
            self.detach()
            return
        self.attach(tree)
        try:
            self._open_new_bodies(tree)
            if self.source is not tree:
                self._open_new_bodies(self.source)    # FreeCAD's tree under the ordered one too (the flyout lends it)
            looks = self._looks_sig()
            self._looks_ticks = getattr(self, "_looks_ticks", 0) + 1
            # The rows' data and row signals already ask for the looks (_looks_soon); the tick only
            # catches what they miss, so it walks every row when the bodies changed, else every 8th
            # tick (27 ms a tick on a 200-feature part, about 4 a second, were the idle cost).
            if looks != getattr(self, "_looks_last", None) or self._looks_ticks >= 8:
                self._looks_last = looks
                self._looks_ticks = 0
                self.apply_looks()
            sig = tuple((lay.key(), lay.bar_y, lay.end_y) for lay in layouts(tree))
        except Exception:
            sig = None
        sig = (sig, tree.viewport().size().width(), tree.verticalScrollBar().value())
        if sig != self._sig:
            self._sig = sig
            self._repaint()

    @staticmethod
    def _looks_sig():
        """What the grey-under-the-bar looks hang on: each open document's bodies, their Tip and size
        (kept for the documents' generation: it walked every object of every document 4 times a second)."""
        try:
            from . import docgen
            return docgen.cached(("rollback_looks",), RollbackBar._looks_sig_now)
        except Exception:
            return RollbackBar._looks_sig_now()

    @staticmethod
    def _looks_sig_now():
        out = []
        for doc in App.listDocuments().values():
            for obj in doc.Objects:
                if obj.TypeId == "PartDesign::Body":
                    tip = obj.Tip
                    out.append((doc.Name, obj.Name, tip.Name if tip is not None else "", len(obj.Group)))
        return tuple(out)

    def _open_new_bodies(self, tree):
        """SolidWorks always lists the features: a body opens the first time it shows up."""
        self._opened = [p for p in self._opened if p.isValid()]
        for doc, body, index in body_rows(tree):
            if any(p == index for p in self._opened):
                continue
            self._opened.append(QtCore.QPersistentModelIndex(index))
            if not tree.isExpanded(index):
                tree.expand(index)

    def _rolled(self, body):
        self._open_folders(body)
        self._repaint()
        self._looks_soon()

    def _open_folders(self, body):
        """The bar went into a folded folder: SolidWorks opens it so the bar shows between its features."""
        tree = self.tree
        if tree is None or not alive(tree):
            return
        try:
            for doc, b, index in body_rows(tree):
                if b is body and tree.isExpanded(index):
                    for folder in folders_to_open(tree, body, index):
                        tree.expand(folder)
        except Exception as _fw_err:
            _fw_log("rollbackbar.py:open-folders", _fw_err)

    def shown(self, tree):
        """The bars' y to paint, the dragged one where it would land."""
        out = []
        for lay in layouts(tree):
            bar_y = lay.bar_y
            if self.drag is not None and self.drag[0] == lay.key() and self.drag[2] is not None:
                bar_y = self.drag[2][0]
            out.append(bar_y)
        return out

    def picked_ys(self, tree):
        if self.picked is None or self.drag is not None:
            return []
        return [lay.bar_y for lay in layouts(tree) if lay.key() == self.picked]

    def pick(self, key):
        self.picked = key
        self._repaint()

    def step(self, up):
        """Up or Down with the bar picked: one feature up (Rollback) or down (Roll Forward)."""
        body = self._body(self.picked) if self.picked is not None else None
        if body is None or editing():
            return False
        if up:
            tip = body.Tip
            solids = [obj.Name for obj in solid_features(body)]
            done = tip is not None and tip.Name in solids and ROLLS.back_to(tip)
        else:
            done = ROLLS.forward(body)
        self._repaint()
        return done

    # ------------------------------------------------------------ grey means rolled back
    def apply_looks(self):
        """The text of rows above a bar as usual and grey under it, in every body of the tree (also
        folded ones, so nothing flickers when they open)."""
        tree = self.source
        if tree is None or not alive(tree):
            return
        model = tree.model()
        seen, seen_objects = set(), set()
        self._applying = True
        try:
            for doc, body, index in body_rows(tree, every=True):
                names = None
                for child, obj, back in body_children(tree, body, index):
                    self._look(child, obj, body, back, seen, seen_objects)
                    if not model.rowCount(child) or treefolders.is_folder(obj):
                        continue        # a folder's rows come one by one from body_children
                    if names is None:
                        names = {label: objs[0] for label, objs in _by_label(body).items()}
                    for sub in _descendants(model, child):
                        self._look(sub, _named(names, sub.data(Qt.DisplayRole)), body, back, seen, seen_objects)
        finally:
            self._applying = False
        for row in [row for row in self._changed if row not in seen]:
            key = self._changed.pop(row)[0]
            if key not in seen_objects:
                self._restore(key)
        if self.tree is not tree and self.tree is not None and alive(self.tree):
            self.tree.viewport().update()     # the ordered tree's own folder rows grey with the rest (fmtree)

    def _look(self, index, obj, body, back, seen, seen_objects):
        """Sets the row's look when FreeCAD's (or an earlier one of ours) does not fit: the text
        colour is not the one wanted, or FreeCAD has drawn the icon again since it was set here
        (it does so when the feature is touched, rebuilt, fails or is edited, and draws a hidden
        feature's icon grey; every feature of a part but the last is hidden)."""
        if obj is None or not _usable(obj):
            return
        row = index.internalId()
        key = (obj.Document.Name, obj.Name)
        colour = _fg(index)
        palette = self.source.palette()
        grey = back or bool(getattr(obj, "Suppressed", False))     # SolidWorks greys a suppressed feature too
        if grey:
            wrong = colour != palette.color(QtGui.QPalette.Disabled, QtGui.QPalette.Text)
        else:
            wrong = colour is not None and colour != palette.color(QtGui.QPalette.Active, QtGui.QPalette.Text)
        known = self._changed.get(row)
        if not wrong and known is not None and (len(known) < 4 or known[3] != _icon_key(index)):
            wrong = True
        if not wrong and known is None and _is_tip(obj, body):
            wrong = True        # FreeCAD's icon of the Tip carries its green arrow: the plain one, as SolidWorks
        if not wrong and known is None and grey and _status_mark(obj) == "overlay_recompute":
            wrong = True        # asmpkg347: FreeCAD's icon of a held (touched) feature under the bar carries its rebuild mark
        if wrong:
            self._set_look(index, obj, body, grey)
            self._changed[row] = (key, (body.Document.Name, body.Name), back, _icon_key(index))
        if row in self._changed:
            seen.add(row)
            seen_objects.add(key)

    def _set_look(self, index, obj, body, grey):
        """Grey text under the bar, the usual text above it: set outright, FreeCAD's tree takes an
        explicit colour even on a row it paints disabled. The icon: grey under the bar; above it
        a feature's own icon as usual, a hidden sketch's or plane's grey as FreeCAD has it."""
        palette = self.source.palette()
        colour = palette.color(QtGui.QPalette.Disabled if grey else QtGui.QPalette.Active, QtGui.QPalette.Text)
        model = index.model()
        model.setData(index, QtGui.QBrush(colour), Qt.ForegroundRole)
        hidden = not obj.ViewObject.Visibility
        icon = row_icon(self.source, obj, body, grey or (hidden and not _is_solid(obj)), quiet=grey)
        if icon is not None:
            model.setData(index, icon, Qt.DecorationRole)

    @staticmethod
    def _restore(key):
        """FreeCAD's own look for every row of the object."""
        obj = _object(key)
        try:
            if obj is not None and obj.ViewObject is not None:
                obj.ViewObject.signalChangeIcon()
        except Exception as _fw_err:
            _fw_log("rollbackbar.py:1071", _fw_err)

    def _restore_looks(self):
        changed, self._changed = self._changed, {}
        self._applying = True
        try:
            for key in set(entry[0] for entry in changed.values()):
                self._restore(key)
        finally:
            self._applying = False

    def _looks_soon(self):
        """Once FreeCAD has finished with the rows: before the tree is painted, which Qt posts with
        a lower priority than this."""
        if not self._looks_due:
            self._looks_due = True
            QtCore.QTimer.singleShot(0, self._looks_now)

    def _looks_now(self):
        self._looks_due = False
        if _recomputing():
            # rows change by the hundred while a rebuild runs (FreeCAD lets the event loop run):
            # the looks are put right once, by the first tick after it
            self._looks_last = None
            return
        if self.tree is not None and enabled():
            try:
                self.apply_looks()
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: rollback bar: %s\n" % error)

    def _data_changed(self, first, last, roles=()):
        """FreeCAD rewrites a row's look when its object is shown, hidden, touched, rebuilt or made
        the Tip. A row this set is set again at once, before anything is painted."""
        if self._applying or self.tree is None or (roles and not any(_role(role) in LOOK_ROLES for role in roles)):
            return
        if _recomputing():
            # fh268 (PERF-1127): rows change by the hundred while a rebuild runs and the tree is not painted then
            # (fmtree holds it): the looks are put right once, after the rebuild (_looks_now)
            self._looks_soon()
            return
        known = self._changed.get(first.internalId()) if first.column() == 0 else None
        if known is None:
            self._looks_soon()
            return
        key, body_key, back = known[:3]
        obj, body = _object(key), _object(body_key)
        if obj is None or body is None or body.TypeId != BODY or not _usable(obj):
            self._looks_soon()
            return
        self._applying = True
        try:
            self._set_look(first, obj, body, back or bool(getattr(obj, "Suppressed", False)))
            self._changed[first.internalId()] = (key, body_key, back, _icon_key(first))
        except Exception as _fw_err:
            _fw_log("rollbackbar.py:1121", _fw_err)
        finally:
            self._applying = False

    def _rows_inserted(self, *args):
        if not self._applying:
            self._looks_soon()

    # ------------------------------------------------------------ the mouse
    def _at_bar(self, y, below=None):
        tree = self.tree
        if tree is None:
            return None
        for lay in layouts(tree):
            middle = lay.bar_y + (LIGHT_PX + DARK_PX) / 2.0
            if below is not None and lay.bar_y < y <= lay.end_y:
                below.append(lay)
            if abs(y - middle) <= GRAB:
                return lay
        return None

    def _set_cursor(self, viewport, on, shape=Qt.OpenHandCursor):
        if on:
            viewport.setCursor(shape)
            self._cursor = True
        elif self._cursor:
            viewport.unsetCursor()
            self._cursor = False

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        tree = self.tree
        if tree is None or not alive(tree):
            return False
        t = event.type()
        if obj is tree:
            if t == QtCore.QEvent.KeyPress and self.picked is not None and arrow_keys():
                key = event.key()
                if key in (Qt.Key_Up, Qt.Key_Down) and not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
                    self.step(key == Qt.Key_Up)
                    return True
                if key == Qt.Key_Escape:
                    self.pick(None)
                    return True
                self.pick(None)
                return False
            if t == QtCore.QEvent.FocusOut and self.picked is not None and event.reason() != Qt.PopupFocusReason:
                self.pick(None)
            if t in (QtCore.QEvent.Resize, QtCore.QEvent.LayoutRequest, QtCore.QEvent.Show):
                if self.overlay is not None and alive(self.overlay):
                    self.overlay.place()
            return False
        if obj is not tree.viewport():
            return False
        try:
            return self._viewport_event(obj, event, t)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: rollback bar: %s\n" % error)
            self.drag = None
            return False

    def _cancel_drag(self, viewport):
        self.drag = None
        self._set_cursor(viewport, False)
        self._repaint()

    def _inactive_key(self, pos):
        """An inactive row gets the rollback menu, not feature actions."""
        tree = self.tree
        if not hasattr(tree, "_row_obj"):
            return None
        index = tree.indexAt(pos)
        if not index.isValid() or pos.x() < tree.visualRect(index).left():
            return None  # leave expansion arrows alone
        obj = tree._row_obj(index)
        if obj is None or getattr(obj, "Visibility", True) or not hasattr(obj, "getParentGeoFeatureGroup"):
            return None
        body = obj.getParentGeoFeatureGroup()
        if (body is None or body.TypeId != BODY or body.Tip == obj
                or obj not in ROLLS.below(body)):
            return None
        return ROLLS.key(body)

    def _viewport_event(self, viewport, event, t):
        if t == QtCore.QEvent.Resize:
            if self.overlay is not None and alive(self.overlay):
                self.overlay.place()
            return False
        if t in (QtCore.QEvent.MouseMove, QtCore.QEvent.HoverMove):
            y = event.position().y()
            if self.drag is not None:
                if t == QtCore.QEvent.MouseMove:
                    if not event.buttons() & Qt.LeftButton:
                        self._cancel_drag(viewport)     # the release went somewhere else
                        return False
                    self._drag_to(y)
                return True
            if t == QtCore.QEvent.MouseMove and event.buttons() != Qt.NoButton:
                return False
            self._set_cursor(viewport, self._at_bar(y) is not None and not editing())
            return False
        if t == QtCore.QEvent.MouseButtonPress:
            self._inactive_press = False
            if self.drag is not None:
                self._cancel_drag(viewport)
            below = []
            lay = self._at_bar(event.position().y(), below)
            if lay is None or editing():
                if self.picked is not None:
                    self.pick(None)
                if (below and lay is None and not event.modifiers() and event.button() in (Qt.LeftButton, Qt.RightButton)
                        and not editing()):
                    key = self._inactive_key(event.position().toPoint())
                    if key is not None:
                        from . import treehover
                        treehover.clear()
                        Gui.Selection.clearPreselection()
                        Gui.Selection.clearSelection()
                        self.tree.selectionModel().clear()
                        if event.button() == Qt.RightButton:
                            self._right = key
                        else:
                            self._inactive_press = True
                        return True
                return False
            if event.button() == Qt.LeftButton:
                self.drag = (lay.key(), lay.gaps, (lay.bar_y, lay.body.Tip))
                self._set_cursor(viewport, True, Qt.ClosedHandCursor)
                self._repaint()
                return True
            if event.button() == Qt.RightButton:
                self._right = lay.key()
                return True
            return False
        if t == QtCore.QEvent.MouseButtonRelease:
            if getattr(self, "_inactive_press", False) and event.button() == Qt.LeftButton:
                self._inactive_press = False
                return True
            if self.drag is not None and event.button() == Qt.LeftButton:
                self._drop()
                self._set_cursor(viewport, self._at_bar(event.position().y()) is not None)
                return True
            if self._right is not None and event.button() == Qt.RightButton:
                key, self._right = self._right, None
                self.open_menu(key, viewport.mapToGlobal(event.position().toPoint()))
                return True
            return False
        if t == QtCore.QEvent.MouseButtonDblClick:
            return (not editing() and (self._at_bar(event.position().y()) is not None
                                       or self._inactive_key(event.position().toPoint()) is not None))
        if t == QtCore.QEvent.ToolTip:
            lay = self._at_bar(event.pos().y())
            text = bar_tip(lay.body) if lay is not None else ""
            if text:
                QtWidgets.QToolTip.showText(event.globalPos(), text, viewport)
                return True
            return False
        if t == QtCore.QEvent.ContextMenu:
            return self._right is not None or (not editing() and (
                self._at_bar(event.pos().y()) is not None or
                (not event.modifiers() and self._inactive_key(event.pos()) is not None)))
        if t in (QtCore.QEvent.Leave, QtCore.QEvent.HoverLeave) and self.drag is None:
            self._set_cursor(viewport, False)
        return False

    def _drag_to(self, y):
        key, gaps, preview = self.drag
        body = self._body(key)
        if body is not None:
            gaps = [g for g in gaps if not above_freeze(body, g[1])]     # the bar stops at the Freeze bar
        if gaps:
            best = min(gaps, key=lambda gap: abs(gap[0] - y))
            if preview is None or best[0] != preview[0]:
                self.drag = (key, gaps, best)
                self._repaint()

    def _drop(self):
        key, gaps, preview = self.drag
        self.drag = None
        self.drags += 1
        body = self._body(key)
        moved = False
        if body is not None and preview is not None:
            tip = preview[1]
            if tip is None:         # the gap above the first feature: no Tip (Rollback on the first feature)
                solids = solid_features(body)
                moved = bool(solids) and ROLLS.back_to(solids[0])
            else:
                moved = ROLLS.roll(body, tip)
        # a click that did not move it picks the bar, for the arrow keys
        self.picked = None if moved else key
        if not moved and self.tree is not None and alive(self.tree):
            self.tree.setFocus(Qt.MouseFocusReason)
        self._repaint()

    @staticmethod
    def _body(key):
        doc = App.getDocument(key[0]) if key[0] in App.listDocuments() else None
        body = doc.getObject(key[1]) if doc is not None else None
        return body if body is not None and body.TypeId == BODY else None

    # ------------------------------------------------------------ the menu
    def open_menu(self, key, global_pos):
        """Roll Forward, Roll to Previous and Roll to End, as on SolidWorks' bar."""
        body = self._body(key)
        if body is None:
            return None
        self._close_menu()
        can = ROLLS.can(body)
        if not any(can.values()):
            return None             # nothing applies (at the end, never moved): no menu of dead entries
        menu = QtWidgets.QMenu(self.tree)
        menu.setObjectName("SWRollbackMenu")
        tree_rows = _tree_entries_on()
        hidden = _hidden_entries() if tree_rows else set()
        for name, text in MENU:
            if not can[name] or name in hidden:
                continue            # only what applies now (no greyed entries)
            action = menu.addAction(text)
            action.setObjectName(name)
            action.triggered.connect(lambda checked=False, name=name, key=key: self._chosen(name, key))
        if tree_rows:
            # SolidWorks' bar menu goes on with the tree's own entries (study shot 25b): Document
            # Properties..., Hide/Show Tree Items..., Collapse Items, Customize Menu
            view = self.tree
            for name, text in TREE_ENTRIES:
                if name in hidden:
                    continue
                action = menu.addAction(text)
                action.setObjectName(name)
                action.triggered.connect(lambda checked=False, name=name, view=view: _tree_entry(name, view))
        menu.aboutToHide.connect(self._menu_hidden)
        self.menu, self._menu_body = menu, key
        menu.popup(global_pos)
        return menu

    def _chosen(self, name, key):
        body = self._body(key)
        if body is None:
            return
        {"RollForward": ROLLS.forward, "RollToPrevious": ROLLS.to_previous, "RollToEnd": ROLLS.to_end,
         "DeleteBelow": ROLLS.delete_below}[name](body)
        self._repaint()

    def _menu_hidden(self):
        menu = self.menu
        self.menu = self._menu_body = None
        if menu is not None and alive(menu):
            menu.deleteLater()

    def _close_menu(self):
        menu = self.menu
        if menu is not None and alive(menu):
            menu.hide()

    def remove(self):
        self.timer.stop()
        try:
            ROLLS.after.remove(self._rolled)
        except ValueError as _fw_err:
            _fw_log("rollbackbar.py:1323", _fw_err)
        self.detach()
