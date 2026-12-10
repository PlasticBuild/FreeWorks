# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: in an assembly, Note, Surface Finish and Weld Symbol attach to a component's face, edge or vertex,
as in a part. They are on the assembly's MBD tab (with Balloon), their PropertyManagers take picks on the
components, and the annotation keeps pointing at the same face of the same component: move the component (drag it,
change a mate) and the leader moves with it; delete it and the annotation is dangling.

Before this the assembly's MBD tab had none of them, and a pick on a component gave an annotation that could not
find its face: mbd read the picked object's own Shape, which a component (a link to a part) does not have.

How: a reference to a component is kept as (component, path below it, e.g. "Body.Face3"); its shape is the
component's part as placed in the assembly (Part.getShape through the link, then the assembly's own placement).
mbd's _elements / _el / dangling / make read references through that when the object has no Shape of its own;
objects with a Shape (everything in a part) go the old way, unchanged.

Off by default until the PC check passes: Preferences parameter "AssemblyAnnotations" (Mod/FreeWorks/MBD) = True,
read when FreeCAD starts. install(mbdtab) wraps mbd and mbd.PickPM.addSelection; install_asm(asmtabs) puts Note,
Surface Finish and Weld Symbol on the assembly's MBD tab.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/MBD"
PARAM = "AssemblyAnnotations"
KEYS = ("MBD_SurfaceFinish", "MBD_Weld", "MBD_Note")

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def has_shape(o):
    try:
        import Part
        return isinstance(getattr(o, "Shape", None), Part.Shape)
    except Exception:
        return False


def _parents(o):
    """The placement of the groups o sits in (the assembly), outermost first applied."""
    pl = App.Placement()
    try:
        g = o.getParentGeoFeatureGroup()
        while g is not None:
            pl = App.Placement(g.Placement).multiply(pl)
            g = g.getParentGeoFeatureGroup()
    except Exception as error:
        _fw_log("mbdasmrefs parents", error)
    return pl


def ref_shape(o, sub=""):
    """The shape of o (or of the element sub below it) as it sits in the document, for an object with no Shape
    of its own (a component)."""
    import Part
    s = Part.getShape(o, str(sub or ""), needSubElement=bool(sub), transform=True)
    pl = _parents(o)
    if not pl.isIdentity():
        s = s.copy()
        s.transformShape(pl.toMatrix())
    return s


def _subs(subs):
    return [x for x in (subs if isinstance(subs, (list, tuple)) else [subs])]


def element(o, sub):
    """The element sub of o: the old way for an object with a Shape, else through the component."""
    if has_shape(o):
        return o.Shape.getElement(str(sub).split(".")[-1]) if sub else o.Shape
    return ref_shape(o, sub)


def needs_us(refs):
    return any(o is not None and not has_shape(o) for o, _s in refs or [])


def wrap_mbd(M):
    if getattr(M, "_fw_asm_refs", False):
        return
    elements0, el0, dangling0, make0 = M._elements, M._el, M.dangling, M.make

    def _elements(obj, _elements0=elements0):
        if not needs_us(obj.References):
            return _elements0(obj)
        out = []
        for o, subs in obj.References or []:
            for s in _subs(subs):
                try:
                    out.append(element(o, s))
                except Exception as error:
                    _fw_log("mbdasmrefs element", error)
        return out

    def _el(obj, sub, _el0=el0):
        if has_shape(obj):
            return _el0(obj, sub)
        return ref_shape(obj, sub)

    def dangling(obj, _dangling0=dangling0):
        if not needs_us(getattr(obj, "References", None)):
            return _dangling0(obj)
        try:
            for o, subs in obj.References:
                if o is None:
                    return True
                for s in _subs(subs):
                    if s:
                        e = element(o, s)
                        if e is None or e.isNull():
                            return True
            return not obj.References
        except Exception:
            return True

    def make(doc, kind, refs, text, value=0.0, plus=M.TOL, minus=-M.TOL, position=None, _make0=make0):
        if not refs or not needs_us(refs):
            return _make0(doc, kind, refs, text, value, plus, minus, position)
        if position is None:
            position = text_position(M, doc, refs)
        obj = _make0(doc, kind, [], text, value, plus, minus, position)
        obj.References = [(o, [s]) for o, s in refs]
        doc.recompute()
        return obj
    M._elements, M._el, M.dangling, M.make = _elements, _el, dangling, make
    M._fw_asm_refs = True


def text_position(M, doc, refs):
    """Off the component, away from its middle by Offset from model (and a quarter of its size)."""
    pts = []
    for o, s in refs:
        try:
            e = element(o, s)
            pts.append(e.CenterOfMass if hasattr(e, "CenterOfMass") else e.Point)
        except Exception as error:
            _fw_log("mbdasmrefs anchor", error)
    at = sum(pts, App.Vector()) * (1.0 / len(pts)) if pts else App.Vector()
    try:
        base = ref_shape(refs[0][0])
        size = base.BoundBox.DiagonalLength * 0.25
    except Exception:
        base, size = None, 10.0
    gap = float(M._dp(doc, "Dimensions", "Offset from model", 6.0))
    return M._out_of(base, at, size + gap)


def resolve(doc, name, sub):
    """(holder, sub below it) of an assembly pick: the component picked and the path in it ("Body.Face3"), or
    None when the pick is not on a component (the old way handles it)."""
    obj = doc.getObject(name)
    if obj is None or not sub:
        return None
    path = str(sub).split(".")
    holder, rest = obj, path
    for i, part in enumerate(path[:-1]):
        child = doc.getObject(part)
        if child is not None:
            holder, rest = child, path[i + 1:]
    if has_shape(holder):
        return None
    return holder, ".".join(rest)


def wrap_pick(M):
    P = getattr(M, "PickPM", None)
    if P is None or getattr(P, "_fw_asm_refs", False):
        return
    add0 = P.addSelection

    def addSelection(self, doc, name, sub, pos, _add0=add0):
        if enabled():
            try:
                d = App.getDocument(doc)
                got = resolve(d, name, sub)
                if got is not None:
                    self._add(*got)
                    if len(self.items) >= self.need:
                        from . import safe_later as _sl
                        _sl.later(0, self._done_auto, self, "msg")
                    return None
            except Exception as error:
                _fw_log("mbdasmrefs pick", error)
        return _add0(self, doc, name, sub, pos)
    P.addSelection = addSelection
    P._fw_asm_refs = True
    picks0 = getattr(M, "_picks", None)
    if picks0 is None:
        return

    def _picks(_picks0=picks0):
        """The picks made before the PM opened, components resolved as addSelection does."""
        old = _picks0()
        if not enabled():
            return old
        try:
            import FreeCADGui as Gui
            mine = []
            for sel in Gui.Selection.getSelectionEx("", 0):
                for sub in sel.SubElementNames:
                    mine.append(resolve(sel.Object.Document, sel.Object.Name, sub))
            if len(mine) != len(old):
                return old
            return [m if m is not None else o for m, o in zip(mine, old)]
        except Exception as error:
            _fw_log("mbdasmrefs picks", error)
            return old
    M._picks = _picks


def install(MT):
    if not enabled():
        return
    from . import mbd as M
    wrap_mbd(M)
    wrap_pick(M)


def place_keys(layout):
    """The assembly MBD tab with Surface Finish, Weld Symbol and Note (before the first separator), once."""
    out = list(layout)
    have = {e[1] for e in out if e[0] == "large"}
    add = [("large", k, None) for k in KEYS if k not in have]
    if not add:
        return tuple(out)
    at = next((i for i, e in enumerate(out) if e[0] == "large" and e[1] == "MBD_Balloon"),
              next((i for i, e in enumerate(out) if e[0] == "sep"), len(out)))
    return tuple(out[:at] + add + out[at:])


def install_asm(AT):
    if not enabled() or getattr(AT, "_fw_asm_refs", False):
        return
    all0 = AT.all_tabs

    def all_tabs(_all0=all0):
        out = _all0()
        try:
            from . import catalog
            if not all(k in catalog.BY_KEY for k in KEYS):
                return out
            return [(t, place_keys(lay) if t == "MBD" else lay) for t, lay in out]
        except Exception as error:
            _fw_log("mbdasmrefs asm tab", error)
            return out
    AT.all_tabs = all_tabs
    AT._fw_asm_refs = True
