# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: a part's configurations in its drawing views, as SolidWorks.

- Model View and the Drawing View PM: Reference Configuration lists the part's configurations (its
  ConfigurationManager / design table), the active one first picked. Drawing View Properties has SolidWorks'
  Configuration information: "Use model's "in-use" or last saved configuration" / "Use named configuration".
- A view of another configuration than the part's active one draws a copy of the part as that configuration shows
  it (a "configuration shape", FwPartConfigShape, kept hidden in the drawing). It is read by showing that
  configuration in the part for a moment, then the active one again, and read again when the part rebuilds.
  The part window keeps showing its own configuration.
- A view that was given a configuration by name keeps it (SWNamedConfiguration): it goes on drawing the part itself while the
  part shows that configuration, and gets such a copy as soon as the part shows another one. A renamed configuration is
  followed, also by a drawing that was closed (the part keeps the older names). One that is gone: a message, once.
- A model without a table has one configuration, Default: a view made then is given that name too, so it stays with Default
  when the first other configuration is made. An older drawing's views get the name when that happens and the drawing is open.
- Copies are read again when the part rebuilds, and after an opening when the part was saved later than the drawing.
- The drawing code that asks a view for its model (drawviews.source_shapes) gets the part's bodies back for such a
  view, so BOMs, Model Items, balloons, the View Palette and Open Part work as on any part view.

(Assemblies have the same through the assemblies thread's asmdrawing view models; this file only acts on parts.)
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
from PySide import QtCore, QtWidgets

KIND = "FwPartConfigShape"
IN_USE = "Use model's \"in-use\" or last saved configuration"
NAMED = "Use named configuration:"
NAMED_PROP = "SWNamedConfiguration"
FIRST = "Default"               # the only configuration of a model without a table
WAS = "FreeWorks:CfgWas:"       # in the part's Meta: a configuration's older names, one per line
_BUSY = [False]
_RENAMED = []           # (part's name, old, new) in this session: Undo brings an old name back
_GONE = set()           # (drawing's name, part's name, configuration) the user has been told of
_WAITING = {}           # part's name -> (part, the drawings to look at)
_NEW_TABLE = set()      # the parts and assemblies whose first table was just made


# --------------------------------------------------------------------------- the part's configurations

def _fw_xs(v):
    """v's XSource as its model(s) (drawviews.xsource: an assembly view's model parts read back as the model)."""
    from . import drawviews as DV
    return DV.xsource(v)

def _table(doc):
    try:
        from . import configmanager
        return configmanager.table(doc)
    except Exception as _fw_err:
        _fw_log("drawpartcfg.py:51", _fw_err)
        return None


def is_assembly(doc):
    return doc is not None and any(o.TypeId == "Assembly::AssemblyObject" for o in doc.Objects)


def configurations(doc):
    """([names], active) of a part document's configurations; ([], None) without a configuration table (and for
    assemblies, which asmdrawing handles)."""
    if doc is None or is_assembly(doc):
        return [], None
    t = _table(doc)
    if t is None:
        return [], None
    names = t.names()
    return names, (t.active() if names else None)


def _model_shapes(doc):
    from . import drawings as D
    return [o for o in D.model_shapes(doc) if getattr(o, "TypeId", "") != "Spreadsheet::Sheet"]


def config_shape(doc, name):
    """The part's shape as configuration name shows it (a copy), or None."""
    import Part
    t = _table(doc)
    if name not in (t.names() if t is not None else [FIRST]):
        return None
    from .cleanfiles import _keep_modified, _modified
    active, was = t.active() if t is not None else FIRST, _modified(doc)
    _BUSY[0] = True
    try:
        if name != active:
            setattr(t.sheet, t.prop, name)
            doc.recompute()
        shapes = []
        for o in _model_shapes(doc):
            try:
                if not o.Shape.isNull():
                    shapes.append(o.Shape.copy())
            except Exception as _fw_err:
                _fw_log("drawpartcfg.py:92", _fw_err)
        return Part.makeCompound(shapes) if shapes else None
    finally:
        if name != active:
            try:
                setattr(t.sheet, t.prop, active)
                doc.recompute()
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: configuration back to %s: %s\n" % (active, error))
        _BUSY[0] = False
        _keep_modified(doc, was)                # put back as it was: the part has not changed


# --------------------------------------------------------------------------- the configuration shapes
def is_config_shape(o):
    return o is not None and getattr(o, "SWKind", "") == KIND


def part_of(o):
    """The part document a configuration shape was read from (open), else None."""
    model = getattr(o, "SWModel", None)
    if model is not None:
        return model.Document
    name, path = getattr(o, "SWPartDoc", ""), getattr(o, "SWPartFile", "")
    import os
    moved = None
    for d in App.listDocuments().values():
        try:
            if d.Name == name or (path and d.FileName and os.path.normcase(d.FileName) == os.path.normcase(path)):
                return d
            mine = o.Document.FileName          # the part and its drawing were moved together
            if path and mine and d.FileName and d is not o.Document and os.path.dirname(d.FileName) == os.path.dirname(mine) \
                    and os.path.basename(d.FileName) == path.replace("\\", "/").rsplit("/", 1)[-1]:
                moved = d
        except Exception as _fw_err:
            _fw_log("drawpartcfg.py:111", _fw_err)
    return moved


def named(v):
    """The configuration view v was given by name, "" when it goes with the part's."""
    return getattr(v, NAMED_PROP, "") if NAMED_PROP in v.PropertiesList else ""


def set_named(v, name):
    if NAMED_PROP not in v.PropertiesList:
        if not name:
            return
        v.addProperty("App::PropertyString", NAMED_PROP, "FreeCAD", "the configuration this view was given by name")
        v.setPropertyStatus(NAMED_PROP, "Hidden")
    if getattr(v, NAMED_PROP) != name:
        setattr(v, NAMED_PROP, name)


def placed(v, name=None):
    """A new view of a model: it keeps the configuration picked on the Model View page, else the one in use, also when the
    part or the assembly shows another one later. (A flat pattern shows one body, a configuration's copy the whole part.)"""
    if getattr(v, "SWFlatPattern", False):
        return
    try:
        table = next((_table(o.Document) for o in _raw(v) if o.Document is not v.Document), None)
        if table is None:
            name = FIRST if any(o.Document is not v.Document for o in _raw(v)) else ""
        elif (name or table.active()) in table.names():
            name = name or table.active()
        else:
            name = ""
        if name:
            set_named(v, name)
    except Exception as _fw_err:
        _fw_log("drawpartcfg.py:placed", _fw_err)


def now(doc, name):
    """What the configuration name of a part or an assembly is called now, None when it is gone."""
    table = _table(doc)
    names = table.names() if table is not None else [FIRST]
    if name in names:
        return name
    meta = dict(doc.Meta or {})
    for other in names:
        if name in meta.get(WAS + other, "").split("\n"):
            return other
    for part, old, new in reversed(_RENAMED):
        if part == doc.Name and new == name and old in names:
            return old
    return None


def first_table(doc):
    """doc gets its first table: a view that was made before configurations had names shows Default from now on."""
    drawings = [d for d in App.listDocuments().values() if _unnamed(d, doc)]
    if drawings:
        _NEW_TABLE.add(doc.Name)
        for d in drawings:
            _look_later(doc, d)


def _unnamed(drawing, doc):
    """The drawing's views of doc that never had a configuration's name and are not drawn from another view."""
    from . import asmdrawing, drawselect
    return [v for v in drawing.findObjects("TechDraw::DrawViewPart")
            if NAMED_PROP not in v.PropertiesList and not getattr(v, "SWFlatPattern", False)
            and v.TypeId not in ("TechDraw::DrawViewSection", "TechDraw::DrawViewDetail", "TechDraw::DrawComplexSection")
            and any(o.Document is doc for o in _raw(v)) and asmdrawing.model_of(v) is None and drawselect.parent_of(v) is None]


def model_changed(v, doc):
    """Replace Model: a view keeps its configuration when the new model doc has one of that name, else it takes the one in use."""
    if NAMED_PROP not in v.PropertiesList or not named(v):
        return
    table = _table(doc)
    names = table.names() if table is not None else [FIRST]
    if named(v) not in names:
        set_named(v, table.active() if table is not None else FIRST)
    if table is not None:
        _look_later(doc, v.Document)


def config_renamed(doc, old, new):
    """The part's configuration has another name now: the open drawings go along, a closed one finds it by the old name."""
    meta = dict(doc.Meta or {})
    was = [n for n in meta.pop(WAS + old, "").split("\n") if n and n != new]
    meta[WAS + new] = "\n".join([n for n in was if n != old][-20:] + [old])
    doc.Meta = meta
    _RENAMED.append((doc.Name, old, new))
    del _RENAMED[:-200]
    _look_later(doc)


def _same(a, b):
    """The two shapes are the same to the eye and to a dimension."""
    def print_(s):
        return ([len(s.Solids), len(s.Faces)] + [round(c, 6) for v in s.Vertexes for c in v.Point] + [round(e.Length, 6) for e in s.Edges]
                + [round(x, 5) for f in s.Faces for x in [f.Area] + list(f.CenterOfMass)])
    try:
        return a.isNull() == b.isNull() and print_(a) == print_(b)
    except Exception:
        return False


def shape_holder(drawing, doc, name):
    """The drawing's configuration shape of doc's configuration name (made, or read again)."""
    for o in drawing.Objects:
        if is_config_shape(o) and part_of(o) is doc and o.SWConfiguration == name:
            refresh(o)
            return o
    sh = config_shape(doc, name)
    if sh is None:
        return None
    o = drawing.addObject("Part::Feature", "ConfigShape")
    o.Label = "%s (%s)" % (doc.Label, name)
    for prop, val in (("SWKind", KIND), ("SWPartDoc", doc.Name), ("SWPartFile", doc.FileName or ""),
                      ("SWConfiguration", name)):
        o.addProperty("App::PropertyString", prop, "FreeCAD", "the part configuration this shape shows")
        setattr(o, prop, val)
    o.Shape = sh
    _link(o, doc)
    try:
        o.ViewObject.Visibility = False
        o.ViewObject.ShowInTree = False
    except Exception as _fw_err:
        _fw_log("drawpartcfg.py:142", _fw_err)
    return o


def _link(o, doc):
    """The part opens with the drawing, also when every view shows another configuration than the part."""
    if "SWModel" in o.PropertiesList:
        return
    body = next(iter(_model_shapes(doc)), None)
    if body is None or not doc.FileName or not o.Document.FileName:
        return
    try:
        o.addProperty("App::PropertyXLink", "SWModel", "FreeCAD", "the part this shape was read from")
        o.setPropertyStatus("SWModel", "Hidden")
        o.SWModel = body
    except Exception as _fw_err:
        _fw_log("drawpartcfg.py:link", _fw_err)


def refresh(o):
    """The configuration's shape read again. True when it is another one now."""
    doc = part_of(o)
    if doc is None:
        return False
    name = now(doc, o.SWConfiguration)
    if name is None:
        gone(o.Document, doc, o.SWConfiguration)
        return False
    if name != o.SWConfiguration:
        o.SWConfiguration = name
        o.Label = "%s (%s)" % (doc.Label, name)
    sh = config_shape(doc, name)
    if sh is None:
        return False
    _link(o, doc)
    if _same(o.Shape, sh):
        return False
    o.Shape = sh
    return True


def gone(drawing, doc, name):
    key = drawing.Name, doc.Name, name
    if key in _GONE:
        return
    _GONE.add(key)
    text = "%s has no configuration \"%s\" any more. The views of it in %s stay as they were: pick another configuration for them." \
        % (doc.Label, name, drawing.Label)
    App.Console.PrintWarning("FreeCAD: %s\n" % text)
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 15000)
    except Exception as _fw_err:
        _fw_log("drawpartcfg.py:gone", _fw_err)


def _raw(v):
    return _fw_xs(v) + list(getattr(v, "Source", []) or [])


def view_shape(v):
    for o in _raw(v):
        if is_config_shape(o):
            return o
    return None


def shown_copy(v):
    """The configuration's copy that v shows, or that the shapes it shows are made from."""
    return next((o for o in _models(v) if is_config_shape(o)), None)


def cuts_of(v):
    """The shapes that the drawing made for view v from its model: broken out, mirrored, cut to a depth..."""
    from . import drawviews as DV
    out, todo = [], _raw(v)
    while todo:
        o = todo.pop(0)
        if o is not None and o not in out and DV.is_drawing_shape(o):
            out.append(o)
            todo += o.Base
    return out


def _models(v):
    """What view v shows, or what the shapes it shows are made from."""
    cuts = cuts_of(v)
    return [o for o in _raw(v) + [b for c in cuts for b in c.Base] if o is not None and o not in cuts]


def bodies_of(o):
    """The part's bodies that a configuration's copy o shows, [] for anything else."""
    doc = part_of(o) if is_config_shape(o) else None
    return _model_shapes(doc) if doc is not None else []


def listed(o):
    """drawviews.components of a configuration's copy: the part's bodies as that configuration has them."""
    bodies, shapes = [b for b in bodies_of(o) if not b.Shape.isNull()], o.Shape.childShapes()
    if len(bodies) != len(shapes):          # a body is empty in one of the configurations
        return [{"name": o.Name, "label": o.Label, "part": o.Name, "shape": o.Shape}]
    return [{"name": b.Name, "label": b.Label, "part": b.Name, "shape": s} for b, s in zip(bodies, shapes)]


def view_configuration(v):
    """(part document, configuration name or "" for in-use) of a part view."""
    o = shown_copy(v)
    if o is not None:
        return part_of(o), o.SWConfiguration
    from . import drawviews as DV
    for s in _models(v) if cuts_of(v) else DV.source_shapes(v):
        try:
            names = configurations(s.Document)[0]
            if names:
                return s.Document, named(v) if named(v) in names else ""
        except Exception as _fw_err:
            _fw_log("drawpartcfg.py:179", _fw_err)
    return None, ""


def _children(v):
    """The projected / section / detail views made from v (they follow its configuration, as SolidWorks)."""
    try:
        from . import drawhalfcut, drawselect as DS
    except Exception:
        return []
    out = []
    for w in v.Document.Objects:
        if w is v or not w.isDerivedFrom("TechDraw::DrawViewPart"):
            continue
        try:
            if DS.parent_of(w) is v or getattr(w, "BaseView", None) is v or \
                    v.Name in (getattr(w, "SWDepthTwinOf", ""), getattr(w, "SWScopeOverlayOf", ""), getattr(w, drawhalfcut.ON, "")):
                out.append(w)
        except Exception as _fw_err:
            _fw_log("drawpartcfg.py:197", _fw_err)
    return out


def _set_view(v, doc, holder, name):
    from . import drawings as D
    cuts = cuts_of(v)
    for c in cuts:
        if any(b not in cuts for b in c.Base):
            c.Base = [b for b in c.Base if b in cuts] + ([holder] if holder is not None else _model_shapes(doc))
    if cuts:
        pass            # it goes on showing what was cut
    elif holder is not None:
        v.Source = []
        v.XSource = [holder]
    else:
        v.Source = []
        D.link_source(v, _model_shapes(doc))
    if "SWConfiguration" not in v.PropertiesList:
        v.addProperty("App::PropertyString", "SWConfiguration", "FreeCAD", "Drawing View option")
    v.SWConfiguration = name


def apply_view(v, name):
    """The view (and the views made from it) shows the part in configuration name ("" or the active one: the
    part as it is)."""
    doc, _cur = view_configuration(v)
    if doc is None:
        return False
    from . import drawviews as DV
    names, active = configurations(doc)
    drawing = v.Document
    holder, by_name = None, name if name in names else ""
    if name and name != active and name in names:
        holder = shape_holder(drawing, doc, name)
        if holder is None:
            return False
    else:
        name = active or ""
    olds = set()
    todo, seen = [v], set()
    while todo:
        w = todo.pop(0)
        if w.Name in seen:
            continue
        seen.add(w.Name)
        old = shown_copy(w)
        if old is not None:
            olds.add(old.Name)
        _set_view(w, doc, holder, name)
        set_named(w, by_name)
        todo += _children(w)
    for n in olds:                         # a configuration shape no view shows any more goes
        o = drawing.getObject(n)
        if o is not None and not any(o in (w.Base if DV.is_drawing_shape(w) else _raw(w)) for w in drawing.Objects
                                     if w.isDerivedFrom("TechDraw::DrawView") or DV.is_drawing_shape(w)):
            drawing.removeObject(n)
    drawing.recompute()
    return True


def _fill(combo, doc, current=""):
    names, active = configurations(doc)
    if not names:
        return False
    combo.blockSignals(True)
    combo.clear()
    combo.addItems(names)
    combo.setCurrentText(current or active)
    combo.blockSignals(False)
    return True


# --------------------------------------------------------------------------- the drawing code asks for the part
class _Mapped(list):
    """source_shapes' answer for a configuration view: the part's bodies; .raw what the view draws."""
    raw = ()


def _patch_drawviews():
    from . import drawings as D
    from . import drawviews as DV
    if getattr(DV, "_fw_partcfg", False):
        return
    DV._fw_partcfg = True
    src0, centre0, link0 = DV.source_shapes, DV.model_centre, D.link_source

    def source_shapes(v):
        got = src0(v)
        if not any(is_config_shape(o) for o in got):
            return got
        out = _Mapped()
        for o in got:
            doc = part_of(o) if is_config_shape(o) else None
            out += _model_shapes(doc) if doc is not None else [o]
        out.raw = list(got)
        return out

    def model_centre(v):
        o = view_shape(v)
        if o is None:
            return centre0(v)
        return o.Shape.BoundBox.Center

    def link_source(view, shapes):
        if isinstance(shapes, _Mapped):      # a view made from a configuration view shows the same configuration
            shapes = shapes.raw
        return link0(view, shapes)

    DV.source_shapes, DV.model_centre, D.link_source = source_shapes, model_centre, link_source


def _patch_model_view():
    from . import drawings as D
    cls = D.ModelViewPanel
    if getattr(cls, "_fw_partcfg", False):
        return
    cls._fw_partcfg = True
    go0, place0 = cls.go_page, cls._place

    def go_page(self, n):
        go0(self, n)
        if n == 2 and self.source() is not None and not is_assembly(self.source()):
            _fill(self.config, self.source())

    def _place(self, p):
        src = self.source()
        names, active = configurations(src) if src is not None else ([], None)
        want = self.config.currentText() if names else ""
        if not names or not want or want == active or want not in names:
            return place0(self, p)
        holder = shape_holder(self.doc, src, want)
        if holder is None:
            return place0(self, p)
        ms0 = D.model_shapes
        name = src.Name
        D.model_shapes = lambda doc: [holder] if getattr(doc, "Name", None) == name else ms0(doc)
        try:
            return place0(self, p)
        finally:
            D.model_shapes = ms0

    cls.go_page, cls._place = go_page, _place


def _patch_view_pm():
    from . import drawselect as DS
    cls = DS.DrawingViewPanel
    if getattr(cls, "_fw_partcfg", False):
        return
    cls._fw_partcfg = True
    build0 = cls.build

    def build(self):
        build0(self)
        v = self.view
        doc, cur = view_configuration(v)
        if doc is None or is_assembly(doc) or not _fill(self.config, doc, cur):
            return
        linked = DS.parent_of(v) is not None or v.TypeId in (
            "TechDraw::DrawViewSection", "TechDraw::DrawViewDetail", "TechDraw::DrawComplexSection")
        if linked:
            # SolidWorks: "Default <Link to parent>" picked; another configuration can still be picked for this
            # view (and the views made from it). Never greyed: a greyed combo is hidden here, which left the
            # group empty (usage run 11-27).
            self.config.setItemText(self.config.currentIndex(), self.config.currentText() + " <Link to parent>")
        self.config.currentIndexChanged.connect(
            lambda *_: self.change(lambda: apply_view(self.view,
                                                      self.config.currentText().replace(" <Link to parent>", ""))))

    cls.build = build


# --------------------------------------------------------------------------- the part rebuilt: its shapes again
class _Observer:
    def slotActivateDocument(self, doc):
        from . import asmdrawing
        asmdrawing.in_front(doc)

    def slotDeletedDocument(self, doc):
        from . import asmdrawing
        asmdrawing.closed(doc)

    def slotStartSaveDocument(self, doc, _file):
        from . import asmdrawing
        asmdrawing.saving(doc)

    def slotRecomputedDocument(self, doc):
        if _BUSY[0]:
            return
        try:
            if _table(doc) is not None or _copies(doc):
                _look_later(doc)
            from . import asmdrawing
            asmdrawing.rebuilt(doc)
        except Exception as _fw_err:
            _fw_log("drawpartcfg.py:372", _fw_err)


def _copies(doc):
    """An open drawing holds a copy of one of doc's configurations (an Undo took doc's table away)."""
    return any(is_config_shape(o) and part_of(o) is doc for d in App.listDocuments().values()
               if d.findObjects("TechDraw::DrawPage") for o in d.findObjects("Part::Feature"))


def _users(drawing):
    """[(part or assembly, a copy, an assembly's view model or a view with a configuration of its own by name)] in the drawing."""
    from . import asmdrawing
    out = []
    for o in drawing.Objects:
        if is_config_shape(o):
            out.append((part_of(o), o))
        elif asmdrawing.is_model(o):
            asm = asmdrawing.assembly_of_model(o)
            out.append((asm.Document if asm is not None else None, o))
        elif o.isDerivedFrom("TechDraw::DrawViewPart") and named(o) and shown_copy(o) is None and asmdrawing.model_of(o) is None:
            out.append((next((s.Document for s in _models(o) if s.Document is not drawing), None), o))
    return [(part, o) for part, o in out if part is not None]


def _look_later(doc, drawing=None):
    """The views of the part's configurations are looked at when nobody works in the part or the drawing."""
    drawings = [drawing] if drawing is not None else [
        d for d in App.listDocuments().values() if any(part is doc for part, _o in _users(d))]
    if not drawings:
        return
    known = _WAITING.get(doc.Name)
    waits = known is not None and known[0] is doc
    _WAITING[doc.Name] = doc, (known[1] if waits else []) + [d for d in drawings if not waits or d not in known[1]]
    if not waits:
        QtCore.QTimer.singleShot(0, lambda name=doc.Name: _look(name))


def _look(name):
    from .asmdrawing import _in_use
    doc, drawings = _WAITING.get(name, (None, []))
    opened = App.listDocuments()
    if doc is None or opened.get(name) is not doc:
        _WAITING.pop(name, None)
        _NEW_TABLE.discard(name)
        return
    drawings = [d for d in opened.values() if d in drawings]
    if any(_in_use(d) for d in [doc] + drawings):
        QtCore.QTimer.singleShot(400, lambda: _look(name))
        return
    _WAITING.pop(name, None)
    for drawing in drawings:
        try:
            _follow(drawing, doc)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: configuration shape: %s\n" % error)
    _NEW_TABLE.discard(name)


def _follow(drawing, doc):
    from . import asmdrawing
    table = _table(doc)
    changed, active = False, table.active() if table is not None else FIRST
    if doc.Name in _NEW_TABLE:
        for v in _unnamed(drawing, doc):
            set_named(v, FIRST)
    for part, o in _users(drawing):
        if part is not doc:
            continue
        if is_config_shape(o):
            changed = refresh(o) or changed
            continue
        if asmdrawing.is_model(o):          # (asmdrawing reads its shape)
            asmdrawing.follow_name(o)
            continue
        if shown_copy(o) is not None or asmdrawing.model_of(o) is not None:
            continue                        # (its parent has just given it one)
        name = now(doc, named(o))
        if name is None:
            gone(drawing, doc, named(o))
        elif name != active and is_assembly(doc):
            asmdrawing.apply_view(o, config=name, state=asmdrawing.display_states(doc, name)[1])
            changed = True
        elif name != active:
            apply_view(o, name)
        elif name != named(o):
            set_named(o, name)
            o.SWConfiguration = name
    for v in drawing.Objects:           # a view of a copy goes by the copy's name
        copy = shown_copy(v) if v.isDerivedFrom("TechDraw::DrawViewPart") else None
        if copy is not None and getattr(v, "SWConfiguration", copy.SWConfiguration) != copy.SWConfiguration:
            v.SWConfiguration = copy.SWConfiguration
            if named(v):
                set_named(v, copy.SWConfiguration)
    if changed:
        drawing.recompute()


def opened(doc):
    """doc has opened: a drawing whose part was saved later than it, or a part of an open drawing."""
    from .cleanfiles import _modified
    for drawing in [doc] if _users(doc) else list(App.listDocuments().values()):
        mine = getattr(drawing, "LastModifiedDate", "")
        for part in {p.Name: p for p, _o in _users(drawing) if doc in (p, drawing)}.values():
            date = "" if _modified(part) else getattr(part, "LastModifiedDate", "")
            if not mine or not date or date >= mine:
                _look_later(part, drawing)


_OBS = []


def install():
    for fn in (_patch_drawviews, _patch_model_view, _patch_view_pm):
        try:
            fn()
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: part configurations in drawings: %s\n" % error)
    if not _OBS:
        _OBS.append(_Observer())
        App.addDocumentObserver(_OBS[0])
        from . import restorehook
        restorehook.on_restored(opened, delay=700)
