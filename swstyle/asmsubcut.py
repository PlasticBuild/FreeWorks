# SPDX-License-Identifier: LGPL-2.1-or-later
"""Assembly cuts and holes go through the parts of a subassembly too, as in SOLIDWORKS: in this assembly only, the
subassembly's own file stays as it is.

A part in a subassembly is a link of its own in this document (it is in the Group of the AssemblyLink), so it is cut in
the way of any other component: the link shows a cut body (asmfeature.CutBody) in place of the part. Inner stands for
such a part wherever asmfeature works with a component.

FreeCAD compares the links in an AssemblyLink with the components of the subassembly each time it rebuilds the
AssemblyLink, and deletes a link that shows something else. So each cut link gets its own component back just before a
rebuild (give_back) and its cut body again as soon as FreeCAD has compared them (put_back), before the mates are looked
at. It has its own component in the saved file too, because FreeCAD also compares them while it opens a file: a link it
makes anew is shown, in the assembly's colours and under another name. heal() gives the links their cut bodies after the
file was opened, and also a link that FreeCAD did make anew, which gets the mates of the old one."""
import json

import FreeCAD as App
import FreeCADGui as Gui

from . import asmcore as ac

WAY_PROP = "FwAsmCutWay"        # on a cut body: the names on the way to its link, from the subassembly down
# on a cut body in a saved file: {"object property": [names on the cut body, names on the whole part]} of the mates and
# sketches on it. The link shows the whole part in the file, and the wall of a hole has no name there.
NAMES_PROP = "FwAsmCutNames"
_HAS = set()        # documents with a cut part in a subassembly (or that had one)
_AWAY = {}          # (document, link) -> _Away, while the link shows its own component
_SEEN = set()
_watch = []


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/SWStyle").GetBool("AssemblyCutsInSubassemblies", True)


# --------------------------------------------------------------------------------------- a part in a subassembly
class Inner:
    """A part in a subassembly, as a component of the assembly: it stands where the subassembly has put it. When the
    subassembly has a cut in it, the subassembly's cut body is the part here."""
    TypeId = "App::Link"

    def __init__(self, way):
        self.way = tuple(way)           # the links on the way to it, from the assembly's own component down
        self.link = self.way[-1]
        self.head = ".".join(o.Name for o in self.way[1:]) + "."    # how a pick on it begins, after the component

    @property
    def Placement(self):
        at = App.Placement()
        for link in self.way:
            at = at.multiply(link.Placement)
        return at

    def within(self):
        """Where it stands in the assembly's own component: that can be moved, and is looked at by itself."""
        at = App.Placement()
        for link in self.way[1:]:
            at = at.multiply(link.Placement)
        return at

    @property
    def LinkedObject(self):
        """The cut body, or the part itself (the link goes to the component in the subassembly's file)."""
        return _body(self.link) or passed(self) or self.link.getLinkedObject(True)

    @LinkedObject.setter
    def LinkedObject(self, target):
        away = _AWAY.get(_key(self.link))
        if away is not None:
            away.body = target if hasattr(target, WAY_PROP) else None
        else:
            _show(self.link, target)

    def __getattr__(self, name):
        return getattr(self.__dict__["link"], name)

    def __eq__(self, other):
        return isinstance(other, Inner) and other.link == self.link

    def __hash__(self):
        return hash(_key(self.link))


def _key(obj):
    return obj.Document.Name, obj.Name


def _show(link, target):
    """The link shows target, and is not left to be rebuilt for it."""
    from . import cleanfiles
    touched = "Touched" in link.State
    if link.LinkedObject != target:
        cleanfiles._swap(link, "LinkedObject", target)      # after a save too: not an edit made while the file was written
        _new_shape(link)
        look(link)
    if not touched:
        link.purgeTouched()


def look(link):
    """A component keeps the look it was given (its transparency, its shine). FreeCAD draws only the colour of it once
    the link shows something else, until the look is written again."""
    vo = link.ViewObject if App.GuiUp else None
    if vo is None or not getattr(vo, "OverrideMaterial", False):
        return
    from . import cleanopen, linkmat
    with cleanopen.unchanged(link.Document):
        linkmat.put(vo, linkmat.get(vo))


_LOOKS = []         # (document, link) that showed something else just now: Undo, Replace, Edit Part


def _look_soon(link):
    """FreeCAD tells us before it has drawn the change."""
    if not _LOOKS:
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, _look_now)
    if _key(link) not in _LOOKS:
        _LOOKS.append(_key(link))


def _look_now():
    links, _LOOKS[:] = list(_LOOKS), []
    for name, link in links:
        doc = App.listDocuments().get(name)
        try:
            if doc is not None and doc.getObject(link) is not None:
                look(doc.getObject(link))
        except Exception as err:
            _fw_log("asmsubcut look", err)


_GONE = {}          # (document, link) -> how a cut link looked that FreeCAD has deleted


def _going(link):
    vo = link.ViewObject if App.GuiUp else None
    if vo is not None and any(getattr(b, WAY_PROP)[-1] == link.Name for b in _bodies(link.Document)):
        from . import linkmat
        _GONE[(link.Document.Name, link.Name)] = (vo.Visibility, vo.OverrideMaterial, linkmat.get(vo))


def _dressed(link, name):
    """The link stands for the one of that name, which FreeCAD has deleted: hidden like it, with its colour."""
    visible, override, material = _GONE.pop((link.Document.Name, name), (True, False, None))
    vo = link.ViewObject if App.GuiUp else None
    if vo is None or visible and not override:
        return
    from . import linkmat
    if override:
        vo.OverrideMaterial = True
        linkmat.put(vo, material)
    if not visible:
        vo.Visibility = False


def _new_shape(link):
    """Part.getShape remembers the shapes of links and assemblies, and forgets them only when these properties are
    touched: the mates read the faces of the part that was shown before."""
    from . import cleanfiles
    cleanfiles._quiet[0] += 1
    try:
        link.touch("_LinkTouched")
    finally:
        cleanfiles._quiet[0] -= 1
    while True:
        link = next((o for o in link.InList if o.TypeId.startswith("Assembly::Assembly") and link in o.Group), None)
        if link is None:
            return
        touched = "Touched" in link.State
        link.touch("_GroupTouched")
        if not touched:
            link.purgeTouched()


def _body(link):
    """The cut body a link shows (also while it shows its component for FreeCAD), or None."""
    away = _AWAY.get(_key(link))
    target = away.body if away is not None else link.LinkedObject
    # (not one of the subassembly's file, which a link to it passes on)
    return target if target is not None and target.Document == link.Document and hasattr(target, WAY_PROP) else None


def _there(way):
    """The part at the end of way as the subassembly at its start has it in its own file, or None."""
    out = [way[1].LinkedObject]
    for link in way[2:]:
        if not ac.is_subassembly(out[-1]):
            return None
        out.append(next((o for o in ac.sub_components(out[-1]) if component(o) == component(link)), None))
    return Inner(out) if out[-1] is not None else None


def passed(comp):
    """The cut body that a subassembly has made of a part in a subassembly of its own, or None. FreeCAD links such a part
    here to the file it is a component of, past the subassembly in between: so it gets a cut body here as well."""
    there = _there(comp.way) if isinstance(comp, Inner) and len(comp.way) > 2 else None
    return (_body(there.link) or passed(there)) if there is not None else None


def not_passed(asm):
    """The parts that a subassembly has cut like that, and that are still whole here."""
    return [comp for comp in parts(asm) if _body(comp.link) is None and passed(comp) is not None]


def component(link):
    """The component in the subassembly's file that a link in a subassembly stands for (a cut one shows its cut body)."""
    from . import asmfeature as af
    body = _body(link) if getattr(link, "TypeId", "") == "App::Link" else None
    return getattr(body, af.BODY_PROP) if body is not None else getattr(link, "LinkedObject", None)


def part(comp):
    """comp as asmfeature works with it: a link in a subassembly as an Inner."""
    if isinstance(comp, Inner) or comp.TypeId != "App::Link":
        return comp
    way = [comp]
    while True:
        up = next((o for o in way[0].InList if ac.is_subassembly(o) and way[0] in o.Group), None)
        if up is None:
            return Inner(way) if len(way) > 1 else comp
        way.insert(0, up)


def is_away(body):
    """Its link shows the whole part for a moment."""
    return any(away.body == body for away in _AWAY.values())


def fits(body, comp):
    """Was the cut body made for this component?"""
    way = [o.Name for o in comp.way] if isinstance(comp, Inner) else []
    return list(getattr(body, WAY_PROP, ())) == way


def _walk(comp, way, out):
    for link in ac.sub_components(comp):
        if getattr(link, "LinkedObject", None) is None:
            continue
        if ac.is_subassembly(link):
            _walk(link, way + (link,), out)
        elif link.TypeId == "App::Link":
            out.append(Inner(way + (link,)))


def parts(asm):
    """Every part in a subassembly, as a component. Suppressed ones too, as those of the assembly itself: they show their
    cuts again with Undo, when nothing is worked out anew."""
    out = []
    if on():
        for comp in ac.components(asm):
            if ac.is_subassembly(comp) and comp.LinkedObject is not None:
                _walk(comp, (comp,), out)
    return out


def cut(asm):
    """Those that show an assembly cut."""
    if asm.Document.Name not in _HAS:
        return []
    out = []
    for comp in ac.components(asm):
        if ac.is_subassembly(comp):
            _walk(comp, (comp,), out)
    return [p for p in out if _body(p.link) is not None]


def shown_parts(comp):
    """The parts in a subassembly that are not suppressed."""
    from . import asmtools
    inside = []
    _walk(comp, (comp,), inside)
    return [one for one in inside if not asmtools._suppressed(one.link)]


def shape(comp, shown=False):
    """What stands in a subassembly, in the assembly, from its parts as they are now. FreeCAD works out the Shape of a
    subassembly at its next rebuild: just after Undo in a part's window it is the old one, and a face looked for there was
    not found. shown: with the cuts of this assembly, or None: nothing is known of it but its Shape."""
    import Part
    from . import asmfeature as af
    out = []
    for one in shown_parts(comp):
        own = one.LinkedObject if shown else af.own_part(one)
        if own is not None and not own.Shape.isNull():
            out.append(af._local(own).transformed(one.Placement.toMatrix()))
    return Part.Compound(out) if out else None


def seen(comp, subs):
    """(component, names) of a pick: on a part in a subassembly the part and the names in it. As it is for any other."""
    if comp is None or not ac.is_subassembly(comp) or not subs:
        return comp, subs
    way, head = [comp], []
    for name in subs[0].lstrip("?").split(".")[:-1]:
        link = comp.Document.getObject(name)
        if link is None:
            return comp, subs
        way.append(link)
        head.append(name)
        if not ac.is_subassembly(link):
            break
    if len(way) < 2 or way[-1].TypeId != "App::Link":
        return comp, subs
    inner = Inner(way)
    if any(not s.lstrip("?").startswith(inner.head) for s in subs):
        return comp, subs
    return inner, ["?" * s.startswith("?") + s.lstrip("?")[len(inner.head):] for s in subs]


def pick(comp, names):
    """What a mate or a sketch keeps for names of comp: the other way round. A lost one has its "?" in front of all:
    FreeCAD drops the face from "Component.?Face6", and the mate was on the whole component then."""
    if not isinstance(comp, Inner):
        return comp, list(names)
    return comp.way[0], ["?" * n.startswith("?") + comp.head + n.lstrip("?") for n in names]


def top(comp):
    """The component of the assembly itself that comp is, or stands in."""
    return comp.way[0] if isinstance(comp, Inner) else comp


def own(comp, target):
    """What a cut body is to stand for: the component in the subassembly's file, which FreeCAD looks for."""
    return comp.link.LinkedObject if isinstance(comp, Inner) else target


def begin(comp, body):
    """body is to be shown by comp."""
    watch()
    if not isinstance(comp, Inner):
        return
    body.addProperty("App::PropertyStringList", WAY_PROP, "FreeWorks", "The part in the subassembly", 4 | 8 | 16)
    setattr(body, WAY_PROP, [o.Name for o in comp.way])
    known(body.Document)


def source(body):
    """The part a cut body stands for."""
    from . import asmcutcfg, asmfeature as af
    target = getattr(body, af.BODY_PROP)
    if target is None or not hasattr(body, WAY_PROP):
        return asmcutcfg.shown(body) or target
    way = [body.Document.getObject(name) for name in getattr(body, WAY_PROP)]
    return (passed(Inner(way)) if None not in way else None) or target.getLinkedObject(True)


# ------------------------------------------------------------------------------- while FreeCAD rebuilds a subassembly
class _Away:
    def __init__(self, link, body, holder, refs):
        self.link, self.body, self.holder, self.refs = link, body, holder, refs


def _bodies(doc):
    return [o for o in doc.findObjects("Part::FeaturePython") if hasattr(o, WAY_PROP)]


def _through(value, way):
    """Does a pick (object, names) go through the link at the end of way?"""
    if not value or value[0] is None or not value[1]:
        return False
    for i, name in enumerate(way):
        if value[0].Name == name:
            head = "".join(n + "." for n in way[i + 1:])
            return any(s.lstrip("?").startswith(head) for s in value[1])
    return False


def _refs(doc, way):
    """[(object, property, value)] of the mates, sketches and others on the part at the end of way (names): FreeCAD
    renames them when its link shows something else."""
    asm = ac.assembly_of(doc)
    out, seen_ = [], set()
    users = [(j, ("Reference1", "Reference2")) for j in ac.joint_items(asm)] if asm is not None else []
    for name in way:
        users += [(o, None) for o in doc.getObject(name).InList if o.Document == doc]
    for obj, props in users:
        if obj.Name in seen_:
            continue
        seen_.add(obj.Name)
        for prop in props or [p for p in obj.PropertiesList if "LinkSub" in obj.getTypeIdOfProperty(p)]:
            value = getattr(obj, prop, None)
            if isinstance(value, list):
                value = [(o, list(names)) for o, names in value]
                if any(_through(v, way) for v in value):
                    out.append((obj, prop, value))
            elif _through(value, way):
                out.append((obj, prop, (value[0], list(value[1]))))
    return out


def _quietly(refs, change, names_too=True):
    """change() shows another shape under the mates and sketches in refs: they are not solved or rebuilt for it.
    names_too: they get the names in refs, which are of the shape that is shown then."""
    from . import asmfeature as af, asmpersist, cleanfiles
    af._hush()
    names = {j.Name for j, _p, _v in refs}
    touched = {j.Name for j, _p, _v in refs if "Touched" in j.State}
    af._QUIET.update(names)
    asmpersist._setting.append(1)
    try:
        change()
        for joint, prop, value in refs if names_too else ():
            cleanfiles._swap(joint, prop, value)        # (also the same names: FreeCAD has looked at the other shape)
    finally:
        asmpersist._setting.pop()
        af._QUIET.difference_update(names)
    for joint in {j.Name: j for j, _p, _v in refs}.values():
        if joint.Name not in touched and "Invalid" not in joint.State:
            joint.purgeTouched()


def give_back(doc, holder=None):
    """The cut links (of one subassembly) show the components of the subassembly again."""
    from . import asmfeature as af, cleanopen
    for body in _bodies(doc):
        way = getattr(body, WAY_PROP)
        link, held = (doc.getObject(n) for n in (way[-1:] + way[-2:-1]))
        if link is None or held is None or holder is not None and held != holder or _key(link) in _AWAY or \
                link.LinkedObject != body or getattr(body, af.BODY_PROP) is None:
            continue
        refs = _refs(doc, way)
        with cleanopen.unchanged(doc):          # (a rebuild that finds nothing new leaves the file unchanged)
            _quietly(refs, lambda k=link, b=body: _show(k, getattr(b, af.BODY_PROP)), False)
        _AWAY[_key(link)] = _Away(link, body, held, refs)


def put_back(doc, holder=None):
    """FreeCAD has compared them: the links show their cut bodies again."""
    from . import cleanopen
    for key, away in list(_AWAY.items()):
        if key[0] != doc.Name or holder is not None and away.holder.Name != holder.Name:
            continue
        del _AWAY[key]
        try:
            if away.body is not None and doc.getObject(key[1]) is not None:
                with cleanopen.unchanged(doc):
                    _quietly(away.refs, lambda a=away: _show(a.link, a.body))
        except Exception as err:
            _fw_log("asmsubcut put back", err)


def _names(value):
    return [list(names) for _o, names in value] if isinstance(value, list) else list(value[1])


def _write_names(doc):
    """Before a file is written, with the whole parts in it: what the mates and sketches are on in the cut ones."""
    for away in _AWAY.values():
        body = away.body
        if away.link.Document != doc or body is None:
            continue
        text = json.dumps({"%s %s" % (o.Name, p): [_names(v), _names(getattr(o, p))] for o, p, v in away.refs}) \
            if away.refs else ""
        if NAMES_PROP not in body.PropertiesList:
            if not text:
                continue
            body.addProperty("App::PropertyString", NAMES_PROP, "FreeWorks", "What the mates are on")
            body.setPropertyStatus(NAMES_PROP, ["Hidden", "Output", "NoRecompute"])
        if getattr(body, NAMES_PROP) != text:
            setattr(body, NAMES_PROP, text)


def _read_names(body, refs):
    """refs with the names on the cut body that its file has. One that has another pick now is left out."""
    try:
        kept = json.loads(getattr(body, NAMES_PROP, "") or "{}")
    except ValueError:
        kept = {}
    out = []
    for obj, prop, value in refs:
        cut, whole = kept.get("%s %s" % (obj.Name, prop), (None, None))
        if cut is None or json.dumps(whole).replace("?", "") != json.dumps(_names(value)).replace("?", ""):
            continue
        out.append((obj, prop, [(v[0], n) for v, n in zip(value, cut)] if isinstance(value, list) else (value[0], cut)))
    return out


def _holders(doc):
    out = {}
    for body in _bodies(doc):
        held = doc.getObject((getattr(body, WAY_PROP)[-2:-1] or [""])[0])
        if held is not None:
            out[held.Name] = held
    return list(out.values())


def heal(doc):
    """Links that show the whole part, after the file was opened or because FreeCAD has deleted a cut link and made a new
    one: they show their cut bodies, and have the mates."""
    from . import asmfeature as af, cleanfiles
    n = 0
    for body in reversed(_bodies(doc)):         # (the newest first: an older one can be left over)
        way = list(getattr(body, WAY_PROP))
        link, target = doc.getObject(way[-1]), getattr(body, af.BODY_PROP)
        held = doc.getObject(way[-2]) if len(way) > 1 else None
        if target is None or held is None or not ac.is_subassembly(held):
            continue
        if (doc.Name, way[-1]) in af._PARKED:
            continue            # Edit Part shows the whole part
        if link is not None:
            if link.LinkedObject == target and _key(link) not in _AWAY:
                every = _refs(doc, way)
                refs = _read_names(body, every)
                _quietly(every, lambda k=link, b=body: _show(k, b), False)
                _quietly(refs, lambda: None)
                n += 1
            continue
        new = next((c for c in ac.sub_components(held) if c.TypeId == "App::Link" and c.LinkedObject == target), None)
        if new is None:
            continue
        old, now = ".".join(way[1:]) + ".", ".".join(way[1:-1] + [new.Name]) + "."
        refs = [(j, p, (r[0], [s.replace(old, now, 1) if s.lstrip("?").startswith(old) else s for s in r[1]]))
                for j in ac.joint_items(ac.assembly_of(doc)) for p in ("Reference1", "Reference2")
                for r in [getattr(j, p, None)]
                if r and r[0] is not None and r[0].Name == way[0] and any(s.lstrip("?").startswith(old) for s in r[1])]
        setattr(body, WAY_PROP, way[:-1] + [new.Name])
        for feat in af.features(ac.assembly_of(doc)):
            if way[-1] in getattr(feat, "Scope", ()):
                cleanfiles._swap(feat, "Scope", [new.Name if n == way[-1] else n for n in feat.Scope])
        _dressed(new, way[-1])
        _quietly(refs, lambda k=new, b=body: _show(k, b))
        for joint, _p, _v in refs:
            joint.touch()
        n += 1
    return n


class _Watch:
    def slotBeforeRecomputeDocument(self, doc):
        try:
            for each in _rebuilt_with(doc):
                todo = _to_do(each)
                give_back(each)         # (also when nothing is out of date: a forced rebuild does not tell)
                for held in _holders(each) if todo else ():
                    held.touch()                # it is rebuilt in any case, before the mates
        except Exception as err:
            _fw_log("asmsubcut before", err)

    def slotDeletedObject(self, obj):
        try:
            if obj.TypeId == "App::Link" and obj.Document.Name in _HAS:
                _going(obj)
        except Exception as err:
            _fw_log("asmsubcut deleted", err)

    def slotRecomputedObject(self, obj):
        try:
            doc = obj.Document
            if doc.Name not in _HAS:
                return
            for held in obj.InList if obj.TypeId in ("App::Link", "Assembly::AssemblyLink") else ():
                # (a component of a subassembly that it has been over already: it goes over the subassembly once more)
                if ac.is_subassembly(held) and held.Document == doc and obj in held.Group:
                    give_back(doc, held)
            if obj.TypeId == "Assembly::AssemblyLink":
                put_back(doc, obj)
                heal(doc)
            elif obj.TypeId == "Assembly::AssemblyObject":
                left = {o.Name for o in doc.Objects if "Touched" in o.State and o != obj}
                for held in _holders(doc) if left else ():
                    if held.Name in left or any(o.Name in left for o in held.OutListRecursive):
                        give_back(doc, held)        # (moved by the solver, or a part was: FreeCAD goes over it once more)
        except Exception as err:
            _fw_log("asmsubcut object", err)

    def slotRecomputedDocument(self, doc):
        try:
            for each in _rebuilt_with(doc):
                put_back(each)
        except Exception as err:
            _fw_log("asmsubcut after", err)

    def slotStartSaveDocument(self, doc, _file):
        if doc.Name in _HAS:
            try:
                give_back(doc)
                _write_names(doc)
            except Exception as err:
                _fw_log("asmsubcut save", err)

    def slotFinishSaveDocument(self, doc, _file):
        if doc.Name in _HAS:
            try:
                put_back(doc)
            except Exception as err:
                _fw_log("asmsubcut saved", err)

    def slotBeforeChangeObject(self, obj, prop):
        if prop == "Rigid" and obj.Document.Name in _HAS:       # FreeCAD compares them at once
            try:
                give_back(obj.Document, obj)
            except Exception as err:
                _fw_log("asmsubcut rigid", err)
        elif prop == "Group" and obj.TypeId.startswith("Assembly::Assembly"):   # and here, in every assembly it is in
            for doc, held in _holding(obj):
                give_back(doc, held)

    def slotChangedObject(self, obj, prop):
        if prop == "LinkedObject" and App.GuiUp and obj.TypeId == "App::Link" and not obj.Document.Restoring:
            _look_soon(obj)
            return
        if prop == "Rigid" and obj.Document.Name in _HAS:
            try:
                put_back(obj.Document, obj)
            except Exception as err:
                _fw_log("asmsubcut rigid after", err)
        elif prop == "Group" and obj.TypeId.startswith("Assembly::Assembly"):
            for doc, held in _holding(obj):
                put_back(doc, held)

    def slotDeletedDocument(self, doc):
        _HAS.discard(doc.Name)
        for each in (_AWAY, _GONE):
            for key in [k for k in each if k[0] == doc.Name]:
                del each[key]


def _holding(source):
    """[(document, subassembly in it)] that show the subassembly source and have a cut part in it."""
    try:
        return [(doc, held) for doc in [App.getDocument(n) for n in list(_HAS)] if doc != source.Document
                for held in _holders(doc) if source in (held.LinkedObject, held.getLinkedObject(True))]
    except Exception as err:
        _fw_log("asmsubcut holding", err)
        return []


def _rebuilt_with(doc):
    """The documents with a cut part in a subassembly that FreeCAD goes over when it rebuilds doc: those of its
    subassemblies too, and for them it sends no message of its own."""
    return [d for d in doc.getDependentDocuments() if d.Name in _HAS] if _HAS else []


def _to_do(doc):
    """Is there anything for FreeCAD to rebuild?"""
    return any(d.isTouched() for d in [doc] + list(doc.getDependentDocuments())) or \
        any(getattr(o, "MustExecute", False) for o in doc.Objects)


def known(doc):
    """doc has a cut part in a subassembly: its rebuilds are watched from now on."""
    _HAS.add(doc.Name)
    watch()


def watch():
    """From the first assembly cut of the session on."""
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])


def _clear(doc):
    """The cut bodies of parts that are not in the subassembly any more. Only right after opening: until then Undo can
    bring the part back."""
    from . import asmfeature as af
    mode, doc.UndoMode = doc.UndoMode, 0
    try:
        for body in _bodies(doc):
            way = [doc.getObject(n) for n in getattr(body, WAY_PROP)]
            if getattr(body, af.BODY_PROP) is None or len(way) < 2 or None in way[:-1]:
                if not [o for o in body.InList if o.TypeId == "App::Link"]:
                    doc.removeObject(body.Name)
    finally:
        doc.UndoMode = mode


def opened(doc):
    """A file was opened: the links show their cut bodies, and that is no change of the file."""
    from . import asmfeature as af
    for other in doc.getDependentDocuments():       # first the subassemblies' own cuts
        if other != doc and other.Name not in _HAS and _bodies(other):
            opened(other)
    if any(af.is_body(o) for o in doc.Objects):
        watch()
    if not _bodies(doc):
        return 0
    known(doc)
    view = Gui.getDocument(doc.Name) if App.GuiUp else None
    was = view is not None and view.Modified
    _clear(doc)
    n = heal(doc)
    if view is not None and not was and view.Modified:
        view.Modified = False
    return n
