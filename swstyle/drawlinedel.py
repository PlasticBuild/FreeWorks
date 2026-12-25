# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: Delete takes a picked center mark, centerline, cosmetic thread line or sketch entity off its view.

SolidWorks: pick a center mark (any of its lines), a centerline or a drawing sketch entity on the sheet and press
Delete; it goes, with the dimensions made to it, in one Undo step. The sheet's own Delete key only took whole views
and annotations, so such a pick did nothing, and Edit > Delete went to FreeCAD's own delete, which FreeCAD 26.3 cannot
undo (it closes: see cosmeticsafe).

A center mark goes whole whichever line was picked. Lines a view setting draws (tangent edges with font, shown hidden
edges, break lines, bend line colours, the sketch's points) are that setting's and stay. Model edges are the model's
and stay too. Cosmetic Eraser (Drawing Tools) erases every picked cosmetic line, as FreeCAD's does, but can be undone.
"""

import FreeCAD as App
import FreeCADGui as Gui

from . import cosmeticsafe
from . import drawthreadfollow

SETTING_LINES = ("SWTangentCosmetics", "SWHiddenOfCosmetics", "SWBreakLines", "SWBendColorLines", "SWSketchPoints")
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _of_settings(view):
    out = set()
    for prop in SETTING_LINES:
        out.update(getattr(view, prop, None) or [])
    return out


def _whole(view, tag):
    """The tags that go with tag: a center mark's every line, a sketch entity's every line."""
    for prop, at in (("SWCenterMarkAnchors", 0), ("SWSketchEntities", 1)):
        for row in getattr(view, prop, None) or []:
            f = row.split("|")
            tags = [t for t in f[at].split(",") if t] if len(f) > at else []
            if tag in tags:
                return tags
    for item in drawthreadfollow.links(view):                   # a cosmetic thread: its circle or its lines
        if tag in item.get("tags", []):
            return list(item["tags"])
    if tag in (getattr(view, "SWCenterMarks", None) or []):     # a mark kept without a row: its other line
        from . import drawrotate
        ends = drawrotate._cross_lines(view)
        if tag in ends:
            m = (ends[tag][0] + ends[tag][1]) * 0.5
            return [t for t, (a, b) in ends.items() if ((a + b) * 0.5 - m).Length < 1e-4]
    return [tag]


def picked(doc, everything=False):
    """[(view, {tags})] of the cosmetic lines, points and centerlines picked in doc's views."""
    out = []
    for s in Gui.Selection.getSelectionEx(doc.Name):
        view = s.Object
        if view is None or not hasattr(view, "getCosmeticEdgeBySelection"):
            continue
        keep = set() if everything else _of_settings(view)
        tags = set()
        for sub in s.SubElementNames:
            tag = cosmeticsafe.tag_of(view, sub)
            if tag and tag not in keep:
                tags.update(_whole(view, tag))
        if tags:
            out.append((view, tags))
    return out


def _forget(view, tags):
    """The rows of the view's FreeWorks lists that name a line gone."""
    for prop in view.PropertiesList:
        if not prop.startswith("SW") or view.getTypeIdOfProperty(prop) != "App::PropertyStringList":
            continue
        rows = list(getattr(view, prop))
        if prop == "SWEdgeTags":            # kept by position, written again at each save
            continue
        left = [r for r in rows if not any(t in r for t in tags)]
        if len(left) != len(rows):
            setattr(view, prop, left)


def _forget_threads(view, tags):
    items = drawthreadfollow.links(view)
    left = [i for i in items if not tags.intersection(i.get("tags", []))]
    if len(left) != len(items):
        drawthreadfollow.set_links(view, left)


def take_off(items):
    """The (view, tags) items off their views, with the dimensions on them. The caller holds the Undo step."""
    for view, tags in items:
        doc = view.Document
        for name in [d.Name for d in cosmeticsafe.dimensions_on(view, tags)]:
            if doc.getObject(name) is not None:
                doc.removeObject(name)
        sketch = any(any(t in row for t in tags) for row in (getattr(view, "SWSketchEntities", None) or []))
        cosmeticsafe.drop_edges(view, tags)
        cosmeticsafe.drop_vertices(view, tags)
        cosmeticsafe.drop_centerlines(view, tags)
        _forget(view, tags)
        _forget_threads(view, tags)
        if sketch:
            from . import drawsketch
            drawsketch.show_points(view)
        view.requestPaint()


def delete(doc, label="Delete", everything=False):
    """The picked lines deleted in one Undo step. True when there were any."""
    items = picked(doc, everything)
    if not items:
        return False
    Gui.Selection.clearSelection()
    doc.openTransaction(label)
    try:
        take_off(items)
    except BaseException:
        doc.abortTransaction()
        raise
    doc.commitTransaction()
    doc.recompute()
    return True


def from_menu():
    """Edit > Delete with only cosmetic lines picked, on a sheet or in the tree. True when they were deleted."""
    if Gui.ActiveDocument is None or Gui.ActiveDocument.getInEdit() is not None:
        return False
    doc = Gui.ActiveDocument.Document
    sel = Gui.Selection.getSelectionEx(doc.Name)
    if not sel or not all(hasattr(s.Object, "getCosmeticEdgeBySelection") and s.SubElementNames for s in sel):
        return False
    return delete(doc)
