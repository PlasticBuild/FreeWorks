# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' keys on a drawing sheet (the sheet window has the keyboard).

Ctrl+A selects everything on the sheet (views and annotations, not the sheet format), Esc clears the
selection, Delete deletes the picked views and annotations (with what hangs on them: a view's dimensions,
balloons and projected views), the arrow keys move the picked views and annotations by the keyboard
movement increment (System Options > Drawings; nothing picked: they pan the sheet), Ctrl+C / Ctrl+X /
Ctrl+V copy, cut and paste views and annotations (pasted where the pointer is), Ctrl+P prints the sheet
and Ctrl+Shift+Z goes back to the previous zoom (F, Z, Shift+Z and the wheel each keep one).
With System Options > Drawings > Performance > Show contents while dragging drawing view off, a dragged
view shows only its frame until it is dropped.
The other SolidWorks keys (F, Z, Shift+Z, Ctrl+B, Ctrl+R, Ctrl+S, F7, ...) are the add-on's global ones."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import contextlib

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import drawings as D
from . import drawcrop
from . import drawleaderstay
from . import drawlinedel

Qt = QtCore.Qt
PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
CAPTION = 65548              # QGraphicsItem.type() of TechDraw's caption text, in the middle of every view and symbol. An
#                              empty one is 0.8 x 8 mm (only its margins, 8 units wide) and took the press there.
CLIP = {"doc": None, "names": []}
HISTORY = {}                 # id(page view) -> [(transform, h scroll, v scroll)]
OWN_DRAG = ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon")     # TechDraw drags these in an undo step
SKIP = ("TechDraw::DrawPage", "TechDraw::DrawSVGTemplate", "TechDraw::DrawParametricTemplate")


@contextlib.contextmanager
def own_step(doc, name):
    """An Undo step of the sheet's own. The step of a PropertyManager open beside the sheet (the picked item's) goes on
    after it, so what is changed there next can be undone and its Cancel does not reach this one."""
    before = App.getActiveTransaction()
    doc.openTransaction(name)
    try:
        yield
    finally:
        doc.commitTransaction()
        if before and Gui.Control.activeDialog():
            doc.openTransaction(before[0])


def _moved(objs):
    """The open page of a moved item shows its new place."""
    panel = D.picked_pm()
    if panel is not None and D.PICKED[1] in objs and hasattr(panel, "_show_xy"):
        same = D._fields(panel) == D.PICKED[2]
        panel._show_xy()
        if same:
            D.PICKED[2] = D._fields(panel)


def increment():
    """Keyboard movement increment in mm (SolidWorks' default 10 mm)."""
    return App.ParamGet(PARAM).GetFloat("KeyboardMovementIncrement", 10.0)


def _page_of(gv):
    page = D.active_page()
    if page is None:
        return None
    try:
        return page if D.page_view(page) is gv else None
    except Exception:
        return None


def sheet_items(page):
    """Everything on the sheet: its views (projection group members too) and annotations."""
    out = []

    def add(views):
        for v in views:
            if v.TypeId in SKIP or v in out:
                continue
            out.append(v)
            if v.TypeId == "TechDraw::DrawProjGroup":
                add(list(v.Views))
    add(list(page.Views))
    return out


def picked(page):
    """The picked views and annotations (whole objects: an edge picked inside a view does not count)."""
    items = sheet_items(page)
    out = []
    for s in Gui.Selection.getSelectionEx(page.Document.Name):
        o = s.Object
        if o in items and not [n for n in s.SubElementNames if n] and o not in out:
            out.append(o)
    return out


def select_all(page):
    Gui.Selection.clearSelection()
    for o in sheet_items(page):
        Gui.Selection.addSelection(page.Document.Name, o.Name)


def dependents(objs, page):
    """objs and what hangs on them on this sheet (dimensions, balloons, projected / section / detail views)."""
    items = sheet_items(page)
    out = list(objs)
    for o in objs:
        for d in o.InListRecursive:
            if d in items and d not in out:
                out.append(d)
    # SolidWorks: a view's balloons, view label and area hatch go with it; FreeWorks' balloons and labels name
    # their view (SWView / SWHatchView / SWAttachedTo) instead of linking it, so InList misses them (bug hunt round 15)
    names = {o.Name for o in out if _is_view(o)}
    for d in items:
        if d not in out and (getattr(d, "SWView", "") in names or getattr(d, "SWHatchView", "") in names
                             or getattr(d, "SWAttachedTo", "") in names
                             or any(getattr(d, p, "") in names for p in ("SWCutHatchOf", "SWCutLineOf", "SWDetailCircleOf",
                                                                         "SWDepthLineOf", "SWScopeOverlayOf", "SWGraphicOverlayOf",
                                                                         "SWDetailProfileOf", "SWDetailLeaderOf",
                                                                         "SWDetailJaggedOf", "SWBrokenLineOf"))):
            out.append(d)
    from . import drawtabletags
    out += [m for t in objs for m in drawtabletags.marks_of(t) if m not in out]      # a table's tags and origin
    try:
        from . import drawpalette as DP
        if getattr(DP, "ALT_MANAGE", False):      # a view's alternate positions go with it (SolidWorks)
            out += [d for d in DP.alt_hangers(out) if d not in out]
    except Exception as _fw_err:
        _fw_log("drawkeys.py:alternate positions", _fw_err)
    return out


CONFIRM_ANSWER = [None]     # checks: the Confirm Delete answer given at once (1 Yes, 2 Yes to All, 3 No, 4 Cancel)
_KINDS = {"TechDraw::DrawViewDimension": "Dimension", "TechDraw::DrawViewBalloon": "Balloon",
          "TechDraw::DrawLeaderLine": "Leader", "TechDraw::DrawViewSpreadsheet": "Table",
          "TechDraw::DrawViewSymbol": "Annotation", "TechDraw::DrawViewAnnotation": "Note"}


def _is_view(o):
    return o.isDerivedFrom("TechDraw::DrawViewPart") or o.TypeId == "TechDraw::DrawProjGroup"


def _kind(o):
    if _is_view(o):
        return "Drawing View"
    return getattr(o, "SWAnnotation", "") or _KINDS.get(o.TypeId, "Annotation")


def confirm_views(objs, page):
    """SolidWorks' Confirm Delete for each picked drawing view (the view and its dependent items; Yes, Yes to All,
    No, Cancel), the same box as for features. Annotations go without asking. Returns the items to delete, or None
    (Cancel)."""
    from . import confirmdelete as CD
    views = [o for o in objs if _is_view(o)]
    if not views or not CD.params().GetBool("FeatureAsk", True):
        return objs
    keep = [o for o in objs if not _is_view(o)]
    ask = True
    for v in views:
        if not ask:
            keep.append(v)
            continue
        box = CD.ConfirmDelete(v, len(views) > 1)
        box.name.setText("%s ( %s )" % (v.Label, _kind(v)))
        for w in (box.absorbed_box, box.child_box, box.equation_box, box.advanced):
            w.setVisible(False)
            try:
                w.toggled.disconnect()
            except Exception as _fw_err:
                _fw_log("drawkeys.py:confirm disconnect", _fw_err)
        box.list.clear()
        box.list.setRootIsDecorated(False)
        for o in dependents([v], page)[1:]:
            box.list.addTopLevelItem(QtWidgets.QTreeWidgetItem(["%s ( %s )" % (o.Label, _kind(o))]))
        if CONFIRM_ANSWER[0] is not None:
            box.answer = CONFIRM_ANSWER[0]
        else:
            box.exec()
        if box.answer == box.CANCEL:
            return None
        if box.answer in (box.YES, box.YES_ALL):
            keep.append(v)
        if box.answer == box.YES_ALL:
            ask = False
    return keep


def _cut_lines(gone):
    """The lines that the offset and aligned sections in gone cut along, that no other view uses."""
    return [w for w in dict.fromkeys(getattr(o, "CuttingToolWireObject", None) for o in gone)
            if w is not None and w.TypeId == "Part::Feature" and w.Name.startswith("SectionProfile") and all(u in gone for u in w.InList)]


def _twins(gone):
    """The hidden views, and what they are made from, that sections in gone with a depth or a scope are cut from."""
    from . import drawviews as DV
    twins = [b for b in dict.fromkeys(getattr(o, "BaseView", None) for o in gone)
             if getattr(b, "SWDepthTwinOf", "") and b not in gone and all(u in gone or u.TypeId == "TechDraw::DrawPage" for u in b.InList)]
    out, todo = [], twins + [o for o in gone if getattr(o, "SWScopeOverlayOf", "")]
    while todo:
        o = todo.pop(0)
        if o not in out and o not in gone:
            out.insert(0, o)
        todo += [b for b in list(getattr(o, "Source", None) or []) + list(getattr(o, "Base", None) or [])
                 if DV.is_drawing_shape(b) and all(u in gone or u in out or u is o for u in b.InList)]
    return out


def from_menu():
    """Edit > Delete, or the Delete key in the tree, with views or annotations picked: as Delete on the sheet. (FreeCAD's own
    takes a view without its dimensions and hatches, which then lie on the sheet for nothing.) True when it was done or
    cancelled."""
    if Gui.ActiveDocument is None:
        return False
    sel = Gui.Selection.getSelectionEx(Gui.ActiveDocument.Document.Name)
    page = D.page_of(sel[0].Object) if sel and sel[0].Object.isDerivedFrom("TechDraw::DrawView") else None
    items = picked(page) if page is not None else []
    if not items or len(items) != len(sel):
        return False
    if Gui.Control.activeDialog() and not D.VIEW_PM and D.picked_pm() is None:      # a command's page holds an open step, and may
        # need the view. (The page of the picked item itself does not count.)
        from . import confirmdelete
        return confirmdelete._never(confirmdelete.T_PAGE_OPEN)
    delete(page, items)
    return True


def delete(page, objs=None, ask=True):
    lines = drawlinedel.picked(page.Document) if objs is None else []   # center marks, centerlines, sketch entities
    objs = picked(page) if objs is None else objs
    if objs and ask:
        objs = confirm_views(objs, page)
        if objs is None:                        # Cancel: nothing goes
            return False
    if not objs and not lines:
        return False
    doc = page.Document
    D.end_picked()                              # the page of an item that goes
    gone = dependents(objs, page)
    gone = _twins(gone) + gone
    gone = _cut_lines(gone) + gone              # (deleted from the end: a section goes before its line)
    doc.openTransaction("Delete")
    try:
        Gui.Selection.clearSelection()
        drawlinedel.take_off([(v, tags) for v, tags in lines if v not in gone])
        # dependents first, so nothing is left pointing at a removed view
        for o in reversed(gone):
            try:
                if doc.getObject(o.Name) is not None:
                    doc.removeObject(o.Name)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Delete %s: %s\n" % (o.Label, error))
    finally:
        doc.commitTransaction()
    doc.recompute()
    return True


def nudge(page, dx, dy, objs=None):
    """Move the picked items by (dx, dy) mm on the sheet. Locked ones stay, and so do the dimensions whose place is an
    expression of their view's (ordinate, chamfer, arc length)."""
    objs = picked(page) if objs is None else objs
    objs = [o for o in objs if not getattr(o, "LockPosition", False)]
    objs = [o for o in dict.fromkeys(map(drawcrop.mover, objs)) if not getattr(o, "LockPosition", False) and hasattr(o, "X") and
            not any(p in ("X", "Y") for p, _e in o.ExpressionEngine)]
    if not objs:
        return False
    doc = page.Document
    held = drawleaderstay.hold(objs)
    with own_step(doc, "Move"):
        for o in objs:
            try:
                o.X = float(o.X) + dx
                o.Y = float(o.Y) + dy
            except Exception as _fw_err:
                _fw_log("drawkeys.py:131", _fw_err)
        drawleaderstay.put(held)
    doc.recompute()
    _moved(objs)
    return True


def pan(gv, dx, dy):
    for bar, d in ((gv.horizontalScrollBar(), dx), (gv.verticalScrollBar(), dy)):
        bar.setValue(bar.value() + int(d * max(bar.pageStep(), 20) * 0.1))


NOT_COPIED = ("Proxy", "ExpressionEngine", "Label", "Visibility")


def snapshot(o):
    """What a cut item needs to be made again: its type, Python class and properties."""
    props = []
    crop = drawcrop.is_crop(o)
    for name in o.PropertiesList:
        if name in NOT_COPIED or crop and name == "Views":
            continue
        try:
            props.append((name, o.getTypeIdOfProperty(name), o.getGroupOfProperty(name),
                          o.getDocumentationOfProperty(name), o.getPropertyByName(name)))
        except Exception as _fw_err:
            _fw_log("drawkeys.py:155", _fw_err)
    proxy = getattr(o, "Proxy", None)
    return {"type": o.TypeId, "name": o.Name, "label": o.Label, "props": props,
            "views": [v.Name for v in o.Views] if crop else [],
            "proxy": type(proxy) if proxy is not None and not isinstance(proxy, (str, bytes)) else None,
            "vproxy": type(o.ViewObject.Proxy) if getattr(o, "ViewObject", None) is not None and
            getattr(o.ViewObject, "Proxy", None) is not None else None}


def remake(doc, snap):
    o = doc.addObject(snap["type"], snap["name"])
    if snap["proxy"] is not None:
        try:
            snap["proxy"](o)
        except Exception as _fw_err:
            _fw_log("drawkeys.py:169", _fw_err)
    for name, kind, group, doc_text, value in snap["props"]:
        try:
            if name not in o.PropertiesList:
                o.addProperty(kind, name, group, doc_text)
            setattr(o, name, value)
        except Exception as _fw_err:
            _fw_log("drawkeys.py:176", _fw_err)
    if snap["vproxy"] is not None and getattr(o, "ViewObject", None) is not None:
        try:
            snap["vproxy"](o.ViewObject)
        except Exception as _fw_err:
            _fw_log("drawkeys.py:181", _fw_err)
    return o


def copy(page, objs=None):
    objs = drawcrop.whole(picked(page) if objs is None else objs)
    CLIP["doc"] = page.Document.Name if objs else None
    CLIP["names"] = [o.Name for o in objs]
    CLIP["snaps"] = [snapshot(o) for o in objs]
    return bool(objs)


def _pointer(page):
    gv = D.page_view(page)
    if gv is None:
        return None
    vp = gv.viewport().mapFromGlobal(QtGui.QCursor.pos())
    if not gv.viewport().rect().contains(vp):
        return None
    sp = gv.mapToScene(vp)
    return sp.x() / D.REZ, -sp.y() / D.REZ


def paste_from(page, at=None):
    """Paste into another drawing: copies of the clipboard's views (and the annotations on them) from the drawing
    they were copied in, the first at the pointer (else where it was)."""
    try:
        src = App.getDocument(CLIP["doc"]) if CLIP.get("doc") else None
    except Exception:
        src = None
    if src is None:
        return []
    objs = [src.getObject(n) for n in CLIP.get("names") or []]
    views = [o for o in objs if o is not None and o.isDerivedFrom("TechDraw::DrawViewPart")]
    lone = [o for o in views if getattr(o, "BaseView", None) is not None and o.BaseView not in views]
    if lone:                                    # it is cut from that view: a view of the same name here is another one
        _tell("%s needs the view it is taken from: copy both." % ", ".join(o.Label for o in lone))
        views = [o for o in views if o not in lone]
    if not views:
        return []
    from . import drawattach, drawbrokenlines, drawdetailcircle, drawhalfcut, drawviewbodies
    doc = page.Document
    at = at if at is not None else _pointer(page)
    D.end_picked()                              # the pasted items are picked next
    doc.openTransaction("Paste")
    made = []
    try:
        lead = drawcrop.mover(views[0])
        first = (float(lead.X), float(lead.Y))
        ox, oy = (at[0] - first[0], at[1] - first[1]) if at is not None else (0.0, 0.0)
        views = drawcrop.whole(views)
        copies = doc.copyObject(views, False)       # together: a section goes to the copy of its view
        for o, c in zip(views, copies if isinstance(copies, (list, tuple)) else [copies]):
            if not o.isDerivedFrom("TechDraw::DrawViewPart"):       # a crop, its mask or its outline
                page.addView(c)
                made.append(c)
                continue
            from . import drawviews as DV
            src_shapes = drawviewbodies.sources_in(doc, list(o.XSource or []) or list(getattr(o, "Source", []) or []))
            try:
                c.Source = []
                D.link_source(c, src_shapes)    # the same model, linked from this drawing's file
            except Exception as _fw_err:
                _fw_log("drawkeys.py:232", _fw_err)
            page.addView(c)
            made.append(c)
        drawattach.own_names([(o.Name, c) for o, c in zip(views, made)], foreign=True)      # first: an aligned view stays
        drawcrop.rejoin(made)
        for o, c in zip(views, made):
            if drawcrop.is_part(c):
                if not drawcrop.crop_name(c):
                    c.X, c.Y = o.X, o.Y             # its place in the crop
                continue
            c.X, c.Y = float(o.X) + ox, float(o.Y) + oy
        drawhalfcut.pasted(page, list(zip(views, made)))
        drawdetailcircle.pasted(page, list(zip(views, made)))
        drawbrokenlines.pasted(page, list(zip(views, made)))
    finally:
        doc.commitTransaction()
    doc.recompute()
    _pick(made)
    return made


def _pick(made):
    """The pasted items picked (of a cropped view the view, as a click on it does)."""
    Gui.Selection.clearSelection()
    for c in made:
        if not (drawcrop.is_crop(c) or drawcrop.crop_name(c)):
            Gui.Selection.addSelection(c.Document.Name, c.Name)


def _tell(text):
    Gui.getMainWindow().statusBar().showMessage(text, 8000)


def _carry_leader(c, dx, dy):
    """A pasted annotation's leader points go with it (they are kept as places on the sheet)."""
    tip = getattr(c, "SWTip", None)
    if tip is not None and getattr(tip, "z", -1) >= 0:
        c.SWTip = App.Vector(tip.x + dx, tip.y + dy, 0)
    drawleaderstay.carry(c, dx, dy)
    from . import drawnoteleaders
    drawnoteleaders.shift(c, dx, dy)


def paste(page, at=None):
    """Copies of the clipboard's views and annotations on this sheet: the first one at the pointer (else 10 mm
    off the original); a dimension or balloon stays on its view, 5 mm off."""
    from . import drawattach, drawbrokenlines, drawdetailcircle, drawhalfcut, drawviews as DV
    doc = page.Document
    if CLIP["doc"] != doc.Name:
        return paste_from(page, at)              # SolidWorks pastes views into another drawing too
    snaps = CLIP.get("snaps") or []
    if not snaps:
        return []
    at = at if at is not None else _pointer(page)
    D.end_picked()                              # the pasted items are picked next
    doc.openTransaction("Paste")
    made = []
    try:
        first = None
        origs = [doc.getObject(snap["name"]) for snap in snaps]
        if all(o is not None and o.TypeId == snap["type"] for o, snap in zip(origs, snaps)):
            made = doc.copyObject(origs, False)      # together: a copied view's dimensions go with the copy
            made = list(made) if isinstance(made, (list, tuple)) else [made]
        else:
            for n, snap in enumerate(snaps):
                if origs[n] is not None and origs[n].TypeId == snap["type"]:
                    made.append(doc.copyObject(origs[n], False))
                else:
                    origs[n] = remake(doc, snap)     # cut: made again from what was kept
                    made.append(origs[n])
        for c in made:
            page.addView(c)
        copies = {snap["name"]: c for snap, c in zip(snaps, made)}
        for snap, c in zip(snaps, made):
            for v in [copies[n] for n in snap["views"] if n in copies]:
                if v not in c.Views:
                    c.addView(v)                     # a crop made again
        drawattach.own_names(list(copies.items()))   # first: an aligned view stays
        drawcrop.rejoin(made)
        for snap, o, c in zip(snaps, origs, made):
            on_view = o.TypeId in ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon")
            try:
                if drawcrop.is_part(c):
                    if not drawcrop.crop_name(c):    # its place in the crop, as it was copied
                        c.X, c.Y = next(p[4] for p in snap["props"] if p[0] == "X"), next(p[4] for p in snap["props"] if p[0] == "Y")
                elif on_view:
                    if not any(v in made for v in c.OutList):      # its view is not among the copies
                        c.X, c.Y = float(o.X) + 5.0, float(o.Y) + 5.0
                else:
                    if first is None:
                        first = (float(o.X), float(o.Y))
                    ox, oy = (at[0] - first[0], at[1] - first[1]) if at is not None else (10.0, -10.0)
                    c.X, c.Y = float(o.X) + ox, float(o.Y) + oy
                    _carry_leader(c, ox, oy)
            except Exception as _fw_err:
                _fw_log("drawkeys.py:276", _fw_err)
        for c in made:
            if getattr(c, "SWAttachedTo", ""):
                view = drawattach.attached_to(c)
                if view is None or D.page_of(view) is not page:         # pasted on another sheet without its view
                    view = DV.focus_view(page, (float(c.X), float(c.Y)), margin=0.0)
                drawattach.attach(c, view)
        drawhalfcut.pasted(page, list(zip(origs, made)))
        drawdetailcircle.pasted(page, list(zip(origs, made)))
        drawbrokenlines.pasted(page, list(zip(origs, made)))
    finally:
        doc.commitTransaction()
    doc.recompute()
    _pick(made)
    return made


def remember(gv):
    h = HISTORY.setdefault(id(gv), [])
    state = (QtGui.QTransform(gv.transform()), gv.horizontalScrollBar().value(), gv.verticalScrollBar().value())
    if not h or h[-1][0] != state[0] or h[-1][1:] != state[1:]:
        h.append(state)
        del h[:-20]


def previous_view(gv):
    h = HISTORY.get(id(gv), [])
    if not h:
        return False
    t, x, y = h.pop()
    gv.setTransform(t)
    gv.horizontalScrollBar().setValue(x)
    gv.verticalScrollBar().setValue(y)
    return True


def print_sheet(page):
    try:
        Gui.runCommand("FreeWorks_DrawPrint", 0)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Print: %s\n" % error)


ARROWS = {Qt.Key_Left: (-1, 0), Qt.Key_Right: (1, 0), Qt.Key_Up: (0, 1), Qt.Key_Down: (0, -1)}


def _owned(event):
    """The keys this layer takes on a sheet: (name, handler key)."""
    k, m = event.key(), event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier)
    ctrl = m == Qt.ControlModifier
    if m == Qt.NoModifier:
        if k in ARROWS:
            return "arrow"
        if k == Qt.Key_Delete:
            return "delete"
        if k == Qt.Key_Escape:
            return "escape"
        if k == Qt.Key_T:
            return "overgeometry"
    if ctrl and k == Qt.Key_A:
        return "all"
    if ctrl and k == Qt.Key_C:
        return "copy"
    if ctrl and k == Qt.Key_X:
        return "cut"
    if ctrl and k == Qt.Key_V:
        return "paste"
    if ctrl and k == Qt.Key_P:
        return "print"
    if ctrl and k == Qt.Key_B:
        return "rebuild"
    if m == (Qt.ControlModifier | Qt.ShiftModifier) and k == Qt.Key_Z:
        return "previous"
    return None


def _free(name):
    """No PropertyManager or drawing tool holds the keyboard (the picked view's or dimension's own PM does not
    count: SolidWorks moves, deletes and copies with it open). Esc is the open PM's own."""
    try:
        if name == "escape":
            try:
                from . import drawdimtools
                if drawdimtools.SMART:
                    return False        # Smart Dimension's own Esc: drop the picks, then end the tool
            except Exception as _fw_err:
                _fw_log("drawkeys.py:_free", _fw_err)
            if (D.VIEW_PM and Gui.Control.activeDialog()) or D.picked_pm() is not None:
                return True             # a picked item's PM (keys stay on the sheet): Esc drops the pick, which closes it
            return not Gui.Control.activeDialog()
        return not D.busy()
    except Exception:
        return True


def _sheet_for(obj):
    """(page, its sheet view) when obj, the widget with the keyboard, is the sheet window in front (its view or
    the page window holding it), else (None, None)."""
    page = D.active_page()
    if page is None:
        return None, None
    try:
        gv = D.page_view(page)
    except Exception:
        return None, None
    if gv is None or not isinstance(obj, QtWidgets.QWidget):
        return None, None
    if obj is gv or obj is gv.viewport():
        return page, gv
    if obj is not Gui.getMainWindow() and obj.isAncestorOf(gv) and not isinstance(obj, QtWidgets.QMdiArea):
        return page, gv
    return None, None


class SheetKeys(QtCore.QObject):
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False          # a stale PySide wrapper can arrive here
        try:
            t = event.type()
            if t == QtCore.QEvent.Wheel:
                gv = obj.parent() if not isinstance(obj, QtWidgets.QGraphicsView) else obj
                if isinstance(gv, QtWidgets.QGraphicsView) and _page_of(gv) is not None:
                    remember(gv)
                    if zoom_about_center():
                        k = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
                        anchor = gv.transformationAnchor()
                        gv.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
                        gv.scale(k, k)
                        gv.setTransformationAnchor(anchor)
                        return True
                return False
            if t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonRelease):
                gv = obj.parent() if isinstance(obj, QtWidgets.QWidget) else None
                if isinstance(gv, QtWidgets.QGraphicsView) and obj is gv.viewport() and _page_of(gv) is not None:
                    if id(gv) not in RULERS and rulers_on():
                        add_rulers(gv)
                    if OVER["on"]:
                        return self.over_event(gv, event)
                    if PAN["on"]:
                        return self.pan_event(gv, event)
                    return _drag().handle(obj, event)
                return False
            if t not in (QtCore.QEvent.ShortcutOverride, QtCore.QEvent.KeyPress):
                return False
            if obj is not QtWidgets.QApplication.focusWidget():
                return self.keep_lines(obj, event)
            page, gv = _sheet_for(obj)
            if page is None:
                return False
            if t == QtCore.QEvent.ShortcutOverride and event.modifiers() in (Qt.NoModifier, Qt.ShiftModifier) \
                    and event.key() in (Qt.Key_F, Qt.Key_Z):
                remember(gv)                       # F, Z, Shift+Z: the zoom before it, for Previous View
                return False
            name = _owned(event)
            if name is None or not _free(name):
                return self.keep_lines(obj, event)
            if name == "rebuild":
                from . import drawdocprops
                if not drawdocprops.held(page.Document):
                    return False                   # the add-on's own Ctrl+B rebuild
            if t == QtCore.QEvent.ShortcutOverride:
                event.accept()                     # the key comes to the sheet, not to a menu shortcut
                return True
            self.run(name, page, gv, event)
            return True
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: sheet key: %s\n" % error)
            return False

    def keep_lines(self, obj, event):
        """True for a Delete key the add-on does not take (another panel is open) while cosmetic lines are picked:
        FreeCAD's sheet would take the picked line off by itself, one line of a center mark, in no Undo step (it does
        so on the ShortcutOverride that comes before the key press)."""
        if event.key() != Qt.Key_Delete:
            return False
        page, gv = _sheet_for(obj)
        if gv is None or obj not in (gv, gv.viewport()) or not drawlinedel.picked(page.Document, True):
            return False
        event.accept()
        if D.busy():
            Gui.getMainWindow().showMessage("Close the open panel to delete lines on the sheet.", 5000)
        return True

    def over_event(self, gv, event):
        """Select over Geometry (T): the next drag draws a selection box even when it starts on a view or an
        annotation (left to right: the items wholly inside; right to left: the items it touches)."""
        t = event.type()
        pos = event.pos() if hasattr(event, "pos") else event.position().toPoint()
        if t == QtCore.QEvent.MouseButtonPress:
            if event.button() != Qt.LeftButton:
                set_over(False)
                return True
            OVER["from"] = pos
            band = QtWidgets.QRubberBand(QtWidgets.QRubberBand.Rectangle, gv.viewport())
            band.setGeometry(QtCore.QRect(pos, QtCore.QSize()))
            band.show()
            OVER["band"] = band
            return True
        if t == QtCore.QEvent.MouseMove and OVER.get("from") is not None:
            if OVER.get("band") is not None:
                OVER["band"].setGeometry(QtCore.QRect(OVER["from"], pos).normalized())
            return True
        if t == QtCore.QEvent.MouseButtonRelease and OVER.get("from") is not None:
            a = D.to_sheet(gv.mapToScene(OVER["from"]))
            b = D.to_sheet(gv.mapToScene(pos))
            page = _page_of(gv)
            if page is not None:
                box_select(page, a, b, crossing=pos.x() < OVER["from"].x(),
                           add=bool(event.modifiers() & (Qt.ControlModifier | Qt.ShiftModifier)))
            set_over(False)                       # for the one drag, as SolidWorks
            return True
        return False

    def pan_event(self, gv, event):
        t = event.type()
        if t == QtCore.QEvent.MouseButtonPress:
            if event.button() != Qt.LeftButton:
                set_pan(False)                     # a right-click ends Pan, as Esc does
                return True
            PAN["from"] = event.globalPos() if hasattr(event, "globalPos") else event.globalPosition().toPoint()
            if PAN.get("mode") == "zoom":
                remember(gv)                       # Previous View goes back to the zoom before the drag
            return True
        if t == QtCore.QEvent.MouseMove and PAN.get("from") is not None:
            now = event.globalPos() if hasattr(event, "globalPos") else event.globalPosition().toPoint()
            d = now - PAN["from"]
            PAN["from"] = now
            if PAN.get("mode") == "zoom":
                zoom_drag(gv, d.y())
                return True
            gv.horizontalScrollBar().setValue(gv.horizontalScrollBar().value() - d.x())
            gv.verticalScrollBar().setValue(gv.verticalScrollBar().value() - d.y())
            return True
        if t == QtCore.QEvent.MouseButtonRelease:
            PAN["from"] = None
            return True
        return False

    def run(self, name, page, gv, event):
        if name == "arrow":
            dx, dy = ARROWS[event.key()]
            if not nudge(page, dx * increment(), dy * increment()):
                pan(gv, dx, -dy)
        elif name == "delete":
            delete(page)
        elif name == "overgeometry":
            set_over(not OVER["on"])
        elif name == "escape":
            if OVER["on"]:
                set_over(False)
            elif PAN["on"]:
                set_pan(False)
            else:
                try:        # a dimension moved by code would write a "Drag Dimension" step as it is let go
                    from . import drawdimtools
                    drawdimtools.settle_labels(page)
                except Exception as _fw_err:
                    _fw_log("drawkeys.py:escsettle", _fw_err)
                Gui.Selection.clearSelection()
        elif name == "all":
            select_all(page)
        elif name == "copy":
            copy(page)
        elif name == "cut":
            objs = picked(page)
            if copy(page, objs):
                delete(page, objs, ask=False)          # Cut takes them without asking
        elif name == "paste":
            paste(page)
        elif name == "print":
            QtCore.QTimer.singleShot(0, lambda: print_sheet(page))
        elif name == "previous":
            previous_view(gv)
        elif name == "rebuild":
            from . import drawdocprops
            drawdocprops.release(page.Document)


PAN = {"on": False, "from": None, "mode": "pan"}


def set_pan(on, mode="pan"):
    """Pan (drag moves the sheet) or Zoom In/Out (SolidWorks' View > Modify > Zoom In/Out: drag up zooms in,
    down zooms out) until Esc or a right-click."""
    PAN["on"], PAN["from"], PAN["mode"] = bool(on), None, mode if on else "pan"
    page = D.active_page()
    gv = D.page_view(page) if page is not None else None
    if gv is not None:
        if on:
            gv.viewport().setCursor(Qt.SizeVerCursor if mode == "zoom" else Qt.OpenHandCursor)
        else:
            gv.viewport().unsetCursor()


OVER = {"on": False, "from": None, "band": None}


def set_over(on):
    """Select over Geometry (T) on a sheet: on for the next drag."""
    OVER["on"], OVER["from"] = bool(on), None
    band = OVER.get("band")
    OVER["band"] = None
    if band is not None:
        try:
            band.hide()
            band.deleteLater()
        except Exception as _fw_err:
            _fw_log("drawkeys.py:over band", _fw_err)
    page = D.active_page()
    gv = D.page_view(page) if page is not None else None
    if gv is not None:
        if on:
            gv.viewport().setCursor(Qt.CrossCursor)
        else:
            gv.viewport().unsetCursor()


def box_select(page, a, b, crossing=False, add=False):
    """The sheet's views and annotations in the box from a to b (sheet mm): wholly inside, or touching it when
    crossing. Returns the items picked."""
    from . import drawmenu
    x0, x1 = sorted((a[0], b[0]))
    y0, y1 = sorted((a[1], b[1]))
    got = []
    for o in sheet_items(page):
        try:
            bb = drawmenu.view_box(o)
        except Exception:
            bb = None
        if not bb:
            continue
        inside = x0 <= bb[0] and bb[2] <= x1 and y0 <= bb[1] and bb[3] <= y1
        touch = not (bb[2] < x0 or bb[0] > x1 or bb[3] < y0 or bb[1] > y1)
        if inside or (crossing and touch):
            got.append(o)
    if not add:
        Gui.Selection.clearSelection()
    for o in got:
        Gui.Selection.addSelection(page.Document.Name, o.Name)
    return got


def set_zoom(on):
    set_pan(on, "zoom")


def zoom_drag(gv, dy):
    """Zoom In/Out by a drag of dy pixels (up: in), about the middle of the window."""
    k = 1.01 ** (-dy)
    anchor = gv.transformationAnchor()
    gv.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorViewCenter)
    gv.scale(k, k)
    gv.setTransformationAnchor(anchor)
    return k


def zoom_about_center():
    return App.ParamGet(PARAM).GetBool("ZoomAboutScreenCenter", False)


# =========================================================================== View > User Interface > Rulers
RULER_W = 18
UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8, "um": 0.001}
RULERS = {}                  # id(page view) -> (top ruler, left ruler, viewport filter, margins used)


def rulers_on():
    return App.ParamGet(PARAM).GetBool("Rulers", False)


def ruler_unit():
    """The document's length unit (Document Properties > Units), as SolidWorks' rulers show."""
    try:
        from . import customprops
        u = customprops._doc_unit("length") or "mm"
    except Exception:
        u = "mm"
    return u if u in UNIT_MM else "mm"


def ruler_step(px_per_unit):
    """The tick step in units: the smallest of 1, 2, 5 x 10^n that keeps major ticks >= 50 px apart."""
    import math
    if px_per_unit <= 0:
        return 1.0
    want = 50.0 / px_per_unit
    e = math.floor(math.log10(want))
    for m in (1, 2, 5, 10):
        if m * 10 ** e >= want:
            return float(m * 10 ** e)
    return float(10 ** (e + 1))


class _Ruler(QtWidgets.QWidget):
    """One ruler along the top (horizontal) or the left (vertical) of a sheet window: sheet coordinates from
    the sheet's origin (bottom left), in the document's units, with a mark where the pointer is."""

    def __init__(self, gv, horizontal):
        super().__init__(gv)
        self.gv, self.horizontal = gv, horizontal
        self.setObjectName("SWRulerTop" if horizontal else "SWRulerLeft")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.pointer = None

    def span(self):
        """(first value, last value, pixels per unit) along the ruler, in document units."""
        vp = self.gv.viewport()
        mm = UNIT_MM[ruler_unit()]
        if self.horizontal:
            a, b = self.gv.mapToScene(QtCore.QPoint(0, 0)), self.gv.mapToScene(QtCore.QPoint(vp.width(), 0))
            v0, v1, n = a.x() / D.REZ / mm, b.x() / D.REZ / mm, vp.width()
        else:
            a, b = self.gv.mapToScene(QtCore.QPoint(0, 0)), self.gv.mapToScene(QtCore.QPoint(0, vp.height()))
            v0, v1, n = -a.y() / D.REZ / mm, -b.y() / D.REZ / mm, vp.height()
        return v0, v1, (n / abs(v1 - v0)) if v1 != v0 else 0.0

    def ticks(self):
        """[(pixel along the ruler, value, major)] for the ruler's span."""
        import math
        v0, v1, ppu = self.span()
        step = ruler_step(ppu)
        minor = step / 5.0
        lo, hi = sorted((v0, v1))
        out = []
        k = math.ceil(lo / minor)
        while k * minor <= hi and len(out) < 2000:
            v = k * minor
            px = (v - v0) / (v1 - v0) * (self.width() if self.horizontal else self.height()) if v1 != v0 else 0
            out.append((px, round(v, 6), k % 5 == 0))
            k += 1
        return out

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        try:
            pal = self.palette()
            p.fillRect(self.rect(), pal.color(QtGui.QPalette.Window))
            p.setPen(pal.color(QtGui.QPalette.WindowText))
            f = p.font()
            f.setPointSizeF(7)
            p.setFont(f)
            w = RULER_W
            for px, v, major in self.ticks():
                t = w * (0.6 if major else 0.25)
                text = ("%g" % v) if major else ""
                if self.horizontal:
                    p.drawLine(QtCore.QPointF(px, w), QtCore.QPointF(px, w - t))
                    if text:
                        p.drawText(QtCore.QPointF(px + 2, 8), text)
                else:
                    p.drawLine(QtCore.QPointF(w, px), QtCore.QPointF(w - t, px))
                    if text:
                        p.save()
                        p.translate(8, px - 2)
                        p.rotate(-90)
                        p.drawText(QtCore.QPointF(0, 0), text)
                        p.restore()
            if self.pointer is not None:
                p.setPen(QtGui.QPen(pal.color(QtGui.QPalette.Highlight), 1))
                if self.horizontal:
                    p.drawLine(QtCore.QPointF(self.pointer, 0), QtCore.QPointF(self.pointer, w))
                else:
                    p.drawLine(QtCore.QPointF(0, self.pointer), QtCore.QPointF(w, self.pointer))
            p.setPen(pal.color(QtGui.QPalette.Mid))
            if self.horizontal:
                p.drawLine(0, w - 1, self.width(), w - 1)
            else:
                p.drawLine(w - 1, 0, w - 1, self.height())
        finally:
            p.end()


class _RulerSync(QtCore.QObject):
    """Keeps a sheet window's rulers in step: repainted with the sheet (pan, zoom), the pointer mark moved."""

    def __init__(self, gv):
        super().__init__(gv)
        self.gv = gv

    def eventFilter(self, obj, event):
        try:
            got = RULERS.get(id(self.gv))
            if got is None or not isinstance(event, QtCore.QEvent):
                return False
            top, left = got[0], got[1]
            t = event.type()
            if t == QtCore.QEvent.Paint:
                top.update()
                left.update()
            elif t == QtCore.QEvent.MouseMove:
                pos = event.pos() if hasattr(event, "pos") else event.position().toPoint()
                top.pointer, left.pointer = pos.x(), pos.y()
                top.update()
                left.update()
            elif t == QtCore.QEvent.Leave:
                top.pointer = left.pointer = None
                top.update()
                left.update()
            elif t == QtCore.QEvent.Resize:
                place_rulers(self.gv)
        except Exception as _fw_err:
            _fw_log("drawkeys.py:ruler sync", _fw_err)
        return False


def place_rulers(gv):
    got = RULERS.get(id(gv))
    if got is None:
        return
    top, left, _sync, margins = got
    vg = gv.viewport().geometry()
    if margins:
        top.setGeometry(vg.x(), vg.y() - RULER_W, vg.width(), RULER_W)
        left.setGeometry(vg.x() - RULER_W, vg.y(), RULER_W, vg.height())
    else:                        # over the sheet's top and left edges
        top.setGeometry(vg.x() + RULER_W, vg.y(), vg.width() - RULER_W, RULER_W)
        left.setGeometry(vg.x(), vg.y() + RULER_W, RULER_W, vg.height() - RULER_W)
    top.show()
    left.show()
    top.raise_()
    left.raise_()


def add_rulers(gv):
    """Rulers on one sheet window (SolidWorks puts them outside the sheet: the sheet area moves in)."""
    if gv is None or id(gv) in RULERS:
        return RULERS.get(id(gv))
    margins = True
    try:
        gv.setViewportMargins(RULER_W, RULER_W, 0, 0)
    except Exception:
        margins = False
    top, left = _Ruler(gv, True), _Ruler(gv, False)
    if not margins:
        top.pointer = left.pointer = None
    sync = _RulerSync(gv)
    gv.viewport().installEventFilter(sync)
    RULERS[id(gv)] = (top, left, sync, margins)
    place_rulers(gv)
    gv.destroyed.connect(lambda *_a, k=id(gv): RULERS.pop(k, None))
    return RULERS[id(gv)]


def remove_rulers(gv):
    got = RULERS.pop(id(gv), None)
    if got is None:
        return
    top, left, sync, margins = got
    try:
        gv.viewport().removeEventFilter(sync)
        if margins:
            gv.setViewportMargins(0, 0, 0, 0)
        for w in (top, left):
            w.hide()
            w.deleteLater()
        sync.deleteLater()
    except Exception as _fw_err:
        _fw_log("drawkeys.py:remove rulers", _fw_err)


def _sheet_views():
    out = []
    try:
        for doc in App.listDocuments().values():
            for o in doc.Objects:
                if o.isDerivedFrom("TechDraw::DrawPage"):
                    gv = D.page_view(o)
                    if gv is not None:
                        out.append(gv)
    except Exception as _fw_err:
        _fw_log("drawkeys.py:sheet views", _fw_err)
    return out


def set_rulers(on):
    """View > User Interface > Rulers: on or off for every sheet window (kept for the next session)."""
    App.ParamGet(PARAM).SetBool("Rulers", bool(on))
    try:
        from . import swmenus
        action = swmenus._native_action("FreeWorks_DrawRulers")
        if action is not None and action.isCheckable() and action.isChecked() != bool(on):
            action.blockSignals(True)
            action.setChecked(bool(on))
            action.blockSignals(False)
    except Exception as _fw_err:
        _fw_log("drawkeys.py:rulers check", _fw_err)
    for gv in _sheet_views():
        if on:
            add_rulers(gv)
        else:
            remove_rulers(gv)


# =========================================================================== commands (Edit and View > Modify)
COMMANDS = {
    "FreeWorks_DrawSelectAll": ("Select All", "Selects every view and annotation on the sheet (Ctrl+A).", "edit-select-all"),
    "FreeWorks_DrawCut": ("Cut", "Cuts the picked views and annotations (Ctrl+X).", "edit-cut"),
    "FreeWorks_DrawCopy": ("Copy", "Copies the picked views and annotations (Ctrl+C).", "edit-copy"),
    "FreeWorks_DrawPaste": ("Paste", "Pastes the copied views and annotations at the pointer (Ctrl+V).", "edit-paste"),
    "FreeWorks_DrawDelete": ("Delete", "Deletes the picked views and annotations (Delete).", "edit-delete"),
    "FreeWorks_DrawPreviousView": ("Previous View", "Goes back to the previous zoom of the sheet (Ctrl+Shift+Z).",
                                   "zoom-selection"),
    "FreeWorks_DrawPan": ("Pan", "Drag to move the sheet; Esc or a right-click ends it.", "zoom-border"),
    "FreeWorks_DrawSelectOverGeometry": ("Select over Geometry",
                                         "The next box selection may start on a view or an annotation (T).",
                                         "Std_BoxSelection"),
    "FreeWorks_DrawZoomInOut": ("Zoom In/Out", "Drag up to zoom in, down to zoom out; Esc or a right-click ends it.",
                                "Std_ViewZoomIn"),
    "FreeWorks_DrawRulers": ("Rulers", "Shows or hides the rulers along the top and left of the sheet.",
                             "TechDraw_LengthDimension"),
    "FreeWorks_DrawZoomAboutCenter": ("Zoom About Screen Center",
                                      "The wheel zooms about the middle of the window instead of the pointer.",
                                      "zoom-in"),
}


class _Command:
    def __init__(self, name):
        self.name = name
        self.text, self.tip, self.icon = COMMANDS[name]

    def GetResources(self):
        r = {"MenuText": self.text, "ToolTip": self.tip, "Pixmap": D.pixmap(self.icon)}
        if self.name == "FreeWorks_DrawZoomAboutCenter":
            r["Checkable"] = zoom_about_center()
        elif self.name == "FreeWorks_DrawRulers":
            r["Checkable"] = rulers_on()
        return r

    def IsActive(self):
        page = D.active_page()
        if page is None or not D.sheet_shown(page):
            return False
        n = self.name
        if n in ("FreeWorks_DrawCut", "FreeWorks_DrawCopy", "FreeWorks_DrawDelete"):
            return bool(picked(page)) or (n == "FreeWorks_DrawDelete" and bool(drawlinedel.picked(page.Document)))
        if n == "FreeWorks_DrawPaste":
            return CLIP["doc"] == page.Document.Name and bool(CLIP.get("snaps"))
        if n == "FreeWorks_DrawPreviousView":
            gv = D.page_view(page)
            return gv is not None and bool(HISTORY.get(id(gv)))
        return True

    def Activated(self, checked=None):
        page = D.active_page()
        if page is None:
            return
        gv = D.page_view(page)
        n = self.name
        if n == "FreeWorks_DrawSelectAll":
            select_all(page)
        elif n == "FreeWorks_DrawCut":
            objs = picked(page)
            if copy(page, objs):
                delete(page, objs, ask=False)          # Cut takes them without asking
        elif n == "FreeWorks_DrawCopy":
            copy(page)
        elif n == "FreeWorks_DrawPaste":
            paste(page)
        elif n == "FreeWorks_DrawDelete":
            delete(page)
        elif n == "FreeWorks_DrawPreviousView" and gv is not None:
            previous_view(gv)
        elif n == "FreeWorks_DrawPan":
            set_pan(True)
        elif n == "FreeWorks_DrawZoomInOut":
            set_zoom(True)
        elif n == "FreeWorks_DrawSelectOverGeometry":
            set_over(True)
        elif n == "FreeWorks_DrawZoomAboutCenter":
            on = (not zoom_about_center()) if checked is None else bool(checked)
            App.ParamGet(PARAM).SetBool("ZoomAboutScreenCenter", on)
        elif n == "FreeWorks_DrawRulers":
            set_rulers(not rulers_on())          # a toggle from any route (menu, toolbar, macro)


# --------------------------------------------------------------------------- dragging a view
DRAG_OPTION = ("Performance", "Show contents while dragging drawing view")


def show_contents_while_dragging():
    """System Options > Drawings > Performance > Show contents while dragging drawing view (default on)."""
    return bool(D.system_option(DRAG_OPTION[0], DRAG_OPTION[1], True))


def on_annotation_text(gv, pos):
    """The press is on a dimension's or balloon's text (found from their positions, not from sheet items:
    touching TechDraw's dimension items while it drags one aborted FreeCAD)."""
    page = _page_of(gv)
    if page is None:
        return False
    try:
        x, y = D.to_sheet(gv.mapToScene(pos))
        for o in page.Views:
            if o.TypeId not in ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon"):
                continue
            v = None
            if o.TypeId == "TechDraw::DrawViewDimension":
                for rv, _s in o.References2D or []:
                    v = rv
                    break
            else:
                v = getattr(o, "SourceView", None)
            if v is None:
                continue
            x0, y0 = D.view_position(v)
            if abs(x0 + float(o.X) - x) <= 8.0 and abs(y0 + float(o.Y) - y) <= 4.0:
                return True
    except Exception:
        return False
    return False


def view_item_at(gv, pos):
    """The sheet item of the drawing view (not an annotation) under a viewport point, with its object."""
    page = _page_of(gv)
    if page is None:
        return None, None
    doc = page.Document
    # gv.items(pos) holds the view's own item too (its group): QGraphicsItem.parentItem() is not used, as in
    # PySide 6.8 it hands the parent's wrapper to Python, which then deletes TechDraw's view item when the
    # wrapper goes (a view drag ended FreeCAD: "pure virtual method called", PC handcheck-viewalign-b 11-13)
    passed = set()                      # annotations whose squares hold the point but that draw nothing there
    for it in gv.items(pos):
        try:
            name = it.data(1)
        except Exception:
            name = None
        if name and str(name) not in passed:
            o = doc.getObject(str(name))
            if o is not None and drawcrop.crop_name(o):
                continue                    # the profile or outline of a crop: the view under it
            if o is not None and o.TypeId == "TechDraw::DrawViewSymbol" and getattr(o, "SWAnnotation", ""):
                # an annotation's square reaches as far as its leader: the drag takes what is drawn under the
                # pointer, as a click does (drawselfilter)
                from . import drawselfilter
                if not drawselfilter.drawn_at(o, D.to_sheet(gv.mapToScene(pos))):
                    passed.add(str(name))
                    continue
            if o is not None and o.isDerivedFrom("TechDraw::DrawView") and o.TypeId not in SKIP and \
                    not o.isDerivedFrom("TechDraw::DrawViewDimension") and \
                    not o.isDerivedFrom("TechDraw::DrawViewBalloon") and \
                    not o.isDerivedFrom("TechDraw::DrawViewAnnotation") and \
                    not o.isDerivedFrom("TechDraw::DrawLeaderLine") and \
                    not o.isDerivedFrom("TechDraw::DrawRichAnno"):
                return it, o
    return None, None


def hatched_view(o):
    """The view of the area hatch o, else None."""
    if getattr(o, "SWAnnotation", "") != "AreaHatch":
        return None
    view = o.Document.getObject(getattr(o, "SWHatchView", "") or "")
    return view if view is not None and view.isDerivedFrom("TechDraw::DrawViewPart") else None


def drag_target(o):
    """What a drag of view o moves, as SolidWorks: the view, or the whole projection group when it is the
    group's front (anchor) view; with the axis a projected view keeps ("x", "y" or None). A cropped view: its crop. An area
    hatch: the view that it lies in."""
    view = hatched_view(o)
    if view is not None:
        return drag_target(view)
    crop = drawcrop.mover(o)
    if crop is not o:
        return crop, None
    for g in o.InList:
        if g.TypeId == "TechDraw::DrawProjGroup":
            kind = str(getattr(o, "Type", ""))
            if kind == "Front":
                return g, None
            if kind in ("Left", "Right", "Rear"):
                return o, "x"
            if kind in ("Top", "Bottom"):
                return o, "y"
            return o, None
    return o, None


def _item_of(it, name):
    """The sheet item of view name, in it's scene (found by name: no parentItem(), see view_item_at)."""
    try:
        if it.data(1) == name:
            return it
        sc = it.scene()
    except Exception:
        return None
    for x in (sc.items() if sc is not None else []):
        try:
            if x.data(1) == name:
                return x
        except Exception as _fw_err:
            _fw_log("drawkeys.py:655", _fw_err)
    return None


class ViewDrag:
    """Dragging a drawing view, as SolidWorks: a press anywhere on the view (its lines and faces too, not only
    TechDraw's frame) and a drag moves it (a projection group with its front view, a projected view along its
    alignment). With System Options > Drawings > Performance > Show contents while dragging drawing view off,
    the view shows only its frame until it is dropped.
    No sheet item is kept between events (TechDraw rebuilds them, e.g. when a pick opens the Drawing View PM, and
    a kept handle to a deleted item crashes): items are found again by their view's name."""
    THRESHOLD = 4                # pixels before a press becomes a drag (a click still picks)

    def __init__(self):
        self.state = None
        self.still = None            # the sheet's viewport, not drawn between the release and the drop
        self.quiet = None            # (sheet view, names) of the squares that let this press through
        self.drop = QtCore.QTimer()
        self.drop.setSingleShot(True)
        self.drop.timeout.connect(self.end)

    def item(self):
        st = self.state
        if not st or not st["name"]:
            return None
        try:
            for it in st["gv"].scene().items():
                if it.data(1) == st["name"]:
                    return it
        except Exception as _fw_err:
            _fw_log("drawkeys.py:683", _fw_err)
        return None

    def handle(self, obj, event):
        try:
            t = event.type()
            if t == QtCore.QEvent.MouseButtonPress:
                self.end(commit=False)
                if event.button() == Qt.LeftButton and event.modifiers() == Qt.NoModifier and not D.busy():
                    self.press(obj, event)
                return False
            st = self.state
            if st is None:
                return False
            if t == QtCore.QEvent.MouseMove:
                if not (event.buttons() & Qt.LeftButton):
                    self.end(commit=False)
                    return False
                pt = event.position().toPoint()
                if st["mode"] is None:
                    if (pt - st["press"]).manhattanLength() < self.THRESHOLD:
                        return False
                    page = _page_of(st["gv"])
                    st["steps"] = page.Document.UndoCount if page is not None else 0
                    st["places"] = {o.Name: (float(o.X), float(o.Y)) for o in getattr(page, "Views", ())
                                    if hasattr(o, "X")}
                    it = self.resolve()
                    if st["mode"] == "still":
                        return True
                    if it is None:
                        st["mode"] = "native"           # nothing of the add-on's: whatever TechDraw drags
                        return False
                    if not show_contents_while_dragging():
                        self.hide_contents(it)
                if st["mode"] == "ours":
                    self.follow(event.globalPosition().toPoint())
                    return True
                return st["mode"] == "still"
            if t == QtCore.QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
                if self.quiet is not None:
                    QtCore.QTimer.singleShot(0, self.loud_squares)
                if st["mode"] is None:
                    self.state = None           # a click: nothing moved
                else:
                    self.drop.start(0)          # after TechDraw has had the release
                    it = self.item() if st["mode"] == "ours" else None
                    if it is not None:          # back where it was: TechDraw would make an Undo step of its own
                        self.still = st["gv"].viewport()
                        self.still.setUpdatesEnabled(False)
                        it.setPos(st["start"])
                        self.outlines(QtCore.QPointF(0, 0))
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: view drag: %s\n" % error)
            self.state = None
        return False

    def press(self, viewport, event):
        """Only the press is noted here: no sheet item is touched before TechDraw has had the press (doing so
        lost the pick of a view clicked inside its frame), unless it would go to the empty part of an annotation's
        square."""
        gv = viewport.parent()
        if not isinstance(gv, QtWidgets.QGraphicsView):
            return
        pos = event.position().toPoint()
        self.quiet_squares(gv, pos)
        page = _page_of(gv)
        if page is not None:
            drawcrop.place(page)
        self.state = {"gv": gv, "name": None, "start": None, "press": pos, "gpress": event.globalPosition().toPoint(),
                      "obj": None, "axis": None, "mode": None, "hidden": None, "delta": QtCore.QPointF(0, 0)}

    def resolve(self):
        """At the start of a drag: the view pressed on, what the drag moves, and whether TechDraw already moves
        it (a press on its frame) or the add-on does (a press on its lines or faces)."""
        st = self.state
        if on_annotation_text(st["gv"], st["press"]):
            return None          # a dimension's or balloon's text: TechDraw drags it (its items are not touched)
        it, o = view_item_at(st["gv"], st["press"])
        if it is None:
            return None
        target, axis = drag_target(o)
        hatch = hatched_view(o) is not None
        if hatch:                           # back over its area: TechDraw moved it by the first pixels
            it.setPos(float(o.X) * D.REZ, -float(o.Y) * D.REZ)
        if getattr(target, "LockPosition", False) or not hatch and getattr(o, "LockPosition", False):
            st["mode"] = "still" if hatch else None         # (a hatch does not leave its area)
            return None
        tit = _item_of(it, target.Name) or it
        st.update(name=str(tit.data(1)), obj=target, axis=axis)
        top = target.TypeId == "TechDraw::DrawProjGroup" or \
            not any(g.TypeId == "TechDraw::DrawProjGroup" for g in target.InList)
        if top:                             # its item sits on the sheet (not inside a projection group's)
            home = QtCore.QPointF(float(target.X) * D.REZ, -float(target.Y) * D.REZ)
            moved = (tit.pos() - home).manhattanLength() > 0.5
        else:
            moved = False
        st["start"] = QtCore.QPointF(tit.pos()) if not moved else \
            QtCore.QPointF(float(target.X) * D.REZ, -float(target.Y) * D.REZ)
        st["mode"] = "native" if moved and target.TypeId != "TechDraw::DrawViewSymbol" else "ours"
        if drawcrop.is_crop(target):
            drawcrop.place(_page_of(st["gv"]))      # TechDraw has moved the view in its frame by the first pixels
            names = drawcrop.outlines(target)
            st["with"] = {x.data(1): QtCore.QPointF(x.pos()) for x in st["gv"].scene().items() if x.data(1) in names}
        return tit

    def quiet_squares(self, gv, pos):
        """An annotation's square reaches as far as its leader: the squares that draw nothing at pos let the press
        through to what is drawn there (a view, a dimension, another annotation) until the button is up."""
        self.loud_squares()
        page = _page_of(gv)
        if page is None:
            return
        from . import drawselfilter
        names = drawselfilter.empty_squares(page, D.to_sheet(gv.mapToScene(pos)))
        for it in gv.items(pos):
            if str(it.data(1) or "") in names:
                it.setAcceptedMouseButtons(Qt.NoButton)
            elif it.type() == CAPTION and it.boundingRect().width() <= 8.0:
                it.setAcceptedMouseButtons(Qt.NoButton)
        if names:
            self.quiet = (gv, names)

    def loud_squares(self):
        """The squares take presses again."""
        if self.quiet is None:
            return
        (gv, names), self.quiet = self.quiet, None
        try:
            for it in gv.scene().items():
                if str(it.data(1) or "") in names:
                    it.setAcceptedMouseButtons(Qt.AllButtons)
        except RuntimeError as error:                   # the sheet was closed
            _fw_log("drawkeys.py:loud_squares", error)

    def follow(self, gpt):
        st = self.state
        # the pointer's own travel on the screen (a sheet window that shifts under it, e.g. as the Drawing View
        # PM opens beside it, does not throw the view off)
        gv = st["gv"]
        tr = gv.transform()
        sx, sy = tr.m11() or 1.0, tr.m22() or 1.0
        px = gpt - st["gpress"]
        d = QtCore.QPointF(px.x() / sx, px.y() / sy)
        if st["axis"] == "x":
            d.setY(0)
        elif st["axis"] == "y":
            d.setX(0)
        st["delta"] = d
        it = self.item()
        if it is None:
            return
        h, v = gv.horizontalScrollBar().value(), gv.verticalScrollBar().value()
        it.setPos(st["start"] + d)
        self.outlines(d)
        gv.horizontalScrollBar().setValue(h)       # the sheet stays still under the pointer (the scene grows
        gv.verticalScrollBar().setValue(v)         # as the view nears its edge)
        if st["hidden"] is not None:
            # TechDraw draws the view again as it moves (new, visible items): only the frame stays shown
            for c in it.childItems():
                if c.data(0) != "SWDragFrame" and c.isVisible():
                    c.setVisible(False)

    def outlines(self, d):
        """A crop's profile mask and jagged outline, moved by d with it."""
        starts = self.state.get("with")
        for x in (self.state["gv"].scene().items() if starts else ()):
            if x.data(1) in starts:
                x.setPos(starts[x.data(1)] + d)

    def hide_contents(self, it):
        st = self.state
        rect = it.childrenBoundingRect()
        st["hidden"] = []
        for c in it.childItems():
            st["hidden"].append(c.isVisible())
            c.setVisible(False)
        frame = QtWidgets.QGraphicsRectItem(rect, it)
        pen = QtGui.QPen(QtGui.QColor(90, 90, 90))
        pen.setStyle(Qt.DashLine)
        pen.setCosmetic(True)
        frame.setPen(pen)
        frame.setData(0, "SWDragFrame")

    def let_go(self):
        """The press that was noted went to a page that places something by clicks: nothing to drag."""
        self.end(commit=False)
        self.loud_squares()

    def end(self, commit=True):
        still, self.still = self.still, None
        try:
            if still is not None:
                still.setUpdatesEnabled(True)   # drawn again after the drop
        except RuntimeError as error:           # the sheet was closed
            _fw_log("drawkeys.py:drag end", error)
        st = self.state
        if not st:
            return
        it = self.item()
        self.state = None
        if it is not None and st["hidden"] is not None:
            kids = [c for c in it.childItems() if c.data(0) != "SWDragFrame"]
            for c in it.childItems():
                if c.data(0) == "SWDragFrame" and c.scene() is not None:
                    c.scene().removeItem(c)
            if len(kids) == len(st["hidden"]):
                for c, visible in zip(kids, st["hidden"]):
                    c.setVisible(visible)
            else:
                for c in kids:
                    c.setVisible(True)
        if st["mode"] == "ours":
            d = st["delta"]
            dx, dy = d.x() / D.REZ, -d.y() / D.REZ
            if commit and (abs(dx) > 1e-6 or abs(dy) > 1e-6):
                # where the item was put, not X + the drag: TechDraw itself writes X/Y from a moved item on the
                # release, and adding the drag on top of that landed the view twice as far (dragview off/on)
                at = st["start"] + d
                o, old = st["obj"], st["places"].get(st["obj"].Name)
                if old is not None and (abs(float(o.X) - old[0]) > 1e-6 or abs(float(o.Y) - old[1]) > 1e-6):
                    o.X, o.Y = old      # TechDraw wrote them in no undo step: Undo would bring the drop back
                for v in o.Views if drawcrop.is_crop(o) else ():        # and the place of the view in its crop
                    old = st["places"].get(v.Name)
                    if old is not None and (abs(float(v.X) - old[0]) > 1e-6 or abs(float(v.Y) - old[1]) > 1e-6):
                        v.X, v.Y = old
                self.commit(o, dx, dy, (at.x() / D.REZ, -at.y() / D.REZ))
            elif it is not None:
                it.setPos(st["start"])
        elif commit:
            self.native_done(st)

    def native_done(self, st):
        """TechDraw moved a view itself (a press on its frame) and wrote its X / Y in no undo step: the same move
        again as one."""
        page = _page_of(st["gv"])
        if page is None or page.Document.UndoCount != st["steps"]:
            return
        for o in page.Views:
            old = st["places"].get(o.Name)
            if old is None or o.TypeId in OWN_DRAG:
                continue
            new = (float(o.X), float(o.Y))
            if abs(new[0] - old[0]) > 1e-6 or abs(new[1] - old[1]) > 1e-6:
                o.X, o.Y = old
                self.commit(o, new[0] - old[0], new[1] - old[1], new)
                return

    @staticmethod
    def commit(o, dx, dy, at=None):
        from . import drawviewcmds
        doc = o.Document
        # SolidWorks drops a moved view at once: only its place changed, so its lines are not worked out again
        # (TechDraw marks the view to rebuild on any X/Y change; that hidden-line run took 0.8 s on a 50-part view)
        quiet = "Touched" not in o.State
        before = App.getActiveTransaction()     # a PropertyManager open beside the sheet (picked with the press)
        held = drawleaderstay.hold([o])
        doc.openTransaction("Move")
        try:
            for g in o.InList:
                if g.TypeId == "TechDraw::DrawProjGroup" and getattr(g, "AutoDistribute", False):
                    g.AutoDistribute = False        # a projected view placed by hand stays where it is dropped
                    quiet = False
            drawviewcmds.put(o, at or (float(o.X) + dx, float(o.Y) + dy))
            if drawleaderstay.put(held) or drawcrop.is_crop(o):
                quiet = False
        finally:
            doc.commitTransaction()
            if before:
                doc.openTransaction(before[0])      # its own step goes on: its Cancel does not reach the move
        _moved([o])
        if quiet:
            try:
                o.purgeTouched()
            except Exception as _fw_err:
                _fw_log("drawkeys.py:commit", _fw_err)
        if any("Touched" in x.State for x in doc.Objects):
            doc.recompute()


_FILTER = []
_DRAG = []


def _drag():
    if not _DRAG:
        _DRAG.append(ViewDrag())
    return _DRAG[0]


def hook(gv=None):
    """One application filter: keys reach whichever widget of the sheet window has the keyboard, and the
    mouse on any sheet (pan, dragging a view)."""
    if not _FILTER:
        _FILTER.append(SheetKeys())
        E = QtCore.QEvent
        try:
            from . import events            # the add-on's one application filter
            events.register("draw.keys", (E.Wheel, E.MouseButtonPress, E.MouseMove, E.MouseButtonRelease,
                                          E.ShortcutOverride, E.KeyPress), _FILTER[0].eventFilter)
        except ImportError:
            QtWidgets.QApplication.instance().installEventFilter(_FILTER[0])


def register():
    hook()
    for name in COMMANDS:
        if name not in Gui.listCommands():
            Gui.addCommand(name, _Command(name))
