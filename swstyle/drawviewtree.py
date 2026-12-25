# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' drawing FeatureManager tree: each drawing view's row holds its model (Part1, or the assembly), and
the model's own tree under it (bodies, features, sketches; an assembly's components), so the views can be told
apart by what they show. FreeCAD's tree shows a view's dimensions and annotations under it (FreeWorks hides those,
as SolidWorks does), never its model, which lives in another file.

The model rows are read only: they show the model's tree as it is (expand and collapse); a right-click on the
model's row offers Open Part / Open Assembly (the model's window brought forward, drawviewcmds.open_model).

After the model come the view's Broken-out Sections; a right-click offers Edit Definition and Delete.

On by default. Switch: Preferences parameter "DrawingViewModelTree" (Mod/FreeWorks/Drawings) =
True. The rows are made again when the drawing's tree is rebuilt.
"""

import weakref

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DrawingViewModelTree"
MAX_ROWS = 400                    # per view: a big assembly's tree is cut there (a "..." row says so)
MAX_DEPTH = 8
_rows = weakref.WeakKeyDictionary()     # model row node -> (drawing doc name, view name)
_cuts = weakref.WeakKeyDictionary()     # Broken-out Section's row node -> (drawing doc name, view name, its name)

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


def _is_view(o):
    try:
        return o is not None and o.isDerivedFrom("TechDraw::DrawViewPart")
    except Exception:
        return False


def sources(v):
    """The models the view shows. The drawing itself has the shape of a cut, mirrored or shortened model and the parts
    an assembly is drawn from; those stand for their model."""
    from . import asmdrawing, drawviews as DV
    out = []
    todo = [o for name in ("XSource", "Source") for o in getattr(v, name, []) or []]
    while todo:
        o = todo.pop(0)
        if o is None:
            continue
        if DV.is_drawing_shape(o):
            todo[:0] = asmdrawing.shown_by(o.Base)
            continue
        if DV.is_model_part(o):
            o = o.SWModel
        if o is not None and o not in out:
            out.append(o)
    return out


def _in_tree(o):
    try:
        vo = o.ViewObject
        return vo is None or bool(getattr(vo, "ShowInTree", True))
    except Exception:
        return True


def tree_children(o):
    """The rows FreeCAD's tree puts under o (its view provider's claimed children)."""
    try:
        vo = o.ViewObject
        kids = list(vo.claimChildren()) if vo is not None and hasattr(vo, "claimChildren") else []
    except Exception:
        kids = []
    if not kids:
        kids = list(getattr(o, "Group", []) or [])
    return [k for k in kids if k is not None and _in_tree(k)]


def model_tops(v):
    """[(text, top objects)] of the models a view shows: one row per model file (its label), its top objects
    (those no other object of the file claims) under it; a source in the drawing's own file is its own row."""
    out = []
    seen = set()
    for o in sources(v):
        doc = o.Document
        if doc is v.Document:
            out.append((o.Label, [o], o))
            continue
        if doc.Name in seen:
            continue
        seen.add(doc.Name)
        claimed = set()
        for x in doc.Objects:
            for k in tree_children(x):
                claimed.add(k.Name)
        tops = [x for x in doc.Objects if x.Name not in claimed and _in_tree(x) and
                not x.TypeId.startswith("TechDraw::")]
        out.append((doc.Label, tops, o))
    return out


def _icon(o):
    try:
        return o.ViewObject.Icon
    except Exception:
        return None


def add_rows(model, node, node_class):
    """fmtree hook: under a drawing view's row, its model's row and the model's tree (read only)."""
    v = getattr(node, "obj", None)
    if not _is_view(v) or not enabled():
        return
    budget = [MAX_ROWS]

    def put(under, objs, depth, seen):
        for o in objs:
            if budget[0] <= 0:
                under.add(node_class(text="...", tip="More rows than the drawing's tree shows"))
                return
            if o.Name in seen:
                continue
            budget[0] -= 1
            row = under.add(node_class(text=o.Label, icon=_icon(o), tip="%s (%s)" % (o.Label, o.TypeId)))
            if depth < MAX_DEPTH:
                put(row, tree_children(o), depth + 1, seen | {o.Name})

    made = []
    for text, tops, first in model_tops(v):
        icon = _icon(tops[0]) if len(tops) == 1 else _icon(first)
        row = node.add(node_class(text=text, icon=icon, tip="%s: the model this view shows" % text))
        _rows[row] = (v.Document.Name, v.Name)
        if len(tops) == 1 and tops[0].Document is v.Document:
            put(row, tree_children(tops[0]), 1, {tops[0].Name})
        else:
            put(row, tops, 1, set())
        made.append(row)
    from . import drawviews as DV
    for cut in reversed(DV.broken_outs_of(v)):
        row = node.add(node_class(text=cut.Label, icon=Gui.getIcon("actions/TechDraw_SectionView"), tip=cut.Label))
        _cuts[row] = (v.Document.Name, v.Name, cut.Name)
        made.append(row)
    if made:        # SolidWorks: the model comes first under the view
        rest = [c for c in node.children if c not in made]
        node.children[:] = made + rest
        for n, c in enumerate(node.children):
            c.row = n


def is_model_row(node):
    return node in _rows


def _cut_menu(entry, pos, parent):
    from . import drawviews as DV
    doc = App.listDocuments().get(entry[0])
    v, cut = (doc.getObject(entry[1]), doc.getObject(entry[2])) if doc is not None else (None, None)
    if v is None or cut is None:
        return
    m = QtWidgets.QMenu(parent)
    m.setObjectName("SWBrokenOutRowMenu")
    m.addAction("Edit Definition...").triggered.connect(lambda: DV.edit_broken_out(v, cut))
    m.addAction("Delete").triggered.connect(lambda: DV.delete_broken_out_cmd(v, cut))
    _LAST[:] = [m]
    m.popup(pos)


def menu(node, pos, parent=None):
    """The shortcut menu of a model's row (Open Part / Open Assembly) or a Broken-out Section's. True when node is one."""
    if node in _cuts:
        _cut_menu(_cuts[node], pos, parent)
        return True
    entry = _rows.get(node)
    if entry is None:
        return False
    from . import drawviewcmds
    try:
        v = App.getDocument(entry[0]).getObject(entry[1])
    except Exception:
        return True
    if v is None:
        return True
    try:
        asm = any(getattr(o, "TypeId", "") == "Assembly::AssemblyObject" for o in sources(v)) or \
            any(o.TypeId == "Assembly::AssemblyObject" for o in sources(v)[0].Document.Objects)
    except Exception:
        asm = False
    m = QtWidgets.QMenu(parent)
    m.setObjectName("SWViewModelRowMenu")
    act = m.addAction(("Open Assembly (%s)" if asm else "Open Part (%s)") % node.text)
    act.setObjectName("SWViewModelRowOpen")
    act.triggered.connect(lambda: drawviewcmds.open_model(v))
    _LAST[:] = [m]
    m.popup(pos)
    return True


_LAST = []          # the model row menu shown last (checks)
