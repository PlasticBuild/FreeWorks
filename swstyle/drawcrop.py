# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: a cropped view moves, is picked and is dimensioned as in SolidWorks.

A crop is a TechDraw clip frame (Crop) with the view in it, and the view's X and Y are its place in that frame. What is not a
rectangle is a paper-white mask over the frame, and a jagged outline is a symbol on it.

- A drag or an arrow key moved the view in its frame: the picture went behind the frame's edge and the cropped view stayed
  where it was. It moves the crop (mover).
- The mask took every click on the view. Mask and outline let them through to the view.
- The frame cut off the view's dimensions and balloons too. Their sheet items are taken out of the view's into the frame's, or
  the mask's, so they are drawn whole. A dimension with nothing of what it measures inside the crop stays behind the frame.
- FreeCAD 26.3 draws a view that is almost in line with another one, or with the middle of its own crop, in line with it. In a
  crop that moved the picture by up to 2 mm, and the next click on the view wrote this place into the file, in no Undo step.
  FreeCAD does it when the sheet item says that it is being moved, so the item of a view in a crop does not say so.

Only sheet items are changed (place), nothing in the document.
"""

import FreeCAD as App
from PySide import QtCore, QtWidgets

OWN_ITEMS = "TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon"      # drawn in their view's sheet item, at its middle
_SEEN = {}              # (document, sheet) name -> (document edits seen, sheet scene) at the last place()
_OUT = set()            # the sheets that had crops: Undo of one leaves a dimension's item where the crop had it, a moment later
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def is_crop(o):
    return o.TypeId == "TechDraw::DrawViewClip" and o.Name.startswith("Crop")


def crop_name(o):
    """The name of the crop whose profile mask or jagged outline o is, else ""."""
    return getattr(o, "SWCropMaskOf", "") or getattr(o, "SWCropJaggedOf", "")


def mover(o):
    """What moves when o is moved on the sheet: the crop it is in, else o."""
    return next((c for c in o.InList if is_crop(c)), o)


def outlines(clip):
    """The names of the profile mask and the jagged outline of a crop: they follow it by an expression."""
    return [o.Name for o in clip.InList if crop_name(o) == clip.Name]


def whole(objs):
    """objs, each cropped view among them with its crop, profile mask and jagged outline (for Copy and a move to a sheet)."""
    out = []
    for o in objs:
        clip = o.Document.getObject(crop_name(o)) if crop_name(o) else mover(o) if not is_crop(o) else o
        parts = [o]
        if clip is not None and is_crop(clip):
            parts = list(clip.Views) + [clip] + [clip.Document.getObject(n) for n in outlines(clip)]
        out += [p for p in parts if p not in out]
    return out


def is_part(o):
    """o goes where a crop goes: a view in one, a profile mask or an outline."""
    return bool(crop_name(o)) or mover(o) is not o


def rejoin(copies):
    """The masks and outlines among pasted copies follow the pasted crop, a mask above the lines."""
    for o in copies:
        for prop in ("X", "Y") if crop_name(o) else ():
            o.setExpression(prop, "%s.%s" % (crop_name(o), prop))
        if getattr(o, "SWCropMaskOf", ""):
            o.ViewObject.StackOrder = 50            # (Paste after Cut makes it again without its display properties)


def _view_of(o):
    """The view that dimension or balloon o belongs to."""
    if o.TypeId == "TechDraw::DrawViewDimension":
        return next((v for v, _subs in o.References2D or ()), None)
    return getattr(o, "SourceView", None)


def _inside(o, v, clip):
    """False when o is a dimension and nothing of what it measures is in the crop."""
    refs = [s for _v, subs in getattr(o, "References2D", None) or () for s in (subs if isinstance(subs, (list, tuple)) else [subs])]
    if not refs:
        return True
    from . import drawviews as DV
    k, w, h = DV.view_scale(v), float(clip.Width) / 2, float(clip.Height) / 2
    x, y = float(v.X), float(v.Y)
    for sub in refs:
        try:
            b = (v.getEdgeByIndex(int(sub[4:])) if sub.startswith("Edge") else v.getVertexByIndex(int(sub[6:]))).BoundBox
        except Exception:               # lost: it says so with its text
            return True
        if x + b.XMin * k <= w and x + b.XMax * k >= -w and y + b.YMin * k <= h and y + b.YMax * k >= -h:
            return True
    return False


def _shown(v):
    vo = getattr(v, "ViewObject", None)
    return vo is None or bool(vo.Visibility)


def _carriers(page):
    """{dimension or balloon: the crop or mask whose item it goes into} for page's cropped views."""
    out, masks = {}, {crop_name(o): o.Name for o in page.Views if getattr(o, "SWCropMaskOf", "")}
    for o in page.Views:
        if o.TypeId not in OWN_ITEMS:
            continue
        v = _view_of(o)
        clip = mover(v) if v is not None and _shown(v) else None        # a hidden view's go with it
        if clip is not None and clip is not v and _inside(o, v, clip):
            out[o.Name] = masks.get(clip.Name, clip.Name)
    return out


def place(page, edits=None):
    """The items of page's cropped views as they belong. edits: the count of document edits, for a call that has nothing to do
    when it is the one of the last call."""
    from . import drawings as D, tdscene
    key = page.Document.Name, page.Name
    views = {v.Name: v for c in page.Views if is_crop(c) for v in c.Views}
    if not views and key not in _OUT:
        return
    scene = tdscene.scene_for_page(page)
    frames = {c.Name: _shown(c) for c in page.Views if is_crop(c)}
    frames.update({o.Name: _shown(o) and frames.get(crop_name(o), True) for o in page.Views if crop_name(o)})
    seen = edits, id(scene), tuple(_shown(v) for v in views.values()), tuple(frames.values())
    if scene is None or edits is not None and _SEEN.get(key) == seen:
        return
    flags = QtWidgets.QGraphicsItem.GraphicsItemFlag
    items = {str(it.data(1)): it for it in scene.items() if it.data(1)}
    _SEEN[key] = seen if all(frames.values()) else None     # a double-click on the sheet's name shows a hidden crop's outline
    for name, shown in frames.items():          # (FreeCAD leaves a hidden crop on the sheet, and in the PDF)
        if name in items and items[name].isVisible() != shown:
            items[name].setVisible(shown)
            crop = page.Document.getObject(name)
            if shown and is_crop(crop):         # hidden since the file was opened: TechDraw has not drawn it yet
                crop.recompute()
    for name, v in views.items():
        it = items.get(name)
        if it is None:
            continue
        home = QtCore.QPointF(float(v.X) * D.REZ, -float(v.Y) * D.REZ)
        if it.flags() & flags.ItemSendsGeometryChanges:
            it.setFlag(flags.ItemSendsGeometryChanges, False)
            it.setFlag(flags.ItemSendsScenePositionChanges, False)
        if (it.pos() - home).manhattanLength() > 1e-6:
            it.setPos(home)
    for o in page.Views:
        it = items.get(o.Name) if crop_name(o) else None
        if it is not None and it.acceptedMouseButtons() != QtCore.Qt.NoButton:
            it.setAcceptedMouseButtons(QtCore.Qt.NoButton)
            it.setAcceptHoverEvents(False)
            it.setFlag(flags.ItemIsSelectable, False)
    into = _carriers(page)
    for o in page.Views:
        carrier = into.get(o.Name)
        it = items.get(o.Name) if o.TypeId in OWN_ITEMS else None
        view = items.get(getattr(_view_of(o), "Name", "")) if it is not None else None
        parent = items.get(carrier) if carrier else view
        if view is None or parent is None:
            continue
        # (not parentItem(): PySide then deletes TechDraw's item. TechDraw puts it back into the view's itself, as at Undo)
        if not parent.isAncestorOf(it) or carrier and view.isAncestorOf(it):
            it.setParentItem(parent)
        at = view.pos() if carrier else QtCore.QPointF(0, 0)
        if (it.pos() - at).manhattanLength() > 1e-6:
            it.setPos(at)
    _OUT.add(key)


# --------------------------------------------------------------------------- at once after a dimension or crop is made or goes
class _Observer:
    waiting = set()             # names of documents

    def slotCreatedObject(self, obj):
        self.later(obj)

    def slotDeletedObject(self, obj):
        self.later(obj)

    def slotStartSaveDocument(self, doc, _file):
        from . import savenote
        for o in doc.findObjects("TechDraw::DrawViewClip"):     # FreeCAD writes "shown" for a hidden one, and opens it so
            if o.Visibility != _shown(o):
                savenote.note(o, "Visibility", _shown(o))

    def later(self, obj):
        if obj.TypeId in OWN_ITEMS or obj.TypeId == "TechDraw::DrawViewClip" or crop_name(obj):
            if not self.waiting:
                QtCore.QTimer.singleShot(0, self.run)
            self.waiting.add(obj.Document.Name)

    def run(self):
        names, _Observer.waiting = self.waiting, set()
        for name in names:
            doc = App.listDocuments().get(name)
            for page in doc.findObjects("TechDraw::DrawPage") if doc is not None else ():
                try:
                    place(page)
                except Exception as error:
                    _fw_log("drawcrop.py:place", error)


_OBSERVER = []


def install():
    if not _OBSERVER:
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])
