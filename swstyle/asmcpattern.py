# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' component patterns as features, as the FeatureManager shows them: LocalLPattern1,
LocalCirPattern1, DerivedLPattern1, LocalSketchPattern1, LocalCurvePattern1, LocalChainPattern1,
MirrorComponent1, each with its instances under it.

- The instances follow their seed: after each solve each one is put back where the pattern
  keeps it against its seed (the same move as when it was made; a mirror copy mirrored again).
  They are not fixed; they are driven by the pattern, as in SolidWorks.
- Edit Feature (double-click, right-click) reopens the pattern's PropertyManager with its values;
  OK makes the instances again.
- Delete takes the instances away with the pattern. Dissolve Pattern keeps them as plain
  components, fixed where they are.
- Instances to Skip: the PMs list the instances, (2), (3)... or (2,1) for two directions;
  a checked one is not made.
- Linear Component Pattern: Direction 1 and Direction 2, each a picked edge, axis or flat face
  (its normal), or the assembly's X, Y or Z; Spacing, Instances, Reverse direction; Pattern seed
  only (Direction 2 copies the seed alone). Rotate instances (Direction 1): each instance is turned
  the angle further about an axis; with Align to seed it goes round without turning itself.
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

import contextlib
import json
import math
import re

import FreeCAD as App

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
except Exception:   # pragma: no cover
    Gui = None

from . import asmcore as ac


def _show(box, raw):
    """SolidWorks' "Edge<1>@Plate-1" in a one-element pick box; the saved label stays the document's."""
    from . import asmpattern
    asmpattern.show_pick(box, raw)


def _raw(box):
    from . import asmpattern
    return asmpattern.pick_raw(box)

V = App.Vector
KIND_PROP = "FwCompPattern"         # linear, circular, driven, sketch, curve, chain, mirror
DATA_PROP = "FwCompPatternData"     # json: the PM's values, to edit it again
OF_PROP = "FwPatternOf"             # on an instance: its pattern's name
SEED_PROP = "FwPatternSeed"
MOVE_PROP = "FwPatternMove"         # the instance's placement = move * seed's placement
MIRROR_PROP = "FwPatternMirror"     # a mirror copy: point, normal, flip
INDEX_PROP = "FwPatternIndex"       # (2), (3,1)...
NAMES = {"linear": "LocalLPattern", "circular": "LocalCirPattern", "driven": "DerivedLPattern",
         "sketch": "LocalSketchPattern", "curve": "LocalCurvePattern", "chain": "LocalChainPattern",
         "mirror": "MirrorComponent"}
TITLES = {"linear": "Linear Component Pattern", "circular": "Circular Component Pattern",
          "driven": "Pattern Driven Component Pattern", "sketch": "Sketch Driven Component Pattern",
          "curve": "Curve Driven Component Pattern", "chain": "Chain Component Pattern",
          "mirror": "Mirror Components"}
AXES = (("X", V(1, 0, 0)), ("Y", V(0, 1, 0)), ("Z", V(0, 0, 1)))


# ---------------------------------------------------------------- the feature
def is_pattern(obj):
    return obj is not None and bool(getattr(obj, KIND_PROP, ""))


def patterns(asm):
    return [o for o in asm.Group if is_pattern(o)]


def copies(asm):
    """The components that stand where a pattern of asm, not suppressed, has them."""
    return [c for feat in patterns(asm) if not getattr(feat, "Suppressed", False) for c in instances(feat)
            if getattr(c, SEED_PROP, None) is not None]


def instances(feat):
    return [o for o in (getattr(feat, "FwPatternInstances", None) or []) if o is not None]


def seeds(feat):
    return [o for o in (getattr(feat, "FwPatternSeeds", None) or []) if o is not None]


def data(feat):
    try:
        return json.loads(getattr(feat, DATA_PROP, "") or "{}")
    except ValueError:
        return {}


def _name(asm, kind):
    stem = NAMES[kind]
    taken = {o.Label for o in asm.Document.Objects}
    n = 1
    while "%s%d" % (stem, n) in taken:
        n += 1
    return "%s%d" % (stem, n)


def _unfix(asm, comp):
    g = ac.grounded(asm).get(comp)
    if g is not None:
        asm.Document.removeObject(g.Name)


def _drive(asm, feat, seed, link, index, mirror=None):
    """link becomes an instance of feat: driven by its seed, not fixed."""
    _unfix(asm, link)
    for prop, t in ((OF_PROP, "App::PropertyString"), (SEED_PROP, "App::PropertyLink"),
                    (MOVE_PROP, "App::PropertyPlacement"), (MIRROR_PROP, "App::PropertyString"),
                    (INDEX_PROP, "App::PropertyString")):
        if not hasattr(link, prop):
            link.addProperty(t, prop, "FreeCAD", "Component pattern instance")
            link.setEditorMode(prop, 2)
    setattr(link, OF_PROP, feat.Name)
    setattr(link, SEED_PROP, seed)
    setattr(link, INDEX_PROP, index)
    if mirror is not None:
        setattr(link, MIRROR_PROP, json.dumps(mirror))
    else:
        setattr(link, MOVE_PROP, link.Placement.multiply(seed.Placement.inverse()))


def make_feature(asm, kind, entries, values, label=None):
    """entries: [(seed, index, link, mirror spec or None)] in order. The pattern feature, its
    instances driven by their seeds. label: the feature being edited (it is kept, its old
    instances are already gone) or None for a new one."""
    mated = False
    if label is not None and not isinstance(label, str) and is_pattern(label):
        feat = label
        mated = _keep_old(asm, feat, entries)
    else:
        feat = asm.newObject("App::FeaturePython", NAMES[kind])
        PatternFeature(feat)
        setattr(feat, KIND_PROP, kind)
        feat.Label = _name(asm, kind)
        if App.GuiUp and feat.ViewObject is not None:
            ViewProviderPattern(feat.ViewObject)
    setattr(feat, DATA_PROP, json.dumps(_keep_reference(asm, kind, values, [e[2] for e in entries])))
    order = []
    for seed, _i, _l, _m in entries:
        if seed not in order:
            order.append(seed)
    feat.FwPatternSeeds = order
    for seed, index, link, mirror in entries:
        _drive(asm, feat, seed, link, index, mirror)
    for seed in order:
        _as_seed(seed, [e[2] for e in entries if e[0] is seed])
    feat.FwPatternInstances = [e[2] for e in entries]
    asm.Document.recompute()
    if mated:
        from . import asmrebuild
        asmrebuild.after(asm)       # what is mated to the copies comes along, and the copies of these copies
    return feat


_making = []        # assemblies whose pattern is being made (build): one rebuild at the end


def rebuilt(asm):
    """After a run of new components. Inside build() the pattern's own rebuild does it, once for all of them."""
    if asm.Document.Name not in _making:
        asm.Document.recompute()


@contextlib.contextmanager
def _still(doc):
    """The file's 3D views wait with drawing: FreeCAD's progress bar draws them again and again meanwhile, for a
    pattern of 500 components several seconds."""
    held = []
    try:
        gd = Gui.getDocument(doc.Name) if App.GuiUp else None
        for view in gd.mdiViewsOfType("Gui::View3DInventor") if gd is not None else ():
            widget = view.graphicsView()
            if widget.updatesEnabled():
                widget.setUpdatesEnabled(False)
                held.append(widget)
    except Exception as _fw_err:
        _fw_log("asmcpattern._still", _fw_err)
    try:
        yield
    finally:
        for widget in held:
            try:
                widget.setUpdatesEnabled(True)
            except RuntimeError:        # the view is gone
                pass


def build(asm, kind, comps, generate, values, skip=(), label=None, mirror=None):
    """_build() with one rebuild and the views' drawing held."""
    name = asm.Document.Name
    _making.append(name)
    try:
        with _still(asm.Document):
            return _build(asm, kind, comps, generate, values, skip, label, mirror)
    finally:
        if name in _making:
            _making.remove(name)


def _build(asm, kind, comps, generate, values, skip, label, mirror):
    """Runs generate(seed) for each seed: [(index, link)] in order. Skipped indexes are taken
    away again; the rest become the pattern's instances. mirror(seed, link): the link's mirror
    spec, for Mirror Components."""
    doc = asm.Document
    entries = []
    skip = set(skip or ())
    for seed in comps:
        for index, link in generate(seed):
            if index in skip:
                _unfix(asm, link)
                doc.removeObject(link.Name)
                continue
            entries.append((seed, index, link, mirror(seed, link) if mirror else None))
    _making.remove(asm.Document.Name)
    if not entries and label is None:
        asm.Document.recompute()
        return None
    values = dict(values, skip=sorted(skip), seeds=[c.Name for c in comps])
    feat = make_feature(asm, kind, entries, values, label)
    if values.get("sync_cfg"):
        for seed, _index, link, _m in entries:
            sync_configuration(seed, link)
    return feat


def numbered(links, first=2):
    return [("(%d)" % (i + first), l) for i, l in enumerate(links)]


def _parameters():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def _stand(comp):
    """[name, place now, its own number]. A name is given again as soon as its component is deleted: the next part inserted is
    "Component" too, and the pattern would jump to it. The number is never given twice, and is kept in the file."""
    return [comp.Name, list(comp.Placement.toMatrix().A), comp.ID]


def _spot(comp, elem):
    """What a pattern's reference is on, to find it again when its part has changed: FreeCAD's history name of the face or
    edge, what the history says it is (as for a mate's picks), and where it is in the part. None for an element without
    such a name."""
    try:
        from . import asmtrail, persistrefs
        part = comp.LinkedObject
        shape = part.Shape
        name = shape.getElementMappedName(elem)
        g = ac.geometry(comp.getSubObject(elem))
        if not isinstance(name, str) or ";" not in name or g is None:
            return None
        back = comp.Placement.inverse()
        way = back.Rotation.multVec(V(g[2])).normalize() if len(g) > 2 else None
        spot = {"e": elem, "m": name, "kind": g[0], "p": list(back.multVec(V(g[1]))), "d": list(way) if way else None}
        rec = asmtrail._record((shape, part, elem), asmtrail._cache(part))
        if rec:
            look = persistrefs.signature(shape, elem, persistrefs._norm(shape))
            spot["r"], spot["s"] = rec, look and [list(x) if isinstance(x, (tuple, V)) else x for x in look]
        return json.loads(json.dumps(spot))
    except Exception as error:
        _fw_log("asmcpattern._spot", error)
        return None


def _same_spot(a, b):
    """Both lie in one plane, on one line or in one point."""
    if a["kind"] != b["kind"]:
        return False
    off = V(*b["p"]) - V(*a["p"])
    if not a["d"]:
        return off.Length < 1e-6
    way = V(*a["d"])
    if abs(way.dot(V(*b["d"]))) < 1.0 - 1e-12:
        return False
    along = abs(off.dot(way))
    return (along if a["kind"] == "plane" else math.sqrt(max(off.Length ** 2 - along ** 2, 0.0))) < 1e-6


_seen = {}          # (document, component, history name, place) -> (the part's shape, the reference in it)


def _by_history(comp, was):
    """The name of the face or edge now, "" when the part has it no more, None when its history doesn't tell."""
    if not was.get("r"):
        return None
    try:
        from . import asmtrail
        part, s = comp.LinkedObject, was.get("s")
        look = s and (s[0], s[1], tuple(s[2]), V(*s[3]) if s[3] is not None else None, s[4], s[5], tuple(s[6]))
        got = asmtrail._find(was["r"], None, part, part.Shape, was["e"], look, asmtrail._cache(part))
        return None if got is None else got[1] or ""
    except Exception as error:
        _fw_log("asmcpattern._by_history", error)
        return None


def _spot_now(comp, was):
    """The reference was of _spot() as the part has it now: by its history name, or what its history says it is (a later
    feature that cuts into a face renames it), or else the face or edge that lies where it lay. None when there is none."""
    shape = comp.LinkedObject.Shape
    key = comp.Document.Name, comp.Name, was["m"], tuple(was["p"])
    if key in _seen and _seen[key][0].isSame(shape):
        return _seen[key][1]
    elem = shape.getElementName(was["m"])
    if not re.match(r"(Face|Edge|Vertex)\d+$", elem or ""):
        elem = _by_history(comp, was)
    now = _spot(comp, elem) if elem else None
    if elem is None:
        kind = re.match("[A-Za-z]*", was["e"]).group()
        count = len({"Face": shape.Faces, "Edge": shape.Edges}.get(kind, ()))
        like = [x for x in (_spot(comp, "%s%d" % (kind, i + 1)) for i in range(count)) if x and _same_spot(was, x)]
        now = min(like, key=lambda x: (V(*x["p"]) - V(*was["p"])).Length, default=None)
    if now is not None and now["kind"] != was["kind"]:
        now = None
    if len(_seen) > 2000:
        _seen.clear()
    _seen[key] = shape, now
    return now


def _shift(was, now):
    """The way from the reference was to now, in the part: no turn about it and no slide in it."""
    if _same_spot(was, now):
        return App.Placement()
    turn, off = App.Rotation(), V(*now["p"]) - V(*was["p"])
    if was["d"]:
        one, two = V(*was["d"]), V(*now["d"])
        if one.dot(two) < 0.0:
            two = two * -1.0
        turn, along = App.Rotation(one, two), two * off.dot(two)
        off = along if was["kind"] == "plane" else off - along
    at = V(*was["p"])
    return App.Placement(at + off, turn).multiply(App.Placement(at * -1.0, App.Rotation()))


def _leads(feat):
    """The names of what places this pattern's copies: its originals, and the parts with its axis, directions or plane."""
    on = data(feat).get("on") or []
    return [c.Name for c in seeds(feat)] + [at[0] for at in ([on] if isinstance(on, list) else on.values()) if at]


def _in_order(asm):
    """The patterns, each one after those that place its originals or the part with its axis (after an edit they can stand in
    another order, and the copies were one solve behind)."""
    feats = patterns(asm)
    maker = {link.Name: feat for feat in feats for link in instances(feat)}
    out = []

    def put(feat, above):
        if feat in out or feat in above:
            return
        for name in _leads(feat):
            if name in maker:
                put(maker[name], above + [feat])
        out.append(feat)
    for feat in feats:
        put(feat, [])
    return out


def _placed_by(asm, links):
    """The names of links and of every copy that other patterns make from them or about them: they all stand where the
    pattern with these links puts them, so none of them can lead it."""
    names = {link.Name for link in links}
    for feat in _in_order(asm):
        if names.intersection(_leads(feat)):
            names.update(link.Name for link in instances(feat))
    return names


def _reference(asm, label, led=()):
    """_stand() of the component that a reference like "Edge3@Plate<1>" is on; None when it isn't on one (an origin axis or
    plane), or on one of led: with its axis on its own copy a pattern went on turning with every solve."""
    elem, name = _parse_label(label if isinstance(label, str) else "")
    comp = next((c for c in ac.components(asm) if c.Label == name), None) if name else None
    if comp is None or comp.Name in led:
        return None
    spot = _spot(comp, elem)
    return _stand(comp) + ([spot] if spot else [])


def _linear_references(v):
    """[(label, the values it belongs to, names of its points, names of its directions)]: the references of a linear pattern can
    be on different parts, and a direction without one is the assembly's own axis."""
    labels = (list(v.get("labels") or ()) + ["", ""])[:2]
    out = [(label, v, (), ("d%d" % (k + 1),)) for k, label in enumerate(labels)]
    if v.get("rot"):
        out.append((v["rot"].get("label"), v["rot"], ("point",), ("dir",)))
    for up in v.get("upto") or ():
        out.append((up.get("label"), up, ("point",), ("normal",)))
        out.append((up.get("seed_label"), up, ("seed_point",), ()))
    return out


def _keep_reference(asm, kind, v, links=()):
    """v with "on": the component its axis or plane is on and where that one stands now; of a linear pattern {label: the same}.
    links: the pattern's own copies."""
    if len(v.get("on") or ()) == 2 and isinstance(v["on"], list):       # read from a file: name and place
        comp = asm.Document.getObject(v["on"][0])
        return v if comp is None else dict(v, on=v["on"] + [comp.ID])
    if "on" in v or v.get("src") or kind not in ("circular", "linear", "mirror"):
        return v
    try:
        led = _placed_by(asm, links)
        if kind == "linear":
            on = {label: _reference(asm, label, led) for label, *_rest in _linear_references(v)}
            on = {label: at for label, at in on.items() if at is not None}
        else:
            on = _reference(asm, v.get("axis_label" if kind == "circular" else "plane"), led)
    except Exception as error:
        _fw_log("asmcpattern._keep_reference", error)
        return v
    return dict(v, on=on) if on else v


def _moved(asm, on):
    """(how what the reference is on moved since, on for now): its component, see _stand, or the face or edge in the
    component's part, see _spot. None when it didn't, or is gone."""
    comp = asm.Document.getObject(on[0])
    if comp is None or (len(on) > 2 and comp.ID != on[2]):
        return None
    was = App.Placement(App.Matrix(*on[1]))
    spot = on[3] if len(on) > 3 else None
    now = _spot_now(comp, spot) if spot else None
    # (the last digits differ after saving and opening: written again, the assembly would open as changed)
    if comp.Placement.isSame(was, 1e-9) and (now is None or (now["e"], now["m"]) == (spot["e"], spot["m"])
                                             and _same_spot(now, spot)):
        return None
    way = comp.Placement.multiply(_shift(spot, now)) if now else comp.Placement
    return way.multiply(was.inverse()), _stand(comp) + ([now or spot] if spot else [])


def _take_along(d, values, points, ways):
    for key in points:
        if values.get(key):
            values[key] = list(d.multVec(V(*values[key])))
    for key in ways:
        if values.get(key):
            values[key] = list(d.Rotation.multVec(V(*values[key])))


def _one_plane(feat, v):
    """The copies of a mirror mirrored about the plane its values name. (An Undo can take back one of the two only.)"""
    if not (v.get("point") and v.get("normal")):
        return
    for link in instances(feat):
        spec = getattr(link, MIRROR_PROP, "")
        if spec:
            m = json.loads(spec)
            if m["point"] != v["point"] or m["normal"] != v["normal"]:
                m["point"], m["normal"] = v["point"], v["normal"]
                setattr(link, MIRROR_PROP, json.dumps(m))


def _carry(asm, feat, v):
    """The component with the pattern's axis, direction or plane was moved, or its part changed there: they go along, as in
    SolidWorks. Without this the copies turned about the place where the axis was when the pattern was made."""
    kind, on = getattr(feat, KIND_PROP, ""), v.get("on")
    if not on or kind not in ("circular", "linear", "mirror") or not _parameters().GetBool("PatternsFollowReference", True):
        return v
    out = json.loads(json.dumps(v))
    if kind == "linear":
        moved = {label: got for label, got in ((label, _moved(asm, at)) for label, at in on.items()) if got is not None}
        if not moved:
            return v
        for label, values, points, ways in _linear_references(out):
            if label in moved:
                _take_along(moved[label][0], values, points, ways)
        out["on"].update({label: now for label, (_d, now) in moved.items()})
        for link in instances(feat):
            seed = getattr(link, SEED_PROP, None)
            if seed is None:
                continue
            i, j = (int(n) for n in (getattr(link, INDEX_PROP).strip("()") + ",1").split(",")[:2])
            change = instance_move(out, i, j, seed).multiply(instance_move(v, i, j, seed).inverse())
            setattr(link, MOVE_PROP, change.multiply(getattr(link, MOVE_PROP)))
    else:
        got = _moved(asm, on)
        if got is None:
            _one_plane(feat, v)
            return v
        d, out["on"] = got
        _take_along(d, out, ("axis_point", "point"), ("axis", "normal"))
        _one_plane(feat, out)
        for link in instances(feat) if kind == "circular" else ():
            if hasattr(link, MOVE_PROP):
                setattr(link, MOVE_PROP, d.multiply(getattr(link, MOVE_PROP)).multiply(d.inverse()))
    setattr(feat, DATA_PROP, json.dumps(out))
    return out


def drivers(asm):
    """[(name, shape's code)] of what the component patterns go by in the assembly's own file: a driving sketch or curve.
    A change of it is a reason to look at the patterns (asmrebuild), as the change of a part is."""
    out, parts = [], ac.components(asm)
    for feat in patterns(asm):
        v = data(feat)
        for src in (v.get("src"), v.get("src2")):
            top = asm.Document.getObject(src[1]) if src else None
            path = top.getSubObjectList(src[2]) if top is not None else ()
            if any(obj in parts for obj in path):
                continue
            out += [(obj.Name, obj.Shape.hashCode()) for obj in path
                    if obj.Document is asm.Document and obj.isDerivedFrom("Part::Feature")]
    return out


def follow(asm):
    """After a solve: every pattern instance back where its pattern keeps it."""
    from . import asmpattern
    for feat in _in_order(asm):
        if getattr(feat, "Suppressed", False):
            continue
        v = data(feat)
        try:
            v = _carry(asm, feat, v)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: pattern reference: %s\n" % error)
        if v.get("src") and getattr(feat, KIND_PROP, "") in ("curve", "sketch", "chain"):
            try:
                nv = asmpattern.refollow(asm, feat, v)
                if nv is not None:
                    setattr(feat, DATA_PROP, json.dumps(nv))
                    v = nv
            except Exception as error:
                App.Console.PrintLog("FreeCAD: driven pattern: %s\n" % error)
        if getattr(feat, KIND_PROP, "") == "driven":
            try:
                nv = asmpattern.refollow_driven(asm, feat, v)     # the driving pattern changed
                if nv is not None:
                    setattr(feat, DATA_PROP, json.dumps(nv))
                    v = nv
            except Exception as error:
                App.Console.PrintLog("FreeCAD: driven pattern: %s\n" % error)
        sync = bool(v.get("sync"))
        sync_cfg = bool(v.get("sync_cfg"))
        for link in instances(feat):
            seed = getattr(link, SEED_PROP, None)
            if seed is None:
                continue
            try:
                spec = getattr(link, MIRROR_PROP, "")
                if spec:
                    m = json.loads(spec)
                    if m.get("type"):       # the middle of the part as it is now
                        ref = asmpattern.mirror_ref_now(seed, m["type"])
                        if ref and (V(*ref) - V(*m["ref"])).Length > 1e-6:
                            m["ref"] = ref
                            setattr(link, MIRROR_PROP, json.dumps(m))
                    if m.get("hand"):
                        want = asmpattern.hand_placement(seed.Placement, V(*m["point"]), V(*m["normal"]), m["hand"])
                    else:
                        want = asmpattern.mirrored_placement(seed.Placement, V(*m["point"]), V(*m["normal"]), tuple(m["flip"]),
                                                             m.get("ref"))
                elif (v.get("rot") or {}).get("align"):     # the point that goes round moves with the seed
                    i, j = (int(n) for n in (getattr(link, INDEX_PROP).strip("()") + ",1").split(",")[:2])
                    move = instance_move(v, i, j, seed)
                    if not getattr(link, MOVE_PROP).isSame(move, 1e-9):
                        setattr(link, MOVE_PROP, move)      # a Pattern Driven pattern reads it
                    want = move.multiply(seed.Placement)
                else:
                    want = getattr(link, MOVE_PROP).multiply(seed.Placement)
                if not link.Placement.isSame(want, 1e-9):
                    link.Placement = want
                if sync:
                    sync_flexible(seed, link)
                if sync_cfg:
                    sync_configuration(seed, link)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: pattern instance: %s\n" % error)


def sync_flexible(seed, inst):
    """Synchronize movement of flexible subassembly components: a flexible subassembly's
    instance takes its components where the seed has them (each in its own frame)."""
    if not ac.is_flexible(seed) or not ac.is_subassembly(inst):
        return False
    if getattr(inst, "Rigid", True):
        ac.set_rigid(inst, False)
    moved = False
    for b, a in ac.pair(ac.sub_components(inst), ac.sub_components(seed)):
        if not b.Placement.isSame(a.Placement, 1e-9):
            b.Placement = App.Placement(a.Placement)
            moved = True
    return moved


SYNC_TEXT = "Synchronize movement of flexible subassembly components"
SYNC_CFG_TEXT = "Synchronize configuration of patterned components to seed"


def add_options(panel):
    """SolidWorks' Options box of the component patterns: Synchronize movement of flexible
    subassembly components (off by default); kept in the pattern's values."""
    if getattr(panel, "sync", None) is not None or not hasattr(panel, "form"):
        return panel
    from . import asmpm
    lay = getattr(panel, "_options_lay", None)     # asmpkg371: a PM with its own Options group gets the box there
    box = None
    if lay is None:
        box, lay = asmpm._box("Options")
    panel.sync = QtWidgets.QCheckBox(SYNC_TEXT)
    panel.sync.setObjectName("FW_PatternSync")
    panel.sync.setToolTip("Instances of a flexible subassembly move their components as the seed's do")
    if not getattr(panel, "NO_SYNC_MOVEMENT", False):     # SW read 040b: the Chain PM's Options has no such row
        lay.addWidget(panel.sync)
    # SW read 040b (Circular and Chain): Synchronize configuration of patterned components to seed
    panel.sync_cfg = QtWidgets.QCheckBox(SYNC_CFG_TEXT)
    panel.sync_cfg.setObjectName("FW_PatternSyncConfig")
    panel.sync_cfg.setToolTip("The instances show the configuration the seed shows, and follow it when it changes")
    lay.addWidget(panel.sync_cfg)
    if box is not None:
        panel.form = list(panel.form) + [box]
    values0, load0 = panel.values, getattr(panel, "load", None)

    def values():
        v = values0()
        v["sync"] = panel.sync.isChecked() and not getattr(panel, "NO_SYNC_MOVEMENT", False)
        v["sync_cfg"] = panel.sync_cfg.isChecked()
        return v
    panel.values = values
    if load0 is not None:
        def load(v):
            load0(v)
            panel.sync.setChecked(bool(v.get("sync")))
            panel.sync_cfg.setChecked(bool(v.get("sync_cfg")))
        panel.load = load
    return panel


def seed_configuration_changed(seed):
    """A component shown in another configuration: the patterns that keep their instances in their seed's
    configuration (Synchronize configuration of patterned components to seed) bring this seed's along."""
    asm = ac.assembly_of(seed.Document)
    if asm is None:
        return False
    changed = False
    for feat in patterns(asm):
        if not data(feat).get("sync_cfg") or seed not in seeds(feat):
            continue
        for link in instances(feat):
            if getattr(link, SEED_PROP, None) is seed:
                changed = sync_configuration(seed, link) or changed
    return changed


def sync_configuration(seed, inst):
    """Synchronize configuration of patterned components to seed: the instance shows the seed's
    configuration. True when it changed."""
    try:
        from . import asmcfginst, asminsert
        src = asmcfginst.source(seed)
        if src is None or asmcfginst.is_subassembly(seed) != asmcfginst.is_subassembly(inst):
            return False
        want = asmcfginst.configuration(seed)
        changed = False
        part = asmcfginst.source(inst)
        if part is not src and (asminsert.is_virtual(inst) or part is None or part.Document is not inst.Document):
            return False                        # a part of its own by now (Make Virtual, Make Independent)
        if part is not src and not asmcfginst.is_copy(inst):
            inst.LinkedObject = src             # made from the seed's own copy: the part itself, shown in want
            changed = True
        if want and asmcfginst.configuration(inst) != want:
            changed = bool(asmcfginst.set_configuration(inst, want, recompute=False)) or changed
        return changed
    except Exception as _fw_err:
        _fw_log("asmcpattern.py:sync configuration", _fw_err)
    return False


def delete(feat):
    """The pattern and its instances (SolidWorks deletes the instances with the pattern)."""
    asm = ac.assembly_of(feat.Document)
    doc = feat.Document
    doc.openTransaction("Delete %s" % feat.Label)
    try:
        for link in instances(feat):
            _unfix(asm, link)
            doc.removeObject(link.Name)
        doc.removeObject(feat.Name)
    finally:
        doc.commitTransaction()
    doc.recompute()


def dissolve(feat):
    """Dissolve Pattern: the instances stay as plain components, fixed where they are."""
    asm = ac.assembly_of(feat.Document)
    doc = feat.Document
    doc.openTransaction("Dissolve Pattern")
    try:
        for link in instances(feat):
            for prop in (OF_PROP, SEED_PROP, MOVE_PROP, MIRROR_PROP, INDEX_PROP):
                if hasattr(link, prop):
                    link.removeProperty(prop)
            ac.fix(asm, link)
        feat.FwPatternInstances = []
        doc.removeObject(feat.Name)
    finally:
        doc.commitTransaction()
    doc.recompute()


def edit(feat):
    """Edit Feature: the pattern's PM with its values; OK makes it again under the same name."""
    from . import asmpm, asmpattern
    asm = ac.assembly_of(feat.Document)
    if asm is None or not asmpm.close_open():
        return None
    cls = {"linear": LinearPanel, "circular": asmpattern.CircularPatternPanel, "mirror": asmpattern.MirrorPanel,
           "sketch": asmpattern.SketchPatternPanel, "curve": asmpattern.CurvePatternPanel,
           "chain": asmpattern.ChainPatternPanel, "driven": asmpattern.PatternDrivenPanel}[getattr(feat, KIND_PROP)]
    panel = cls(asm, seeds(feat))
    if getattr(feat, KIND_PROP) != "mirror":
        add_options(panel)
    panel.editing = feat
    if hasattr(panel, "load"):
        panel.load(data(feat))
    asmpm._track(panel)
    Gui.Control.showDialog(panel)
    return panel


def replace_old(panel):
    """On OK while editing: the old instances wait for the new ones (_keep_old); returns the feature, kept for them."""
    feat = getattr(panel, "editing", None)
    if feat is None:
        return None
    doc = feat.Document
    asm = ac.assembly_of(doc)
    _OLD[(doc.Name, feat.Name)] = instances(feat)
    feat.FwPatternInstances = []
    panel.editing = None
    return feat


_OLD = {}           # (document, pattern being edited) -> its copies until then


_HAND_VALUES = ("prefix", "suffix", "derived", "break_link", "folder", "transfer", "visual")


def opposite_kept(feat, values, comps):
    """{seed: its opposite-hand copy} of those that stay when feat is edited: the options they were made with are the same,
    and their part is still the mirror image of the seed's. A new part file for each OK left the old one behind, and the
    mates on the copy and what was changed in its part were gone."""
    from . import asmcfginst
    before = data(feat)
    if any(before.get(k) != values.get(k) for k in _HAND_VALUES):
        return {}
    out = {}
    for copy in instances(feat):
        seed = getattr(copy, SEED_PROP, None)
        if seed in comps and '"hand"' in getattr(copy, MIRROR_PROP, "") \
                and _mirror_image(asmcfginst.source(copy), seed, json.loads(getattr(copy, MIRROR_PROP))["hand"]):
            out[seed] = copy
    return out


def _mirror_image(part, seed, key):
    """part was made as the mirror image of what the component seed shows, and still is (key: the matrix from part to
    original)."""
    from . import asmcfginst
    original = seed.LinkedObject
    if part is None or original is None:
        return False
    if part.TypeId == "Part::Mirroring":
        source = part.Source
        if asmcfginst.has_copy(seed):       # (each has a body of its own; in older files both had the seed's)
            return asmcfginst.has_copy(source) and asmcfginst.source(source) is asmcfginst.source(seed) \
                and asmcfginst.configuration(source) == asmcfginst.configuration(seed)
        return source is not None and source.getLinkedObject(True) is original.getLinkedObject(True)
    a, b = part.Shape, original.Shape        # (Break link to original part: nothing in it says what it came from)
    if a.isNull() or b.isNull() or len(a.Vertexes) != len(b.Vertexes) or any(
            abs(x - y) > 1e-6 * max(abs(x), abs(y)) for x, y in ((a.Volume, b.Volume), (a.Area, b.Area))):
        return False
    # as large, but maybe with a hole in another place, or the other hand: every corner must lie on its image
    k, corners = App.Matrix(*key), {}
    for v in b.Vertexes:        # (by cells of 0.01 mm: Shape.distToShape took half a minute for a thousand corners)
        corners.setdefault(tuple(math.floor(q * 100) for q in v.Point), []).append(v.Point)

    def there(p):
        x, y, z = (math.floor(q * 100) for q in p)
        return any((p - q).Length < 1e-3 for i in (-1, 0, 1) for j in (-1, 0, 1) for n in (-1, 0, 1)
                   for q in corners.get((x + i, y + j, z + n), ()))
    return (k.multVec(a.CenterOfGravity) - b.CenterOfGravity).Length < 1e-3 and all(
        there(k.multVec(v.Point)) for v in a.Vertexes)


def _keep_old(asm, feat, entries):
    """A copy stays the same component when its pattern is edited: the old one takes the place of the new one with its
    number, also when it has become a part of its own (Make Virtual, Make Independent) or shows another configuration. Its
    mates, a pattern made on it, and that it is hidden or suppressed stay with it. The others go, and an opposite-hand copy
    that has to be another part now. True when one stays that has a mate or the copies of another pattern: these come along."""
    from . import asmcfginst
    olds = _OLD.pop((asm.Document.Name, feat.Name), ())
    if not olds:
        return False
    mated = {r[0] for j in ac.mates(asm) for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)) if r}
    mated.update(seed for other in patterns(asm) if other is not feat for seed in seeds(other))
    at = {(seed.Name, index): k for k, (seed, index, _link, _mirror) in enumerate(entries)}
    kept = False
    for old in olds:
        seed = getattr(old, SEED_PROP, None)
        k = at.get((seed.Name, getattr(old, INDEX_PROP, ""))) if seed is not None else None
        if k is not None:
            _seed, index, link, mirror = entries[k]
            if link is old:             # an opposite-hand copy that stayed as it is (opposite_kept)
                kept = kept or old in mated
                continue
            plain = mirror is None or "hand" not in mirror and '"hand"' not in getattr(old, MIRROR_PROP, "")
            if plain or old.TypeId == link.TypeId and asmcfginst.source(old) is asmcfginst.source(link):
                old.Placement = link.Placement
                entries[k] = (seed, index, old, mirror)
                kept = kept or old in mated
                old = link
        _unfix(asm, old)
        asm.Document.removeObject(old.Name)
    return kept


def deleted(asm, comp):
    """A copy is deleted: SOLIDWORKS adds it to the pattern's Instances to Skip, so that it does not come back when the
    pattern is edited or what drives it changes. (Where two seeds have copies with one number, once both are gone.) Mirror
    Components has no such list: what was mirrored goes from its Components to Mirror."""
    seed = getattr(comp, SEED_PROP, None)
    feat = asm.Document.getObject(getattr(comp, OF_PROP, ""))
    if seed is None or not is_pattern(feat):
        return
    v = data(feat)
    if getattr(comp, MIRROR_PROP, ""):
        feat.FwPatternSeeds = [c for c in feat.FwPatternSeeds if c is not seed]
        setattr(feat, DATA_PROP, json.dumps(dict(v, seeds=[name for name in v.get("seeds") or [] if name != seed.Name])))
        return
    index = getattr(comp, INDEX_PROP, "")
    if any(link is not comp and getattr(link, INDEX_PROP, "") == index for link in instances(feat)):
        return
    if index not in (v.get("skip") or []):
        setattr(feat, DATA_PROP, json.dumps(dict(v, skip=sorted(set(v.get("skip") or []) | {index}))))


def _as_seed(seed, links):
    """Copies made while their seed is suppressed are suppressed with it, and come back with it."""
    from . import asmcomp
    if not asmcomp.is_suppressed(seed):
        return
    new = [link for link in links if not asmcomp.is_suppressed(link)]
    for link in new:
        asmcomp.suppress(link, True, solve=False)
    if new:
        prop = asmcomp.WITH_SEED_PROP
        if not hasattr(seed, prop):
            seed.addProperty("App::PropertyStringList", prop, "FreeCAD", "Pattern instances suppressed with it")
            seed.setEditorMode(prop, 2)
        setattr(seed, prop, list(getattr(seed, prop) or []) + [link.Name for link in new])


class PatternFeature:
    def __init__(self, obj):
        obj.Proxy = self
        if not hasattr(obj, KIND_PROP):
            obj.addProperty("App::PropertyString", KIND_PROP, "FreeCAD", "Component pattern")
            obj.addProperty("App::PropertyString", DATA_PROP, "FreeCAD", "Its PropertyManager's values")
            obj.addProperty("App::PropertyLinkListHidden", "FwPatternSeeds", "FreeCAD", "Seed components")
            obj.addProperty("App::PropertyLinkListHidden", "FwPatternInstances", "FreeCAD", "Instances")
            obj.addProperty("App::PropertyBool", "Suppressed", "FreeCAD", "Suppressed")
            for p in (KIND_PROP, DATA_PROP):
                obj.setEditorMode(p, 2)

    def execute(self, obj):
        pass

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderPattern:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        try:
            from pivy import coin
            vobj.addDisplayMode(coin.SoGroup(), "Default")
        except Exception as _fw_err:
            _fw_log("asmcpattern.py:354", _fw_err)

    def getIcon(self):
        kind = getattr(getattr(self, "Object", None), KIND_PROP, "linear")
        return {"circular": "PartDesign_PolarPattern", "mirror": "PartDesign_Mirrored"}.get(kind, "PartDesign_LinearPattern")

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def claimChildren(self):
        if _SHOW_ALL[0]:
            return []           # every_component(): the writers walk past what a row holds
        obj = getattr(self, "Object", None)
        if obj is None:
            return []
        _give_back_later(obj.Document)
        return instances(obj)

    def doubleClicked(self, vobj):
        edit(vobj.Object)
        return True

    def setupContextMenu(self, vobj, menu):
        menu.addAction("Edit Feature").triggered.connect(lambda: edit(vobj.Object))
        menu.addAction("Dissolve Pattern").triggered.connect(lambda: dissolve(vobj.Object))

    def onDelete(self, vobj, subs):
        feat = vobj.Object
        doc = feat.Document
        asm = ac.assembly_of(doc)
        for link in instances(feat):
            try:
                _unfix(asm, link)
                doc.removeObject(link.Name)
            except Exception as _fw_err:
                _fw_log("asmcpattern.py:387", _fw_err)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


# ---------------------------------------------------------------- Instances to Skip
if Gui is not None:
    class SkipBox:
        """SolidWorks' Instances to Skip: the instances by number; a checked one is not made."""

        def __init__(self, labels_fn, title="Instances to Skip", caption=""):
            from . import asmpm
            self.labels_fn = labels_fn
            self.box, lay = asmpm._box(title)
            if caption:         # SW read 040b: Circular's Instances to Override, its "Skipped instances" list
                lay.addWidget(QtWidgets.QLabel(caption))
            self.list = QtWidgets.QListWidget()
            self.list.setObjectName("FW_PatternSkip")
            self.list.setFixedHeight(asmpm._rows(self.list, 4))
            self.list.setToolTip("Check the instances not to make")
            lay.addWidget(self.list)
            self.refresh()

        def refresh(self, *args):
            keep = self.skipped()
            self.list.clear()
            for label in self.labels_fn():
                it = QtWidgets.QListWidgetItem(label)
                it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
                it.setCheckState(QtCore.Qt.Checked if label in keep else QtCore.Qt.Unchecked)
                self.list.addItem(it)

        def skipped(self):
            return [self.list.item(i).text() for i in range(self.list.count())
                    if self.list.item(i).checkState() == QtCore.Qt.Checked]

        def set(self, labels):
            for i in range(self.list.count()):
                it = self.list.item(i)
                it.setCheckState(QtCore.Qt.Checked if it.text() in labels else QtCore.Qt.Unchecked)


# ---------------------------------------------------------------- Linear Component Pattern
def turned(v, i, seed):
    """Rotate instances: what turns instance i of Direction 1 before it moves along the directions,
    (i - 1) times the angle about the axis. Align to seed: only the seed's bounding box center or
    origin goes round, the instance keeps the seed's orientation."""
    r = v.get("rot")
    if not r:
        return App.Placement()
    axis = V(*r["dir"]) * (-1 if r.get("reverse") else 1)
    turn = App.Placement(V(), App.Rotation(axis, r["angle"] * (i - 1)), V(*r["point"]))
    if not r.get("align"):
        return turn
    c = V(seed.Placement.Base) if r.get("ref") == "origin" else _bbox_center([seed])
    return App.Placement(turn.multVec(c) - c, App.Rotation())


def instance_move(v, i, j, seed):
    """The placement that takes the seed to instance (i, j) of a Linear Component Pattern."""
    move = V(*v["d1"]).normalize() * (v["s1"] * (i - 1))
    if j > 1:
        move = move + V(*v["d2"]).normalize() * (v["s2"] * (j - 1))
    return App.Placement(move, App.Rotation()).multiply(turned(v, i, seed))


def linear_instances(asm, seed, d1, s1, n1, d2=None, s2=0.0, n2=1, seed_only=False, turn=None):
    """[(index, link)]: (i) along Direction 1, (i,j) with Direction 2 ((1,j) the seed's own
    column; Pattern seed only: Direction 2 copies the seed alone). turn(i): Rotate instances."""
    from . import asmcfginst
    out = []
    d1 = V(d1).normalize()
    d2 = V(d2).normalize() if d2 is not None and n2 > 1 else None
    for j in range(1, (n2 if d2 is not None else 1) + 1):
        for i in range(1, n1 + 1):
            if i == 1 and j == 1:
                continue
            if seed_only and j > 1 and i > 1:
                continue
            move = d1 * (s1 * (i - 1))
            if d2 is not None:
                move = move + d2 * (s2 * (j - 1))
            pl = App.Placement(seed.Placement) if turn is None else turn(i).multiply(seed.Placement)
            pl.Base = pl.Base + move
            link = asmcfginst.another(asm, seed, pl)
            link.Placement = pl
            out.append(("(%d)" % i if d2 is None else "(%d,%d)" % (i, j), link))
    rebuilt(asm)
    return out


def _ref_geometry(shape):
    """(point, normal or None) of a picked reference: a flat face's plane, else a point on it."""
    g = ac.geometry(shape)
    if g is not None and g[0] == "plane":
        return V(g[1]), V(g[2]).normalize()
    try:
        if shape.ShapeType == "Vertex":
            return V(shape.Point), None
        return V(shape.CenterOfMass if hasattr(shape, "CenterOfMass") else shape.BoundBox.Center), None
    except Exception:
        return V(shape.BoundBox.Center), None


def _parse_label(label):
    elem, _at, comp = (label or "").partition("@")
    return elem.strip(), comp.strip()


def substitute(asm, label, d):
    """(label, how) for a direction reference "Edge3@Plate<1>": itself when it is still there and
    still along d, else (SolidWorks 2024) an edge or face of the same component along d, nearest
    the old element's place; ("", "missing") when there is none."""
    elem, comp_label = _parse_label(label)
    if not elem or not comp_label:
        return label, "ok"
    comp = next((c for c in ac.components(asm) if c.Label == comp_label), None)
    if comp is None:
        return "", "missing"
    d = V(d).normalize()
    try:
        shape = comp.Shape
    except Exception:
        return "", "missing"
    try:
        got = _direction_of(shape.getElement(elem))
        if got is not None and abs(abs(got.dot(d)) - 1.0) < 1e-6:
            return label, "ok"
    except Exception as _fw_err:
        _fw_log("asmcpattern.py:495", _fw_err)
    for kind, items in (("Edge", shape.Edges), ("Face", shape.Faces)):
        if not elem.startswith(kind):
            continue
        for i, e in enumerate(items, 1):
            try:
                got = _direction_of(e)
            except Exception:
                got = None
            if got is not None and abs(abs(got.dot(d)) - 1.0) < 1e-6:
                return "%s%d@%s" % (kind, i, comp.Label), "repaired"
    return "", "missing"


def substitute_axis(asm, label, point, d):
    """A circular pattern's axis reference: itself, else an edge or face of the same component on
    the same axis line (SolidWorks 2024); ("", "missing") when none."""
    elem, comp_label = _parse_label(label)
    comp = next((c for c in ac.components(asm) if c.Label == comp_label), None) if comp_label else None
    if comp is None:
        return ("", "missing") if comp_label else (label, "ok")
    p0, d = V(point), V(d).normalize()

    def on_line(shape):
        g = ac.geometry(shape)
        if g is None or g[0] not in ("axis", "line"):
            return False
        if abs(abs(V(g[2]).normalize().dot(d)) - 1.0) > 1e-6:
            return False
        off = V(g[1]) - p0
        return (off - d * off.dot(d)).Length < 1e-4
    try:
        if on_line(comp.Shape.getElement(elem)):
            return label, "ok"
    except Exception as _fw_err:
        _fw_log("asmcpattern.py:530", _fw_err)
    for kind, items in (("Face", comp.Shape.Faces), ("Edge", comp.Shape.Edges)):
        for i, e in enumerate(items, 1):
            try:
                if on_line(e):
                    return "%s%d@%s" % (kind, i, comp.Label), "repaired"
            except Exception:
                continue
    return "", "missing"


def repair_references(asm, v):
    """The pattern's direction references checked (and repaired) before its PM shows them."""
    labels = list(v.get("labels") or [])
    if not labels:
        return v
    out = dict(v)
    new, notes = [], []
    for k, label in enumerate(labels):
        d = v.get("d%d" % (k + 1))
        if not label or d is None:
            new.append(label)
            continue
        got, how = substitute(asm, label, d)
        new.append(got)
        if how != "ok":
            notes.append("%s: %s" % (label, "replaced by " + got if how == "repaired" else "missing (the direction is kept)"))
    out["labels"] = new
    if notes:
        App.Console.PrintMessage("FreeCAD: pattern references: %s\n" % "; ".join(notes))
    out["repairs"] = notes
    return out


def _direction_of(shape):
    """A straight edge or round face's axis, or a flat face's normal; None otherwise."""
    g = ac.geometry(shape)
    if g is None:
        return None
    if g[0] in ("axis", "line", "plane"):
        return V(g[2]).normalize()
    return None


class InstancePreview:
    """SolidWorks shows a component pattern's instances while its PM is open, and Reverse direction,
    Spacing or Instances move them at once. Each instance is the seed's own picture moved by its
    offset (nothing is made in the document until OK); while a pattern is edited its old instances
    are hidden."""

    def __init__(self, asm):
        self.asm = asm
        self.root = None
        self.moves = []
        self.hidden = []

    def _view(self):
        try:
            gd = Gui.getDocument(self.asm.Document.Name)
            return gd.ActiveView if gd is not None else None
        except Exception:
            return None

    def show(self, comps, moves, only=None):
        """moves: each instance's offset from the seed in the assembly: a vector (a move) or an
        App.Placement (a move and turn, e.g. round a circular pattern's axis). only: the component each
        of them is for, where they differ (Align to seed)."""
        from pivy import coin
        self.clear()
        view = self._view()
        if view is None or not comps or not moves:
            self.moves = list(moves) if comps else []
            return
        self.root = coin.SoSeparator()
        self.root.setName("FW_PatternPreview")
        try:
            gp = self.asm.getGlobalPlacement()
        except Exception:
            gp = App.Placement()
        for k, move in enumerate(moves):
            sep = coin.SoSeparator()
            t = coin.SoTransform()
            delta = move if isinstance(move, App.Placement) else App.Placement(V(move), App.Rotation())
            pl = delta.multiply(gp)
            t.translation.setValue(tuple(pl.Base))
            q = pl.Rotation.Q
            t.rotation.setValue(q[0], q[1], q[2], q[3])
            sep.addChild(t)
            for comp in comps if only is None else [only[k]]:
                try:
                    node = comp.ViewObject.RootNode
                except Exception:
                    node = None
                if node is not None:
                    sep.addChild(node)
            self.root.addChild(sep)
        view.getSceneGraph().addChild(self.root)
        self.moves = list(moves)

    def clear(self):
        if self.root is not None:
            view = self._view()
            try:
                if view is not None:
                    from . import scenedetach; scenedetach.detach_later(view.getSceneGraph(), self.root)   # issue #17: not mid-traversal
            except Exception as _fw_err:
                _fw_log("asmcpattern.py:635", _fw_err)
        self.root = None
        self.moves = []

    def hide_old(self, links):
        from . import cleanopen
        for link in links:
            try:
                if link.ViewObject.Visibility:
                    with cleanopen.unchanged(link.Document):    # (Cancel left the file marked as changed)
                        link.ViewObject.Visibility = False
                    self.hidden.append(link)
            except Exception as _fw_err:
                _fw_log("asmcpattern.py:646", _fw_err)

    def restore_old(self):
        from . import cleanopen
        for link in self.hidden:
            try:
                with cleanopen.unchanged(link.Document):
                    link.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("asmcpattern.py:653", _fw_err)
        self.hidden = []


def linear_moves(v, skipped=(), seed=None):
    """[(label, offset)] of a Linear Component Pattern's instances from its PM values, less the
    skipped ones (the same instances and labels as linear_instances makes). With Rotate instances
    each offset is the seed's placement change."""
    d1 = V(*v["d1"]).normalize()
    n2 = int(v.get("n2", 1) or 1)
    d2 = V(*v["d2"]).normalize() if n2 > 1 else None
    out = []
    for j in range(1, (n2 if d2 is not None else 1) + 1):
        for i in range(1, int(v["n1"]) + 1):
            if (i, j) == (1, 1) or (v.get("seed_only") and j > 1 and i > 1):
                continue
            label = "(%d)" % i if d2 is None else "(%d,%d)" % (i, j)
            if label in skipped:
                continue
            if v.get("rot"):
                out.append((label, instance_move(v, i, j, seed)))
                continue
            move = d1 * (v["s1"] * (i - 1))
            if d2 is not None:
                move = move + d2 * (v["s2"] * (j - 1))
            out.append((label, move))
    return out


if Gui is not None:
    class LinearPanel:
        """SolidWorks' Linear Component Pattern PM."""

        def __init__(self, asm, comps):
            from . import asmpm, asmpattern
            self.asm = asm
            self.editing = None
            self.dirs = [None, None]        # (vector, label) picked for Direction 1 and 2
            self.active = 0                 # the direction box a pick goes to
            # picks made before the PM opened are its components (the seed): later picks go to the boxes
            self._seen = set()
            try:
                self._seen = {(sel.Object.Name, sub) for sel in Gui.Selection.getSelectionEx("", 0)
                              for sub in (sel.SubElementNames or ("",))}
            except Exception as _fw_err:
                _fw_log("asmcpattern.py:694", _fw_err)
            boxes = []
            self.fields = []
            for n in (1, 2):
                if n == 1:
                    box, lay = asmpm._box("Direction 1", "Linear Pattern", "ASSEMBLIES_LINEAR_PATTERN")
                else:
                    box, lay = asmpm._box("Direction 2")
                row = QtWidgets.QHBoxLayout()
                pick = QtWidgets.QLineEdit("")
                pick.setObjectName("FW_PatternDirection%d" % n)
                pick.setReadOnly(True)
                pick.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
                pick.setToolTip("Pattern Direction: pick an edge, axis or flat face")
                pick.setPlaceholderText("Pattern Direction")
                pick.installEventFilter(self._focus_filter(n - 1))
                asmpattern.click_box(self, ("dir", n - 1), pick)
                axis = QtWidgets.QComboBox()
                axis.setObjectName("FW_PatternAxis" if n == 1 else "FW_PatternAxis2")
                axis.addItems([a for a, _v in AXES])
                axis.setCurrentIndex(0 if n == 1 else 1)
                axis.setToolTip("Without a pick: the assembly's axis")
                # SolidWorks: the Reverse Direction button left of the direction box
                rev = asmpm.reverse_button("FW_PatternReverse%s" % ("" if n == 1 else "2"))
                row.addWidget(rev)
                row.addWidget(pick, 1)
                row.addWidget(axis)
                # SolidWorks: one pick box for the direction. Until an edge, axis or face is picked it
                # names the assembly's axis it uses (X-axis); the axis list itself is not shown
                axis.hide()
                pick.setText("%s-axis" % axis.currentText())
                axis.currentIndexChanged.connect(lambda _i, k=n - 1: self._axis_shown(k))
                lay.addLayout(row)
                spacing = QtWidgets.QDoubleSpinBox()
                spacing.setObjectName("FW_PatternSpacing" if n == 1 else "FW_PatternSpacing2")
                spacing.setRange(0.001, 1.0e6)
                spacing.setDecimals(2)
                spacing.setSuffix("mm")
                spacing.setValue(25.0)
                count = QtWidgets.QSpinBox()
                count.setObjectName("FW_PatternCount" if n == 1 else "FW_PatternCount2")
                count.setRange(1 if n == 2 else 2, 1000)
                count.setValue(2 if n == 1 else 1)
                # SolidWorks: Spacing and instances, or Up to reference (a face, plane, edge or vertex)
                mode_si = QtWidgets.QRadioButton("Spacing and instances")
                mode_si.setObjectName("FW_PatternSpacingMode%d" % n)
                mode_ur = QtWidgets.QRadioButton("Up to reference")
                mode_ur.setObjectName("FW_PatternUpTo%d" % n)
                mode_si.setChecked(True)
                mgroup = QtWidgets.QButtonGroup(box)
                mgroup.addButton(mode_si)
                mgroup.addButton(mode_ur)
                lay.addWidget(mode_si)
                lay.addWidget(mode_ur)
                ref = QtWidgets.QLineEdit("")
                ref.setObjectName("FW_PatternRef%d" % n)
                ref.setReadOnly(True)
                ref.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
                ref.setPlaceholderText("Reference Geometry")
                ref.setToolTip("Pick the face, plane, edge or vertex the pattern goes up to")
                ref.installEventFilter(self._focus_filter(n - 1))
                asmpattern.click_box(self, ("ref", n - 1), ref)
                offset = QtWidgets.QDoubleSpinBox()
                offset.setObjectName("FW_PatternOffset%d" % n)
                offset.setRange(0.0, 1.0e6)
                offset.setDecimals(2)
                offset.setSuffix("mm")
                off_rev = QtWidgets.QCheckBox("Reverse offset direction")
                off_rev.setObjectName("FW_PatternOffsetReverse%d" % n)
                set_sp = QtWidgets.QRadioButton("Set spacing")
                set_sp.setObjectName("FW_PatternSetSpacing%d" % n)
                set_ct = QtWidgets.QRadioButton("Set number of instances")
                set_ct.setObjectName("FW_PatternSetCount%d" % n)
                set_sp.setChecked(True)
                sgroup = QtWidgets.QButtonGroup(box)
                sgroup.addButton(set_sp)
                sgroup.addButton(set_ct)
                upto = QtWidgets.QWidget()
                ulay = QtWidgets.QVBoxLayout(upto)
                ulay.setContentsMargins(0, 0, 0, 0)
                ulay.addWidget(ref)
                urow = QtWidgets.QFormLayout()
                urow.addRow("Offset distance:", offset)
                ulay.addLayout(urow)
                ulay.addWidget(off_rev)
                # SolidWorks: Seed reference, the seed's bounding box center or a picked reference
                seed_bb = QtWidgets.QRadioButton("Bounding box center")
                seed_bb.setObjectName("FW_PatternSeedBox%d" % n)
                seed_sel = QtWidgets.QRadioButton("Selected reference")
                seed_sel.setObjectName("FW_PatternSeedSel%d" % n)
                seed_bb.setChecked(True)
                kgroup = QtWidgets.QButtonGroup(box)
                kgroup.addButton(seed_bb)
                kgroup.addButton(seed_sel)
                seed_ref = QtWidgets.QLineEdit("")
                seed_ref.setObjectName("FW_PatternSeedRef%d" % n)
                seed_ref.setReadOnly(True)
                seed_ref.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
                seed_ref.setPlaceholderText("Seed Reference")
                seed_ref.setToolTip("Pick a face, edge or vertex of the seed the distance is measured from")
                seed_ref.installEventFilter(self._focus_filter(n - 1))
                asmpattern.click_box(self, ("seed", n - 1), seed_ref)
                seed_ref.setVisible(False)
                ulay.addWidget(QtWidgets.QLabel("Seed reference:"))
                ulay.addWidget(seed_bb)
                ulay.addWidget(seed_sel)
                ulay.addWidget(seed_ref)
                ulay.addWidget(set_sp)
                ulay.addWidget(set_ct)
                lay.addWidget(upto)
                upto.setVisible(False)
                form = QtWidgets.QFormLayout()
                form.addRow("Spacing:", spacing)
                form.addRow("Instances:", count)
                lay.addLayout(form)
                if n == 1:
                    self._rotate_rows(lay)
                f = {"pick": pick, "axis": axis, "reverse": rev, "spacing": spacing, "count": count,
                     "upto": mode_ur, "ref": ref, "offset": offset, "off_rev": off_rev, "set_spacing": set_sp,
                     "set_count": set_ct, "upto_box": upto, "refgeo": None,
                     "seed_sel": seed_sel, "seed_ref": seed_ref, "seedgeo": None}
                seed_sel.toggled.connect(lambda on, ff=f: (ff["seed_ref"].setVisible(on), on and ff["seed_ref"].setFocus(),
                                                           self._upto_shown(ff)))
                mode_ur.toggled.connect(lambda on, ff=f: self._upto_shown(ff))
                set_sp.toggled.connect(lambda on, ff=f: self._upto_shown(ff))
                for w in (offset, spacing, count):
                    w.valueChanged.connect(lambda *_a, ff=f: ff["upto"].isChecked() and self._upto_shown(ff))
                off_rev.toggled.connect(lambda *_a, ff=f: self._upto_shown(ff))
                if n == 2:
                    self.seed_only = QtWidgets.QCheckBox("Pattern seed only")
                    self.seed_only.setObjectName("FW_PatternSeedOnly")
                    lay.addWidget(self.seed_only)
                    self.seed_only.toggled.connect(lambda *_: self.skip.refresh())
                self.fields.append(f)
                boxes.append(box)
            # legacy names the older checks and keys use
            self.axis, self.reverse = self.fields[0]["axis"], self.fields[0]["reverse"]
            self.spacing, self.count = self.fields[0]["spacing"], self.fields[0]["count"]
            from . import asmpattern
            seeds_box = asmpattern._Panel._components_box(self, "Components to Pattern")
            self.skip = SkipBox(self.instance_labels)
            for f in self.fields:
                f["count"].valueChanged.connect(self.skip.refresh)
            self.comps = []
            for comp in comps:
                self._add(comp)
            self.form = boxes + [seeds_box, self.skip.box]
            QtCore.QTimer.singleShot(0, lambda: _fold(boxes[1]))
            Gui.Selection.addObserver(self, 0)
            # the instances previewed as the values change (SolidWorks' yellow-free preview)
            self.preview = InstancePreview(asm)
            self._preview_due = False
            for f in self.fields:
                for w in (f["spacing"], f["count"], f["offset"]):
                    w.valueChanged.connect(self.update_preview)
                for w in (f["reverse"], f["upto"], f["off_rev"], f["set_spacing"]):
                    w.toggled.connect(self.update_preview)
                f["axis"].currentIndexChanged.connect(self.update_preview)
            self.rot_angle.valueChanged.connect(self.update_preview)
            for w in (self.rotate, self.rot_reverse, self.rot_align, self.rot_box_center):
                w.toggled.connect(self.update_preview)
            self.seed_only.toggled.connect(self.update_preview)
            self.skip.list.itemChanged.connect(self.update_preview)
            self.update_preview()

        def _rotate_rows(self, lay):
            """SolidWorks' Rotate instances below Direction 1's Instances: Axis of rotation with its Reverse
            direction, Angle, and Align to seed with the point of the seed that goes round."""
            from . import asmpm, asmpattern
            self.rot_axis = None            # (point, direction, label) picked for Axis of rotation
            self.rotate = QtWidgets.QCheckBox("Rotate instances")
            self.rotate.setObjectName("FW_PatternRotate")
            self.rotate.setToolTip("Turns each instance further about an axis")
            lay.addWidget(self.rotate)
            self.rot_rows = QtWidgets.QWidget()
            rows = QtWidgets.QVBoxLayout(self.rot_rows)
            rows.setContentsMargins(0, 0, 0, 0)
            rows.addWidget(QtWidgets.QLabel("Axis of rotation:"))
            self.rot_reverse = asmpm.reverse_button("FW_PatternRotateReverse")
            self.rot_pick = QtWidgets.QLineEdit("")
            self.rot_pick.setObjectName("FW_PatternRotateAxis")
            self.rot_pick.setReadOnly(True)
            self.rot_pick.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
            self.rot_pick.setToolTip("Axis of rotation: pick an axis, a straight edge, a circular edge or a round face")
            asmpattern.click_box(self, "rot", self.rot_pick)
            row = QtWidgets.QHBoxLayout()
            row.addWidget(self.rot_reverse)
            row.addWidget(self.rot_pick, 1)
            rows.addLayout(row)
            self.rot_angle = QtWidgets.QDoubleSpinBox()
            self.rot_angle.setObjectName("FW_PatternRotateAngle")
            self.rot_angle.setRange(0.0, 360.0)
            self.rot_angle.setDecimals(2)
            self.rot_angle.setSuffix("deg")
            self.rot_angle.setValue(15.0)
            form = QtWidgets.QFormLayout()
            form.addRow("Angle:", self.rot_angle)
            rows.addLayout(form)
            self.rot_align = QtWidgets.QCheckBox("Align to seed")
            self.rot_align.setObjectName("FW_PatternAlignToSeed")
            self.rot_align.setToolTip("The instances go round the axis and keep the seed's orientation")
            rows.addWidget(self.rot_align)
            self.rot_refs = QtWidgets.QWidget()
            refs = QtWidgets.QVBoxLayout(self.rot_refs)
            refs.setContentsMargins(16, 0, 0, 0)
            self.rot_box_center = QtWidgets.QRadioButton("Bounding box center")
            self.rot_box_center.setObjectName("FW_PatternAlignBox")
            self.rot_origin = QtWidgets.QRadioButton("Component origin")
            self.rot_origin.setObjectName("FW_PatternAlignOrigin")
            self.rot_box_center.setChecked(True)
            refs.addWidget(self.rot_box_center)
            refs.addWidget(self.rot_origin)
            rows.addWidget(self.rot_refs)
            lay.addWidget(self.rot_rows)
            self.rot_rows.setVisible(False)
            self.rot_refs.setVisible(False)
            self.rot_align.toggled.connect(self.rot_refs.setVisible)
            self.rotate.toggled.connect(self._rotate_shown)

        def _rotate_shown(self, on):
            self.rot_rows.setVisible(on)
            if on and self.rot_axis is None and getattr(self, "comps", None) is not None:
                self._use_box("rot", self.rot_pick)     # the next pick is its axis
            elif not on and self.__dict__.get("_user_box") == "rot":
                self._use_box("comps", self.list)

        def _use_box(self, key, widget):
            from . import asmpattern
            self._user_box = key
            for w in self.__dict__.get("_fw_boxes", []):
                asmpattern.mark_active(w, w is widget)

        def _rotate_about(self, point, direction, label):
            self.rot_axis = (V(point), V(direction).normalize(), label)
            _show(self.rot_pick, label)
            self.update_preview()

        def update_preview(self, *args):
            """Shown once the values settle (one redraw for a run of changes)."""
            if self._preview_due:
                return
            self._preview_due = True
            QtCore.QTimer.singleShot(0, self.refresh_preview)

        def refresh_preview(self):
            self._preview_due = False
            if getattr(self, "_closed", False):
                return
            try:
                if self.editing is not None and not self.preview.hidden:
                    self.preview.hide_old(instances(self.editing))
                v = self.values()
                skipped = self.skip.skipped()
                if v.get("rot"):
                    rows = [(m, c) for c in self.comps for _l, m in linear_moves(v, skipped, c)]
                    self.preview.show(self.comps, [m for m, _c in rows], [c for _m, c in rows])
                else:
                    self.preview.show(self.comps, [m for _l, m in linear_moves(v, skipped)])
            except Exception as error:
                App.Console.PrintLog("FreeCAD: pattern preview: %s\n" % error)

        def _end_preview(self, keep_old):
            self._closed = True
            try:
                self.preview.clear()
                if not keep_old:
                    self.preview.restore_old()
                else:
                    self.preview.hidden = []
            except Exception as _fw_err:
                _fw_log("asmcpattern.py:874", _fw_err)

        def _focus_filter(self, which):
            panel = self

            class F(QtCore.QObject):
                def eventFilter(self, obj, ev):
                    if not isinstance(ev, QtCore.QEvent):
                        return False
                    if ev.type() == QtCore.QEvent.FocusIn:
                        panel.active = which
                    return False
            f = F()
            # one per box: kept under the direction's number, the next box's filter threw this one away, and
            # a click in the Direction 2 box then left Direction 1 taking the pick
            self.__dict__.setdefault("_focus_filters", []).append(f)
            return f

        def _add(self, comp):
            if comp in self.comps:
                return
            self.comps.append(comp)
            self.list.addItem(comp.Label)
            if hasattr(self, "preview"):
                self.update_preview()

        def instance_labels(self):
            n1 = self.fields[0]["count"].value()
            n2 = self.fields[1]["count"].value()
            if n2 <= 1:
                return ["(%d)" % i for i in range(2, n1 + 1)]
            out = []
            for j in range(1, n2 + 1):
                for i in range(1, n1 + 1):
                    if (i, j) == (1, 1) or (self.seed_only.isChecked() and j > 1 and i > 1):
                        continue
                    out.append("(%d,%d)" % (i, j))
            return out

        def addSelection(self, doc, obj, sub, pnt):
            QtCore.QTimer.singleShot(0, self._route)

        def removeSelection(self, doc, obj, sub):
            self._seen.discard((obj, sub))

        def clearSelection(self, *args):
            self._seen.clear()

        def _route(self):
            for sel in Gui.Selection.getSelectionEx("", 0):
                for sub in sel.SubElementNames:
                    if (sel.Object.Name, sub) in self._seen:
                        continue
                    self._seen.add((sel.Object.Name, sub))
                    from . import asmpattern
                    found = asmpattern.datum(sel.Object, sub)
                    if found is not None and asmpattern.user_box(self) == "rot":
                        if found[0] == "axis":
                            self._rotate_about(*found[1:])
                        continue
                    if found is not None:
                        # an axis (its line) or a plane (its normal) from the tree: the direction
                        self.dirs[self.active] = (found[2], found[3])
                        self.fields[self.active]["pick"].setText(found[3])
                        self.update_preview()
                        continue
                    ref = ac.reference(self.asm, sel.Object, sub) if sub else None
                    if ref is None:
                        continue
                    shape = ac.element(*ref)
                    if asmpattern.user_box(self) == "rot":
                        axis = asmpattern.axis_of(shape) if shape is not None else None
                        if axis is not None:
                            self._rotate_about(axis[0], axis[1], "%s@%s" % (ref[1].split(".")[-1], ref[0].Label))
                        continue
                    d = _direction_of(shape) if shape is not None else None
                    which = self.active
                    f = self.fields[which]
                    user = asmpattern.user_box(self)
                    if user == "comps":
                        self._add(ref[0])       # asmpkg364: Components to Pattern clicked
                        continue
                    if user == ("dir", which) and d is not None:
                        label = "%s@%s" % (ref[1].split(".")[-1], ref[0].Label)
                        self.dirs[which] = (d, label)
                        _show(f["pick"], label)
                        if hasattr(self, "preview"):
                            self.update_preview()
                        continue
                    if f["upto"].isChecked() and shape is not None and f["seed_sel"].isChecked() and \
                            ref[0] in self.comps and (f["seed_ref"].hasFocus() or f["seedgeo"] is None):
                        f["seedgeo"] = _seed_point(shape)
                        _show(f["seed_ref"], "%s@%s" % (ref[1].split(".")[-1], ref[0].Label))
                        self._upto_shown(f)
                        continue
                    if f["upto"].isChecked() and shape is not None and ref[0] not in self.comps and \
                            (self.dirs[which] is not None or d is None or f["ref"].hasFocus()):
                        f["refgeo"] = _ref_geometry(shape)
                        _show(f["ref"], "%s@%s" % (ref[1].split(".")[-1], ref[0].Label))
                        self._upto_shown(f)
                        continue
                    if d is not None and self.dirs[which] is None:
                        label = "%s@%s" % (ref[1].split(".")[-1], ref[0].Label)
                        self.dirs[which] = (d, label)
                        _show(self.fields[which]["pick"], label)
                        continue
                    self._add(ref[0])
                if sel.Object in ac.components(self.asm):
                    self._add(sel.Object)

        def _axis_shown(self, which):
            f = self.fields[which] if which < len(getattr(self, "fields", [])) else None
            if f is not None and self.dirs[which] is None:
                f["pick"].setText("%s-axis" % f["axis"].currentText())

        def direction(self, which=0):
            f = self.fields[which]
            d = V(self.dirs[which][0]) if self.dirs[which] else V(AXES[f["axis"].currentIndex()][1])
            return d * -1 if f["reverse"].isChecked() else d

        def _upto_shown(self, f):
            """Up to reference: the reference box, offset and Set spacing / Set number of
            instances; the other of Spacing and Instances follows from the distance."""
            on = f["upto"].isChecked()
            f["upto_box"].setVisible(on)
            if not on:
                f["spacing"].setEnabled(True)
                f["count"].setEnabled(True)
                return
            f["spacing"].setEnabled(f["set_spacing"].isChecked())
            f["count"].setEnabled(not f["set_spacing"].isChecked())
            got = self.up_to(self.fields.index(f))
            if got is None:
                return
            sp, n = got
            for w, val in ((f["spacing"], sp), (f["count"], n)):
                if abs(w.value() - val) > 1e-9:
                    w.blockSignals(True)
                    w.setValue(val)
                    w.blockSignals(False)
            self.skip.refresh()

        def up_to(self, which):
            """(spacing, instances) for Up to reference: from the seeds' centre to the reference
            along the direction, less the offset."""
            f = self.fields[which]
            g = f["refgeo"]
            if not f["upto"].isChecked() or g is None or not self.comps:
                return None
            from . import asmpattern
            d = V(self.direction(which)).normalize()
            if f["seed_sel"].isChecked():
                if f["seedgeo"] is None:
                    return None
                c = V(f["seedgeo"])
            else:
                c = _bbox_center(self.comps)
            point, normal = V(g[0]), (V(g[1]) if g[1] is not None else None)
            if normal is not None and abs(d.dot(normal)) > 1e-9:
                dist = (point - c).dot(normal) / d.dot(normal)
            else:
                dist = (point - c).dot(d)
            dist += f["offset"].value() if f["off_rev"].isChecked() else -f["offset"].value()
            if dist <= 1e-9:
                return (f["spacing"].value(), 1 if which == 1 else 2)
            if f["set_spacing"].isChecked():
                sp = max(f["spacing"].value(), 1e-6)
                return (sp, max(1 if which == 1 else 2, int(math.floor(dist / sp + 1e-9)) + 1))
            n = max(2, f["count"].value())
            return (dist / (n - 1), n)

        def values(self):
            f1, f2 = self.fields
            for f in self.fields:
                if f["upto"].isChecked():
                    self._upto_shown(f)
            ups = []
            for f in self.fields:
                g = f["refgeo"]
                ups.append({"on": f["upto"].isChecked(), "label": _raw(f["ref"]),
                            "point": list(g[0]) if g else None, "normal": list(g[1]) if g and g[1] is not None else None,
                            "offset": f["offset"].value(), "rev": f["off_rev"].isChecked(),
                            "set": "spacing" if f["set_spacing"].isChecked() else "count",
                            "seed": "selected" if f["seed_sel"].isChecked() else "box",
                            "seed_point": list(f["seedgeo"]) if f["seedgeo"] is not None else None,
                            "seed_label": _raw(f["seed_ref"])})
            out = {"d1": list(self.direction(0)), "s1": f1["spacing"].value(), "n1": f1["count"].value(),
                    "d2": list(self.direction(1)), "s2": f2["spacing"].value(), "n2": f2["count"].value(),
                    "seed_only": self.seed_only.isChecked(),
                    "labels": [self.dirs[0][1] if self.dirs[0] else "", self.dirs[1][1] if self.dirs[1] else ""],
                    "axes": [f1["axis"].currentIndex(), f2["axis"].currentIndex()], "upto": ups}
            if self.rotate.isChecked() and self.rot_axis is not None:
                point, direction, label = self.rot_axis
                out["rot"] = {"point": list(point), "dir": list(direction), "label": label,
                              "reverse": self.rot_reverse.isChecked(), "angle": self.rot_angle.value(),
                              "align": self.rot_align.isChecked(),
                              "ref": "box" if self.rot_box_center.isChecked() else "origin"}
            return out

        def load(self, v):
            v = repair_references(self.asm, v)       # SolidWorks 2024: a substitute for a missing reference
            for k, f in enumerate(self.fields):
                n = str(k + 1)
                d = V(*v.get("d" + n, AXES[k][1]))
                f["axis"].setCurrentIndex((v.get("axes") or [0, 1])[k])
                lbl = (v.get("labels") or ["", ""])[k]
                self.dirs[k] = (d, lbl) if lbl else None
                _show(f["pick"], lbl or "%s-axis" % f["axis"].currentText())
                if not lbl:
                    f["reverse"].setChecked(d.dot(AXES[f["axis"].currentIndex()][1]) < 0)
                f["spacing"].setValue(v.get("s" + n, 25.0))
                f["count"].setValue(v.get("n" + n, 2 if k == 0 else 1))
            for f, u in zip(self.fields, v.get("upto") or []):
                f["refgeo"] = (V(*u["point"]), V(*u["normal"]) if u.get("normal") else None) if u.get("point") else None
                _show(f["ref"], u.get("label", ""))
                f["offset"].setValue(u.get("offset", 0.0))
                f["off_rev"].setChecked(bool(u.get("rev")))
                f["seedgeo"] = V(*u["seed_point"]) if u.get("seed_point") else None
                _show(f["seed_ref"], u.get("seed_label", ""))
                f["seed_sel"].setChecked(u.get("seed") == "selected")
                (f["set_spacing"] if u.get("set", "spacing") == "spacing" else f["set_count"]).setChecked(True)
                f["upto"].setChecked(bool(u.get("on")))
                self._upto_shown(f)
            self.seed_only.setChecked(bool(v.get("seed_only")))
            r = v.get("rot")
            if r:
                label, how = substitute_axis(self.asm, r["label"], r["point"], r["dir"])
                self._rotate_about(V(*r["point"]), V(*r["dir"]), label or r["label"] + " (missing)")
                if how != "ok":
                    App.Console.PrintMessage("FreeCAD: pattern references: %s: %s\n" % (
                        r["label"], "replaced by " + label if label else "missing (the axis is kept)"))
                self.rot_reverse.setChecked(bool(r.get("reverse")))
                self.rot_angle.setValue(r["angle"])
                self.rot_align.setChecked(bool(r.get("align")))
                (self.rot_origin if r.get("ref") == "origin" else self.rot_box_center).setChecked(True)
            self.rotate.setChecked(bool(r))
            self.skip.refresh()
            self.skip.set(v.get("skip", []))

        def accept(self):
            if self.comps and self.rotate.isChecked() and self.rot_axis is None:
                Gui.getMainWindow().statusBar().showMessage("Select an edge or axis for Axis of rotation.", 6000)
                self._use_box("rot", self.rot_pick)
                self.rot_pick.setFocus()
                return False
            Gui.Selection.removeObserver(self)
            self._end_preview(keep_old=False)
            if self.comps:
                doc = self.asm.Document
                doc.openTransaction("Linear Component Pattern")
                try:
                    label = replace_old(self)
                    v = self.values()
                    d2 = V(*v["d2"]) if v["n2"] > 1 else None
                    build(self.asm, "linear", self.comps,
                          lambda seed: linear_instances(self.asm, seed, V(*v["d1"]), v["s1"], v["n1"], d2, v["s2"],
                                                        v["n2"], v["seed_only"],
                                                        (lambda i: turned(v, i, seed)) if v.get("rot") else None),
                          v, self.skip.skipped(), label)
                finally:
                    doc.commitTransaction()
                from . import asmtools
                asmtools._refresh()
            Gui.Control.closeDialog()
            return True

        def reject(self):
            Gui.Selection.removeObserver(self)
            self._end_preview(keep_old=False)
            Gui.Control.closeDialog()
            return True

        def getStandardButtons(self):
            return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


def _fold(box):
    """Direction 2 starts closed, as SolidWorks shows its check off."""
    try:
        from . import asmpm
        asmpm.fold(box)
    except Exception as _fw_err:
        _fw_log("asmcpattern.py:1096", _fw_err)


def _bbox_center(comps):
    """SolidWorks' Seed reference "Bounding box center": the centre of the seeds' box."""
    from . import asmtools
    box = None
    for c in comps:
        try:
            shape = asmtools._global_shape(c)
            if ac.is_subassembly(c):        # with its hidden parts: the copies don't move when one is hidden or shown
                shape = asmtools._with_hidden(c, shape)
            b = shape.BoundBox
            if not b.isValid():             # all its parts are suppressed
                continue
        except Exception as _fw_err:
            _fw_log("asmcpattern.py:1108", _fw_err)
            continue
        if box is None:
            box = App.BoundBox(b)
        else:
            box.add(b)
    if box is None:
        from . import asmpattern
        return asmpattern.centroid(comps[0])
    return V(box.Center)


def _seed_point(shape):
    """A picked seed reference as a point: a vertex itself, a circle's centre, else its centre of mass."""
    try:
        if shape.ShapeType == "Vertex":
            return V(shape.Point)
        if shape.ShapeType == "Edge" and hasattr(shape.Curve, "Center"):
            return V(shape.Curve.Center)
        return V(shape.CenterOfMass)
    except Exception:
        return V(shape.BoundBox.Center)


# --------------------------------------------------------------------------- every copy in every written file
# FreeCAD marks a component that the tree shows under another row (a copy under its LocalLPattern or
# MirrorComponent row) as left out of the assembly's sub-objects, and its STEP, IGES and mesh writers walk those:
# the copies were missing from the file. While one of them writes, the rows claim nothing.
_SHOW_ALL = [0]


@contextlib.contextmanager
def every_component():
    """Every component of every open assembly is one of its sub-objects inside this block."""
    views = []
    for doc in App.listDocuments().values():
        if any(is_pattern(o) for o in doc.Objects):
            views += [o.ViewObject for o in doc.Objects
                      if o.TypeId == "Assembly::AssemblyObject" and getattr(o, "ViewObject", None) is not None]
    _SHOW_ALL[0] += 1
    try:
        for view in views:
            view.claimChildren()        # asking the assembly for its rows works the marks out again
        yield
    finally:
        _SHOW_ALL[0] -= 1
        if not _SHOW_ALL[0]:
            for view in views:
                try:
                    view.claimChildren()
                except Exception as _fw_err:
                    _fw_log("asmcpattern.py:every component", _fw_err)


_GIVE_BACK = set()          # names of documents whose copies are given back to their assembly in a moment


def _give_back_later(doc):
    """The tree has just asked for the rows, so FreeCAD has marked the copies as left out. It needs the marks only for that
    answer; everything that reads the shape of the whole assembly (a drawing view, Part.getShape, FreeCAD's own export)
    would miss them. So they are taken away again as soon as the tree is done, or before the next rebuild if that comes
    first. Its rows stay as they are."""
    if doc.Name in _GIVE_BACK:
        return
    _GIVE_BACK.add(doc.Name)
    QtCore.QTimer.singleShot(0, lambda name=doc.Name: _give_back(name))


_WHOLE = {}                 # (document, assembly): what its shape held with every copy in it, and the names of what it shows


def _read_again(group):
    """FreeCAD keeps the shape of an assembly once it was read. Read while the copies were left out, it stayed without them:
    the drawing's views showed no copies, and the parts list counted them. (Only then: the tree is drawn after it.)
    Views drawn from it meanwhile, as after Undo of Delete Pattern, are drawn again."""
    from . import cleanopen, drawmaint
    if not hasattr(group, "Shape"):                 # every component is hidden or suppressed
        return
    key, names, had = (group.Document.Name, group.Name), [o.Name for o in group.Group if o.Visibility], len(group.Shape.childShapes())
    if _WHOLE.get(key) == (had, names):
        return
    with cleanopen.unchanged(group.Document):       # no edit
        waits = "Touched" in group.State
        group.touch("_GroupTouched")
        if not waits:
            group.purgeTouched()
    _WHOLE[key] = (len(group.Shape.childShapes()), names)
    if _WHOLE[key][0] != had:
        drawmaint.check_models(group.Document)


def give_back_now():
    """For whoever reads the shape of an assembly between two rebuilds."""
    for name in list(_GIVE_BACK):
        _give_back(name)


class _BeforeRebuild:
    def slotBeforeRecomputeDocument(self, doc):
        give_back_now()


def _give_back(name):
    if name not in _GIVE_BACK:
        return                      # a rebuild came first
    _GIVE_BACK.discard(name)
    doc = App.listDocuments().get(name)
    if doc is None:
        return
    _SHOW_ALL[0] += 1
    try:
        for asm in doc.findObjects("Assembly::AssemblyObject"):
            asm.ViewObject.claimChildren()
            if patterns(asm):
                for group in [asm] + [o for o in asm.InListRecursive if "_GroupTouched" in o.PropertiesList]:
                    _read_again(group)
    except Exception as _fw_err:
        _fw_log("asmcpattern.py:give back", _fw_err)
    finally:
        _SHOW_ALL[0] -= 1


def _guard_writers():
    """Import.export, ImportGui.export and Mesh.export, whoever calls them (Save As, FreeCAD's own Export, a macro).
    This module is loaded as soon as a pattern is made or a file that has one is opened."""
    for name in ("Import", "ImportGui", "Mesh"):
        try:
            module = __import__(name)
        except Exception:
            continue
        old = getattr(module, "export", None)
        if old is None or getattr(old, "_fw_every", False):
            continue

        def export(*args, _old=old, **kwargs):
            with every_component():
                return _old(*args, **kwargs)
        export._fw_every = True
        module.export = export


if Gui is not None:
    _guard_writers()
    App.addDocumentObserver(_BeforeRebuild())
