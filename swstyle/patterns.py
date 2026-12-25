# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks patterns FreeCAD has no command for: Curve Driven, Sketch Driven, Table Driven and
Fill Pattern. Each copies the seed features' material (their AddSubShape) to new places and adds
or cuts it like the seed did.
"""
from . import editobj

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import bisect
import math
import re

import FreeCAD as App
import Part

from . import bodynames, copiesagain, copynames, lostpicks, smcopies
from . import simplefeature as sf
from .simplefeature import Field
from . import patternscope
from .copynames import Places, named, settling
from .patternscope import body_of, fields as scope_fields, tidy as tidy_groups
from .facemerge import tidy

V = App.Vector
SUBTRACTIVE_WORDS = ("Pocket", "Hole", "Groove", "Subtractive", "Cut")
BOSSES = ("PartDesign::Pad", "PartDesign::Revolution", "PartDesign::Additive")        # known without their volumes


def _subtractive(feature):
    if any(word in feature.TypeId for word in SUBTRACTIVE_WORDS):
        return True
    if feature.TypeId.startswith(BOSSES):
        return False
    base = getattr(feature, "BaseFeature", None)
    try:
        return base is not None and feature.Shape.Volume < base.Shape.Volume - 1e-9
    except Exception:
        return False


def _seeds(obj, base=None, whole=None):
    """(shape, subtractive) of each seed: the features' material and, with the part given, the
    Faces to Pattern closed off into a solid (a boss's faces add, a pocket's faces cut)."""
    whole = _copies_all(obj) if whole is None else whole
    seeds = _listed(obj, whole)
    out = _face_seeds(obj, base) if base is not None else []
    if not seeds:
        return out
    seeds, regions = _fold_dressups(seeds, whole, _copies_full(obj))
    out.extend(regions)
    for feature in seeds:
        if feature.AddSubShape.isNull():
            continue
        # AddSubShape is in the feature's own coordinates
        shape = feature.AddSubShape.copy()
        shape.Placement = feature.Placement.multiply(shape.Placement)
        out.append(_tool(shape, _subtractive(feature), feature))
    return _in_order(out) if _copies_full(obj) else out


# --------------------------------------------------------------------------- the order of the features
# A copy is joined to the part first and cut out of it after that. A boss that stands in a pocket, or a dome on its floor, was
# cut away with the pocket. So each cut is made without what a later one of the features puts back into it.
class _Tool(tuple):
    """(shape, subtractive) with the place of its feature in the body; whole: the cut before something was taken out of it."""
    order, whole = None, None


def _rank(feature):
    try:
        return list(feature.getParentGeoFeatureGroup().Group).index(feature)
    except Exception:
        return None


def _tool(shape, subtractive, feature=None, order=None):
    out = _Tool((shape, subtractive))
    out.order = order if order is not None else _rank(feature) if feature is not None else None
    return out


def _in_order(tools):
    """tools, as many as before, each cut without the material that a later feature among them adds there."""
    out = list(tools)
    for k, tool in enumerate(tools):
        shape, subtractive = tool
        order = getattr(tool, "order", None)
        if not subtractive or order is None or shape.isNull():
            continue
        later = [t[0] for t in tools if not t[1] and getattr(t, "order", None) is not None and t.order > order and not t[0].isNull()
                 and shape.BoundBox.intersect(t[0].BoundBox)]
        later = [add for add in later if _meet(shape, add)]
        if later:
            out[k] = _tool(_boolean("cut", shape, later, once=True), True, order=order)
            out[k].whole = shape if tool.whole is None else tool.whole
    return out


def _meet(cut, add):
    met = cut.common(add, 1e-6)
    return bool(met.Solids) and met.Volume > 1e-6


# --------------------------------------------------------------------------- a pattern or mirror to copy
# SolidWorks copies all of a pattern or mirror: what it was made from and every copy it made. FreeWorks' own keep
# their copies in AddSubShape, bosses and cuts in one and without the seed; FreeCAD's have no AddSubShape.
STOCK_PATTERNS = ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::Mirrored")
STOCK_COPIERS = STOCK_PATTERNS + ("PartDesign::MultiTransform", "PartDesign::Scaled", "PartDesign::PathPattern",
                                  "PartDesign::PointPattern")
_caught = []            # the copies of the patterns being asked for theirs, the innermost last


def is_copier(feature):
    """A pattern or a mirror, FreeCAD's or FreeWorks' own."""
    return feature.TypeId in STOCK_COPIERS or getattr(feature, "SWStyleKind", "") in (
        "CurveDrivenPattern", "SketchDrivenPattern", "TableDrivenPattern", "FillPattern", "LinearPattern",
        "CircularPattern", "Mirror", "ChainPattern", "VariablePattern")


def _copies_all(obj):
    """False for a pattern or mirror made before 0.5.5 of another one: it copied FreeWorks' own without their seed
    and passed FreeCAD's over (a mirror took what they had changed). It stays as it is until it is picked again."""
    return int(getattr(obj, "CopyRules", 1)) > 1


def _copies_full(obj):
    """Whether a filleted boss or cut is copied in full, also where the seed met another feature, as it is without the fillet.
    A pattern or mirror from an older file copies what the part gained or lost there, until its features are picked again."""
    return bool(getattr(obj, "FullCopies", False)) and _copies_all(obj)


def _older_faces(obj):
    """Whether the picked faces are closed off as before 0.6.1: into one solid, which left a hole out that went deeper than
    its boss or stood beside it. Such a file keeps its shape until its faces are picked again."""
    return not getattr(obj, "FullCopies", False)


def _older_rules(obj):
    named = list(getattr(obj, "Features", None) or [])
    return 1 if any(is_copier(f) or smcopies.copied(f) for f in named) or _bare(obj, named) else 2    # (3: copynames)


def _bare(obj, named):
    """The fillets, chamfers and drafts that were left off the copies before 0.5.5: all of them in a mirror, and in a
    pattern of a cut the ones made after another feature."""
    dress = [f for f in named if f.isDerivedFrom("PartDesign::DressUp")]
    if getattr(obj, "SWStyleKind", "") == "Mirror":
        return dress
    if not any(not is_dressup(f) and hasattr(f, "AddSubShape") and _subtractive(f) for f in named):
        return []
    return [f for f in dress if _dressed(f) not in named]


def take_features(obj, features):
    """Features to Pattern or Mirror from the page. A changed list is copied by the rules of today."""
    if list(obj.Features or []) != list(features):
        obj.Features = list(features)
        relisted(obj, "Features")


def take_faces(obj, picks):
    """Faces to Pattern or Mirror from the page, [(object, face name)]. Other faces are closed off by the rules of today."""
    changed = [(o, s) for o, subs in obj.Faces or [] for s in subs] != list(picks)
    obj.Faces = [(o, [s]) for o, s in picks]
    if changed:
        relisted(obj, "Faces")


def keeps_faces(obj, picks):
    """Whether obj, a mirror or None, has these faces since an older file (_older_faces)."""
    return "FullCopies" in getattr(obj, "PropertiesList", ()) and _older_faces(obj) and bool(picks) \
        and [(o, s) for o, subs in obj.Faces or [] for s in subs] == list(picks)


def relisted(obj, name):
    if name in ("Features", "Faces") and "CopyRules" in obj.PropertiesList:
        obj.CopyRules = max(obj.CopyRules, 2)
        if "FullCopies" in obj.PropertiesList:
            obj.FullCopies = True


def _another_face(obj, _pairs, key):
    """A click that adds a face to the box."""
    relisted(obj, "Faces")
    return key


def left_out(obj):
    """The label of a feature that obj copies only a part of, or not at all, or "" (_copies_all)."""
    try:
        if obj.TypeId in STOCK_PATTERNS:
            found = [f for f in obj.Originals if is_copier(f)]
        elif not is_copier(obj) or _copies_all(obj):
            return ""
        else:
            named = list(getattr(obj, "Features", None) or [])
            mirror = obj.SWStyleKind == "Mirror"
            found = [f for f in named if is_copier(f) and not (mirror and f.TypeId in STOCK_COPIERS)
                     and (f.TypeId in STOCK_COPIERS or getattr(f, "Faces", None)
                          or any(seed not in named for seed in _made_from(f))
                          or len({_subtractive(seed) for seed in _made_from(f)}) > 1)] or _bare(obj, named) \
                or [f for f in named if smcopies.copied(f)]
        return found[0].Label if found and not getattr(obj, "Suppressed", False) else ""
    except Exception as _fw_err:
        _fw_log("patterns.py:left out", _fw_err)
        return ""


_unlike = {}        # (document, feature) -> (the shape and settings it was asked for, label)


def unlike(obj):
    """The label of a feature whose copies in obj, a pattern or mirror from an older file, are not like it, or "": something
    that stands in a pocket is missing on them (_in_order), an Up To end is somewhere else (_end_of), or a fillet was left off
    with Vary sketch. Such a file keeps its shape until its features are picked again."""
    try:
        if "FullCopies" not in obj.PropertiesList or _copies_full(obj) or getattr(obj, "Suppressed", False) or not obj.Shape.Solids:
            return ""
        key, state = (obj.Document.Uid, obj.ID), (obj.Shape.hashCode(), getattr(obj, "GeometryPattern", True))
        if _unlike.get(key, ("",))[0] != state:
            if len(_unlike) > 500:
                _unlike.clear()
            _unlike[key] = state, _find_unlike(obj)
        return _unlike[key][1]
    except Exception as _fw_err:
        _fw_log("patterns.py:unlike", _fw_err)
        return ""


def _find_unlike(obj):
    listed = [f for f in _listed(obj) if not is_copier(f) and hasattr(f, "AddSubShape")]
    if getattr(obj, "VarySketch", False):
        dressed = [f for f in listed if is_dressup(f) and not _own_ends(f)]
        if dressed:
            return dressed[0].Label
        for f in listed:
            if not is_dressup(f) and f.BaseFeature is not None and _sketch_way(f) is not _extruded_like:
                made, tool = _extruded_like(f, f.Profile[0].Shape, f.Profile[0].Placement.Rotation.multVec(V(0, 0, 1))), _tool_shape(f)
                if made is None or not _the_same(*(_in_part(x, f.BaseFeature.Shape, _subtractive(f)) for x in (made, tool))):
                    return f.Label          # its draft or Direction 2 was left off
    listed = [f for f in listed if not is_dressup(f)]
    tools = [(f, _tool(_tool_shape(f), _subtractive(f), f)) for f in listed if _tool_shape(f) is not None]
    for _f, cut in tools:
        for f, add in tools:
            if cut[1] and not add[1] and _in_order([cut, add])[0] is not cut:
                return f.Label
    if not getattr(obj, "GeometryPattern", True):
        from . import varydims
        for f, tool in tools:
            made = _regrown(f, App.Placement()) if _open_end(f) else None
            if made is not None and f.BaseFeature is not None:
                now, own = (_in_part(shape, f.BaseFeature.Shape, tool[1]) for shape in (made, tool[0]))
                if abs(now.Volume - own.Volume) > 1e-4 * max(own.Volume, 1e-9) or varydims._apart(now, own) > 1e-3 * own.BoundBox.DiagonalLength:
                    return f.Label
    return ""


_alone = {}         # (document, feature) -> (the shape it was asked for, labels)


def alone(obj):
    """(label of a fillet, chamfer, draft, dome or shell that is on none of obj's copies because the feature it is on is not in
    the list, that feature's label or ""), or None."""
    try:
        if not is_copier(obj) or getattr(obj, "Suppressed", False) or not obj.Shape.Solids or obj.BaseFeature is None \
                or getattr(obj, "TransformMode", "") == "Whole shape" or any(getattr(obj, p, None) for p in ("Whole", "Faces", "Bodies")) \
                or not any(_a_dress(f) for f in _picked_features(obj)):
            return None
        key, state = (obj.Document.Uid, obj.ID), obj.Shape.hashCode()
        if _alone.get(key, ("",))[0] != state:
            if len(_alone) > 500:
                _alone.clear()
            _alone[key] = state, _find_alone(obj)
        return _alone[key][1]
    except Exception as _fw_err:
        _fw_log("patterns.py:alone", _fw_err)
        return None


def _picked_features(obj):
    return list((obj.Originals if obj.TypeId in STOCK_COPIERS else getattr(obj, "Features", None)) or [])


def _a_dress(feature):
    from . import varydress
    return is_dressup(feature) and not _own_ends(feature) or varydress.size(feature) is not None


def _find_alone(obj):
    listed, base = _picked_features(obj), obj.BaseFeature.Shape
    dresses = [f for f in listed if _a_dress(f)]
    if any(is_copier(f) or not hasattr(f, "AddSubShape") for f in listed):
        return None
    tools = [(_tool_shape(f), _subtractive(f)) for f in listed if f not in dresses]
    tools = [(shape, cut) for shape, cut in tools if shape is not None and shape.Solids]
    moves = _some(_every_move(obj), 60)
    if not moves:
        return None
    for dress in dresses:
        below = getattr(dress, "BaseFeature", None)
        if below is None or below.Shape.isNull():
            continue
        spots = _picked_spots(dress)
        if any(spot.distToShape(shape)[0] < 1e-5 for spot in spots for shape, _cut in tools):
            continue                    # (quick, for nearly all of them)
        lost, gained = _boolean("cut", below.Shape, [dress.Shape], once=True), _boolean("cut", dress.Shape, [below.Shape], once=True)
        least = 1e-4 * (lost.Volume + gained.Volume)
        if least <= 0.0 or any(piece.distToShape(shape)[0] < 1e-6 for shape, _cut in tools for piece in (lost, gained) if piece.Solids):
            continue                    # it is on one of them
        if any(_boolean("cut", there, [base], once=True).Volume > least if new else there.common(base).Volume > least
               for move in moves for piece, new in ((lost, False), (gained, True)) if piece.Solids
               for there in (_moved(piece, move),)):
            continue                    # it changes the part at a copy, like a rounded corner copied round a square block
        return dress.Label, _stands_on(dress)
    return None


def _some(rows, count):
    """Not more than count of rows, from all over."""
    return rows if len(rows) <= count else [rows[i * (len(rows) - 1) // (count - 1)] for i in range(count)]


def _moved(shape, move):
    return shape.transformGeometry(move) if move.determinant() < 0 else shape.transformed(move, copy=True)


def _picked_spots(dress, count=6):
    """A point on each of the first edges and faces dress is on."""
    from . import skinnames, varydress
    below = dress.BaseFeature
    if getattr(dress, "UseAllEdges", False):
        return []
    picked = [e for _s, e in sf.elements(dress, "Faces")] if varydress._is_dome(dress) else \
        [below.Shape.getElement(sub.rsplit(".", 1)[-1]) for sub in dress.Base[1] if sub]
    return [Part.Vertex(e.valueAt(0.53 * e.FirstParameter + 0.47 * e.LastParameter) if e.ShapeType == "Edge"
                        else skinnames.inner_point(e)) for e in picked[:count]]


def _stands_on(dress):
    """The label of the feature that made the first edge or face dress is on, or ""."""
    spots, below = _picked_spots(dress, 1), dress.BaseFeature
    while below is not None:
        if hasattr(below, "AddSubShape") and not _a_dress(below) and not is_copier(below):
            shape = _tool_shape(below)
            if spots and shape is not None and not shape.isNull() and any(
                    face.distToShape(spots[0])[0] < 1e-5 for face in shape.Faces):
                return below.Label
        below = getattr(below, "BaseFeature", None)
    return ""


def _made_from(copier):
    """The features a pattern or mirror copies."""
    if getattr(copier, "Seed", "") == "Create seed cut":
        return []
    return with_own_ends(list(getattr(copier, "Originals", None) or getattr(copier, "Features", None) or []))


def _every_move(copier):
    """[Matrix] to every copy a pattern or mirror makes, in the body's coordinates, the skipped ones left out."""
    from . import drawcopyplaces, refpattern
    kind = getattr(copier, "SWStyleKind", "")
    if kind == MIRROR.internal:
        return [m for _name, m in refpattern.moves(copier)[1]]
    if kind in [spec.internal for spec in ALL]:
        return [place.toMatrix() for _key, place in places(copier)]
    return list(drawcopyplaces._stock_places(copier).values()) if copier.TypeId in STOCK_COPIERS else []


def copies_of(feature, unknown=None):
    """[Matrix] to every copy of a feature in the part, by the patterns and mirrors up to the Tip and through patterns of
    patterns. Whole bodies patterned or mirrored don't count. unknown: a list that gets the patterns whose copies are at
    places FreeWorks can't work out (FreeCAD's own with a spacing for each gap)."""
    body = feature.getParentGeoFeatureGroup()
    at, chain = body.Tip if body is not None and body.TypeId == "PartDesign::Body" else None, []
    while at is not None and at is not feature and at not in chain:
        chain.append(at)
        at = getattr(at, "BaseFeature", None)
    if at is None:
        return []                               # after the Tip, or in no body
    out, held = [], {feature.Name: [App.Matrix()]}      # held: where each of the features has it
    for f in reversed(chain):
        if not is_copier(f) or getattr(f, "Suppressed", False):
            continue
        listed = _made_from(f) if f.TypeId in STOCK_COPIERS else _listed(f, True)
        inside = [m for seed in listed for m in held.get(seed.Name, ())]
        if not inside:
            continue
        try:
            made = [move.multiply(m) for move in _every_move(f) for m in inside]
        except Exception as error:
            _fw_log("patterns.py:copies of", error)
            made = []
            if unknown is not None:
                unknown.append(f)
        out += made
        held[f.Name] = inside + made
    return out


def _listed(obj, whole=None):
    """The features obj copies. One that a pattern or mirror among them is made from comes with that one."""
    if not (_copies_all(obj) if whole is None else whole):
        return [f for f in (getattr(obj, "Features", None) or []) if hasattr(f, "AddSubShape")]
    features = [f for f in (getattr(obj, "Features", None) or [])
                if hasattr(f, "AddSubShape") or is_copier(f) or smcopies.copied(f)]
    todo, inside = [f for f in features if is_copier(f)], set()
    while todo:
        for feature in _made_from(todo.pop()):
            if feature.Name not in inside:
                inside.add(feature.Name)
                if is_copier(feature):
                    todo.append(feature)
    return [f for f in features if f.Name not in inside]


def _seeds_in(copier, full=True):
    """[(shape, subtractive)] of what a pattern or mirror is made from. full: _copies_full of what asks for it."""
    base = copier.BaseFeature.Shape if copier.BaseFeature is not None else Part.Shape()
    whole = getattr(copier, "TransformMode", "") == "Whole shape" or getattr(copier, "Whole", False)
    if whole or _bodies(copier, base):
        raise RuntimeError("%s copies whole bodies. Select the bodies it made instead." % copier.Label)
    if getattr(copier, "Seed", "") == "Create seed cut":
        return []                   # it cuts its seed itself, with the copies
    if copier.TypeId not in STOCK_COPIERS:
        return _seeds(copier, base, True)
    out = []
    for feature in copier.Originals:
        out.extend(_ranked(_material(feature, full), feature) if is_copier(feature) else
                   [_tool(shape, _subtractive(feature), feature) for shape in (_tool_shape(feature),) if shape is not None])
    return _in_order(out) if full else out


def _ranked(tools, feature):
    """tools, all of them at the place of feature in the body."""
    order = _rank(feature)
    return [_tool(shape, subtractive, order=order) for shape, subtractive in tools]


def _changed(copier, base):
    """[(shape, subtractive)] of what the part lost and gained at a FreeCAD pattern or mirror."""
    if base.isNull() or copier.Shape.isNull():
        return []
    taken, added = base.cut(copier.Shape), copier.Shape.cut(base)
    return [(shape, cut) for shape, cut in ((taken, True), (added, False)) if shape.Volume > 1e-9]


def _stock_copies(copier, base, seeds):
    """[(shape, subtractive)] of the copies a FreeCAD pattern or mirror made: its seeds, moved by its own settings.
    With settings refpattern does not know, what the part lost and gained, which is short where a copy reached past
    the part (a hole through all, copied to where the part is thicker)."""
    from . import refpattern
    way = refpattern.plain_moves(copier)
    if way is None:
        return _changed(copier, base)
    kind, found = way
    out = []
    for move in found:
        for shape, cut in seeds:
            if kind == "mirror":
                copy = shape.mirror(*move)
            else:
                copy = shape.copy()
                copy.Placement = move.multiply(copy.Placement)
            out.append((copy, cut))
    return out


def _material(copier, full=True):
    """[(shape, subtractive)] of all that a pattern or mirror stands for: its seeds, then its copies."""
    if getattr(copier, "Suppressed", False):
        return []
    seeds = _seeds_in(copier, full)
    base = copier.BaseFeature.Shape if copier.BaseFeature is not None else Part.Shape()
    if copier.TypeId in STOCK_COPIERS:
        return seeds + _stock_copies(copier, base, seeds)
    from . import ownframe
    _caught.append([])
    try:
        with ownframe.reading(copier):
            sf.SPECS[copier.SWStyleKind].compute(_Copies(copier), base)
        return seeds + _caught[-1]
    except RuntimeError as error:
        raise RuntimeError("%s: %s" % (copier.Label, error))
    finally:
        _caught.pop()


def tools_of(feature):
    """[(shape, subtractive)] of what one picked feature copies (the ghost, the colours, the seed's centre)."""
    if is_copier(feature):
        return _material(feature)
    if smcopies.changes(feature):
        return smcopies.material([feature])
    shape = _tool_shape(feature) if hasattr(feature, "AddSubShape") else None
    return [(shape, _subtractive(feature))] if shape is not None else []


def is_dressup(feature):
    try:
        return feature.isDerivedFrom("PartDesign::DressUp") or _own_ends(feature)
    except Exception:
        return False


def _own_ends(feature):
    """The Hole Options feature that gives each position of a hole its own depth, or opens the hole up to a round
    face. It makes FreeCAD's one Hole anew, so a copy needs both: what the part lost from before the hole to after
    the options. A Normal Cut and the cut it squares are such a pair too."""
    return getattr(feature, "SWStyleKind", "") == "HoleOptions" and (
        bool(getattr(feature, "OwnEnds", False)) or bool(getattr(feature, "Mouth", False))) \
        or smcopies.cut_of(feature) is not None


def _ended(options):
    """The hole or cut that a feature of _own_ends finishes."""
    return smcopies.cut_of(options) or options.Hole


def with_options(features):
    """The features to copy, each hole with its Hole Options: a copy of the Hole alone has no countersinks."""
    from . import holeoptions
    out = []
    for feature in features:
        hole = feature.Hole if getattr(feature, "SWStyleKind", "") == "HoleOptions" else feature
        options = holeoptions.existing(hole) if getattr(hole, "TypeId", "") == "PartDesign::Hole" else None
        out += [f for f in (hole, options) if f is not None and f not in out]
    return out


def without_options(features):
    """The features as the user sees them: a hole stands for its Hole Options."""
    return [f for f in features if not (getattr(f, "SWStyleKind", "") == "HoleOptions" and f.Hole in features)]


def with_own_ends(features):
    """The features to copy, a hole always with the Hole Options that end its positions, and the other way round. So a
    cut with its Normal cut option."""
    out = list(features)
    for feature in features:
        if feature.TypeId == "PartDesign::Hole":
            more = [o for o in feature.InList if _own_ends(o) and _ended(o) is feature]
        elif _own_ends(feature):
            more = [_ended(feature)] if _ended(feature) is not None else []
        else:
            more = [o for o in (smcopies.squared_by(feature),) if o is not None]
        out.extend(f for f in more if f not in out)
    return out


def _dressed(feature):
    """The feature a dress-up (Fillet, Chamfer, Draft, Shell) is on."""
    base = getattr(feature, "Base", None)
    if isinstance(base, tuple):
        base = base[0]
    return base if base is not None else getattr(feature, "BaseFeature", None)


def _fold_dressups(features, whole=True, full=False):
    """SolidWorks patterns a feature together with the fillet on it (Features and Faces = Boss1, Fillet1:
    filleted copies). A dress-up's AddSubShape is not its material (a Fillet's is the whole part, so its
    copies swallowed the hub), so each dress-up is folded into the seed it is on: that seed's material
    becomes what the part gained (and lost) from just before the seed up to the last dress-up on it. A
    dress-up listed alone stands for what it changed itself.
    Returns (features left to copy by their AddSubShape, [(shape, subtractive)] of the folded regions). A pattern
    or mirror comes with the regions too (whole off: as any other feature, _copies_all). full: _copies_full."""
    features = with_own_ends(features)
    dress = [f for f in features if is_dressup(f)]
    if not dress:
        return _without_copiers(features, whole, full)
    plain = [f for f in features if not is_dressup(f)]
    top = {}                       # seed (or lone dress-up) -> the last dress-up on it
    for d in dress:
        start, seen = d, set()
        while is_dressup(start) and start.Name not in seen:
            seen.add(start.Name)
            below = _dressed(start)
            if below is None or below in plain:
                start = below if below is not None else start
                break
            if below in dress:
                start = below
                continue
            break                  # a dress-up on a feature not in the list: it stands alone
        key = start if start in plain else d
        last = top.get(key)
        if last is None or _later(d, last):
            top[key] = d
    regions = []
    trimmed = {}                    # a cut -> its material without what a later dress-up put back into it
    for start, last in top.items():
        if whole and is_copier(start):
            regions.extend(_ranked(_seeds_in(start, full), start))      # the change from just before a pattern is its copies only
        before = getattr(start, "BaseFeature", None)
        after = last.Shape
        if before is None or before.Shape.isNull():
            gained, lost = after.copy(), None
        else:
            try:
                _sound(last, after)
                gained = _boolean("cut", after, [before.Shape], once=True)
                lost = _boolean("cut", before.Shape, [after], once=True)
                _all_found(last, before.Shape, after, gained, lost)
            except _Faulty:
                found = _on_its_own(start, last, before.Shape)
                if found is None:
                    raise
                gained, lost = found
            if full and start is not last and not is_copier(start):
                gained, lost = _in_full(start, last, before.Shape, gained, lost)
            if whole and start is last:     # on its own in the list, made after another feature than the cut it is in
                gained = _put_back(gained, [f for f in plain if f not in top], trimmed)
        for shape, subtractive in ((gained, False), (lost, True)):
            if shape is not None and not shape.isNull() and shape.Solids and shape.Volume > 1e-6:
                regions.append(_tool(bodynames.compound(shape.Solids) if len(shape.Solids) > 1 else shape.Solids[0], subtractive, start))
    regions.extend(_tool(shape, True, feature) for feature, shape in trimmed.values())
    done = [feature for feature, _shape in trimmed.values()]
    plain, copied = _without_copiers([f for f in plain if f not in top and f not in done], whole, full)
    return plain, regions + copied


class _Faulty(RuntimeError):
    """The solid of the part is faulty at a seed."""


def _faulty(feature):
    return _Faulty("The copies cannot be calculated: the solid is faulty at %s. Change its size or place a "
                        "little." % feature.Label)


def _on_its_own(start, last, before):
    """(gained, lost) of a boss or cut with the fillets and chamfers on its own edges, when FreeCAD left a faulty solid there (a
    boss over the rounded rim of a pocket): they are made again on the boss or cut alone. None when that can't be done, or
    when the meshes don't say that it is what the part got."""
    from . import raywitness
    chain, feature = [], last
    while feature is not None and feature is not start and len(chain) < 20:
        chain.append(feature)
        feature = _dressed(feature)
    if feature is not start or not chain or is_copier(start) or not hasattr(start, "AddSubShape"):
        return None
    try:
        tool, cut = _tool_shape(start), _subtractive(start)
        for dress in reversed(chain):
            tool = _dress(tool, dress, cut, True)
        if tool is None or not tool.isValid():
            return None
        inside, outside = tool.common(before, 1e-6), tool.cut(before, 1e-6)
        piece = inside if cut else outside
        # FreeCAD can get these wrong too, and give most of the part or a bit of it. So they have to add up, and the piece is
        # looked at all over the tool
        if not piece.isValid() or not piece.Volume > 0.0 or abs(inside.Volume + outside.Volume - tool.Volume) > 1e-3 * tool.Volume \
                or raywitness.says(before, piece, last.Shape, not cut, tool) is not True:
            return None
        return (Part.Shape(), piece) if cut else (piece, None)
    except Exception as _fw_err:
        _fw_log("patterns.py:_on_its_own", _fw_err)
        return None


def _in_full(start, last, before, gained, lost, again=False):
    """gained and lost, with the rest of the boss or cut: where it met another feature there was nothing to add or to take.
    When that can't be told because FreeCAD left a faulty solid at the last fillet, the boss or cut with its fillets alone is
    asked (again: it was), and it stops when that doesn't help: the copies would lack a piece without a word."""
    def short():
        if last.Shape.isValid():
            return gained, lost
        found = None if again else _on_its_own(start, last, before)
        if found is None:
            raise _faulty(last)
        return _in_full(start, last, before, found[0], found[1], True)

    if not hasattr(start, "AddSubShape") or copiesagain._winding(before):
        return gained, lost
    try:
        tool, cut = _tool_shape(start), _subtractive(start)
        if tool is None or not tool.Solids or copiesagain._winding(tool):
            return gained, lost
        round_it = None if again else _round_it(start, last, before, tool, cut, lost if cut else gained)
        if round_it is not None:
            return (gained, round_it) if cut else (round_it, lost)
        met = tool.cut(before, 1e-6) if cut else tool.common(before, 1e-6)
        if not met.Solids or met.Volume < 1e-6 * tool.Volume:
            return gained, lost
        chain, feature = [], last
        while feature is not None and feature is not start and len(chain) < 20:
            chain.append(feature)
            feature = _dressed(feature)
        whole = tool
        for dress in reversed(chain):       # (one on an edge that is not its own: at the foot of a boss, round a pocket)
            tool = _dress(tool, dress, cut) or tool
            whole = whole and _dress(whole, dress, cut, True)
        known = lost if cut else gained
        new = tool.common(before, 1e-6) if cut else tool.cut(before, 1e-6)
        other = new.cut(known, 1e-6).Volume if known is not None and known.Solids else None
        if whole and other is not None and other > 1e-4 * known.Volume and known.Volume < whole.Volume and whole.isValid() \
                and abs(new.Volume - known.Volume) < 1e-2 * known.Volume and _lies_in(known, whole):
            return (gained, whole) if cut else (whole, lost)    # a rounding ends in another way at the other feature
        if other is None or other > 1e-4 * known.Volume:
            return short()                  # the part got something else there: the fillet can't be told on it alone
        result = known.fuse(tool, 1e-6).removeSplitter()
        right = tool.Volume + known.cut(tool, 1e-6).Volume
        if not result.isValid() or not result.Volume > known.Volume or abs(result.Volume - right) > 1e-3 * right:
            return short()
        return (gained, result) if cut else (result, lost)
    except _Faulty:
        raise
    except Exception as _fw_err:
        _fw_log("patterns.py:_in_full", _fw_err)
        return gained, lost


def _round_it(start, last, before, tool, cut, known):
    """The piece known of a boss with a fillet or chamfer round its foot, or of a cut with one round its rim, without the gaps
    where another feature stands in the way: it is made again on a plain block. None: nothing is missing, or it can't be told."""
    chain, feature = [], last
    while feature is not None and feature is not start and len(chain) < 20:
        chain.append(feature)
        feature = _dressed(feature)
    if feature is not start or not chain or known is None or not known.Solids:
        return None
    if any(dress.TypeId not in ("PartDesign::Fillet", "PartDesign::Chamfer") or getattr(dress, "UseAllEdges", False)
           or not all(name.startswith("Edge") for name in dress.Base[1]) for dress in chain):
        return None
    ground = _ground(chain, tool, before, cut)
    if ground is None:
        return None
    size = max(getattr(dress, "Radius", None) or getattr(dress, "Size", None) for dress in chain).Value
    block = _block(ground, tool.BoundBox, tool.BoundBox.DiagonalLength + 4.0 * size + 1.0)
    if block is None:
        return None
    whole = block.cut(tool, 1e-6) if cut else block.fuse(tool, 1e-6)
    for dress in reversed(chain):
        whole = _dress(whole, dress)
        if whole is None:
            return None
    piece = block.cut(whole, 1e-6) if cut else whole.cut(block, 1e-6)
    if not piece.Solids or not piece.isValid():
        return None
    if abs(piece.Volume - known.Volume) < 1e-6 * known.Volume:
        return known                    # nothing is missing
    if _all_on(known, ground, cut):
        return _whole_piece(piece, known, ground, before, cut)
    # what lies on the other side of the ground is right as it is: a boss that begins deeper, over a pocket; a cut that goes
    # through a boss first
    beyond, seen = (known.cut(block, 1e-6), known.common(block, 1e-6)) if cut else (known.common(block, 1e-6), known.cut(block, 1e-6))
    if beyond.Solids and beyond.Volume > 1e-6 * known.Volume:
        if not seen.Solids or abs(beyond.Volume + seen.Volume - known.Volume) > 1e-3 * known.Volume:
            return None
        found = _whole_piece(piece, seen, ground, before, cut)
        if found is None or found is seen:
            return found and known
        result = found.fuse(beyond, 1e-6).removeSplitter()
        right = found.Volume + beyond.Volume
        return result if result.isValid() and abs(result.Volume - right) < 1e-3 * right else None
    return _whole_piece(piece, known, ground, before, cut)


def _all_on(known, ground, cut):
    """Whether all of known lies on its own side of the ground: out of the part for a boss, in it for a cut."""
    if not known.isValid():
        return False                    # (the mesh of a broken one can take for ever)
    import numpy as np
    surface, point, normal = ground
    places = np.array([tuple(p) for p in known.tessellate(max(0.01, known.BoundBox.DiagonalLength / 200.0))[0]])
    if type(surface) is Part.Plane:
        above = (places - tuple(point)) @ np.array(normal)
    else:
        start = surface.Apex if type(surface) is Part.Cone else surface.Center
        axis = V() if type(surface) is Part.Sphere else App.Vector(surface.Axis).normalize()
        up = (places - tuple(start)) @ np.array(axis)
        wide = np.linalg.norm(places - tuple(start) - np.outer(up, tuple(axis)), axis=1)
        middle = start + axis * (point - start).dot(axis)
        radius = (point - middle).Length
        above = wide - (radius * up / (point - start).dot(axis) if type(surface) is Part.Cone else radius)
        above *= 1 if (point - middle).dot(normal) > 0 else -1
    return bool((above * (-1 if cut else 1)).min() > -1e-4)


def _whole_piece(piece, known, ground, before, cut):
    """known with what it lacks of piece; known itself: it lacks nothing; None: it can't be told."""
    free = cut or _stands(piece, ground, before)
    if free and _lies_in(known, piece):
        return piece
    other = known.cut(piece, 1e-6).Volume / known.Volume
    missing = piece.cut(known, 1e-6)
    if free:                            # (a rounding ends in another way where it meets the other feature)
        # FreeCAD can get both wrong, with walls that lie on each other
        sound = other < 0.05 and abs(piece.Volume - missing.Volume - known.Volume * (1.0 - other)) < 1e-3 * piece.Volume
        return piece if sound else None
    if other > 1e-4:
        return None                     # the part got something else there
    missing = missing.common(before, 1e-6)      # at the border of the part a foot ends where the part does
    if missing.Volume < 1e-6 * known.Volume:
        return known
    result = known.fuse(missing, 1e-6).removeSplitter()
    right = known.Volume + missing.Volume
    return result if result.isValid() and abs(result.Volume - right) < 1e-3 * right else None


def _lies_in(small, big):
    """Whether all of small but a few hundredths lies in big, looked at point by point."""
    if small.isValid() and big.isValid():
        # by their meshes: Shape.isInside takes milliseconds a point where faces are free-form
        import numpy as np
        one, two = _askew(small), _askew(big)
        if one is None or two is None:
            return False
        low, high = one[1].min(0), one[2].max(0)
        at = [low[k] + (high[k] - low[k]) * (np.arange(12) + 0.5) / 12.0 for k in range(3)]
        seen = both = 0
        for x in at[0]:
            at_x = []
            for mesh in (one, two):
                near = (mesh[1][:, 0] <= x) & (mesh[2][:, 0] >= x)
                at_x.append(tuple(row[near] for row in mesh))
            for y in at[1]:
                inside = _along(at_x[0], x, y, at[2])
                if inside.any():
                    seen += inside.sum()
                    both += (inside & _along(at_x[1], x, y, at[2])).sum()
        return bool(seen > 20 and both > 0.95 * seen)
    box = small.BoundBox                # (the mesh of a broken one can take for ever)
    steps = [(i + 0.5) / 12.0 for i in range(12)]
    points = [V(box.XMin + x * box.XLength, box.YMin + y * box.YLength, box.ZMin + z * box.ZLength)
              for x in steps for y in steps for z in steps]
    points = [point for point in points if small.isInside(point, 1e-6, False)]
    return len(points) > 20 and sum(big.isInside(point, 1e-3, True) for point in points) > 0.95 * len(points)


def _askew(shape):
    """(the corners of each triangle of its mesh, the lowest and the highest place of each), turned a little: upright rays then
    don't run along walls."""
    import numpy as np
    points, faces = shape.tessellate(max(0.005, shape.BoundBox.DiagonalLength / 400.0))
    if not faces:
        return None
    turn = App.Rotation(V(3, 7, 2), 31.7)
    corners = np.array([tuple(turn.multVec(p)) for p in points])[np.array(faces)]
    a, b, c = corners[:, 0], corners[:, 1], corners[:, 2]
    corners = corners[abs((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])) > 1e-12]
    return corners, corners.min(1), corners.max(1)


def _along(mesh, x, y, heights):
    """Which of the heights of the upright ray at x, y are inside."""
    import numpy as np
    corners, low, high = mesh
    near = (low[:, 1] <= y) & (high[:, 1] >= y)
    a, b, c = (corners[near, k] for k in range(3))
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    u = ((x - a[:, 0]) * (c[:, 1] - a[:, 1]) - (y - a[:, 1]) * (c[:, 0] - a[:, 0])) / area
    v = ((b[:, 0] - a[:, 0]) * (y - a[:, 1]) - (b[:, 1] - a[:, 1]) * (x - a[:, 0])) / area
    hit = (u >= 0) & (v >= 0) & (u + v < 1)
    over = np.sort((a[:, 2] + u * (b[:, 2] - a[:, 2]) + v * (c[:, 2] - a[:, 2]))[hit])
    return np.searchsorted(over, heights) % 2 == 1


def _ground(chain, tool, before, cut):
    """(surface, a point on it, the normal out of the part there) of the face a boss stands on, or that a cut goes into, where it
    has one of the edges the fillets and chamfers of chain are on. None: there is none."""
    picked = [(dress.Base[0].Shape, dress.Base[0].Shape.getElement(name)) for dress in chain for name in dress.Base[1]]
    picked = [(below, edge, [Part.Vertex(p) for p in edge.discretize(5)]) for below, edge in picked]
    for below, edge, spots in picked:       # the boss or cut has a flat face of its own there
        for face in tool.Faces:
            if type(face.Surface) is Part.Plane and all(face.distToShape(spot)[0] < 1e-5 for spot in spots):
                normal = _normal_of(face) * (1 if cut else -1)
                if any(type(f.Surface) is Part.Plane and _normal_of(f).dot(normal) > 1 - 1e-9
                       for f in below.ancestorsOfType(edge, Part.Face)):
                    return face.Surface, spots[2].Point, normal
    faces = [(face.BoundBox, face) for face in before.Faces if type(face.Surface) in GROUNDS]
    for box, _face in faces:
        box.enlarge(1e-4)
    for below, edge, spots in picked:       # it begins in the part (its sketch is under the face), or the face is round
        point = spots[2].Point
        for box, face in faces:
            if not box.isInside(point) or any(face.distToShape(spot)[0] > 1e-5 for spot in spots):
                continue
            normal = face.normalAt(*face.Surface.parameter(point))
            if any(type(f.Surface) is type(face.Surface) and f.normalAt(*f.Surface.parameter(point)).dot(normal) > 1 - 1e-9
                   for f in below.ancestorsOfType(edge, Part.Face)):
                return face.Surface, point, normal
    return None


GROUNDS = Part.Plane, Part.Cylinder, Part.Cone, Part.Sphere


def _block(ground, box, reach):
    """A plain solid whose surface is the ground, reach around the middle of box. None: a cone's tip is too near."""
    surface, point, normal = ground
    if type(surface) is Part.Plane:
        place = App.Placement(point, App.Rotation(V(0, 0, 1), normal))
        middle = place.inverse().multVec(box.Center)
        block = Part.makeBox(2 * reach, 2 * reach, 2 * reach, V(middle.x - reach, middle.y - reach, -2 * reach))
        block.Placement = place
        return block
    # a full turn, its seam on the far side: an edge of the foot must not be in two there
    if type(surface) is Part.Sphere:
        away = (surface.Center - point).normalize()
        place = App.Placement(surface.Center, App.Rotation(away, V(), away.cross(V(0, 0, 1) if abs(away.z) < 0.9 else V(1, 0, 0)), "XZY"))
        block, far, solid = Part.makeSphere(surface.Radius), surface.Radius + 2 * reach, normal.dot(away) < 0
        around = Part.makeBox(2 * far, 2 * far, 2 * far, V(-far, -far, -far))
    else:
        axis = App.Vector(surface.Axis).normalize()
        start = surface.Center if type(surface) is Part.Cylinder else surface.Apex
        up = (point - start).dot(axis)
        away = (start + axis * up - point).normalize()
        low, high = ((box.Center - start).dot(axis) + side * reach for side in (-1, 1))
        if type(surface) is Part.Cylinder:
            wide = surface.Radius, surface.Radius
        else:
            slope = (start + axis * up - point).Length / up
            if low * high <= 0:
                low, high = (low, -1e-3) if up < 0 else (1e-3, high)
            wide = low * slope, high * slope
        if high - low < reach:
            return None
        place = App.Placement(start + axis * low, App.Rotation(away, V(), axis, "ZXY"))
        far, solid = max(wide) + 2 * reach, normal.dot(away) < 0
        block = Part.makeCylinder(wide[0], high - low) if abs(wide[0] - wide[1]) < 1e-9 else Part.makeCone(wide[0], wide[1], high - low)
        around = Part.makeCylinder(far, high - low)
    if not solid:
        block = around.cut(block)
    block.Placement = place.multiply(block.Placement)
    return block


def _stands(piece, ground, part):
    """Whether the part is under all of the piece's foot."""
    surface, point, normal = ground
    if type(surface) is Part.Plane:
        under = [face.extrude(normal * -0.01) for face in piece.Faces if type(face.Surface) is Part.Plane
                 and _normal_of(face).dot(normal) < -1 + 1e-9 and abs((face.CenterOfMass - point).dot(normal)) < 1e-6]
        foot = Part.makeCompound(under)
        return bool(under) and foot.cut(part, 1e-6).Volume < 1e-3 * foot.Volume
    seen = 0
    for face in piece.Faces:
        if type(face.Surface) is not type(surface):
            continue
        spots = [p for edge in face.Edges if not edge.Degenerated for p in edge.discretize(max(5, min(40, int(edge.Length))))]
        if any((surface.value(*surface.parameter(p)) - p).Length > 1e-3 for p in spots[::5]):
            continue                    # (another round face of the piece)
        for p in spots:
            seen += 1
            if not part.isInside(p + face.normalAt(*face.Surface.parameter(p)) * 0.01, 2e-3, True):
                return False
    return seen > 0


def _normal_of(face):
    """The direction out of the solid at a flat face."""
    return face.normalAt(*(sum(pair) / 2 for pair in (face.ParameterRange[:2], face.ParameterRange[2:])))


def _corner(shape, edge, point, along):
    """(the directions out of the two faces that meet in edge at point, whether it stands out), or None: not to be told."""
    try:
        faces = shape.ancestorsOfType(edge, Part.Face)
        if len(faces) != 2:
            return None
        normals = [face.normalAt(*face.Surface.parameter(point)) for face in faces]
        inward = normals[1].cross(along).normalize()        # along the second face, away from the edge
        step = min(0.01, 0.05 * edge.Length)
        reach = [Part.Vertex(point + inward * step * sign).distToShape(faces[1])[0] for sign in (1, -1)]
        turn = normals[0].dot(inward) * (1 if reach[0] < reach[1] else -1)
        if min(reach) > 0.1 * step or max(reach) < 0.5 * step or abs(turn) < 0.02:
            return None                 # (nearly in line)
        return normals, turn < 0
    except Exception:
        return None


def _same_corner(tool, part, edge, cut, own=None):
    """Whether the part has the corner of tool along edge (of a cut: what is left of it has). At the foot of a boss and at the
    rim of a hole it is the other one: the tool stands out there, and the part has a hollow."""
    first, last = edge.ParameterRange
    at = first + 0.47 * (last - first)
    middle, along = edge.valueAt(at), edge.tangentAt(at)
    here = _corner(tool, own, middle, along) if own is not None else None
    there = _corner(part, edge, middle, along) if here is not None else None
    if there is not None:
        if cut:                         # (the hollow a cut leaves is the tool's corner the other way round)
            there = [-normal for normal in there[0]], not there[1]
        (a, b), (c, d) = here[0], there[0]
        near = lambda one, two: (one - two).Length < 1e-3
        return here[1] == there[1] and (near(a, c) and near(b, d) or near(a, d) and near(b, c))
    side = along.cross(App.Vector(1, 0, 0) if abs(along.x) < 0.7 else App.Vector(0, 1, 0)).normalize()
    step = min(0.01, 0.05 * edge.Length)
    same = 0
    for i in range(16):
        point = middle + App.Rotation(along, 22.5 * i + 7.0).multVec(side) * step
        same += tool.isInside(point, 1e-7, False) == (part.isInside(point, 1e-7, False) != cut)
    return same >= 14


def _dress(tool, dress, cut=False, every=False):
    """tool with the fillet or the equal chamfer dress on the same edges, or None: another kind, or not all of them are its own.
    every: None too when an edge is rounded outside of the tool, for a caller that compares the result with nothing."""
    below, picks = dress.Base
    if tool is None or getattr(dress, "UseAllEdges", False) or not all(name.startswith("Edge") for name in picks):
        return None
    edges = []
    boxes = [(e.BoundBox, e) for e in tool.Edges]
    for box, _edge in boxes:
        box.enlarge(1e-4)
    for name in picks:
        edge = below.Shape.getElement(name)
        spots = [Part.Vertex(p) for p in edge.discretize(5)]        # (a part of its own edge, where it met another feature)
        own = [e for box, e in boxes if box.isInside(spots[1].Point) and all(e.distToShape(spot)[0] < 1e-5 for spot in spots)]
        if len(own) != 1:
            return None
        if not _same_corner(tool, below.Shape, edge, cut, own[0]):
            if every:
                return None
            continue                    # where it stands on the part, or the rim of the hole: rounded outside of the tool
        if not any(e.isSame(own[0]) for e in edges):
            edges += own
    if not edges:
        return tool
    from . import arcfillet         # its guard: some of these close FreeCAD, or go on for ever
    if dress.TypeId == "PartDesign::Fillet":
        return arcfillet.make(tool, dress.Radius.Value, edges)
    if dress.TypeId == "PartDesign::Chamfer" and dress.ChamferType == "Equal distance":
        return arcfillet.chamfer(tool, dress.Size.Value, edges)
    return None


def _sound(feature, shape):
    """Stops when the volume of the part up to feature can't be: FreeCAD's cut doesn't come back from such a solid."""
    if not copiesagain._winding(shape):         # (threads: their volumes take seconds)
        box = shape.BoundBox
        if not 0.0 < shape.Volume < 1.01 * box.XLength * box.YLength * box.ZLength:
            raise _faulty(feature)


def _few_free(shape):
    """Whether the free-form faces are so simple that volumes take no time."""
    faces = [face.Surface for face in shape.Faces if face.Surface.TypeId == "Part::GeomBSplineSurface"]
    return sum(face.NbUPoles * face.NbVPoles for face in faces) < 1000


def _all_found(feature, before, after, gained, lost):
    """Stops when what the part gained and lost up to feature isn't what its volume changed by: on a solid that is
    broken there, FreeCAD finds nothing, or most of the part, and the copies would be missing or swallow it."""
    wide = [_all_over(gained, before), _all_over(lost, before)]
    good = not all(wide)                        # (the part itself came and went)
    good = good and all(solid.Volume > -1e-6 for shape in (gained, lost) for solid in shape.Solids)     # (inside out)
    winding = any(copiesagain._winding(shape) for shape in (before, after))
    # (not a thread: a rounding that FreeCAD left broken, with a face far out of the part)
    broken = winding and _few_free(after) and not all(shape.isNull() or shape.isValid() for shape in (gained, lost))
    # (threads: their volumes take seconds and are only about right, so they are asked when a piece is the whole part or none is there)
    if good and (not winding or broken or any(wide) or not (gained.Solids or lost.Solids)):
        whole = before.Volume
        change = after.Volume - whole
        more, less = (shape.Volume if shape.Solids else 0.0 for shape in (gained, lost))
        # a volume is known to about a hundred-thousandth: of a big shaft that is more than a small hole in it
        slack = 0.05 * abs(change) + (5e-5 if more or less else 1e-6) * whole
        slack += (0.2 if any(wide) and not broken else 1e-4) * whole if winding else 0.0
        good = abs(more - less - change) <= slack and min(more, less) < 0.5 * whole    # (else the part itself came and went)
    if not good:
        raise _faulty(feature)


def _all_over(shape, whole):
    """The shape reaches over the whole part in every direction."""
    if not shape.Solids:
        return False
    box, all_ = shape.BoundBox, whole.BoundBox
    return all(getattr(box, side) > 0.99 * getattr(all_, side) for side in ("XLength", "YLength", "ZLength"))


def _put_back(gained, features, trimmed):
    """What a dress-up gained outside the cuts among features; what it put back into one is taken out of that cut."""
    for feature in features:
        if gained.isNull() or not gained.Solids:
            break
        if is_copier(feature) or not hasattr(feature, "AddSubShape") or not _subtractive(feature) \
                or feature.AddSubShape.isNull():
            continue
        shape = trimmed[feature.Name][1] if feature.Name in trimmed else _tool_shape(feature)
        if shape.common(gained).Volume > 1e-6:
            trimmed[feature.Name] = feature, _boolean("cut", shape, [gained], once=True)
            gained = _boolean("cut", gained, [shape], once=True)
    return gained


def _without_copiers(features, whole, full=False):
    """(the other features, [(shape, subtractive)] of the sheet metal features, patterns and mirrors among them)."""
    sheet = [f for f in features if smcopies.changes(f)]
    regions = smcopies.material(sheet) if sheet else []
    if not whole:
        return [f for f in features if f not in sheet], regions
    return ([f for f in features if not is_copier(f) and f not in sheet],
            regions + [piece for f in features if is_copier(f) for piece in _ranked(_material(f, full), f)])


def _own_end_regions(features, whole=True):
    """(the other features, [(shape, subtractive)] of the patterns and mirrors, and of the holes whose positions
    end at their own depths)."""
    features, regions = _without_copiers(with_own_ends(features), whole)
    for options in [f for f in features if _own_ends(f) and _ended(f) in features]:
        hole = _ended(options)
        features = [f for f in features if f not in (options, hole)]
        regions.extend(_fold_dressups([hole, options])[1])
    return features, regions


def _later(a, b):
    """True when feature a comes after b in their body."""
    try:
        body = a.getParentGeoFeatureGroup()
        group = list(body.Group)
        return group.index(a) > group.index(b)
    except Exception:
        return False


def _on_page(obj):
    """The feature's page is open: what is picked may not be complete yet. Once Cancel has taken the page's step back, the
    feature is as it was saved, and an error it had is said again."""
    try:
        return bool(App.GuiUp) and obj.Document.HasPendingTransaction and (
            (obj.Document.Name, obj.Name) in sf._made or _in_edit(obj))
    except Exception:
        return False


def _face_seeds(obj, base):
    if "Faces" not in obj.PropertiesList or base is None or base.isNull():
        return []
    faces = [shape for _o, shape in sf.elements(obj, "Faces") if shape.ShapeType == "Face"]
    if not faces:
        return []
    try:
        solids = faces_solids(faces, _older_faces(obj), _part_of(obj))
    except Exception:
        if _on_page(obj):
            return []           # picked one by one: OK says it when they still do not close off a solid
        raise
    return [(solid, _hollow(solid, base)) for solid in solids] if _older_faces(obj) else _material_of(solids, base)


def _bodies(obj, base):
    """The solids of the part picked for Bodies to Pattern (a face, edge or vertex of each)."""
    if "Bodies" not in obj.PropertiesList or base is None or base.isNull():
        return []
    solids, out = base.Solids, []
    for _o, picked in sf.elements(obj, "Bodies"):
        number = body_of(solids, picked)
        if number is None:
            raise RuntimeError("A body picked in Bodies is not in the part any more. Select it again.")
        if not any(solids[number].isSame(b) for b in out):
            out.append(solids[number])
    return out


def _with_bodies(obj, base, made, placements):
    """Bodies to Pattern: a copy of each picked body at every instance, kept as bodies of their
    own beside the part (SolidWorks makes new bodies; it does not merge them)."""
    bodies = _bodies(obj, base)
    if not bodies:
        return made
    result, tool = made
    result = base if result is None else result
    copies = []
    for key, placement in copynames.keyed(placements):
        if placement.Base.Length < 1e-7 and abs(placement.Rotation.Angle) < 1e-9:
            continue
        for body in bodies:
            copy = named(body.copy(), obj, key)
            copy.Placement = placement.multiply(copy.Placement)
            copies.append(copy)
    if not copies:
        return made
    solids = list(result.Solids) + copies
    return bodynames.compound(solids), Part.makeCompound(copies + ([tool] if tool is not None else []))


def _nothing(obj, base, seeds):
    """Nothing to pattern: no seed features or faces and no bodies picked."""
    return not seeds and not _bodies(obj, base)


def _center(seeds, obj=None, base=None):
    shapes = [getattr(tool, "whole", None) or tool[0] for tool in seeds]        # (the seed's middle, as if the features stood alone)
    if not shapes and obj is not None:
        shapes = _bodies(obj, base)
    if not shapes:
        raise RuntimeError("Select the features, faces or bodies to pattern.")
    # solid by solid: a hole's material is a compound, which has no CenterOfMass
    shapes = [solid for s in shapes for solid in s.Solids or [s]]
    sizes = [s.Volume for s in shapes]
    if obj is not None and base is not None and not base.isNull() and _copies_all(obj) \
            and any(is_copier(f) for f in getattr(obj, "Features", None) or []):
        # a pattern's holes through all run past the part by different lengths: only what is in the part counts
        part = base.BoundBox
        part.enlarge(1e-3)
        sizes = [size * _share(s.BoundBox, part) for size, s in zip(sizes, shapes)]
    total = sum(sizes)
    if total <= 0:
        return shapes[0].BoundBox.Center
    point = V(0, 0, 0)
    for shape, size in zip(shapes, sizes):
        point += shape.CenterOfMass * (size / total)
    return point


def seen_center(shapes, part, point):
    """Where the seed's centre (point) is shown: a cut through all runs far past the part, so each shape stands
    where it is in the box around the part. It weighs what it did, so the point only moves along the cuts."""
    try:
        box = part.BoundBox
        solids = [solid for s in shapes for solid in s.Solids or [s]]
        total = sum(s.Volume for s in solids)
        if box.DiagonalLength < 1e-7 or total <= 0 or all(_share(s.BoundBox, box) > 1 - 1e-6 for s in solids):
            return point
        block = Part.makeBox(max(box.XLength, 1e-3), max(box.YLength, 1e-3), max(box.ZLength, 1e-3),
                             V(box.XMin, box.YMin, box.ZMin))
        spot = V()
        for tool in solids:
            center = tool.CenterOfMass
            inside = tool.common(block).Solids if _share(tool.BoundBox, box) <= 1 - 1e-6 else []
            size = sum(s.Volume for s in inside)
            if size > 1e-9:
                center = V()
                for s in inside:
                    center += s.CenterOfMass * (s.Volume / size)
            spot += center * (tool.Volume / total)
        return V(*(min(max(c, low), high) for c, low, high in (
            (spot.x, box.XMin, box.XMax), (spot.y, box.YMin, box.YMax), (spot.z, box.ZMin, box.ZMax))))
    except Exception as _fw_err:
        _fw_log("patterns.py:seen center", _fw_err)
        return point


def _share(box, part):
    """How much of box lies in the box of the part, 0 to 1."""
    share = 1.0
    for low, high, a, b in ((box.XMin, box.XMax, part.XMin, part.XMax), (box.YMin, box.YMax, part.YMin, part.YMax),
                            (box.ZMin, box.ZMax, part.ZMin, part.ZMax)):
        if high - low > 1e-9:
            share *= max(min(high, b) - max(low, a), 0.0) / (high - low)
    return share


def _apply(base, seeds, placements, obj):
    """Copies of the seeds moved by each placement (App.Placement acting on body coordinates);
    a placement that leaves the seed where it is makes no copy."""
    adds, cuts = [], []
    for key, placement in copynames.keyed(placements):
        if placement.Base.Length < 1e-7 and abs(placement.Rotation.Angle) < 1e-9:
            continue
        for shape, subtractive in seeds:
            copy = named(shape.copy(), obj, key)
            copy.Placement = placement.multiply(copy.Placement)
            (cuts if subtractive else adds).append(copy)
    return _combine(base, adds, cuts, obj)


def _plain(shape):
    """shape without FreeCAD's element names: 1.1's named boolean gave "Null shape" fusing copies of
    a loft between ellipse or closed spline sections onto the loft's own result (a fan's blades)."""
    solids = [Part.Solid(s) for s in shape.Solids]
    if not solids:
        return shape.copy()
    return solids[0] if len(solids) == 1 else Part.makeCompound(solids)


def _boolean(op, shape, tools, once=False):
    """once: taken as it comes, for what may leave nothing; otherwise a result that can't be right is made again."""
    # (called by their names: safetimer looks for them underneath a waiting call)
    run = (lambda s, t: s.cut(t, 1e-6)) if op == "cut" else (lambda s, t: s.fuse(t, 1e-6))
    try:
        result, right = (run(shape, tools), True) if once else copiesagain.boolean(op == "cut", shape, tools)
        if not result.isNull():
            if not right and copiesagain.lost(shape, result, tools, op != "cut"):
                raise _Faulty("The copies cannot be joined to the part: some of it gets lost. Change the spacing or a size "
                              "a little.")
            return result
    except _Faulty:
        raise
    except Exception as _fw_err:
        _fw_log("patterns.py:_boolean", _fw_err)
    try:
        return run(_plain(shape), [_plain(t) for t in tools])
    except Exception:               # ("Null shape")
        if _pinched(shape):
            raise _Faulty("The part touches itself, for instance where a cut just reaches an edge or another cut, so nothing "
                          "can be joined to it. Change a size or a spacing a little.")
        raise


def _pinched(shape):
    """Whether a face or edge of the part touches itself: no join with it works, FreeCAD says "Null shape"."""
    try:
        shape.check(True)
        return False
    except ValueError as err:
        return "SelfIntersect" in str(err)
    except Exception as _fw_err:
        _fw_log("patterns.py:_pinched", _fw_err)
        return False


def _combine(base, adds, cuts, obj=None):
    """The part with the copies added and cut away; obj: only in the bodies of its Feature Scope."""
    if not adds and not cuts:
        return None, None
    if _caught:         # a pattern or mirror that is copied itself (_material)
        _caught[-1].extend([(shape, False) for shape in adds] + [(shape, True) for shape in cuts])
        return None, None
    scope = patternscope.split(obj, base)
    result = base if scope is None else bodynames.compound(scope[0])
    if adds:
        result = _boolean("fuse", result, adds)
    if cuts:
        result = _boolean("cut", result, cuts)
    if scope is not None:
        result = patternscope.joined(result, *scope[1:])
    return result, Part.makeCompound(adds + cuts)


def _moves(points, origin):
    return [App.Placement(p - origin, App.Rotation()) for p in points]


def _features_field():
    return Field("Features", "pick", "Features to pattern", tip="Pick the seed features in the tree",
                 what="Feature", many=True, optional=True, box="Features and Faces")


def _what_fields():
    """SolidWorks' Features and Faces group (features, and faces of a boss or a pocket) and its
    Bodies group (the bodies of a multibody part to copy)."""
    return [_features_field(),
            Field("Faces", "pick", "Faces to Pattern", tip="The faces of a boss or a pocket", what=("Face",),
                  many=True, optional=True, box="Features and Faces"),
            Field("Bodies", "pick", "Solid/Surface Bodies to Pattern", tip="Pick a face of each body to copy",
                  what=("Face", "Edge", "Vertex"), many=True, optional=True, box="Bodies")]


def _skip_field():
    return Field("Skip", "skip", "Instances to Skip", "", box="Instances to Skip",
                 tip="Click the pink dots in the graphics area to skip instances")


_SITES = {}         # {(doc, feature): (stamp, seed centre, [(key, placement)])} of the last rebuild: the skip dots


def _stamp(obj):
    """Which document and object an entry is for: a name used again (a deleted feature's name taken
    by a new one, a closed document's name by a new document) has another stamp."""
    try:
        return (obj.Document.Uid, obj.ID)
    except Exception:
        return None


def _prune():
    """Entries of closed documents and of removed (or replaced) features go."""
    try:
        open_docs = App.listDocuments()
        for key, entry in list(_SITES.items()):
            doc = open_docs.get(key[0])
            obj = doc.getObject(key[1]) if doc is not None else None
            if obj is None or _stamp(obj) != entry[0]:
                _SITES.pop(key, None)
    except Exception as _fw_err:
        _fw_log("patterns.py:prune", _fw_err)


def _entry(obj):
    """(centre, keyed) recorded for this very object, or (None, [])."""
    try:
        entry = _SITES.get((obj.Document.Name, obj.Name))
    except Exception:
        return None, []
    if entry is None:
        return None, []
    if entry[0] != _stamp(obj):
        _SITES.pop((obj.Document.Name, obj.Name), None)       # another feature had this name
        return None, []
    return entry[1], entry[2]


class _Settings:
    """A pattern's settings for places(): what a calculation sets stays here, the feature is not touched."""
    sites = ()

    def __init__(self, obj):
        self._obj = obj

    def __getattr__(self, name):
        return getattr(self._obj, name)


class _Copies(_Settings):
    """A pattern's settings for _material(): its calculation runs as in a rebuild, up to the copies."""


def places(obj):
    """[((i, j), Placement)] of every copy a FreeWorks pattern makes, without the skipped ones, worked out from its
    settings with nothing built: right after Undo and in a file just opened too. (Mirror: refpattern.moves.)"""
    base = obj.BaseFeature.Shape if obj.BaseFeature is not None else Part.Shape()
    kind = obj.SWStyleKind
    if kind == LINEAR.internal:
        return [((i + 1, j + 1), p) for i, j, p in _linear_grid(obj, _seeds(obj, base), base)]
    if kind == CIRCULAR.internal:
        return [((k + 1 if k > 0 else k - 1, 1), p) for k, p in _circular_ring(obj)]
    settings = _Settings(obj)
    sf.SPECS[kind].compute(settings, base)
    gone = parse_skip(getattr(obj, "Skip", "") or "")
    if kind != CURVE_DRIVEN.internal:
        gone = {(i, 1) for i, _j in gone}
    return [(key, p) for key, p in settings.sites if key not in gone]


def next_to_seed(obj):
    """(the seed's centre as it is seen, the first copy's Placement in Direction 1, in Direction 2) of a Linear, Circular
    or Curve Driven Pattern, skipped or not; None where there is no copy. The spacing and count in the view stand there."""
    settings = _Settings(obj)
    settings.Skip = ""
    base = obj.BaseFeature.Shape if obj.BaseFeature is not None else Part.Shape()
    seeds = _seeds(obj, base)
    kind = obj.SWStyleKind
    if kind == LINEAR.internal:
        made = {(i + 1, j + 1): p for i, j, p in _linear_grid(settings, seeds, base)}
    elif kind == CIRCULAR.internal:
        made = {(k + 1, 1) if k > 0 else (1, 1 - k): p for k, p in _circular_ring(settings)}
    else:
        sf.SPECS[kind].compute(settings, base)
        made = dict(settings.sites)
    centre = seen_center([s for s, _cut in seeds], base, _center(seeds, obj, base))
    return centre, made.get((2, 1)), made.get((1, 2))


def _record(obj, seeds, base, keyed, centre=None):
    """Every instance but the seed, skipped ones too, as the skip dots show them."""
    if isinstance(obj, _Settings):
        obj.sites = list(keyed)
        return
    try:
        _prune()
        centre = centre if centre is not None else seen_center([s for s, _cut in seeds], base, _center(seeds, obj, base))
        _SITES[(obj.Document.Name, obj.Name)] = (_stamp(obj), centre, list(keyed))
    except Exception as _fw_err:
        _fw_log("patterns.py:record", _fw_err)


def skip_sites(obj):
    """[(key, point)] where the skip dots go: the seed's centre carried to each instance."""
    centre, keyed = _entry(obj)
    return [(key, placement.multVec(centre)) for key, placement in keyed] if centre is not None else []


def skip_seed(obj):
    centre, _keyed = _entry(obj)
    return centre


def _option_fields(vary=False, shown=None):
    """SolidWorks' Options group of these patterns."""
    out = [Field("VarySketch", "bool", "Vary sketch", False, box="Options", shown=shown)] if vary else []
    return out + [Field("GeometryPattern", "bool", "Geometry pattern", True, box="Options", shown=shown),
                  Field("Propagate", "bool", "Propagate visual properties", True, box="Options", shown=shown),
                  *copynames.fields(_older_rules)]


def _finish(obj, base, seeds, placements, skip=True):
    """Instances to Skip (by number, the seed being 1), then Geometry pattern / Vary sketch: on,
    copies of the seed; off (or Vary sketch), the seed made again at every instance."""
    if skip:
        _record(obj, seeds, base, [((k, 1), p) for k, p in enumerate(placements, start=2)])
        gone = {i for i, _j in parse_skip(getattr(obj, "Skip", "") or "")}
        kept = [pair for k, pair in enumerate(copynames.keyed(placements), start=2) if k not in gone]
        placements = Places([p for _key, p in kept], [key for key, _p in kept])
    if isinstance(obj, _Settings) and not isinstance(obj, _Copies):
        return None, None
    vary = bool(getattr(obj, "VarySketch", False))
    if vary and getattr(obj, "GeometryPattern", True):
        raise RuntimeError("A pattern with variant sketch option is not suitable for geometry pattern.")
    if vary:
        return _with_bodies(obj, base, _apply_varied_sketch(obj, base, placements), placements)
    if not getattr(obj, "GeometryPattern", True):
        return _with_bodies(obj, base, _apply_regrown(obj, base, placements), placements)
    return _with_bodies(obj, base, _apply(base, seeds, placements, obj), placements)


# --------------------------------------------------------------------------- Sketch Driven
def _placed(obj, source):
    """Where source is in the coordinates obj is built in, its body's: the document's differ as soon as the body or
    its group is moved or turned."""
    try:
        body = obj.getParentGeoFeatureGroup()
        here = body.getGlobalPlacement() if body is not None else App.Placement()
        return here.inverse().multiply(source.getGlobalPlacement())
    except Exception as _fw_err:
        _fw_log("patterns.py:_placed", _fw_err)
        return source.Placement


def _sketch_points(sketch, placement):
    return [point for _id, point in _sketch_marks(sketch, placement)]


def _sketch_marks(sketch, placement):
    """[(the sketch's own number of the point or circle, point)]"""
    marks = []
    for index, geometry in enumerate(sketch.Geometry):
        if isinstance(geometry, Part.Point) and not sketch.getConstruction(index):
            marks.append((sketch.getGeometryId(index), placement.multVec(V(geometry.X, geometry.Y, geometry.Z))))
        elif isinstance(geometry, (Part.Circle, Part.ArcOfCircle)) and not sketch.getConstruction(index):
            marks.append((sketch.getGeometryId(index), placement.multVec(geometry.Center)))
    return marks


def _picked_point(obj, field):
    """The point a vertex (or a sketch point, or a round edge's centre) pick stands for, or None."""
    for _o, shape in sf.elements(obj, field):
        if shape.ShapeType == "Vertex":
            return shape.Point
        if shape.ShapeType == "Edge" and hasattr(shape.Curve, "Center"):
            return V(shape.Curve.Center)
        if shape.ShapeType in ("Edge", "Wire") and shape.Vertexes:
            return shape.Vertexes[0].Point
    return None             # a whole feature is no point (a reference point is a vertex: tdpref-fix01)


def _reference(obj, seeds, fallback=None, base=None):
    """Reference point: the seed's centroid, or the point picked (Selected point)."""
    if getattr(obj, "ReferencePoint", "Centroid") in ("Selected point", "First sketch point"):
        point = _picked_point(obj, "RefPoint") if "RefPoint" in obj.PropertiesList else None
        if point is not None:
            return point
        if fallback is not None:
            return fallback
    return _center(seeds, obj, base) if base is not None else _center(seeds)


def _sketch_driven(obj, base):
    seeds = _seeds(obj, base)
    if _nothing(obj, base, seeds) or obj.Sketch is None:
        return None, None
    placement = _placed(obj, obj.Sketch)
    marks = _sketch_marks(obj.Sketch, placement)
    if not marks:
        raise RuntimeError("The sketch has no points")
    origin = _reference(obj, seeds, marks[0][1], base)
    # Copies move in the sketch plane only: the seed keeps its height above the sketch
    normal = placement.Rotation.multVec(V(0, 0, 1))
    moves = []
    for number, point in marks:
        shift = point - origin
        moves.append((number, App.Placement(shift - normal * shift.dot(normal), App.Rotation())))
    moves = [m for m in moves if m[1].Base.Length > 1e-7]       # the seed's own point
    return _finish(obj, base, seeds, Places([m for _number, m in moves], [number for number, _m in moves]))


def _ref_fields():
    return [Field("ReferencePoint", "radio", "Reference point", "Centroid", values=["Centroid", "Selected point"],
                  box="Reference point"),
            Field("RefPoint", "pick", "Reference vertex", what=("Vertex", "Edge", ""), optional=True,
                  shown=lambda o: getattr(o, "ReferencePoint", "") == "Selected point", box="Reference point")]


def _sketch_route(obj, active, holder, element):
    """The Reference sketch box takes sketches only. A feature or one of its faces clicked while it is active is
    a feature to pattern, as with Curve Driven Pattern. A plane, an axis or a 3D sketch is neither."""
    kind = getattr(holder, "TypeId", "")
    if active == "Sketch" and kind.startswith("PartDesign::") and not kind.startswith(sf._NOT_SEEDS):
        return "Features"
    return active


SKETCH_DRIVEN = sf.Spec(
    "SWStyle_SketchDrivenPattern", "Sketch Driven Pattern", "Sketch-Pattern",
    "Copies features to the points of a sketch.", "FEATURES_SKETCH_DRIVEN_PATTERN", "PartDesign_LinearPattern",
    [Field("Sketch", "pick", "Reference sketch", tip="A sketch with points (circle centers count too)",
           what="Feature", box="Selections")] + _ref_fields() + _what_fields() + [_skip_field()]
    + scope_fields() + _option_fields(),
    settling(_sketch_driven), first_pick="Sketch")
SKETCH_DRIVEN.route = _sketch_route
SKETCH_DRIVEN.fields[0].kinds = ("Sketcher::",)


# --------------------------------------------------------------------------- Table Driven
def _table(text):
    points = []
    for line in text.replace(";", "\n").splitlines():
        parts = [p for p in line.replace(",", " ").replace("\t", " ").split() if p]
        if len(parts) < 2:
            continue
        try:
            values = [float(p) for p in parts[-3:] if p] if len(parts) > 3 else [float(p) for p in parts[:3]]
        except ValueError:
            continue
        points.append(V(values[0], values[1], values[2] if len(values) > 2 else 0.0))
    return points


_POINTS = ("PartDesign::Point", "App::Point", "Part::DatumPoint")
_CSYS = ("PartDesign::CoordinateSystem", "App::LocalCoordinateSystem", "Part::LocalCoordinateSystem", "App::Origin")


def _is_csys(o):
    return getattr(o, "TypeId", "") in _CSYS


def _select_point_option(obj):
    """Reference point: Selected point, on the page too (the page writes its options back after a pick)."""
    obj.ReferencePoint = "Selected point"
    try:
        from PySide import QtWidgets
        for b in QtWidgets.QApplication.allWidgets():
            if b.objectName() == "SWStyle_ReferencePoint_Selectedpoint" and b.isVisible():
                b.blockSignals(True)
                b.setChecked(True)
                b.blockSignals(False)
    except Exception as _fw_err:
        _fw_log("patterns.py:tdpref", _fw_err)


def _table_route(obj, active, holder, element):
    """SolidWorks' Table Driven Pattern picks (tdpref-fix01): a reference point is a point (Reference
    point: Selected point), never the coordinate system; the Coordinate system box takes coordinate
    systems only (a feature clicked then is a feature to pattern)."""
    if element == "" and getattr(holder, "TypeId", "") in _POINTS:
        if getattr(obj, "ReferencePoint", "") != "Selected point":
            _select_point_option(obj)
        return "RefPoint"
    if element == "" and _is_csys(holder):
        return "CoordinateSystem"
    if active == "CoordinateSystem":
        if element.startswith("Vertex") and getattr(obj, "ReferencePoint", "") == "Selected point":
            return "RefPoint"
        return "Features" if element == "" else "Faces"
    if active == "RefPoint" and element == "":
        return "Features"
    return active


def _table_driven(obj, base):
    seeds = _seeds(obj, base)
    points = _table(obj.Points)
    if _nothing(obj, base, seeds):
        return None, None
    # the table's X Y are in the coordinate system picked (else the part's own)
    csys = getattr(obj, "CoordinateSystem", None)
    pl = App.Placement()
    if csys is not None and not _is_csys(csys):
        csys = None                 # only a coordinate system frames the table (tdpref-fix01)
    if csys is not None:
        pl = _placed(obj, csys)
    # Point 0 is the reference point (the seed's centroid or the point picked), as SolidWorks
    # fills it in; the other points are where its copies go
    ref = pl.inverse().multVec(_reference(obj, seeds, base=base))
    lines = [l for l in obj.Points.replace(";", "\n").splitlines() if l.strip()]
    first = "%g %g" % (round(ref.x, 6), round(ref.y, 6))
    if lines and lines[0].strip() != first:
        obj.Points = "\n".join([first] + lines[1:])
        points = _table(obj.Points)
    if len(points) < 2:
        return None, None       # pkg465: point 0 is filled in as soon as the seed is picked (SolidWorks)
    # Row 0 shows the reference point with six digits. The copies are measured from the point itself.
    start = pl.multVec(V(ref.x, ref.y, points[0].z))
    moves = [App.Placement(pl.multVec(p) - start, App.Rotation()) for p in points[1:]]
    numbers = copynames.numbers(obj, [tuple(p) for p in points[1:]])
    return _finish(obj, base, seeds, Places(moves, numbers) if numbers else moves)


_APART = re.compile(r"""(?<=[\d.,])[ \t]+(?=(?:[µμu]?m|mm|cm|in|ft|mil|thou|["'])(?:[\s,]|$))""")      # 2.5 in: one value


_COMMA = re.compile(r"""[-+]?(?:\d+|\d*,\d+)(?:[µμu]?m|mm|cm|in|ft|mil|thou|["'])?""")


def _lines(text):
    """The values of each line of a pattern table file. "1,5 2,5", "40 1,5" and "3 1,5 mm 2 mm" have decimal commas: values
    with blanks between them, none with more than one comma inside. A file with such a line has them everywhere. Else a comma stands
    between values ("1,2", "1.5, 2.5", "0,1,2")."""
    lines = [_APART.sub("", line).split() for line in text.replace(";", "\n").splitlines()]

    def decimal(parts):
        return len(parts) > 1 and any("," in p for p in parts) and all(_COMMA.fullmatch(p) for p in parts)
    if any(decimal(parts) for parts in lines):
        return [[p.replace(",", ".") if _COMMA.fullmatch(p) else p for p in parts] for parts in lines]
    return [" ".join(parts).replace(",", " ").split() for parts in lines]


def file_points(text, unit=("mm", 1.0), unread=None):
    """The points of a pattern table file, in mm. Save as writes "index X Y" rows (the point number
    first, as the PM's table shows it); a file whose first column counts 0, 1, 2... is read that
    way, any other as X Y (or X Y Z) rows. unit: the part's, for numbers without one. An index file
    without units has millimeters (Save as wrote none in FreeWorks 0.5.5 and before). unread: a list that
    gets the lines that begin with a number and are no point."""
    from . import pmlength
    rows = []
    for line, parts in zip(text.replace(";", "\n").splitlines(), _lines(text)):
        if len(parts) >= 2 and all(pmlength.parse(p, *unit) is not None for p in parts):
            rows.append(parts[-3:])
        elif unread is not None and re.match(r"\s*[-+]?[.,]?\d", line):
            unread.append(line.strip())
    size = unit[1]
    if rows and all(len(row) == 3 and pmlength.parse(row[0], "", 1.0) == i for i, row in enumerate(rows)):
        rows, size = [row[1:] for row in rows], 1.0
    return [V(*[pmlength.parse(p, unit[0], size) for p in (row + ["0"])[:3]]) for row in rows]


def _read_table(obj):
    from PySide import QtWidgets
    path, _f = QtWidgets.QFileDialog.getOpenFileName(None, "Read a pattern table", "",
                                                     "Pattern tables (*.sldptab *.txt *.csv);;All files (*)")
    if not path:
        return
    from . import pmlength
    unread = []
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        rows = file_points(handle.read(), pmlength.unit(obj.Document), unread)
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if not rows:
        raise RuntimeError("%s has no points (X and Y on each line)" % name)
    obj.Points = "\n".join("%.10g %.10g" % (p.x, p.y) for p in rows)
    obj.Document.recompute()
    if unread:
        raise RuntimeError("%s of %s left out, no X and Y: %s" % (
            "1 line" if len(unread) == 1 else "%d lines" % len(unread), name, "; ".join(unread[:3])))


def _save_table(obj):
    from PySide import QtWidgets
    path, _f = QtWidgets.QFileDialog.getSaveFileName(None, "Save the pattern table", "pattern.sldptab",
                                                     "Pattern tables (*.sldptab *.txt);;All files (*)")
    if not path:
        return
    from . import pmlength
    sym, size = pmlength.unit(obj.Document)
    sym = "" if size == 1.0 else sym
    with open(path, "w", encoding="utf-8") as handle:
        for i, p in enumerate(_table(obj.Points)):
            handle.write("%d\t%.10g%s\t%.10g%s\n" % (i, p.x / size, sym, p.y / size, sym))


TABLE_DRIVEN = sf.Spec(
    "SWStyle_TableDrivenPattern", "Table Driven Pattern", "Table-Pattern",
    "Copies features to X-Y coordinates from a table.", "FEATURES_TABLE_DRIVEN_PATTERN", "PartDesign_LinearPattern",
    [Field("ReadFile", "button", "Read a file...", action=_read_table, box="Read a file from"),
     Field("SaveFile", "button", "Save as...", action=_save_table, box="Read a file from"),
     Field("CoordinateSystem", "pick", "Coordinate system", what="Feature", optional=True, box="Coordinate system"),
     Field("ReferencePoint", "radio", "Reference point", "Centroid", values=["Centroid", "Selected point"],
           box="Reference point"),
     Field("RefPoint", "pick", "Reference vertex", what=("Vertex", "Edge", ""), optional=True,
           shown=lambda o: getattr(o, "ReferencePoint", "") == "Selected point", box="Reference point"),
     *_what_fields(),
     Field("Points", "text", "Points (X Y per line; point 0 is the seed)", "0 0\n20 0\n20 20",
           tip="One point per line: X Y (or X Y Z), in the coordinate system"),
     Field("RowNumbers", "info", "", "", shown=lambda o: False),
     _skip_field()] + scope_fields() + _option_fields(),
    settling(_table_driven))


TABLE_DRIVEN.route = _table_route
next(f for f in TABLE_DRIVEN.fields if f.name == "CoordinateSystem").kinds = _CSYS
for _f in TABLE_DRIVEN.fields:
    if _f.name == "Points":
        _f.grid = ("X", "Y")         # pkg465: SolidWorks' Point | X | Y table
        _f.default = "0 0"           # a new table holds point 0 only; type the points in the empty row
# pkg453: OK needs something to pattern (it made an empty Table-Pattern before)
TABLE_DRIVEN.need = lambda o: None if any(getattr(o, f, None) for f in ("Features", "Faces", "Bodies")) \
    else "Select the features, faces or bodies to pattern."


# --------------------------------------------------------------------------- Curve Driven
def _curve(obj, field="Curve"):
    picked = sf.elements(obj, field)
    edges = []
    for source, shape in picked:
        if source.TypeId in sf._LINES + sf._PLANES:
            raise RuntimeError("%s has no ends to follow. Select an edge, a curve or a sketch" % source.Label)
        edges += [shape] if shape.ShapeType == "Edge" else shape.Edges
    if not edges:
        return None
    return Part.Wire(Part.__sortEdges__(edges)) if len(edges) > 1 else Part.Wire(edges)


def _frame(t, n):
    """A rotation whose X is the curve's tangent and Z the face normal (or any square to the tangent)."""
    t = V(t).normalize()
    if n is None or abs(V(n).normalize().dot(t)) > 0.999:
        n = V(0, 0, 1) if abs(t.z) < 0.9 else V(1, 0, 0)
    n = V(n)
    z = (n - t * n.dot(t)).normalize()
    y = z.cross(t)
    m = App.Matrix(t.x, y.x, z.x, 0, t.y, y.y, z.y, 0, t.z, y.z, z.z, 0, 0, 0, 0, 1)
    return App.Rotation(m)


def along(wire):
    """(length, at) of a path of one or more edges: at(s) is the point and the tangent at the length s. Several edges are
    taken as one curve. FreeCAD's approximate() stops part-way, without an error, where 200 pieces are too few for the
    path (a helix of 8 turns): such a path is walked edge by edge."""
    edges, whole = wire.Edges, wire.Length
    if len(edges) > 1:
        edge = Part.Edge(wire.approximate(1e-4, 1e-4, 200, 3))
        edges = [edge] if abs(edge.Length - whole) <= 1e-5 * whole + 1e-3 else wire.OrderedEdges
    starts, total = [], 0.0
    for edge in edges:
        starts.append(total)
        total += edge.Length

    def at(s):
        i = max(bisect.bisect_right(starts, s) - 1, 0)
        edge, run = edges[i], s - starts[i]
        length = edge.Length
        back = len(edges) > 1 and edge.Orientation == "Reversed"
        if back:
            run = length - run
        try:
            # the last instance sits on the curve's end: OCC can refuse the full length itself
            u = edge.getParameterByLength(min(max(run, 0.0), length * (1 - 1e-9)))
        except Exception:
            u = edge.FirstParameter if run < length / 2 else edge.LastParameter
        tangent = V(edge.tangentAt(u))
        return V(edge.valueAt(u)), -tangent if back else tangent

    return total, at


def _stations(obj, wire, count, equal, spacing, reverse):
    """(point, tangent) of each instance along the curve."""
    length = wire.Length
    closed = wire.isClosed()
    if equal:
        step = length / count if closed else (length / (count - 1) if count > 1 else 0)
    else:
        step = spacing
    _total, at = along(wire)
    out = []
    for index in range(count):
        distance = index * step
        if distance > length + 1e-6:
            break
        distance = min(distance, length)
        point, tangent = at(length - distance if reverse else distance)
        out.append((point, -tangent if reverse else tangent))
    return out


_MOST = 5000        # more take FreeCAD minutes to hours, with no way to stop it: a number typed wrong


def _curve_driven(obj, base):
    seeds = _seeds(obj, base)
    wire = _curve(obj)
    if _nothing(obj, base, seeds) or wire is None:
        return None, None
    normal_face = [s for _o, s in sf.elements(obj, "FaceNormal")] if "FaceNormal" in obj.PropertiesList else []

    def normal_at(p):
        if not normal_face:
            return None
        f = normal_face[0].Faces[0]
        u, v = f.Surface.parameter(p)
        return V(f.normalAt(u, v))

    stations = _stations(obj, wire, min(max(int(obj.Count), 1), _MOST + 1), obj.EqualSpacing, float(obj.Spacing), obj.Reverse)
    (s0, t0) = stations[0]
    seed_c = _center(seeds, obj, base)
    f0 = _frame(t0, normal_at(s0))
    tangent = getattr(obj, "Alignment", "Tangent to curve") in ("Tangent to curve", "Align to curve")
    transform = getattr(obj, "CurveMethod", "Transform curve") == "Transform curve"
    skips = parse_skip(getattr(obj, "Skip", "") or "")
    first = []
    for i, (p, t) in enumerate(stations):
        turn = _frame(t, normal_at(p)).multiply(f0.inverted())
        if transform:
            # Transform curve: the seed keeps its X/Y offset from the curve's start at every instance
            spot = p + (seed_c - s0)
        else:
            # Offset curve: the seed keeps its distance from the curve, the offset turning with it
            spot = p + turn.multVec(seed_c - s0)
        rot = turn if tangent else App.Rotation()
        first.append((i, App.Placement(spot, rot).multiply(App.Placement(-seed_c, App.Rotation()))))
    wire2 = _curve(obj, "Curve2") if getattr(obj, "UseDirection2", False) else None
    seconds = [(0, App.Placement())]
    if wire2 is not None:
        st2 = _stations(obj, wire2, min(max(int(obj.Count2), 1), _MOST + 1), obj.EqualSpacing2, float(obj.Spacing2), obj.Reverse2)
        seconds = [(j, App.Placement(p - st2[0][0], App.Rotation())) for j, (p, _t) in enumerate(st2)]
    if len(stations) * len(seconds) > _MOST:
        raise RuntimeError("Curve Driven Pattern makes up to %d instances. Set a smaller number of instances" % _MOST)
    placements, keys, sites = [], [], []
    for j, second in seconds:
        for i, placement in first:
            if j > 0 and i > 0 and getattr(obj, "SeedOnly", False):
                continue
            if i or j:
                sites.append(((i + 1, j + 1), second.multiply(placement)))
            if (i + 1, j + 1) in skips:
                continue
            placements.append(second.multiply(placement))
            keys.append((i + 1, j + 1))
    _record(obj, seeds, base, sites)
    return _finish(obj, base, seeds, Places(placements, keys), skip=False)      # (i,j) skips are done above


def whole_curve(*names):
    """Spec.take of the path boxes: a click on one turn of a helix, or on any edge of a projected or composite curve,
    takes the whole curve, which is one entity in SolidWorks (as the path of a Sweep does)."""
    def take(_obj, name, holder, element):
        from . import refgeom2
        whole = name in names and element.startswith("Edge") and refgeom2.one_curve(holder)
        return ("" if whole else element), False
    return take


def _dir2(name):
    return lambda o: getattr(o, "UseDirection2", False)


CURVE_DRIVEN = sf.Spec(
    "SWStyle_CurveDrivenPattern", "Curve Driven Pattern", "Curve-Pattern",
    "Copies features along a curve.", "FEATURES_CURVE_DRIVEN_PATTERN", "PartDesign_LinearPattern",
    [Field("Curve", "pick", "Pattern Direction", tip="The curve the pattern follows. Edges or a sketch to follow", what=("Edge", ""),
           many=True, box="Direction 1"),
     Field("Reverse", "bool", "Reverse direction", False, box="Direction 1"),
     Field("Count", "int", "Number of instances", 4, low=1, box="Direction 1"),
     Field("EqualSpacing", "bool", "Equal spacing", True, box="Direction 1"),
     Field("Spacing", "length", "Spacing", 10.0, shown=lambda o: not o.EqualSpacing, box="Direction 1"),
     Field("CurveMethod", "radio", "Curve method", "Transform curve", values=["Transform curve", "Offset curve"],
           box="Direction 1"),
     Field("Alignment", "radio", "Alignment method", "Tangent to curve", values=["Tangent to curve", "Align to source"],
           box="Direction 1"),
     Field("FaceNormal", "pick", "Face normal (3D curves)", what=("Face",), optional=True, box="Direction 1"),
     Field("UseDirection2", "bool", "Direction 2", False, box="Direction 2"),
     Field("Curve2", "pick", "Pattern Direction", what=("Edge", ""), many=True, optional=True,
           shown=_dir2("Curve2"), box="Direction 2", tip="The curve the pattern follows"),
     Field("Reverse2", "bool", "Reverse direction", False, shown=_dir2("Reverse2"), box="Direction 2"),
     Field("Count2", "int", "Number of instances", 2, low=1, shown=_dir2("Count2"), box="Direction 2"),
     Field("EqualSpacing2", "bool", "Equal spacing", True, shown=_dir2("EqualSpacing2"), box="Direction 2"),
     Field("Spacing2", "length", "Spacing", 10.0, shown=lambda o: _dir2("")(o) and not o.EqualSpacing2, box="Direction 2"),
     Field("SeedOnly", "bool", "Pattern seed only", False, shown=_dir2("SeedOnly"), box="Direction 2"),
     *_what_fields(),
     Field("Skip", "skip", "Instances to Skip", "", tip="Click the pink dots in the graphics area to skip instances",
           box="Instances to Skip")]
    + scope_fields() + _option_fields(vary=True),
    settling(_curve_driven), first_pick="Curve")
CURVE_DRIVEN.skip_pairs = True
CURVE_DRIVEN.take = whole_curve("Curve", "Curve2")


# --------------------------------------------------------------------------- Fill Pattern
FILL_LAYOUTS = ["Perforation", "Circular", "Square", "Polygon"]
SEED_SHAPES = ["Circle", "Square", "Diamond", "Polygon"]


def _loops(obj, origin, along, across, reach):
    """The instance points of the Circular, Square and Polygon layouts: loops round the seed, each
    LoopSpacing further out, the instances on a loop spaced by Spacing (Target spacing) or so many a
    loop (Instances per loop)."""
    loop = float(obj.LoopSpacing)
    if loop <= 0:
        raise RuntimeError("Loop spacing must be more than 0")
    sides = {"Circular": 0, "Square": 4}.get(obj.Layout, max(3, int(obj.Sides)))
    per = obj.SpacingMode == "Instances per loop"
    points = [origin]
    k = 1
    while k * loop <= reach:
        r = k * loop
        if sides == 0:
            n = max(int(obj.PerLoop), 1) if per else max(int(round(2 * math.pi * r / float(obj.Spacing))), 1)
            for i in range(n):
                a = 2 * math.pi * i / n
                points.append(origin + along * (r * math.cos(a)) + across * (r * math.sin(a)))
        else:
            corner = r / math.cos(math.pi / sides) if sides != 4 else r * math.sqrt(2)
            verts = [origin + along * (corner * math.cos(2 * math.pi * i / sides + (math.pi / 4 if sides == 4 else 0)))
                     + across * (corner * math.sin(2 * math.pi * i / sides + (math.pi / 4 if sides == 4 else 0)))
                     for i in range(sides)]
            for i in range(sides):
                a, b = verts[i], verts[(i + 1) % sides]
                side = (b - a).Length
                n = max(int(obj.PerLoop), 1) if per else max(int(round(side / float(obj.Spacing))), 1)
                for m in range(n):
                    points.append(a + (b - a) * (m / n))
        k += 1
    return points


def _seed_sizes(obj):
    """The sizes of a seed cut that belong together. SeedSize holds the size: a circle's diameter, a square's
    side, a diamond's diagonal, twice a polygon's inner radius. The other boxes follow it (one with an
    equation of its own leads)."""
    names = getattr(obj, "PropertiesList", ())
    if "SeedOuter" not in names:
        return
    turn = math.cos(math.pi / max(3, int(obj.SeedSides)))
    factors = {"SeedSide": math.sqrt(2), "SeedInner": 2.0, "SeedOuter": 2.0 * turn}
    used = {"Diamond": ("SeedSide",), "Polygon": ("SeedInner", "SeedOuter")}.get(obj.SeedShape, ())
    leads = {path.lstrip(".") for path, _e in obj.ExpressionEngine or []}
    for name in used:
        if name in leads:
            obj.SeedSize = float(getattr(obj, name)) * factors[name]
            break
    size = float(obj.SeedSize)
    for name, factor in factors.items():
        if name not in leads and abs(float(getattr(obj, name)) - size / factor) > 1e-9:
            setattr(obj, name, size / factor)


def _seed_cut(obj, base, region, centre, along, across, normal, into=None):
    """Create seed cut: a Circle, Square, Diamond or Polygon of the set size at the seed position, from the
    fill boundary into the part (into), or both ways as parts from before Flip Shape Direction have it."""
    size = float(obj.SeedSize)
    if size <= 0:
        raise RuntimeError("The seed cut size must be more than 0")
    turn = App.Rotation(normal, float(obj.SeedRotation))
    a, c = turn.multVec(along), turn.multVec(across)
    if obj.SeedShape == "Circle":
        wire = Part.Wire(Part.makeCircle(size / 2, centre, normal))
    else:
        n = {"Square": 4, "Diamond": 4}.get(obj.SeedShape, max(3, int(obj.SeedSides)))
        start = math.pi / 4 if obj.SeedShape == "Square" else 0.0
        r = size / 2 / math.cos(math.pi / n) if obj.SeedShape != "Diamond" else size / 2
        pts = [centre + a * (r * math.cos(start + 2 * math.pi * i / n)) + c * (r * math.sin(start + 2 * math.pi * i / n))
               for i in range(n)]
        wire = Part.makePolygon(pts + pts[:1])
    tool = Part.Face(wire)
    if into is None:
        depth = region.BoundBox.DiagonalLength + 1e3
        tool.translate(normal * (-depth / 2))
        return tool.extrude(normal * depth)
    return tool.extrude(into * _deep(base, centre))


def _deep(base, point):
    """Through the whole part from point, whichever way."""
    box = base.BoundBox
    return max(box.getPoint(i).distanceToPoint(point) for i in range(8)) + 10.0


def _into(obj, base, normal, outward, seed_at):
    """The way a seed cut goes: into the part from a picked face. A sketch or edges have no outside: against
    the sketch, or the other way when there is nothing of the part on that side. Flip Shape Direction turns it."""
    way = (outward if outward is not None else normal) * -1.0
    if outward is None and base is not None and not base.isNull():
        def some(d):
            return seed_at(d).common(base).Volume > 1e-9
        if not some(way) and some(way * -1.0):
            way = way * -1.0
    return way * -1.0 if getattr(obj, "SeedFlip", False) else way


_CLOSED = "The fill boundary is not closed. Select a closed sketch, or all the edges of a closed outline."


def _is_sketch(obj):
    try:
        return obj.isDerivedFrom("Part::Part2DObject") or obj.isDerivedFrom("Sketcher::SketchObject")
    except Exception:
        return False


def _closed_region(edges):
    """[faces] inside the closed outlines the edges make (an outline inside another is a hole)."""
    runs = Part.sortEdges(edges)
    wires = [Part.Wire(run) for run in runs]
    if not wires or not all(w.isClosed() for w in wires):
        raise RuntimeError(_CLOSED)
    if Part.makeCompound(edges).findPlane() is None:
        raise RuntimeError("The fill boundary must be flat")
    return Part.makeFace(Part.makeCompound(wires), "Part::FaceMakerBullseye").Faces


def _region(obj):
    """(shape to fill, normal, outward or None) of the Fill Boundary: a flat face, faces in one plane, closed
    sketches and closed runs of edges, joined into one region. outward: away from the material of a picked face."""
    picked = sf.elements(obj, "Boundary")
    if len(picked) == 1 and picked[0][1].ShapeType == "Face" and picked[0][0].TypeId not in sf._PLANES:
        face = picked[0][1]
        if not isinstance(face.Surface, Part.Plane):
            raise RuntimeError("Fill Pattern needs a flat face")
        return face, face.Surface.Axis.normalize(), _outward(face)
    faces, loose, outward, normal = [], [], None, None
    for source, shape in picked:
        if source.TypeId in sf._PLANES + sf._LINES:
            raise RuntimeError("%s has no boundary. Select a face or a closed sketch" % source.Label)
        if shape.ShapeType == "Face":
            if not isinstance(shape.Surface, Part.Plane):
                raise RuntimeError("Fill Pattern needs a flat face")
            faces.append(shape)
            if outward is None:
                normal, outward = shape.Surface.Axis.normalize(), _outward(shape)
        elif shape.ShapeType == "Edge":
            loose.append(shape)
        elif shape.Edges:
            faces += _closed_region(shape.Edges)
            if normal is None and _is_sketch(source):
                normal = shape.Placement.Rotation.multVec(V(0, 0, 1)).normalize()
        else:
            raise RuntimeError(_CLOSED)
    if loose:
        faces += _closed_region(loose)
    first = faces[0]
    if normal is None:
        normal = first.Surface.Axis.normalize()
    for face in faces[1:]:
        if (abs(abs(face.Surface.Axis.normalize().dot(normal)) - 1.0) > 1e-9
                or abs((face.Surface.Position - first.Surface.Position).dot(normal)) > 1e-5):
            raise RuntimeError("The faces and sketches of the fill boundary must lie in one plane")
    region = first if len(faces) == 1 else tidy(first.multiFuse(faces[1:]))
    return region, normal, outward


def _outward(face):
    u0, u1, v0, v1 = face.ParameterRange
    return V(face.normalAt((u0 + u1) / 2, (v0 + v1) / 2)).normalize()
def _fill_direction(obj, region, normal, older):
    """The unit pattern direction in the boundary's plane: the picked edge or axis, else the longest straight
    edge of the boundary."""
    along = V(0, 0, 0)
    for source, subs in (getattr(obj, "Direction", None) or [])[:1]:
        sub = subs if isinstance(subs, str) else (subs[0] if subs else "")
        if _origin_line(source, sub):
            along = _line_dir(source)
        else:
            edge = sf.elements(obj, "Direction")[0][1]
            if edge.ShapeType == "Edge":
                along = edge.Vertexes[-1].Point - edge.Vertexes[0].Point
        break
    else:
        if older:
            first = region.Edges[0]
            along = (first.Vertexes[-1].Point - first.Vertexes[0].Point) if len(first.Vertexes) > 1 else V(1, 0, 0)
        else:
            straight = [e.Vertexes[-1].Point - e.Vertexes[0].Point for e in region.Edges
                        if isinstance(e.Curve, (Part.Line, Part.LineSegment))]
            if straight:
                # equal sides: the one along X, then Y, always the same way round
                along = max(straight, key=lambda d: (round(d.Length, 6), round(abs(d.x), 6), round(abs(d.y), 6)))
                if (round(along.x, 6), round(along.y, 6), round(along.z, 6)) < (0.0, 0.0, 0.0):
                    along = along * -1.0
    if along.Length < 1e-9 or abs(V(along).normalize().dot(normal)) > 0.99:
        along = V(1, 0, 0) if abs(normal.x) < 0.9 else V(0, 1, 0)
    return (along - normal * along.dot(normal)).normalize()


def _fill_place(obj, base, seeds):
    """(region, normal, outward, along, across, origin, picked seed point) the layout is made with."""
    make_seed = getattr(obj, "Seed", "Selected features") == "Create seed cut"
    region, normal, outward = _region(obj)
    along = _fill_direction(obj, region, normal, int(getattr(obj, "FillRules", 1)) < 2)
    across = normal.cross(along).normalize()
    at = None
    if make_seed:
        at = _picked_point(obj, "SeedPoint") if "SeedPoint" in obj.PropertiesList else None
        area = sum(f.Area for f in region.Faces)
        origin = at if at is not None else sum((f.CenterOfMass * (f.Area / area) for f in region.Faces), V(0, 0, 0))
    else:
        origin = _center(seeds, obj, base)
    origin = origin - normal * (origin - region.Faces[0].Surface.Position).dot(normal)
    return region, normal, outward, along, across, origin, at


def fill_sizes(obj):
    """{size: way} of a Fill Pattern for the view: way(0) to way(1) is what the size measures, on the filled face. Spacing:
    the seed and the next one in its row, or two on the first loop; LoopSpacing: the seed and that loop; Angle: the turn."""
    base = obj.BaseFeature.Shape if obj.BaseFeature is not None else Part.Shape()
    seeds = [] if getattr(obj, "Seed", "Selected features") == "Create seed cut" else _seeds(obj, base)
    region, normal, _outward, along, across, origin, _at = _fill_place(obj, base, seeds)
    if obj.Layout == "Perforation":
        row = along * float(obj.Spacing)
        if not any(f.isInside(origin + row, 1e-6, True) for f in region.Faces):
            row = row * -1.0
        return {"Spacing": lambda t: origin + row * t,
                "Angle": lambda t: origin + App.Rotation(normal, float(obj.Angle) * t).multVec(row)}
    loop = float(obj.LoopSpacing)
    turn = 0.0 if obj.Layout in ("Circular", "Square") else math.pi / max(3, int(obj.Sides))    # to the middle of a side
    out = {"LoopSpacing": lambda t: origin + (along * math.cos(turn) + across * math.sin(turn)) * (loop * t)}
    ring = _loops(obj, origin, along, across, loop * 1.5)[1:]
    if len(ring) > 1:
        out["Spacing"] = lambda t: ring[0] + (ring[1] - ring[0]) * t
    return out


def _fill(obj, base):
    make_seed = getattr(obj, "Seed", "Selected features") == "Create seed cut"
    older = int(getattr(obj, "FillRules", 1)) < 2
    if make_seed:
        _seed_sizes(obj)
    seeds = [] if make_seed else _seeds(obj, base)
    if not obj.Boundary or (_nothing(obj, base, seeds) and not make_seed):
        _count(obj, None)
        return None, None
    region, normal, outward, along, across, origin, at = _fill_place(obj, base, seeds)
    spacing = float(obj.Spacing)
    if spacing <= 0:
        raise RuntimeError("Spacing must be more than 0")
    # The center of a ring or of two faces lies beside them: the layout is centered on it, nothing is cut there
    seeded = not make_seed or older or at is not None or any(f.isInside(origin, 1e-6, True) for f in region.Faces)
    margin = float(obj.Margin)
    box = region.BoundBox
    reach = box.DiagonalLength
    if not older:       # a seed beside the boundary: as far as the boundary's far corner
        reach = max([reach] + [box.getPoint(i).distanceToPoint(origin) for i in range(8)]) + max(-margin, 0.0)
    box.enlarge(max(-margin, 0.0) + 1e-3)
    if obj.Layout == "Perforation":
        # rows Spacing apart along the pattern direction, each row turned by the stagger angle
        stagger = math.radians(float(obj.Angle) or 60.0)
        cell = spacing * spacing * max(math.sin(stagger), 0.1)
    elif obj.SpacingMode == "Instances per loop":
        cell = reach * max(float(obj.LoopSpacing), 1e-6) / max(int(obj.PerLoop), 1)
    else:
        cell = spacing * max(float(obj.LoopSpacing), 1e-6)
    if region.Area / cell > (_MOST if not older else 4 * _MOST):
        raise RuntimeError("This would make about %d instances. Fill Pattern makes up to %d. Set a larger spacing"
                           % (region.Area / cell, _MOST))
    if obj.Layout == "Perforation":
        row = along * math.cos(stagger) + across * math.sin(stagger)
        steps = int(reach / (spacing * max(math.sin(stagger), 0.1))) + 2
        points = [origin + along * (i * spacing) + row * (j * spacing)
                  for i in range(-2 * steps, 2 * steps + 1) for j in range(-steps, steps + 1)]
    else:
        points = _loops(obj, origin, along, across, reach)
    kept, slack = [], 0.0 if older else 1e-6      # an instance exactly the margin away stays
    for point in points:
        if not box.isInside(point):
            continue
        inside = any(face.isInside(point, 1e-6, True) for face in region.Faces)
        if not inside and (margin >= 0 or region.distToShape(Part.Vertex(point))[0] > -margin + 1e-6):
            continue        # a margin less than 0 lets instances sit that far past the boundary
        if margin > 0 and any(w.distToShape(Part.Vertex(point))[0] < margin - slack for w in region.Wires):
            continue
        kept.append(point)
    # equally far ones stay in the order they were made, so a skipped one stays the same one when the part moves
    kept.sort(key=lambda p: (p - origin).Length if older else round((p - origin).Length, 5))
    moves = [m for m in (App.Placement(p - origin, App.Rotation()) for p in kept) if m.Base.Length > 1e-6]
    # a copy's own number is its place in the layout: another margin or boundary changes which places are filled
    moves = Places(moves, [(round(m.Base.dot(along), 4) + 0.0, round(m.Base.dot(across), 4) + 0.0) for m in moves])
    gone = {i for i, _j in parse_skip(getattr(obj, "Skip", "") or "")}
    left = [m for k, m in enumerate(moves, start=2) if k not in gone]
    _count(obj, len(left) + (1 if seeded else 0))
    if make_seed:
        if not seeded and not left:
            raise RuntimeError("No instance fits in the boundary. Set a smaller margin or spacing")
        first = origin if seeded else origin + left[0].Base     # where to look which way the part is

        def seed_at(way, centre=first):
            return _seed_cut(obj, base, region, centre, along, across, normal, way)
        way = None if older else _into(obj, base, normal, outward, seed_at)
        seeds = [(seed_at(way, origin), True)]
        _record(obj, seeds, base, [((k, 1), m) for k, m in enumerate(moves, start=2)], centre=origin)
        cuts = []
        here = [pair for k, pair in enumerate(copynames.keyed(moves), start=2) if k not in gone]
        for key, m in ([(1, App.Placement())] if seeded else []) + here:
            copy = named(seeds[0][0].copy(), obj, key)
            copy.Placement = m.multiply(copy.Placement)
            cuts.append(copy)
        return _combine(base, [], cuts, obj)
    return _finish(obj, base, seeds, moves)


def _count(obj, n):
    """Instance count on the page: the seed and its copies, without the skipped ones."""
    text = "" if n is None else str(n)
    if getattr(obj, "InstanceCount", text) != text:
        obj.InstanceCount = text


def _layout(*kinds):
    return lambda o: getattr(o, "Layout", "") in kinds


def _seeding(on):
    return lambda o: (getattr(o, "Seed", "") == "Create seed cut") == on


def _shape(*kinds):
    return lambda o: _seeding(True)(o) and getattr(o, "SeedShape", "") in kinds


FILL = sf.Spec(
    "SWStyle_FillPattern", "Fill Pattern", "Fill-Pattern",
    "Fills a flat face with copies of the features.", "FEATURES_FILL_PATTERN", "PartDesign_LinearPattern",
    [Field("Boundary", "pick", "Fill boundary", what=("Face", "Edge", ""), many=True, box="Fill Boundary",
           tip="A flat face, faces in one plane, a closed sketch or the edges of a closed outline"),
     Field("Layout", "radio", "Pattern layout", "Square", values=FILL_LAYOUTS, box="Pattern Layout"),
     Field("Spacing", "length", "Instance spacing", 10.0, box="Pattern Layout",
           shown=lambda o: o.Layout == "Perforation" or o.SpacingMode == "Target spacing"),
     Field("Angle", "angle", "Stagger angle", 60.0, shown=_layout("Perforation"), box="Pattern Layout"),
     Field("LoopSpacing", "length", "Loop spacing", 10.0, shown=_layout("Circular", "Square", "Polygon"),
           box="Pattern Layout"),
     Field("Sides", "int", "Number of sides", 6, low=3, high=24, shown=_layout("Polygon"), box="Pattern Layout"),
     Field("SpacingMode", "radio", "Instances", "Target spacing", values=["Target spacing", "Instances per loop"],
           shown=_layout("Circular", "Square", "Polygon"), box="Pattern Layout"),
     Field("PerLoop", "int", "Instances per loop", 6, low=1,
           shown=lambda o: _layout("Circular", "Square", "Polygon")(o) and o.SpacingMode == "Instances per loop",
           box="Pattern Layout", tip="For a square or polygon layout: per side"),
     Field("Margin", "distance", "Margin", 2.0, box="Pattern Layout",
           tip="Least distance from the boundary to an instance. Less than 0 lets instances sit past the boundary"),
     Field("Direction", "pick", "Pattern direction", what=("Edge",), optional=True, box="Pattern Layout",
           tip="Empty: along the longest straight edge of the boundary"),
     Field("InstanceCount", "info", "Instance count", "", box="Pattern Layout",
           tip="The seed and its copies, without the skipped ones"),
     Field("Seed", "radio", "Features to Pattern", "Selected features", values=["Selected features", "Create seed cut"],
           box="Features to Pattern"),
     Field("SeedShape", "radio", "Seed cut", "Circle", values=SEED_SHAPES, shown=_seeding(True), box="Features to Pattern"),
     Field("SeedSides", "int", "Polygon sides", 6, low=3, high=24, shown=_shape("Polygon"), box="Features to Pattern"),
     # a diamond's side and a polygon's radii are other ways to give SeedSize (_seed_sizes)
     Field("SeedSide", "length", "Dimension", 4.0 / math.sqrt(2), shown=_shape("Diamond"), box="Features to Pattern",
           legacy=lambda o: float(getattr(o, "SeedSize", 4.0)) / math.sqrt(2)),
     Field("SeedSize", "length", "Diameter", 4.0, shown=_shape("Circle", "Square", "Diamond"), box="Features to Pattern"),
     Field("SeedOuter", "length", "Outer radius", 2.0 / math.cos(math.pi / 6), shown=_shape("Polygon"),
           box="Features to Pattern", legacy=lambda o: float(getattr(o, "SeedSize", 4.0)) / 2.0 / math.cos(math.pi / max(3, getattr(o, "SeedSides", 6)))),
     Field("SeedInner", "length", "Inner radius", 2.0, shown=_shape("Polygon"), box="Features to Pattern",
           legacy=lambda o: float(getattr(o, "SeedSize", 4.0)) / 2.0),
     Field("SeedRotation", "angle", "Rotation", 0.0, shown=_shape("Square", "Diamond", "Polygon"), box="Features to Pattern"),
     Field("SeedPoint", "pick", "Vertex or sketch point", what=("Vertex",), optional=True,
           shown=_seeding(True), box="Features to Pattern", tip="Where the seed cut sits. Empty: the center of the boundary"),
     Field("SeedFlip", "bool", "Flip shape direction", False, box="Features to Pattern", tip="Cut the other way from the boundary",
           shown=lambda o: _seeding(True)(o) and o.FillRules > 1),
     # 1: a Fill Pattern from before these options (a seed cut goes both ways, the first edge gives the direction)
     Field("FillRules", "int", "", 2, shown=lambda o: False, box="Features to Pattern", legacy=1),
     Field("Features", "pick", "Features to pattern", tip="Pick the seed features in the tree",
           what="Feature", many=True, optional=True, shown=_seeding(False), box="Features to Pattern"),
     Field("Faces", "pick", "Faces to Pattern", tip="The faces of a boss or a pocket", what=("Face",),
           many=True, optional=True, shown=_seeding(False), box="Features to Pattern"),
     Field("Bodies", "pick", "Solid/Surface Bodies to Pattern", tip="Pick a face of each body to copy",
           what=("Face", "Edge", "Vertex"), many=True, optional=True, shown=_seeding(False), box="Bodies"),
     _skip_field()] + scope_fields() + _option_fields(vary=True, shown=_seeding(False)),
    settling(_fill), first_pick="Boundary")


def _page_shown(page):
    from . import patternpreview
    patternpreview.refresh(page)
    tidy_groups(page)


def _page_closed(page):
    from . import patternpreview
    patternpreview.close(page)


for _spec in (SKETCH_DRIVEN, TABLE_DRIVEN, CURVE_DRIVEN, FILL):
    _spec.after_show, _spec.after_close = _page_shown, _page_closed
    _spec.skip_sites, _spec.skip_seed = skip_sites, skip_seed       # Instances to Skip: the pink dots


# --------------------------------------------------------------------------- Linear and Circular
# SolidWorks' Linear Pattern and Circular Pattern with what FreeCAD's own patterns cannot do:
# Instances to Skip, Pattern seed only, a second circular direction, Geometry pattern off (the
# feature is made again at every instance, so Up To Surface and Through All ends follow the
# part there) and Vary sketch. The page (patternpm) uses FreeCAD's pattern until one of these
# is wanted, then swaps in one of these features.
def _origin_line(obj, sub):
    """An axis of the origin (or a reference axis): an infinite line along the X of its placement,
    whose edge has no vertices to take a direction from."""
    return not sub and getattr(obj, "TypeId", "") in ("App::Line", "PartDesign::Line")


def _line_dir(obj):
    """An origin axis (App::Line) runs along the X of its placement; a reference axis
    (PartDesign::Line) along its Z, as its own shape does."""
    local = V(0, 0, 1) if obj.TypeId == "PartDesign::Line" else V(1, 0, 0)
    return obj.Placement.Rotation.multVec(local).normalize()


def _sketch_axis(obj, sub):
    """(point, unit direction) of a sketch's own axis, FreeCAD's first choice for a pattern or mirror; None for another
    pick. H_Axis, V_Axis, N_Axis, or AxisN for its Nth construction line (FreeCAD reads Axis0 back as Axis)."""
    if not obj.isDerivedFrom("Sketcher::SketchObject") or not re.fullmatch(r"[HVN]_Axis|Axis\d*", sub):
        return None
    start, way = V(), {"H": V(1, 0, 0), "V": V(0, 1, 0), "N": V(0, 0, 1)}.get(sub[0])
    if way is None:
        from . import contours
        line = contours._construction_axis(obj, "Axis" + (sub[4:] or "0"))
        if line is None:
            raise RuntimeError("The sketch has no construction line %s any more" % (int(sub[4:] or 0) + 1))
        start, way = line[0], line[1] - line[0]
    return obj.Placement.multVec(start), obj.Placement.Rotation.multVec(way).normalize()


def direction_of(obj, sub):
    """The unit direction a pick stands for: a straight edge or axis, else a flat face's normal."""
    from . import refplane
    if _origin_line(obj, sub):
        return _line_dir(obj)
    own = _sketch_axis(obj, sub)
    if own is not None:
        return own[1]
    shape = refplane.shape_of(obj, sub)
    if shape.ShapeType == "Face":
        if hasattr(shape.Surface, "Axis") and not isinstance(shape.Surface, Part.Plane):
            return V(shape.Surface.Axis).normalize()
        return V(shape.normalAt(0, 0)).normalize()
    if shape.ShapeType == "Edge":
        if hasattr(shape.Curve, "Axis") and not isinstance(shape.Curve, (Part.Line, Part.LineSegment)):
            return V(shape.Curve.Axis).normalize()
        d = shape.Vertexes[-1].Point - shape.Vertexes[0].Point
        if d.Length > 1e-9:
            return d.normalize()
    raise RuntimeError("Pick a straight edge, an axis or a flat face for the direction")


def axis_of(obj, sub):
    """(point, unit direction) of a pick: a straight edge or axis, a round edge, a round face."""
    from . import refplane
    if _origin_line(obj, sub):
        return V(obj.Placement.Base), _line_dir(obj)
    own = _sketch_axis(obj, sub)
    if own is not None:
        return own
    shape = refplane.shape_of(obj, sub)
    if shape.ShapeType == "Face" and hasattr(shape.Surface, "Axis") and not isinstance(shape.Surface, Part.Plane):
        return V(shape.Surface.Center), V(shape.Surface.Axis).normalize()
    if shape.ShapeType == "Edge":
        if isinstance(shape.Curve, (Part.Circle, Part.ArcOfCircle)):
            return V(shape.Curve.Center), V(shape.Curve.Axis).normalize()
        d = shape.Vertexes[-1].Point - shape.Vertexes[0].Point
        if d.Length > 1e-9:
            return V(shape.Vertexes[0].Point), d.normalize()
    raise RuntimeError("Pick an axis, a straight edge, a round edge or a round face for the axis")


def parse_skip(text):
    """Instances to Skip as SolidWorks lists them, "(2,1) (3,2)" (or "2,1; 3,2"), as a set of
    1-based (i, j); a single number is (i, 1)."""
    out = set()
    for part in text.replace("(", " ").replace(")", " ").replace(";", " ").split():
        nums = [n for n in part.split(",") if n.strip()]
        try:
            if len(nums) == 1:
                out.add((int(nums[0]), 1))
            elif len(nums) >= 2:
                out.add((int(nums[0]), int(nums[1])))
        except ValueError:
            continue
    return out


def replace_feature(body, old, wanted, spec=None, name="Pattern", fill=None):
    """Swaps a feature being edited for one of another type in the same place of the body (the
    native pattern becomes FreeWorks' own when Instances to Skip or Pattern seed only is asked on
    an accepted pattern, ChatGPT C13-03/04, and back again), keeping its label, the tip and what
    is built on it. fill(new) gives the new feature the old one's values; without it a FreeCAD
    pattern's are read here."""
    doc = old.Document
    label = old.Label
    was_tip = body.Tip is old
    new = doc.addObject(wanted, name)
    if spec is not None and wanted == spec.type:
        sf.Feature(new, spec)
        if new.ViewObject is not None:
            sf.View(new.ViewObject)
    body.insertObject(new, old, False)
    from . import refpattern, swaplinks
    refpattern.hand_over(old, new)
    if fill is not None:
        fill(new)
    elif spec is not None and wanted == spec.type and old.TypeId in STOCK_PATTERNS:
        try:
            _take_stock(old, new)
        except Exception as _fw_err:
            _fw_log("patterns.py:replace_feature", _fw_err)
    if getattr(old, "Suppressed", False) and hasattr(new, "Suppressed"):
        new.Suppressed = True
    if was_tip:
        body.Tip = new
    built = swaplinks.built_on(old)
    body.removeObject(old)      # the feature after it now stands on new
    swaplinks.hand_over(old, new, built)
    doc.removeObject(old.Name)
    new.Label = label
    if was_tip:
        body.Tip = new
    try:
        new.ViewObject.Visibility = True
    except Exception as _fw_err:
        _fw_log("patterns.py:745", _fw_err)
    return new


def keep_options(feature, geometry, propagate):
    """Geometry pattern and Propagate visual properties of a FreeCAD pattern or mirror. FreeCAD has no such
    fields, so Edit Feature showed the defaults again: a choice other than the default is kept on the feature."""
    for name, value, usual, tip in (
            ("GeometryPattern", geometry, False, "Geometry pattern: the copies take the seed's shape as it is"),
            ("Propagate", propagate, True, "Propagate visual properties: the copies take the seed's color")):
        if name not in feature.PropertiesList:
            if bool(value) == usual:
                continue
            feature.addProperty("App::PropertyBool", name, "Options", tip)
        if bool(getattr(feature, name)) != bool(value):
            setattr(feature, name, bool(value))


def format_skip(skips):
    return " ".join("(%d,%d)" % ij for ij in sorted(skips))


MODIFY_INSTANCE = "FwPatternModifyInstance"


def modify_instance_on():
    """Instances to Vary > Modify Instance (SolidWorks: right-click an instance's marker). Off by
    default: FreeWorks parameter FwPatternModifyInstance."""
    try:
        from . import paths
        return paths.params().GetBool(MODIFY_INSTANCE, False)
    except Exception:
        return False


MOD_KEYS = ("offset1", "offset2", "depth", "size")


def parse_modified(text):
    """Modified instances of a linear pattern, "(i,j) offset1 offset2 depth size%; ..." as
    {(i, j): {"offset1", "offset2", "depth", "size"}}: what one instance changes on top of the
    Instances to Vary increments (mm along Direction 1 / 2, mm of depth, % of size)."""
    out = {}
    for part in (text or "").split(";"):
        part = part.strip()
        if not part.startswith("("):
            continue
        head, _, rest = part[1:].partition(")")
        try:
            i, j = (int(x) for x in head.split(","))
            vals = [float(x) for x in rest.split()]
        except ValueError:
            continue
        vals = (vals + [0.0] * 4)[:4]
        if any(abs(v) > 1e-12 for v in vals):
            out[(i, j)] = dict(zip(MOD_KEYS, vals))
    return out


def format_modified(mods):
    return "; ".join("(%d,%d) %s" % (ij + (" ".join("%.12g" % float(mods[ij].get(k, 0.0)) for k in MOD_KEYS),))
                     for ij in sorted(mods) if any(abs(float(mods[ij].get(k, 0.0))) > 1e-12 for k in MOD_KEYS))


def modified_of(obj):
    """obj's Modified instances, when Instances to Vary is on ({} otherwise)."""
    if not getattr(obj, "VaryInstances", False):
        return {}
    return parse_modified(getattr(obj, "Modified", "") or "")


UP_TO_REFERENCE = "Up to reference"
SPACING_MODES = ["Spacing and instances", UP_TO_REFERENCE]


def _reach(obj, k, d, seeds, base):
    """Up to reference: how far along d the last instance sits, from the seed's reference point
    (its centroid or the seed vertex picked) to the reference picked (a vertex, edge, face or
    plane), less the offset (or plus, with Reverse offset)."""
    picks = sf.elements(obj, "Reference%d" % k)
    if not picks:
        raise RuntimeError("Select the reference geometry for Direction %d." % k)
    start = None
    if getattr(obj, "RefFrom%d" % k, "Centroid") == "Selected reference":
        start = _picked_point(obj, "SeedReference%d" % k)
    if start is None:
        start = _center(seeds, obj, base)
    source, shape = picks[0]
    if source.TypeId in ("App::Plane", "PartDesign::Plane") and shape.isNull() is False and not shape.Faces:
        shape = Part.getShape(source)
    far = None
    face = shape.Faces[0] if shape.ShapeType in ("Face", "Shell", "Compound") and shape.Faces else None
    if face is not None and isinstance(face.Surface, Part.Plane):
        n = V(face.Surface.Axis)
        if abs(d.dot(n)) > 1e-9:
            far = (V(face.Surface.Position) - start).dot(n) / d.dot(n)
    if far is None:
        # the point of the reference nearest the seed, measured along the direction
        _dist, pairs, _info = shape.distToShape(Part.Vertex(start))
        far = (pairs[0][0] - start).dot(d)
    offset = float(getattr(obj, "Offset%d" % k, 0.0))
    far = far + offset if getattr(obj, "ReverseOffset%d" % k, False) else far - offset
    if far <= 1e-7:
        raise RuntimeError("The reference for Direction %d is behind the seed: use Reverse direction." % k)
    return far


def _vary_to_reference(reach, spacing, count, increment, by_spacing):
    """Fit new varying linear patterns within the distance to the offset reference."""
    if not all(math.isfinite(value) for value in (reach, spacing, increment)):
        raise RuntimeError("Enter finite distances for this pattern.")
    if not by_spacing:
        gaps = count - 1
        if gaps == 0:
            return 0.0, 1
        # Sum of gaps 1 through n = n * base + increment * n * (n + 1) / 2.
        base = reach / gaps - increment * (gaps + 1) / 2.0
        if min(base, base + gaps * increment) <= 1e-7:
            raise RuntimeError("Reduce the spacing increment or the number of instances.")
        return base, count
    if min(spacing, spacing + increment) <= 1e-7:
        raise RuntimeError("Use a positive first spacing.")
    # Increasing distance is required, even with decreasing pitch. The panel
    # accepts 10,000 instances including the seed. Check one gap beyond that.
    lo, hi = 0, 10001
    while hi - lo > 1:
        n = (lo + hi) // 2
        if (spacing + n * increment > 1e-7
                and _pitch_distance(spacing, n, increment, True) <= reach + 1e-7):
            lo = n
        else:
            hi = n
    if lo >= 10000:
        raise RuntimeError("Increase the spacing to use at most 10,000 instances.")
    return spacing, lo + 1


def _direction(obj, k, seeds, base):
    """(unit direction, spacing, instances) of Direction k."""
    picks = getattr(obj, "Direction%d" % k)
    if not picks:
        raise RuntimeError("Select an edge, axis or face for Direction %d." % k)
    o, subs = picks[0] if isinstance(picks, list) else picks
    d = direction_of(o, subs[0] if subs else "")
    if getattr(obj, "Reverse%d" % k):
        d = d * -1
    spacing, count = float(getattr(obj, "Spacing%d" % k)), max(int(getattr(obj, "Count%d" % k)), 1)
    if getattr(obj, "Mode%d" % k, SPACING_MODES[0]) == UP_TO_REFERENCE:
        far = _reach(obj, k, d, seeds, base)
        if getattr(obj, "FwVaryFirstGap", False) is True and getattr(obj, "VaryInstances", False):
            increment = float(getattr(obj, "VarySpacing%d" % k, 0.0))
            if increment:
                by_spacing = getattr(obj, "SetBy%d" % k, "Set spacing") == "Set spacing"
                spacing, count = _vary_to_reference(far, spacing, count, increment, by_spacing)
                return d, spacing, count
        if getattr(obj, "SetBy%d" % k, "Set spacing") == "Set spacing":
            if spacing <= 1e-7:
                raise RuntimeError("Spacing must be more than 0")
            count = int(math.floor(far / spacing + 1e-6)) + 1
        else:
            spacing = far / (count - 1) if count > 1 else 0.0
    return d, spacing, count


def _linear_grid(obj, seeds=(), base=None):
    """[(i, j, placement)] for every instance but the seed, after Pattern seed only and the skips."""
    d1, s1, n1 = _direction(obj, 1, seeds, base)
    d2, s2, n2 = None, 0.0, 1
    if obj.UseDirection2 and obj.Direction2:
        d2, s2, n2 = _direction(obj, 2, seeds, base)
    skips = parse_skip(obj.Skip)
    mods = modified_of(obj)
    out = []
    for i in range(n1):
        for j in range(n2):
            if i == 0 and j == 0:
                continue
            if obj.SeedOnly and i > 0 and j > 0:
                continue
            if (i + 1, j + 1) in skips:
                continue
            move = d1 * _spaced(obj, s1, i, 1)
            if d2 is not None:
                move = move + d2 * _spaced(obj, s2, j, 2)
            mod = mods.get((i + 1, j + 1))
            if mod:
                move = move + d1 * mod["offset1"] + (d2 * mod["offset2"] if d2 is not None else V())
            out.append((i, j, App.Placement(move, App.Rotation())))
    return out


def _pitch_distance(spacing, i, increment, first):
    """Distance after i gaps. Existing features increment only after gap one."""
    return spacing * i + increment * i * (i + 1 if first else i - 1) / 2.0


def _spaced(obj, spacing, i, direction):
    """How far instance i sits from the seed: i spacings, each gap growing by the Instances to Vary
    spacing increment."""
    inc = float(getattr(obj, "VarySpacing%d" % direction, 0.0)) if getattr(obj, "VaryInstances", False) else 0.0
    first = getattr(obj, "FwVaryFirstGap", False) is True
    return _pitch_distance(spacing, i, inc, first)


def _circular_ring(obj):
    """[(k, placement)] for a circular pattern: k = 1.. the instance number around the axis,
    negative for the second direction."""
    picks = obj.Axis
    if not picks:
        raise RuntimeError("Select an axis, a round edge or a round face for the pattern axis.")
    o, subs = picks[0] if isinstance(picks, list) else picks
    point, axis = axis_of(o, subs[0] if subs else "")
    if obj.Reverse1:
        axis = axis * -1
    n = max(int(obj.Count1), 1)
    total = float(obj.Angle)
    if obj.EqualSpacing:
        step = total / n if abs(total - 360.0) < 1e-6 else (total / (n - 1) if n > 1 else 0.0)
    else:
        step = total
    skips = {i for i, _ in parse_skip(obj.Skip)}
    mods = modified_of(obj)     # Modify Instance: offset1 = the instance's extra angle (degrees)

    def turn(key):
        return float((mods.get(key) or {}).get("offset1", 0.0))
    out = []
    for k in range(1, n):
        if (k + 1) in skips:
            continue
        angle = _spaced(obj, step, k, 1) + turn((k + 1, 1))
        out.append((k, App.Placement(V(0, 0, 0), App.Rotation(axis, angle), point)))
    if obj.UseDirection2:
        n2 = max(int(obj.Count1 if obj.Symmetric else obj.Count2), 1)
        step2 = step
        total2 = float(getattr(obj, "Angle2", 0.0))
        if not obj.Symmetric and total2 > 1e-9:
            # Direction 2's own angle and spacing (0 in files made before it: as Direction 1)
            if getattr(obj, "EqualSpacing2", True):
                step2 = total2 / n2 if abs(total2 - 360.0) < 1e-6 else (total2 / (n2 - 1) if n2 > 1 else 0.0)
            else:
                step2 = total2
        for k in range(1, n2):
            if (-k - 1) in skips:
                continue
            angle = _spaced(obj, step2, k, 2) + turn((-k - 1, 1))
            out.append((-k, App.Placement(V(0, 0, 0), App.Rotation(axis, -angle), point)))
    return out


def _regrown(feature, placement, end=None):
    """The feature made again at the placement (Geometry pattern off): a Pad or Pocket whose
    sketch is moved and extruded again with the same end condition; None when it cannot be."""
    def move(shape):
        shape.Placement = placement.multiply(shape.Placement)
        return shape
    return _regrown_by(feature, move, placement.Rotation.multVec, end=end)


# How an Extrude or Cut with an Up To end is made again at another place. A cut went through all of the part there, and a boss up
# to a plane beside the part became a pillar, longer than the part.
MEETS = "meets"     # a boss ends where it first meets the part, a cut where it first comes out of it
AS_IT_IS = "copy"   # neither gives the feature itself where it stands: every instance is a copy of it


def _open_end(feature):
    """Whether an end of the Extrude or Cut is somewhere else at every instance."""
    if feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
        return False
    return str(feature.Type) in OPEN_ENDS or str(getattr(feature, "SideType", "")) == "Two sides" and \
        str(getattr(feature, "Type2", "")) in OPEN_ENDS


_end_known = {}     # (document, feature) -> (the shapes it was found with, _end_of)


def _end_of(feature):
    """MEETS, (point, normal) of the plane that it goes up to, or AS_IT_IS: the first that gives the feature itself where it is."""
    key, before = (feature.Document.Uid, feature.ID), feature.BaseFeature
    state = feature.AddSubShape.hashCode(), before.Shape.hashCode() if before is not None else 0, str(feature.Placement)
    if _end_known.get(key, ("",))[0] != state:
        if len(_end_known) > 500:
            _end_known.clear()
        _end_known[key] = state, _find_end(feature)
    return _end_known[key][1]


def _find_end(feature):
    ways, tool, before = [MEETS], _tool_shape(feature), feature.BaseFeature
    if tool is None or before is None or before.Shape.isNull():
        return AS_IT_IS
    flat, cut = _target_plane(feature), _subtractive(feature)
    if flat is not None:
        way = _way_of(feature)
        shift = abs(float(getattr(feature, "Offset", 0.0)))
        planes = [(flat[0] + way * step, flat[1]) for step in ((0.0, shift, -shift) if shift else (0.0,))]
        ways = planes + ways if cut else ways + planes
    known = _in_part(tool, before.Shape, cut)
    fits = []
    for end in ways:
        made = _regrown(feature, App.Placement(), end)
        if made is None or made.isNull() or not made.Solids:
            continue
        if end != MEETS and _the_same(made, tool):          # (with an offset, also where the end is outside the part)
            return end
        if _the_same(_in_part(made, before.Shape, cut), known):
            fits.append(end)
    return fits[0] if fits else AS_IT_IS


def _the_same(made, known):
    from . import varydims
    size = max(abs(known.Volume), 1e-9)
    return abs(made.Volume - known.Volume) <= 1e-5 * size and varydims._apart(made, known) <= 1e-4 * max(1.0, size ** (1.0 / 3.0))


def _in_part(tool, part, cut):
    """What a cut takes from the part, what a boss adds to it."""
    return tool.common(part) if cut else tool.cut(part)


def _way_of(feature):
    way = feature.Profile[0].Placement.Rotation.multVec(V(0, 0, 1))
    if feature.Reversed:
        way = way * -1
    return way * -1 if feature.TypeId == "PartDesign::Pocket" else way


def _target_plane(feature):
    """(point, normal) of the flat face or plane of Up To Surface, None: another end, or a curved one."""
    if str(feature.Type) != "UpToFace" or not feature.UpToFace:
        return None
    try:
        from . import ownframe
        obj, subs = feature.UpToFace
        shape = ownframe.shape(obj, feature)
        sub = subs[0].rsplit(".", 1)[-1] if subs else ""
        face = shape.getElement(sub) if sub else shape
        face = face.Faces[0]
        return (App.Vector(face.Surface.Position), App.Vector(face.Surface.Axis)) if isinstance(face.Surface, Part.Plane) else None
    except Exception as _fw_err:
        _fw_log("patterns.py:_target_plane", _fw_err)
        return None


def _up_to_plane(prism, face, way, plane, reach):
    """The part of prism between its profile face and the plane, None when it doesn't come to it."""
    point, normal = plane
    if abs(normal.dot(way)) < 1e-6:
        return None
    normal = normal * (1 if normal.dot(way) > 0 else -1)
    size = 4 * (reach + (point - face.BoundBox.Center).Length)
    beyond = Part.makeBox(2 * size, 2 * size, size, V(-size, -size, 0))
    beyond.Placement = App.Placement(point + normal * normal.dot(face.BoundBox.Center - point), App.Rotation(V(0, 0, 1), normal))
    beyond.Placement = App.Placement(beyond.Placement.Base - normal * normal.dot(beyond.Placement.Base - point), beyond.Placement.Rotation)
    pieces = [p for p in prism.cut(beyond).Solids if p.distToShape(face)[0] < 1e-6]
    return (pieces[0] if len(pieces) == 1 else bodynames.compound(pieces)) if len(pieces) == len(face.Faces) else None


def _first_met(prism, face, way, part, cut, length):
    """The pieces of prism at its profile up to where a boss meets the part, or where a cut comes out of it. None when one of them
    runs on to the prism's far end: there it doesn't."""
    pieces = (prism.common(part) if cut else prism.cut(part)).Solids
    near = [p for p in pieces if p.distToShape(face)[0] < 1e-6]
    start = face.BoundBox.Center.dot(way)
    if not near or any(max(v.Point.dot(way) for v in p.Vertexes) > start + 0.75 * length for p in near):
        return None
    return near[0] if len(near) == 1 else near[0].fuse(near[1:])


def _stays(placement, plane):
    """Whether the plane lies on itself after the move."""
    point, normal = plane
    return abs((placement.multVec(point) - point).dot(normal)) < 1e-7 \
        and placement.Rotation.multVec(normal).cross(normal).Length < 1e-9


def _ends_of(obj, features):
    """{feature's name: _end_of} for those with an Up To end. A pattern from an older file keeps the copies it has."""
    return {f.Name: _end_of(f) for f in features if _open_end(f)} if _copies_full(obj) else {}


def _tapered(face, way, length, angle):
    """face drawn out along way with draft (FreeCAD's TaperAngle): each wire lofted to its offset at the end."""
    if abs(angle) < 1e-9:
        return face.extrude(way * length)
    walls = []
    for wire in face.Wires:
        # a hole in the profile closes in where the outside opens out
        step = length * math.tan(math.radians(angle)) * (1 if wire.isSame(face.OuterWire) else -1)
        end = wire.makeOffset2D(step, 2)
        end.translate(way * length)
        walls.append((Part.makeLoft([wire, end], True, True), wire.isSame(face.OuterWire)))
    solid = [w for w, outer in walls if outer][0]
    holes = [w for w, outer in walls if not outer]
    return solid.cut(holes) if holes else solid


def _regrown_by(feature, move, move_dir, longer=0.0, profile=None, change=None, end=None):
    """_regrown with the sketch moved by move(shape) and directions by move_dir(vector); longer is
    added to a Blind depth (Instances to Vary); profile and change: the sketch's shape and the depths
    with varied dimensions (varydims). end: _end_of, None as in an older file."""
    change = change or {}
    if end == AS_IT_IS:
        return None
    if feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket") or not feature.Profile:
        return None
    sketch = feature.Profile[0]
    try:
        shape = move((profile if profile is not None else sketch.Shape).copy())
        closed = [w for w in shape.Wires if w.isClosed()]
        if not closed:
            return None
        try:        # a profile with a loop inside another (a ring) keeps its island, as the feature does
            face = Part.makeFace(closed, "Part::FaceMakerBullseye")
        except Exception:
            faces = [Part.Face(w) for w in closed]
            face = faces[0] if len(faces) == 1 else Part.makeCompound(faces)
        # sketch.Shape and the pattern transforms both use body coordinates.
        # A global normal here tilts the new holes when the Body is rotated.
        normal = sketch.Placement.Rotation.multVec(V(0, 0, 1))
        normal = move_dir(normal)
        if feature.Reversed:
            normal = normal * -1
        if feature.TypeId == "PartDesign::Pocket":
            normal = normal * -1
        if isinstance(end, tuple):          # Up To Surface goes to the plane, whatever Reverse Direction says
            across = normal.dot(end[1])
            if abs(across) > 1e-9 and (end[0] - face.BoundBox.Center).dot(end[1]) / across < 0:
                normal = normal * -1
        kind = str(feature.Type)
        length = float(feature.Length) + longer + change.get("Length", 0.0)
        length2 = float(getattr(feature, "Length2", 0.0)) + change.get("Length2", 0.0)
        taper = float(getattr(feature, "TaperAngle", 0.0))
        reach = feature.BaseFeature.Shape.BoundBox.DiagonalLength * 2 if feature.BaseFeature is not None else 1000.0
        if kind == "ThroughAll" or kind == "UpToFace" or kind == "UpToLast" or kind == "UpToFirst":
            length = reach
        elif kind == "TwoLengths":
            length += length2
            face = face.translate(normal * -length2)
        if length <= 0:
            return None
        # FreeCAD 1.1's Symmetric and Two sides (Through All - Both, as SolidWorks says); older
        # files: Midplane. One side only made the copies cut or add to one side of the sketch.
        side = str(getattr(feature, "SideType", "One side") or "One side")
        if kind == "TwoLengths":
            side = "One side"       # (both lengths are in the prism already)
        elif side == "One side" and getattr(feature, "Midplane", False):
            side = "Symmetric"
        if side == "Two sides" and kind == "ThroughAll" and str(getattr(feature, "Type2", "")) == "ThroughAll":
            side = "Symmetric"          # the same, and one prism without a seam
        if side == "Symmetric":
            face = face.copy().translate(normal * (-length / 2.0 if kind == "Length" else -length))
            length = length if kind == "Length" else 2 * length
        # (what this does not give back is refused by varydims and Vary sketch)
        if side == "Symmetric" and kind == "Length" and abs(taper) > 1e-9:      # drafted from the sketch to both ends
            middle = face.copy().translate(normal * (length / 2.0))
            prism = _tapered(middle, normal, length / 2.0, taper).fuse(_tapered(middle, normal * -1, length / 2.0, taper))
        else:
            prism = _tapered(face, normal, length, taper if kind == "Length" and side != "Symmetric" else 0.0)
        if side == "Two sides":
            kind2 = str(getattr(feature, "Type2", "Length"))
            if kind2 != "Length":
                length2 = reach
            if end is not None and kind2 not in ("Length", "ThroughAll"):
                return None
            if length2 > 0:
                prism = prism.fuse(_tapered(face, normal * -1, length2, float(getattr(feature, "TaperAngle2", 0.0))
                                            if kind2 == "Length" else 0.0))
        if end is not None and kind in OPEN_ENDS:
            if side != "One side":
                return None
            if end == MEETS:
                return _first_met(prism, face, normal, feature.BaseFeature.Shape, _subtractive(feature), length)
            return _up_to_plane(prism, face, normal, end, reach)
        if kind in ("UpToFace", "UpToLast", "UpToFirst") and not _subtractive(feature) \
                and feature.BaseFeature is not None:
            # a boss up to a face stops where it first meets the part there
            try:
                pieces = prism.cut(feature.BaseFeature.Shape).Solids
                near = [p for p in pieces if p.distToShape(face)[0] < 1e-6]
                if near:
                    prism = near[0] if len(near) == 1 else near[0].fuse(near[1:])
            except Exception as _fw_err:
                _fw_log("patterns.py:927", _fw_err)
        return prism
    except Exception:
        return None


def _apply_regrown(obj, base, placements):
    """Geometry pattern off: Up To Surface / Through All seeds are extruded again at every
    instance and stopped by the part there; anything else is a copy."""
    seeds, regions = _fold_dressups(_listed(obj), _copies_all(obj), _copies_full(obj))     # a fillet on a seed: the filleted seed is copied
    adds, cuts = [], []
    placements = copynames.keyed(placements)
    fixed = _face_seeds(obj, base) + regions            # the same at every instance
    same = {}                       # feature: its place among fixed; the others end somewhere else at every instance
    ends = _ends_of(obj, seeds)
    for feature in seeds:
        subtractive = _subtractive(feature)
        kind = str(getattr(feature, "Type", ""))
        grown = None
        end = ends.get(feature.Name)
        if end is not None:
            if isinstance(end, tuple) and all(_stays(placement, end) for _key, placement in placements):
                end = AS_IT_IS
            if end != AS_IT_IS:
                continue
        elif kind == "ThroughAll" or subtractive and kind in UP_TO_KINDS:
            # as long everywhere: extruded once (500 holes: 2 of the 3 seconds)
            grown = _regrown(feature, App.Placement())
        elif kind in UP_TO_KINDS:
            continue
        if grown is None:
            if feature.AddSubShape.isNull():
                same[feature.Name] = None
                continue
            grown = feature.AddSubShape.copy()
            grown.Placement = feature.Placement.multiply(grown.Placement)
        same[feature.Name] = len(fixed)
        fixed.append(_tool(grown, subtractive, feature))
    ordered = _copies_full(obj)
    if ordered:
        fixed = _in_order(fixed)
    listed = set(same.values())

    def copy_of(n, key, placement):
        shape, subtractive = fixed[n]
        copy = named(shape.copy(), obj, key)
        copy.Placement = placement.multiply(copy.Placement)
        return _tool(copy, subtractive, order=getattr(fixed[n], "order", None))
    made = {key: [] for key, _placement in placements}
    for n in range(len(fixed)):
        if n not in listed:
            for key, placement in placements:
                made[key].append(copy_of(n, key, placement))
    first = {key: len(copies) for key, copies in made.items()}
    for key, placement in placements:
        for feature in seeds:
            if feature.Name in same:
                if same[feature.Name] is not None:
                    made[key].append(copy_of(same[feature.Name], key, placement))
                continue
            # an Up To end: what reaches the part, as a rebuilt feature would
            grown = _regrown(feature, placement, ends.get(feature.Name))
            if grown is None:
                if feature.AddSubShape.isNull():
                    continue
                grown = feature.AddSubShape.copy()
                grown.Placement = feature.Placement.multiply(grown.Placement)
                grown.Placement = placement.multiply(grown.Placement)
            made[key].append(_tool(named(grown, obj, key), _subtractive(feature), feature))
        if ordered and len(same) < len(seeds):
            made[key] = _in_order(made[key])
    for start in (True, False):                 # the regions of all instances, then the features instance by instance
        for key, copies in made.items():
            for shape, subtractive in (copies[:first[key]] if start else copies[first[key]:]):
                (cuts if subtractive else adds).append(shape)
    return _combine(base, adds, cuts, obj)


def _sketch_moved(sketch, placement):
    """The seed sketch solved again with its plane moved by placement (Vary sketch): the sketch's
    relations to model edges hold at the new place, so its shape can change there. The sketch is put
    back as it was. Returns its edges (body coordinates) and its normal there."""
    old_offset = App.Placement(sketch.AttachmentOffset)
    old_place = App.Placement(sketch.Placement)
    attached = sketch.MapMode != "Deactivated" and bool(sketch.AttachmentSupport)
    try:
        if attached:
            support = old_place.multiply(old_offset.inverse())
            sketch.AttachmentOffset = support.inverse().multiply(placement.multiply(old_place))
        else:
            sketch.Placement = placement.multiply(old_place)
        sketch.recompute()
        if "Invalid" in sketch.State or sketch.Shape.isNull() or not sketch.Shape.Edges:
            return None, None
        if hasattr(sketch, "solve") and sketch.solve() != 0:
            return None, None
        shape = sketch.Shape.copy()
        normal = sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1))
        return shape, normal
    finally:
        if attached:
            sketch.AttachmentOffset = old_offset
        else:
            sketch.Placement = old_place
        sketch.recompute()
        sketch.purgeTouched()


def _extruded_like(feature, profile, normal):
    """profile (a moved sketch's edges) extruded the way the seed Pad / Pocket is (Blind, Mid Plane,
    two lengths); None for any other end condition."""
    kind = str(getattr(feature, "Type", ""))
    if kind not in ("Length", "TwoLengths") or feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
        return None
    wires = [w for w in profile.Wires if w.isClosed()]
    if not wires:
        return None
    face = Part.makeFace(wires, "Part::FaceMakerBullseye")
    custom = getattr(feature, "UseCustomVector", False)
    way = App.Vector(feature.Direction) if custom else App.Vector(normal)
    if way.Length < 1e-12:
        return None
    way.normalize()
    if feature.TypeId == "PartDesign::Pocket" and not custom:
        way = way * -1
    if getattr(feature, "Reversed", False):
        way = way * -1
    length = float(feature.Length)
    back = float(getattr(feature, "Length2", 0.0)) if kind == "TwoLengths" else 0.0
    if getattr(feature, "Midplane", False) and kind == "Length":
        back = length / 2.0
        length = length / 2.0
    solid = face.extrude(way * (length + back))
    if back:
        solid.translate(way * -back)
    return solid


def _all_of(feature, profile, normal):
    """_extruded_like for an Extrude or Cut with draft or a second direction."""
    return _regrown_by(feature, lambda shape: shape, lambda _normal: normal, profile=profile)


def _sketch_way(feature):
    """How the Extrude or Cut is made from its moved sketch: the first of the two that gives the feature itself where it is
    (_extruded_like leaves out draft and Direction 2, _all_of a direction of its own). None: neither does."""
    profile = getattr(feature, "Profile", None)
    sketch = profile[0] if isinstance(profile, (list, tuple)) and profile else profile
    tool = _tool_shape(feature)
    if getattr(sketch, "TypeId", "") != "Sketcher::SketchObject" or tool is None or str(getattr(feature, "Type", "")) not in (
            "Length", "TwoLengths") or feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
        return _extruded_like
    normal = sketch.Placement.Rotation.multVec(V(0, 0, 1))
    for way in (_extruded_like, _all_of):
        made = way(feature, sketch.Shape, normal)
        if made is not None and _the_same(made, tool):
            return way
    return None


def _apply_varied_sketch(obj, base, placements):
    """SolidWorks' Vary sketch: at every instance each seed's sketch is solved again where the
    instance is, so its relations to the model (an end on a sloped edge) hold there and the
    instance can be a different size; the seed is then extruded again as it was, and gets its fillets and
    chamfers, drafts and domes. A seed that is not an Extrude or Cut from a sketch is copied as Geometry pattern off does."""
    from . import varydress
    full, dresses = _copies_full(obj), []
    listed = _listed(obj)
    if full:            # (they were left off the copies)
        dresses = [f for f in listed if varydress.size(f) or is_dressup(f) and not _own_ends(f)]
    seeds, regions = _own_end_regions([f for f in listed if f not in dresses], _copies_all(obj))
    adds, cuts, tools = [], [], []              # tools: (instance, tool)
    placements = copynames.keyed(placements)
    for tool in _face_seeds(obj, base) + regions:
        shape, subtractive = tool
        for key, placement in placements:
            copy = named(shape.copy(), obj, key)
            copy.Placement = placement.multiply(copy.Placement)
            tools.append((key, _tool(copy, subtractive, order=getattr(tool, "order", None))))
    ends = _ends_of(obj, seeds)
    ways = {f.Name: _sketch_way(f) for f in seeds} if full else {}

    def made_at(feature, placement, number):
        end = ends.get(feature.Name)
        kind = str(getattr(feature, "Type", ""))
        profile = getattr(feature, "Profile", None)
        sketch = profile[0] if isinstance(profile, (list, tuple)) and profile else profile
        if sketch is not None and getattr(sketch, "TypeId", "") != "Sketcher::SketchObject":
            sketch = None
        grown = None
        if sketch is not None:
            moved, normal = _sketch_moved(sketch, placement)
            if moved is None:
                raise RuntimeError("Vary sketch: the sketch of %s cannot be solved at instance %d"
                                   % (feature.Label, number))
            way = ways.get(feature.Name, _extruded_like)
            if way is None:
                raise RuntimeError("Vary sketch: %s cannot be made again from its sketch. Clear Vary sketch" % feature.Label)
            grown = way(feature, moved, normal)
        if grown is None:
            if sketch is not None and full and (kind == "ThroughAll" or end is not None):
                grown = _regrown_by(feature, lambda sh: sh, placement.Rotation.multVec, profile=moved, end=end)
            elif kind in UP_TO_KINDS or end is not None:
                grown = _regrown(feature, placement, end)
        if grown is None:
            if feature.AddSubShape.isNull():
                return None
            grown = feature.AddSubShape.copy()
            grown.Placement = feature.Placement.multiply(grown.Placement)
            grown.Placement = placement.multiply(grown.Placement)
        return grown

    if dresses:
        try:
            plain = {f.Name: made_at(f, App.Placement(), 1) for f in seeds}
            dressing = varydress.Dressing(seeds, dresses, plain)
        except RuntimeError as error:
            text = str(error).rstrip(".")
            raise RuntimeError(text if text.startswith("Vary sketch") else "Vary sketch: %s." % text)
        for number, (key, placement) in enumerate(placements, start=2):
            try:
                made = {f.Name: (made_at(f, placement, number), _subtractive(f)) for f in seeds}
                pieces = dressing.pieces(base, made, {}, placement)
            except RuntimeError as error:
                text = str(error).rstrip(".")
                raise RuntimeError(text if text.startswith("Vary sketch") else "Vary sketch, instance %d: %s." % (number, text))
            tools.extend((key, _tool(named(shape, obj, key), subtractive)) for shape, subtractive in pieces)
        seeds = []
    for feature in seeds:
        for number, (key, placement) in enumerate(placements, start=2):
            grown = made_at(feature, placement, number)
            if grown is not None:
                tools.append((key, _tool(named(grown, obj, key), _subtractive(feature), feature)))
    if full:
        for key, _placement in placements:
            mine = [n for n, (k, _t) in enumerate(tools) if k == key]
            for n, tool in zip(mine, _in_order([tools[n][1] for n in mine])):
                tools[n] = key, tool
    for _key, (shape, subtractive) in tools:
        (cuts if subtractive else adds).append(shape)
    return _combine(base, adds, cuts, obj)


def _vary_check(obj):
    if obj.VarySketch and obj.GeometryPattern:
        raise RuntimeError("A pattern with variant sketch option is not suitable for geometry pattern.")


def extruded(feature, profile, change, longer, grow, placement):
    """A Pad or Pocket with changed dimensions, for varydims.Seed."""
    def move(shape):
        shape = copynames.scaled(shape, grow)
        shape.Placement = placement.multiply(shape.Placement)
        return shape
    return _regrown_by(feature, move, placement.Rotation.multVec, longer, profile, change, _end_of(feature) if _open_end(feature) else None)


def _varied(obj, base, grid, keys=None):
    """Instances to Vary: each instance's seed made again with its dimensions changed by the increments
    times its place in Direction 1 and Direction 2 (varydims). A seed that cannot be made again is an
    error that names it; it was copied unchanged without a word."""
    from . import varydims, varydress
    rows = varydims.rows_of(obj)
    varydims.store(obj, rows)       # on the dimensions as they are now, for the next change of the sketch
    mods = modified_of(obj)     # Modify Instance; keys: the instances' (i, j) when not (i + 1, j + 1) (circular)
    # (a cut made again with other dimensions comes without its Normal cut option)
    seeds = [f for f in with_own_ends(_listed(obj)) if not smcopies.is_option(f)]
    steps = []                  # (instance's name, placement, longer, grow, changed dimensions)
    for n, (i, j, placement) in enumerate(grid):
        key = keys[n] if keys is not None else (i + 1, j + 1)
        mod = mods.get(key) or {}
        longer = float(obj.VaryDepth1) * i + float(obj.VaryDepth2) * j + float(mod.get("depth", 0.0))
        grow = 1.0 + (float(obj.VaryScale1) * i + float(obj.VaryScale2) * j + float(mod.get("size", 0.0))) / 100.0
        if grow <= 0:
            raise RuntimeError("The size increment shrinks an instance to nothing")
        steps.append((key, placement, longer, grow, varydims.changes(rows, seeds, i, j, key)))
    deeper = any(abs(longer) > 1e-12 for _k, _p, longer, _g, _c in steps)
    bigger = any(abs(grow - 1.0) > 1e-12 for _k, _p, _l, grow, _c in steps)
    if not (deeper or bigger or any(change for _k, _p, _l, _g, change in steps)):
        return _apply_regrown(obj, base, Places([step[1] for step in steps], [step[0] for step in steps]))  # only the spacing
    dresses = [f for f in seeds if is_dressup(f) or varydress.size(f) and _copies_full(obj)]     # (a dome was copied as it was)
    dressed = [f for f in seeds if f in dresses and not varydress.takes(f) or is_copier(f) and _copies_all(obj) or smcopies.changes(f)]
    if dressed:
        raise RuntimeError("Instances to Vary: %s cannot follow the changed dimensions. Take it out of Features to "
                           "Pattern, or clear the increments." % dressed[0].Label)
    if deeper and not any(varydims.has_depth(f) for f in seeds):
        raise RuntimeError("Instances to Vary: no feature to pattern has a depth to change. Clear the depth increment.")
    if bigger and not any(varydims.can_grow(f) for f in seeds):
        raise RuntimeError("Instances to Vary: no feature to pattern can change its size. Clear the size increment.")

    adds, cuts = [], []
    ends = _ends_of(obj, seeds)

    def again(feature, placement):
        return _regrown(feature, placement, ends.get(feature.Name))
    makers = {f.Name: varydims.Seed(f, extruded, again if not obj.GeometryPattern and
                                    str(getattr(f, "Type", "")) in UP_TO_KINDS else None) for f in seeds}
    faces = _face_seeds(obj, base)
    dressing = None
    if dresses:
        seeds = [f for f in seeds if f not in dresses]
        try:
            dressing = varydress.Dressing(seeds, dresses, {
                f.Name: makers[f.Name].named(makers[f.Name].make({}, 0.0, 1.0, App.Placement())) for f in seeds})
        except RuntimeError as error:
            raise RuntimeError("Instances to Vary: %s." % str(error).rstrip("."))
    for key, placement, longer, grow, changed in steps:
        made = {}               # with fillets and chamfers: {seed's name: (its solid, subtractive)}
        plain = []              # without
        for shape, subtractive in faces:
            copy = named(shape.copy(), obj, key)
            copy.Placement = placement.multiply(copy.Placement)
            (cuts if subtractive else adds).append(copy)
        for feature in seeds:
            change = changed.get(feature.Name) or {}
            more = longer if varydims.has_depth(feature) else 0.0
            size = grow if varydims.can_grow(feature) else 1.0
            grown = None
            if dressing or change or abs(more) > 1e-12 or abs(size - 1.0) > 1e-12:
                try:
                    grown = makers[feature.Name].make(change, more, size, placement)
                except RuntimeError as error:
                    raise RuntimeError("Instances to Vary, %s at instance (%d,%d): %s." % ((feature.Label,) + tuple(key) + (error,)))
            elif str(getattr(feature, "Type", "")) in UP_TO_KINDS:
                grown = again(feature, placement)
            if grown is not None and (dressing or copynames.has_own(obj, key) or not grown.ElementMap):
                grown = makers[feature.Name].named(grown)       # (else the names it had in the older file)
            if grown is None:
                grown = _tool_shape(feature)
                if grown is None:
                    continue
                grown.Placement = placement.multiply(grown.Placement)
            if _asked and _subtractive(feature):
                _asked[-1].append((feature, placement, grown))
            if dressing:
                made[feature.Name] = grown, _subtractive(feature)
                continue
            plain.append(_tool(named(grown, obj, key), _subtractive(feature), feature))
        for shape, subtractive in _in_order(plain) if _copies_full(obj) else plain:
            (cuts if subtractive else adds).append(shape)
        if dressing:
            sizes = {f.Name: (changed.get(f.Name) or {}).get(varydress.size(f), 0.0) for f in dresses}
            try:
                pieces = dressing.pieces(base, made, sizes, placement)
            except RuntimeError as error:
                raise RuntimeError("Instances to Vary, instance (%d,%d): %s." % (tuple(key) + (str(error).rstrip("."),)))
            for shape, subtractive in pieces:
                (cuts if subtractive else adds).append(named(shape, obj, key))
    return _combine(base, adds, cuts)


_asked = []         # varied_cuts: [(cut, the instance's placement, its solid)] of the pattern being asked


def varied_cuts(obj):
    """[(cut, placement, solid)] of the cuts' copies in a pattern with Instances to Vary, None when only its spacing varies.
    Nothing is built with them."""
    from . import ownframe
    base = obj.BaseFeature.Shape if obj.BaseFeature is not None else Part.Shape()
    found = []
    _asked.append(found)
    _caught.append([])          # (_combine only takes them down)
    try:
        with ownframe.reading(obj):
            sf.SPECS[obj.SWStyleKind].compute(obj, base)
    finally:
        _caught.pop()
        _asked.pop()
    return found or None


def _linear(obj, base):
    _vary_check(obj)
    seeds = _seeds(obj, base)
    if _nothing(obj, base, seeds):
        return None, None
    grid = _linear_grid(obj, seeds, base)
    placements = Places([p for _, _, p in grid], [(i + 1, j + 1) for i, j, _ in grid])
    if getattr(obj, "VaryInstances", False):
        return _with_bodies(obj, base, _varied(obj, base, grid), placements)
    if obj.VarySketch:
        return _with_bodies(obj, base, _apply_varied_sketch(obj, base, placements), placements)
    if not obj.GeometryPattern:
        return _with_bodies(obj, base, _apply_regrown(obj, base, placements), placements)
    return _with_bodies(obj, base, _apply(base, seeds, placements, obj), placements)


def _circular(obj, base):
    _vary_check(obj)
    seeds = _seeds(obj, base)
    if _nothing(obj, base, seeds):
        return None, None
    ring = _circular_ring(obj)
    placements = Places([p for _, p in ring], [(k + 1 if k > 0 else k - 1, 1) for k, _ in ring])
    if getattr(obj, "VaryInstances", False):
        # Instances to Vary (SolidWorks 2022+): instance k of Direction 1 is (k, 0), of Direction 2 (0, k)
        made = _varied(obj, base, [(k, 0, p) if k > 0 else (0, -k, p) for k, p in ring],
                       [(k + 1, 1) if k > 0 else (k - 1, 1) for k, _p in ring])
        return _with_bodies(obj, base, made, placements)
    if obj.VarySketch:
        return _with_bodies(obj, base, _apply_varied_sketch(obj, base, placements), placements)
    if not obj.GeometryPattern:
        return _with_bodies(obj, base, _apply_regrown(obj, base, placements), placements)
    return _with_bodies(obj, base, _apply(base, seeds, placements, obj), placements)


def _up_to(k):
    return lambda o: getattr(o, "Mode%d" % k, "") == UP_TO_REFERENCE


def _spacing_shown(k):
    return lambda o: not _up_to(k)(o) or getattr(o, "SetBy%d" % k, "") == "Set spacing"


def _count_shown(k):
    return lambda o: not _up_to(k)(o) or getattr(o, "SetBy%d" % k, "") == "Set number of instances"


LINEAR = sf.Spec(
    "SWStyle_LinearPatternFeature", "Linear Pattern", "LPattern",
    "Copies features along one or two directions.", "FEATURES_LINEAR_PATTERN", "PartDesign_LinearPattern",
    [Field("Direction1", "pick", "Direction 1", tip="An edge, axis or flat face", what=("Edge", "Face"), box="Direction 1"),
     Field("Reverse1", "bool", "Reverse direction", False, box="Direction 1"),
     Field("Mode1", "radio", "Spacing", SPACING_MODES[0], values=SPACING_MODES, box="Direction 1"),
     Field("Reference1", "pick", "Reference geometry", tip="A vertex, edge, face or plane the pattern runs up to",
           what=("Vertex", "Edge", "Face"), optional=True, shown=_up_to(1), box="Direction 1"),
     Field("Offset1", "length", "Offset distance", 0.0, shown=_up_to(1), box="Direction 1"),
     Field("ReverseOffset1", "bool", "Reverse offset", False, shown=_up_to(1), box="Direction 1"),
     Field("RefFrom1", "radio", "Seed reference", "Centroid", values=["Centroid", "Selected reference"],
           shown=_up_to(1), box="Direction 1"),
     Field("SeedReference1", "pick", "Seed reference vertex", what=("Vertex", "Edge"), optional=True,
           shown=lambda o: _up_to(1)(o) and getattr(o, "RefFrom1", "") == "Selected reference", box="Direction 1"),
     Field("SetBy1", "radio", "Instances", "Set spacing", values=["Set spacing", "Set number of instances"],
           shown=_up_to(1), box="Direction 1"),
     Field("Spacing1", "length", "Spacing", 10.0, shown=_spacing_shown(1), box="Direction 1"),
     Field("Count1", "int", "Number of instances", 2, shown=_count_shown(1), box="Direction 1"),
     Field("UseDirection2", "bool", "Direction 2", False, box="Direction 2"),
     Field("Direction2", "pick", "Direction 2", tip="An edge, axis or flat face", what=("Edge", "Face"), box="Direction 2", optional=True),
     Field("Reverse2", "bool", "Reverse direction", False, box="Direction 2"),
     Field("Mode2", "radio", "Spacing", SPACING_MODES[0], values=SPACING_MODES, box="Direction 2"),
     Field("Reference2", "pick", "Reference geometry", tip="A vertex, edge, face or plane the pattern runs up to",
           what=("Vertex", "Edge", "Face"), optional=True, shown=_up_to(2), box="Direction 2"),
     Field("Offset2", "length", "Offset distance", 0.0, shown=_up_to(2), box="Direction 2"),
     Field("ReverseOffset2", "bool", "Reverse offset", False, shown=_up_to(2), box="Direction 2"),
     Field("RefFrom2", "radio", "Seed reference", "Centroid", values=["Centroid", "Selected reference"],
           shown=_up_to(2), box="Direction 2"),
     Field("SeedReference2", "pick", "Seed reference vertex", what=("Vertex", "Edge"), optional=True,
           shown=lambda o: _up_to(2)(o) and getattr(o, "RefFrom2", "") == "Selected reference", box="Direction 2"),
     Field("SetBy2", "radio", "Instances", "Set spacing", values=["Set spacing", "Set number of instances"],
           shown=_up_to(2), box="Direction 2"),
     Field("Spacing2", "length", "Spacing", 10.0, shown=_spacing_shown(2), box="Direction 2"),
     Field("Count2", "int", "Number of instances", 2, shown=_count_shown(2), box="Direction 2"),
     Field("SeedOnly", "bool", "Pattern seed only", False, box="Direction 2"),
     *_what_fields(),
     Field("Skip", "text", "Instances to Skip", "", tip="(i,j) pairs", box="Instances to Skip"),
     Field("VaryInstances", "bool", "Instances to Vary", False, box="Instances to Vary"),
     Field("VarySpacing1", "distance", "Direction 1 spacing increment", 0.0, box="Instances to Vary"),
     Field("VaryDepth1", "distance", "Direction 1 depth increment", 0.0, box="Instances to Vary", tip="Added to the seed extrude's depth at each instance"),
     Field("VaryScale1", "float", "Direction 1 size increment (%)", 0.0, low=-99.0, high=1000.0, box="Instances to Vary"),
     Field("VarySpacing2", "distance", "Direction 2 spacing increment", 0.0, box="Instances to Vary"),
     Field("VaryDepth2", "distance", "Direction 2 depth increment", 0.0, box="Instances to Vary", tip="Added to the seed extrude's depth at each instance"),
     Field("VaryScale2", "float", "Direction 2 size increment (%)", 0.0, low=-99.0, high=1000.0, box="Instances to Vary"),
     Field("Modified", "text", "Modified instances", "", box="Instances to Vary",
           tip="(i,j) Direction 1 offset, Direction 2 offset, depth change, size change % per instance"),
     Field("VaryDims", "text", "Varied dimensions", "", box="Instances to Vary",
           tip="The seed's dimensions with an increment of their own (set on the page)"),
     Field("VarySketch", "bool", "Vary sketch", False, box="Options"),
     Field("GeometryPattern", "bool", "Geometry pattern", True, box="Options"),
     Field("Propagate", "bool", "Propagate visual properties", True, box="Options"),
     *copynames.fields(_older_rules)],
    settling(_linear), first_pick="Direction1")

CIRCULAR = sf.Spec(
    "SWStyle_CircularPatternFeature", "Circular Pattern", "CirPattern",
    "Copies features around an axis.", "FEATURES_CIRCULAR_PATTERN", "PartDesign_PolarPattern",
    [Field("Axis", "pick", "Pattern Axis", tip="An axis, a straight or round edge, or a round face", what=("Edge", "Face"), box="Direction 1"),
     Field("Reverse1", "bool", "Reverse direction", False, box="Direction 1"),
     Field("EqualSpacing", "bool", "Equal spacing", True, box="Direction 1"),
     Field("Angle", "angle", "Angle", 360.0, box="Direction 1"),
     Field("Count1", "int", "Number of instances", 4, box="Direction 1"),
     Field("UseDirection2", "bool", "Direction 2", False, box="Direction 2"),
     Field("Symmetric", "bool", "Symmetric", False, box="Direction 2"),
     Field("EqualSpacing2", "bool", "Equal spacing", True, shown=lambda o: not o.Symmetric, box="Direction 2"),
     Field("Angle2", "angle", "Angle", 360.0, shown=lambda o: not o.Symmetric, box="Direction 2", legacy=0.0),
     Field("Count2", "int", "Number of instances", 2, shown=lambda o: not o.Symmetric, box="Direction 2"),
     *_what_fields(),
     Field("Skip", "text", "Instances to Skip", "", tip="Instance numbers", box="Instances to Skip"),
     Field("VaryInstances", "bool", "Instances to Vary", False, box="Instances to Vary"),
     Field("VarySpacing1", "angle", "Direction 1 spacing increment", 0.0, box="Instances to Vary"),
     Field("VaryDepth1", "distance", "Direction 1 depth increment", 0.0, box="Instances to Vary", tip="Added to the seed extrude's depth at each instance"),
     Field("VaryScale1", "float", "Direction 1 size increment (%)", 0.0, low=-99.0, high=1000.0, box="Instances to Vary"),
     Field("VarySpacing2", "angle", "Direction 2 spacing increment", 0.0, box="Instances to Vary"),
     Field("VaryDepth2", "distance", "Direction 2 depth increment", 0.0, box="Instances to Vary", tip="Added to the seed extrude's depth at each instance"),
     Field("VaryScale2", "float", "Direction 2 size increment (%)", 0.0, low=-99.0, high=1000.0, box="Instances to Vary"),
     Field("Modified", "text", "Modified instances", "", box="Instances to Vary",
           tip="(k,1) angle offset, 0, depth change, size change % per instance (Direction 2: k negative)"),
     Field("VaryDims", "text", "Varied dimensions", "", box="Instances to Vary",
           tip="The seed's dimensions with an increment of their own (set on the page)"),
     Field("VarySketch", "bool", "Vary sketch", False, box="Options"),
     Field("GeometryPattern", "bool", "Geometry pattern", True, box="Options"),
     Field("Propagate", "bool", "Propagate visual properties", True, box="Options"),
     *copynames.fields(_older_rules)],
    settling(_circular), first_pick="Axis")


# --------------------------------------------------------------------------- Mirror
OPEN_ENDS = ("UpToFace", "UpToLast", "UpToFirst")
UP_TO_KINDS = ("ThroughAll",) + OPEN_ENDS


def mirror_plane(obj, sub, body=None):
    """(point, normal) of a mirror face, or an origin / datum plane, or a sketch: its plane, or the plane through one of its
    axes that stands on it."""
    if obj.isDerivedFrom("Sketcher::SketchObject") and (not sub or _sketch_axis(obj, sub) is not None):
        up = obj.Placement.Rotation.multVec(V(0, 0, 1))
        if sub in ("", "N_Axis"):
            return V(obj.Placement.Base), up
        point, way = _sketch_axis(obj, sub)
        return point, way.cross(up).normalize()
    if sub:
        f = obj.Shape.getElement(sub)
        return App.Vector(f.Surface.Position), App.Vector(f.normalAt(0, 0)).normalize()
    if obj.TypeId in ("App::Plane", "PartDesign::Plane"):
        place = obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement
        # The profile, feature tools and stock are in Body coordinates.
        # Datum and origin planes supply a world placement, unlike a face
        # picked directly on the stock. Free-body mirrors stay in world space.
        if body is not None:
            place = body.getGlobalPlacement().inverse().multiply(place)
        return App.Vector(place.Base), place.Rotation.multVec(V(0, 0, 1))
    f = Part.getShape(obj).Faces[0]
    return App.Vector(f.Surface.Position), App.Vector(f.normalAt(0, 0)).normalize()


def _planes_of(obj, field):
    out = []
    for item in (getattr(obj, field, None) or []):
        source, subs = item
        subs = subs if isinstance(subs, (list, tuple)) else [subs]
        for sub in (subs or [""]):
            out.append(mirror_plane(source, sub, obj.getParentGeoFeatureGroup()))
    return out


def _reflect(v, point, normal):
    return v - normal * (2 * v.dot(normal))


def _tool_shape(feature):
    if feature.AddSubShape.isNull():
        return None
    shape = feature.AddSubShape.copy()
    shape.Placement = feature.Placement.multiply(shape.Placement)
    return shape


def _part_of(obj):
    """The shape that all of the picked faces are on, None when they are on more than one."""
    sources = {source for source, _subs in obj.Faces or []}
    return sources.pop().Shape if len(sources) == 1 else None


def _material_of(solids, base):
    """[(solid, subtractive)] of the solids that picked faces close off."""
    walls = []
    for face in base.Faces:
        box = face.BoundBox
        box.enlarge(1e-4)
        walls.append((box, face))
    return [(_longer(solid, walls), subtractive) for solid, subtractive in zip(solids, _all_hollow(solids, base))]


def _all_hollow(solids, base):
    """_hollow of each of the solids. Many are asked in one go: one by one, 200 holes took 5 seconds."""
    if len(solids) > 8:
        try:
            stock = base.Solids
            _made, parts = stock[0].generalFuse(stock[1:] + solids)
            # (what stayed as it was has no pieces)
            inside = {piece.hashCode() for solid, pieces in zip(stock, parts) for piece in pieces or [solid]}
            return [sum(piece.Volume for piece in pieces or [solid] if piece.hashCode() in inside) < solid.Volume * 0.5
                    for solid, pieces in zip(solids, parts[len(stock):])]
        except Exception as _fw_err:
            _fw_log("patterns.py:hollow", _fw_err)
    return [_hollow(solid, base) for solid in solids]


def _longer(solid, walls):
    """The solid of a hole or a boss, a little longer where it ends in a curved wall. Its lid lies in the wall there, and
    FreeCAD can leave a skin or a sliver when two curved faces lie in one another. A hole gets longer in the air, a boss
    in the material that it stands on."""
    step = max(0.01, 1e-3 * solid.BoundBox.DiagonalLength)
    more = []
    for lid in solid.Faces:
        if isinstance(lid.Surface, Part.Plane) or not _in_wall(lid, walls):
            continue
        way = _way_out(lid, [f for f in solid.Faces if not f.isSame(lid)])
        if way is not None:
            more.append(lid.extrude(way * step))
    if not more:
        return solid
    try:
        longer = solid.fuse(more)
        if len(longer.Solids) == 1 and longer.isValid() and longer.Volume > solid.Volume:
            return longer.Solids[0]
    except Exception as _fw_err:
        _fw_log("patterns.py:longer", _fw_err)
    return solid


def _hollow(solid, base):
    """A boss's faces close off material (the copy adds); a pocket's close off a hole (it cuts)."""
    return solid.common(base).Volume < solid.Volume * 0.5


def _apart(faces):
    """The faces in groups that hang together by their edges, in the order they were picked."""
    known, lead = {}, list(range(len(faces)))       # an edge's hash: [(edge, face number)]; a face: one before it in its group

    def first(i):
        while lead[i] != i:
            i = lead[i]
        return i
    for i, face in enumerate(faces):
        for edge in face.Edges:
            same = known.setdefault(edge.hashCode(), [])
            for other, j in same:
                if edge.isSame(other):
                    a, b = sorted((first(i), first(j)))
                    lead[b] = a
                    break
            else:
                same.append((edge, i))
    groups = {}
    for i, face in enumerate(faces):
        groups.setdefault(first(i), []).append(face)
    return list(groups.values())


def faces_solids(faces, older=False, part=None):
    """The solids that the picked faces close off: one for each boss or pocket, also where they stand apart.
    part: the shape they are on. older: one solid of all the faces, as a pattern or mirror from an older file has it until its faces are picked again."""
    if older:
        return [faces_solid(faces)]
    around = _neighbours(part) if part is not None else None
    groups = _apart(faces)
    if len(groups) == 1:
        return _closed(faces, around)
    solids, lids = [], []
    for group in groups:
        # Each must stand for itself: one round end of a slot does not, its rim goes up, over and down again.
        if len(group) == 1 and any(Part.Wire(rim).findPlane() is None and _cornered(rim)
                                   for rim in Part.sortEdges(Part.Shell(group).getFreeEdges().Edges)):
            raise RuntimeError(OPEN_FACES)
        lids.extend(_lids(group, around))
        solids.extend(_closed(group, around))
    if _crossing(solids):       # one inside another, as a pin in a pocket
        return _pieces(faces + lids) or solids
    return solids


def _middle(face):
    """A point of the face, away from its edges, and the direction out of the solid there."""
    u0, u1, v0, v1 = face.ParameterRange
    for a in (0.5, 0.3, 0.7, 0.15, 0.85):
        for b in (0.5, 0.3, 0.7, 0.15, 0.85):
            u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
            if face.isPartOfDomain(u, v):
                return face.valueAt(u, v), face.normalAt(u, v)
    return None


def _in_wall(face, walls):
    """Whether a face of a hole's or a boss's solid is its lid: the part has no face there, only one that it would be a piece of."""
    found = _middle(face)
    if found is None:
        return False
    point = Part.Vertex(found[0])
    return all(wall.distToShape(point)[0] > 1e-5 for box, wall in walls if box.isInside(found[0]))


def _way_out(lid, walls):
    """The direction in which a hole or a boss goes out through its lid: along its walls, or else straight out."""
    found = _middle(lid)
    if found is None:
        return None
    out = found[1].normalize()
    for wall in walls:
        if isinstance(wall.Surface, Part.Cylinder):
            along = V(wall.Surface.Axis).normalize()
            if abs(along.dot(out)) > 0.3:
                return along if along.dot(out) > 0 else along.negative()
    flat = [w.normalAt(0, 0) for w in walls if isinstance(w.Surface, Part.Plane) and abs(w.normalAt(0, 0).dot(out)) < 0.95]
    for normal in flat[1:]:
        along = flat[0].cross(normal)
        if along.Length > 0.1:
            along.normalize()
            if abs(along.dot(out)) > 0.3:
                return along if along.dot(out) > 0 else along.negative()
    return out


def _cornered(rim):
    """Whether edges that follow each other in a closed rim meet at a corner."""
    if len(rim) < 2:
        return False
    ends = []           # (point, direction) where each edge starts, and where it ends
    for edge in rim:
        pair = [(edge.valueAt(p), edge.tangentAt(p)) for p in (edge.FirstParameter, edge.LastParameter)]
        ends.append(pair[::-1] if edge.Orientation == "Reversed" else pair)
    for i, (_start, (end, way)) in enumerate(ends):
        start, after = ends[(i + 1) % len(ends)][0]
        if not end.isEqual(start, 1e-5) or abs(way.normalize().dot(after.normalize())) < 0.999:
            return True
    return False


def _crossing(solids):
    """Whether two of the solids share room."""
    boxes = sorted(((s.BoundBox, s) for s in solids), key=lambda pair: pair[0].XMin)
    for i, (box, solid) in enumerate(boxes):
        for other_box, other in boxes[i + 1:]:
            if other_box.XMin > box.XMax:
                break
            if box.intersect(other_box) and solid.common(other).Volume > 1e-6:
                return True
    return False


def _closed(faces, around=None):
    """The solids of faces that hang together. A boss with a hole deeper than itself is two: the lid under the boss goes
    across the hole, so the boss is what stands on it and the rest of the hole what lies below. So is a pin that stands
    partly in a pocket."""
    lids = _lids(faces, around)
    # (a shell with a curved lid in it could be inside out there: always in pieces)
    if any(not isinstance(lid.Surface, Part.Plane) or _goes_across(lid, faces) for lid in lids):
        pieces = _pieces(faces + lids)
        if pieces and _all_used(faces, pieces):
            return pieces
    return [faces_solid(faces, lids)]


def _goes_across(lid, faces):
    """Whether one of the faces goes through a flat lid, or meets it away from the lid's rim."""
    rim = [(edge.Length, edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)) for edge in lid.Edges]
    base, up = lid.Surface.Position, lid.Surface.Axis
    for face in faces:
        middles = [(edge.Length, edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)) for edge in face.Edges]
        if any(abs(length - other) < 1e-6 and middle.isEqual(point, 1e-6)
               for length, middle in middles for other, point in rim):
            heights = [(point - base).dot(up) for point in [m for _l, m in middles] + [v.Point for v in face.Vertexes]]
            if min(heights) < -1e-6 and max(heights) > 1e-6:
                return True
        elif lid.distToShape(face)[0] < 1e-6:
            return True
    return False


def _all_used(faces, pieces):
    """Whether each face is a wall of one of the pieces: none was left out."""
    walls = [face for piece in pieces for face in piece.Faces]
    for face in faces:
        found = _middle(face)
        if found is None:
            continue
        point = Part.Vertex(found[0])
        if min(wall.distToShape(point)[0] for wall in walls) > 1e-4:
            return False
    return True


def _pieces(faces):
    """The solids that faces which cross each other close off between them."""
    box = Part.makeCompound(faces).BoundBox
    box.enlarge(1.0 + 0.1 * box.DiagonalLength)
    block = Part.makeBox(box.XLength, box.YLength, box.ZLength, V(box.XMin, box.YMin, box.ZMin))
    try:
        made = block.generalFuse(faces)[0]
    except Exception as _fw_err:
        _fw_log("patterns.py:faces in pieces", _fw_err)
        return []
    outside = box.DiagonalLength * (1 - 1e-6)
    return [solid for solid in made.Solids if solid.BoundBox.DiagonalLength < outside and solid.Volume > 1e-9]


def _lids(faces, around=None):
    """A lid over each open rim of the faces. around: _neighbours of the part they are on."""
    lids = []
    free = Part.Shell(faces).getFreeEdges().Edges
    for group in Part.sortEdges(free):
        wire = _own_edges(group, free) if around else Part.Wire(group)
        lid = _curved_lid(wire, faces, around) if around else None
        if lid is None:
            try:
                lid = Part.Face(wire)
            except Exception:
                try:
                    lid = Part.makeFilledFace(wire.Edges)
                except Exception as error:
                    raise RuntimeError(OPEN_FACES) from error
        lids.append(lid)
    return lids


def _own_edges(rim, free):
    """The wire of a rim. Part.sortEdges makes some edges anew: the faces' own ones, which know their faces, are taken."""
    own = []
    for edge in rim:
        middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
        own.append(next((e for e in free if e.isSame(edge) or abs(e.Length - edge.Length) < 1e-6 and
                         e.valueAt((e.FirstParameter + e.LastParameter) / 2).isEqual(middle, 1e-6)), edge))
    try:
        wire = Part.Wire(own)
        return wire if wire.isClosed() else Part.Wire(rim)
    except Exception as _fw_err:
        _fw_log("patterns.py:rim", _fw_err)
        return Part.Wire(rim)


def _neighbours(shape):
    """{an edge's hash: [(edge, face)]} of the part."""
    found = {}
    for face in shape.Faces:
        for edge in face.Edges:
            found.setdefault(edge.hashCode(), []).append((edge, face))
    return found


def _curved_lid(wire, faces, around):
    """The lid over a rim in a curved wall (a hole in a pipe) follows the wall. One that is flat, or a guess, stays below
    it, and a copy of the hole was then closed off by a thin skin. None: the rim is not in one curved wall."""
    wall = None
    for edge in wire.Edges:
        others = [face for e, face in around.get(edge.hashCode(), ()) if e.isSame(edge)
                  and not any(face.isSame(f) for f in faces)]
        if len(others) != 1 or wall is not None and not wall.isSame(others[0]):
            return None
        wall = others[0]
    if wall is None or isinstance(wall.Surface, Part.Plane):
        return None
    if wire.findPlane() is not None:
        # a round rim in a sphere; the end of a chamfer or a fillet has a flat lid
        outer = wall.OuterWire
        if not any(not w.isSame(outer) and all(any(e.isSame(r) for r in wire.Edges) for e in w.Edges) for w in wall.Wires):
            return None
    try:
        lid = Part.Face(wall.Surface, wire.copy())      # (a copy: this and validate() write into the edges)
        if not lid.isValid():
            lid.validate()
        plain = Part.makeFilledFace(wire.Edges)
        return lid if lid.isValid() and 0.5 < lid.Area / plain.Area < 2.0 else None
    except Exception as _fw_err:
        _fw_log("patterns.py:curved lid", _fw_err)
        return None


def faces_solid(faces, lids=None):
    """The solid a boss's or a pocket's faces close off: the faces and a lid over their open
    rim (SolidWorks' Faces to Mirror works on faces of a dumb solid this way)."""
    shell = Part.Shell(faces + (_lids(faces) if lids is None else lids))
    from . import safesolid
    solid = safesolid.solid(shell)
    try:
        solid.fix(1e-6, 1e-6, 1e-6)
    except Exception as _fw_err:
        _fw_log("patterns.py:1171", _fw_err)
    if not solid.isValid() or solid.Volume < 1e-9:
        solid = Part.makeSolid(shell)
        if solid.Volume < 0:
            solid.reverse()
    if not solid.isValid() or solid.Volume < 1e-9:
        raise RuntimeError(OPEN_FACES)
    return solid


OPEN_FACES = "The faces do not close off a solid. Select the other faces of the feature too."


def open_faces(faces, older=False):
    """What to say while the faces picked so far do not close off a solid, else None."""
    try:
        if faces:
            faces_solids(faces, older)
        return None
    except Exception:
        return OPEN_FACES


def _mirror(obj, base):
    planes = _planes_of(obj, "Plane")
    if not planes:
        return None, None
    point, normal = planes[0]
    second = _planes_of(obj, "Plane2")

    def about(shape, p, n):
        return shape.mirror(p, n)

    tools = []          # (shape to copy, subtractive)
    if not _copies_all(obj):
        for feature in [f for f in (obj.Features or []) if not hasattr(f, "AddSubShape") and getattr(f, "Originals", None)]:
            # a FreeCAD pattern: its seeds plus the material its copies added or took away
            seeds = [(_tool_shape(seed), _subtractive(seed)) for seed in feature.Originals if hasattr(seed, "AddSubShape")]
            before = feature.BaseFeature.Shape if feature.BaseFeature is not None else Part.Shape()
            tools.extend((shape, subtractive, False) for shape, subtractive in seeds + _changed(feature, before)
                         if shape is not None)
    whole = _copies_all(obj)
    seeds, regions = _fold_dressups(_listed(obj), whole, _copies_full(obj)) if whole else _own_end_regions(_listed(obj), whole)
    orders = {}         # number of the tool: the place of its feature in the body
    for region in regions:
        orders[len(tools)] = getattr(region, "order", None)
        tools.append((region[0], region[1], False))
    ends = _ends_of(obj, seeds)
    for name, end in ends.items():      # what the mirror turns round goes the other way, not to the same plane
        if isinstance(end, tuple) and any(abs(_way_of(obj.Document.getObject(name)).dot(n)) > 1e-6 for _p, n in planes[:1] + second):
            ends[name] = AS_IT_IS
    for feature in seeds:
        grown = None
        orders[len(tools)] = _rank(feature)
        if not obj.GeometryPattern and str(getattr(feature, "Type", "")) in UP_TO_KINDS:
            grown = _regrown_by(feature, lambda sh: about(sh, point, normal), lambda d: _reflect(d, point, normal), end=ends.get(feature.Name))
            if grown is not None:
                tools.append((grown, _subtractive(feature), feature))
                continue
        shape = _tool_shape(feature)
        if shape is not None:
            tools.append((shape, _subtractive(feature), False))
    faces = [shape for _, shape in sf.elements(obj, "Faces") if shape.ShapeType == "Face"]
    if faces:
        solids = faces_solids(faces, _older_faces(obj), _part_of(obj))
        if _older_faces(obj):
            tools.extend((solid, _hollow(solid, base), False) for solid in solids)
        else:
            tools.extend((solid, subtractive, False) for solid, subtractive in _material_of(solids, base))
    if obj.Whole:
        tools.append((base, False, False))
    base, made = _mirror_bodies(obj, base, (point, normal), second)
    adds, cuts = [], []
    rows = []           # the copies of each tool
    for number, (shape, subtractive, grown) in enumerate(tools):
        copies = [shape if grown else about(shape, point, normal)]
        images = [None if grown else shape]         # what each copy is the mirror image of
        for p2, n2 in second:
            if grown is not False:
                # (shape is the copy already made about the first plane: the seed is made again
                # about the second one, which was missing; the copy of the copy follows below)
                again = _regrown_by(grown, lambda sh, p2=p2, n2=n2: about(sh, p2, n2),
                                    lambda d, n2=n2: _reflect(d, p2, n2), end=ends.get(grown.Name))
                image = None
                if again is None:
                    image = _tool_shape(grown)
                    again = about(image, p2, n2) if image is not None else None
                if again is not None:
                    copies.append(again)
                    images.append(image)
            else:
                copies.append(about(shape, p2, n2))
                images.append(shape)
            if not getattr(obj, "SeedOnly", False):     # Mirror seed only: no copy of the first copy (pkg125)
                copies.append(about(copies[0], p2, n2))
                images.append(shape)
        for k, (copy, image) in enumerate(zip(copies, images), start=2):
            named(copy, obj, k, image)
        rows.append([_tool(copy, subtractive, order=orders.get(number)) for copy in copies])
    if _copies_full(obj) and len({len(row) for row in rows}) == 1:
        rows = list(zip(*[_in_order(column) for column in zip(*rows)]))
    for row in rows:
        for shape, subtractive in row:
            (cuts if subtractive else adds).append(shape)
    result, tool = _combine(base, adds, cuts)
    if made and result is None:
        return base, Part.makeCompound(made)
    if made:
        tool = Part.makeCompound(made + ([tool] if tool is not None else []))
    return result, tool


def _mirror_bodies(obj, base, plane, second=()):
    """Bodies to Mirror picked one by one in a multibody part (a face, edge or vertex of each): a copy of
    each picked body only, about the secondary plane too. Merge solids on: the copies fuse with the body
    they came from (when they touch); off: each copy is a body of its own (SolidWorks).
    Returns (the part with the copies, the copies)."""
    picked = _bodies(obj, base)
    if not picked:
        return base, []
    merge = getattr(obj, "MergeSolids", True)
    out, made = [], []
    for solid in base.Solids:
        if not any(solid.isSame(p) for p in picked):
            out.append(solid)
            continue
        copies = [solid.mirror(*plane)]
        for plane2 in second:
            copies.append(solid.mirror(*plane2))
            if not getattr(obj, "SeedOnly", False):
                copies.append(copies[0].mirror(*plane2))
        for number, copy in enumerate(copies, start=2):
            named(copy, obj, number, solid)
        made.extend(copies)
        bodies = [solid]
        for copy in copies:
            touching = [b for b in bodies if b.distToShape(copy)[0] < 1e-6] if merge else []
            if not touching:
                bodies.extend(copy.Solids)
                continue
            fused = copy.fuse(touching)
            try:
                fused = tidy(fused)
            except Exception as _fw_err:
                _fw_log("patterns.py:1261", _fw_err)
            bodies = [b for b in bodies if not any(b is t for t in touching)] + fused.Solids
        out.extend(bodies)
    return bodynames.compound(out), made


MIRROR = sf.Spec(
    "SWStyle_MirrorFeature", "Mirror", "Mirror",
    "Mirrors features, faces or the body about a face or plane.", "FEATURES_MIRROR", "PartDesign_Mirrored",
    [Field("Plane", "pick", "Mirror Face/Plane", tip="A flat face or a plane", what=("Face",), box="Mirror Face/Plane"),
     Field("Plane2", "pick", "Secondary Mirror Face/Plane", tip="A second flat face or plane: the copies are mirrored about it too",
           what=("Face",), box="Secondary Mirror Face/Plane", optional=True),
     Field("SeedOnly", "bool", "Mirror seed only", False, box="Secondary Mirror Face/Plane"),
     Field("Features", "pick", "Features to Mirror", tip="Pick the features in the tree", what="Feature", many=True, optional=True),
     Field("Faces", "pick", "Faces to Mirror", tip="The faces of a boss or a pocket", what=("Face",), many=True, optional=True),
     Field("Whole", "bool", "Bodies to Mirror", False),
     Field("Bodies", "pick", "Solid Bodies to Mirror", tip="Pick a face of each body to mirror",
           what=("Face", "Edge", "Vertex"), many=True, optional=True),
     Field("MergeSolids", "bool", "Merge solids", True),
     Field("GeometryPattern", "bool", "Geometry pattern", False, box="Options"),
     Field("Propagate", "bool", "Propagate visual properties", True, box="Options"),
     *copynames.fields(_older_rules)],
    settling(_mirror), first_pick="Plane")


ALL = [CURVE_DRIVEN, SKETCH_DRIVEN, TABLE_DRIVEN, FILL, LINEAR, CIRCULAR, MIRROR]


class MirrorCommand(sf.Command):
    """SolidWorks' Mirror is live in a part of surface bodies only: Bodies to Mirror takes them (the
    car body's half surface, mirrored and then knitted). Without a solid it opens FreeWorks' Mirror page
    (mirrorpm), which mirrors bodies outside the PartDesign body."""

    def IsActive(self):
        import FreeCADGui as Gui
        doc = App.ActiveDocument
        if doc is None or Gui.Control.activeDialog():
            return False
        return sf.ready(self.spec, doc) or bool(self._free(doc))

    @staticmethod
    def _free(doc):
        from . import mirrorpm
        body = sf.body_of(doc)
        return [o for o in doc.Objects if mirrorpm.free_body(o, body)]

    def Activated(self):
        import FreeCADGui as Gui
        doc = App.ActiveDocument
        body = sf.body_of(doc)
        if body is not None and sf.has_solid(body):
            picks = []
            for entry in Gui.Selection.getSelectionEx(doc.Name):
                for sub in (entry.SubElementNames or ("",)):
                    picks.append((entry.Object, sub))
            result = super().Activated()
            if picks:
                self._feed_later(picks)
            return result
        Gui.runCommand("SWStyle_Mirror", 0)

    @staticmethod
    def _feed_later(picks, tries=10):
        """pkg111: the Plane field takes faces only, so a plane picked before the command (Right
        Plane, a datum plane) was dropped and the page opened with Mirror Face/Plane empty. The
        page takes the picks once it is open, as SolidWorks fills its boxes from the pre-selection."""
        from PySide import QtCore

        def feed():
            import FreeCADGui as Gui
            from . import mirrorpm
            try:
                panel = Gui.Control.activeDialog() and getattr(mirrorpm, "_current", None)
            except Exception:
                panel = None
            if panel is None or not hasattr(panel, "_add"):
                if tries > 0:
                    MirrorCommand._feed_later(picks, tries - 1)
                return
            if panel.plane is not None:
                return
            try:
                for obj, sub in picks:
                    panel._add(obj, sub)
                panel.update()
                Gui.Selection.clearSelection()
            except Exception as error:
                App.Console.PrintLog("FreeCAD Mirror: pre-picks: %r\n" % error)
        QtCore.QTimer.singleShot(100, feed)


# --------------------------------------------------------------------------- Propagate visual properties
def _app_colour(app):
    return tuple(round(c, 4) for c in tuple(app.DiffuseColor)[:3])


def recolour(obj):
    """Propagate visual properties on every rebuild (not only when the PM closes): the faces of the
    copies (inside the boxes of the feature's AddSubShape solids) take the seed features' colour,
    the rest the part's. Off, the feature is one colour again."""
    vobj = getattr(obj, "ViewObject", None)
    if vobj is None or "Propagate" not in obj.PropertiesList or obj.Shape.isNull():
        return False
    try:
        apps = list(vobj.ShapeAppearance)
    except Exception:
        return False
    sources = [o for o in (getattr(obj, "Features", None) or getattr(obj, "Originals", None) or [])]
    if "Faces" in obj.PropertiesList:
        sources += [o for o, _subs in (obj.Faces or [])]
    # the part's colour: the feature before, going back past the seeds (a seed is often just before)
    base_obj = getattr(obj, "BaseFeature", None)
    seen = 0
    while base_obj is not None and base_obj in sources and seen < 100:
        base_obj = getattr(base_obj, "BaseFeature", None)
        seen += 1
    try:
        base_app = base_obj.ViewObject.ShapeAppearance[0] if base_obj is not None else apps[0]
    except Exception:
        base_app = apps[0]
    if not obj.Propagate:
        if len(apps) > 1 or _app_colour(apps[0]) != _app_colour(base_app):
            vobj.ShapeAppearance = [base_app]
        return True
    colour = None
    for src in sources:
        try:
            app = src.ViewObject.ShapeAppearance[0]
        except Exception:
            continue
        if _app_colour(app) != _app_colour(base_app):
            colour = app
            break
    if colour is None:
        if len(apps) > 1:
            vobj.ShapeAppearance = [base_app]
        return True
    tool = getattr(obj, "AddSubShape", None)
    if tool is None or tool.isNull():
        return False
    tool = tool.copy()
    tool.Placement = obj.Placement.multiply(tool.Placement)
    pieces = list(tool.Solids or [tool])
    for src in sources:                 # the seeds themselves (AddSubShape holds only the copies)
        for seed, _cut in tools_of(src):
            pieces += list(seed.Solids or [seed])
    boxes = []
    for piece in pieces:
        box = piece.BoundBox
        box.enlarge(1e-3)
        boxes.append((box.XMin, box.XMax, box.YMin, box.YMax, box.ZMin, box.ZMax))

    def inside(face):
        fb = face.BoundBox          # a copy's face lies wholly in its copy's box (cheaper than CenterOfMass)
        for x0, x1, y0, y1, z0, z1 in boxes:
            if x0 <= fb.XMin and fb.XMax <= x1 and y0 <= fb.YMin and fb.YMax <= y1 and z0 <= fb.ZMin and fb.ZMax <= z1:
                return True
        return False
    want = [colour if inside(f) else base_app for f in obj.Shape.Faces]
    if len(want) != len(apps) or any(_app_colour(a) != _app_colour(b) for a, b in zip(want, apps)):
        vobj.ShapeAppearance = want
    return True


class _Recolour:
    """Re-applies Propagate visual properties after each rebuild of a pattern or mirror (a Count
    change, a seed edit): the new instances keep the seed's colour."""

    def __init__(self):
        self.pending = set()

    def slotRecomputedObject(self, obj):
        try:
            if "Propagate" not in obj.PropertiesList:
                return
            key = (obj.Document.Name, obj.Name)
        except Exception:
            return
        if key in self.pending:
            return
        self.pending.add(key)
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda k=key: self.run(k))
        except Exception:
            self.run(key)

    def run(self, key):
        self.pending.discard(key)
        try:
            doc = App.getDocument(key[0])
            obj = doc.getObject(key[1]) if doc is not None else None
            if obj is not None:
                recolour(obj)
        except Exception as _fw_err:
            _fw_log("patterns.py:1459", _fw_err)


_OBSERVER = []


def watch_colours():
    if not _OBSERVER:
        _OBSERVER.append(_Recolour())
        App.addDocumentObserver(_OBSERVER[0])


# --------------------------------------------------------------------------- FreeCAD's patterns that would do nothing
# FreeCAD's LinearPattern, PolarPattern and Mirrored copy nothing of a Pad or Pocket made from
# anything but a plain sketch (Selected Contours, From: Offset, Thin Feature: FreeWorks' profile
# object). FreeWorks' own pattern copies them; a FreeCAD pattern of such a seed becomes one.
def odd_profile(feature):
    """True for a Pad / Pocket whose profile is not a sketch (FreeCAD's patterns skip it)."""
    prof = getattr(feature, "Profile", None)
    src = prof[0] if isinstance(prof, (list, tuple)) and prof else prof
    if src is None or not hasattr(feature, "AddSubShape"):
        return False
    return src.TypeId != "Sketcher::SketchObject"


def stock_misses(feature):
    """True for a feature that FreeCAD's own patterns and mirror do not copy, or copy wrong without a message: an
    odd_profile, a pattern or mirror, a sheet metal feature, and a FreeWorks feature FreeCAD takes for a boss although
    it takes away."""
    if odd_profile(feature) or is_copier(feature) or smcopies.changes(feature):
        return True
    return feature.TypeId == "PartDesign::FeatureAdditivePython" and _subtractive(feature)


def _link(value):
    """(obj, [subs]) of a FreeCAD link property value, or None."""
    if not value:
        return None
    if isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], tuple):
        o, subs = value
    else:
        o, subs = value[0] if isinstance(value, list) else value, [""]
    subs = list(subs) if isinstance(subs, (list, tuple)) else [subs]
    return o, subs or [""]


def _stock_values(old):
    """(spec, {field: value}) for FreeWorks' own feature doing what the FreeCAD pattern old asks."""
    originals = [f for f in old.Originals]
    if old.TypeId == "PartDesign::Mirrored":
        o, subs = _link(old.MirrorPlane)
        return MIRROR, {"Plane": [(o, subs)], "Features": originals}
    count = max(int(old.Occurrences), 1)
    mode = str(getattr(old, "Mode", "Extent"))
    if old.TypeId == "PartDesign::LinearPattern":
        o, subs = _link(old.Direction)
        if mode == "Spacing":
            spacing = float(old.Offset)
        else:
            spacing = float(old.Length) / (count - 1) if count > 1 else float(old.Length)
        values = {"Direction1": [(o, subs)], "Reverse1": bool(old.Reversed), "Spacing1": spacing,
                  "Count1": count, "Features": originals}
        second = _link(getattr(old, "Direction2", None))
        count2 = int(getattr(old, "Occurrences2", 1) or 1)
        if second is not None and second[0] is not None and count2 > 1:
            if str(getattr(old, "Mode2", "Spacing")) == "Spacing":
                spacing2 = float(old.Offset2)
            else:
                spacing2 = float(old.Length2) / (count2 - 1)
            values.update({"UseDirection2": True, "Direction2": [(second[0], second[1])],
                           "Reverse2": bool(old.Reversed2), "Spacing2": spacing2, "Count2": count2})
        return LINEAR, values
    o, subs = _link(old.Axis)
    if mode == "Spacing":
        return CIRCULAR, {"Axis": [(o, subs)], "Reverse1": bool(old.Reversed), "EqualSpacing": False,
                          "Angle": float(old.Offset), "Count1": count, "Features": originals}
    return CIRCULAR, {"Axis": [(o, subs)], "Reverse1": bool(old.Reversed), "EqualSpacing": True,
                      "Angle": float(old.Angle), "Count1": count, "Features": originals}


def _take_stock(old, new):
    """The values of the FreeCAD pattern old, on FreeWorks' own feature new."""
    for name, value in _stock_values(old)[1].items():
        try:
            setattr(new, name, value)
        except Exception:
            if name == "Features":
                setattr(new, name, [(f, [""]) for f in value])
            else:
                raise


def own_for_stock(old):
    """Swaps FreeCAD's pattern old for FreeWorks' own doing the same, in its place; returns it."""
    from . import refplane
    spec = _stock_values(old)[0]
    body = refplane.body_of(old.Document)
    for b in old.Document.Objects:
        if b.TypeId == "PartDesign::Body" and old in b.Group:
            body = b
    new = replace_feature(body, old, spec.type, spec, spec.internal)
    new.touch()
    return new


def _in_edit(obj):
    try:
        import FreeCADGui as Gui
        vp = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        return vp is not None and editobj.of(vp) is obj
    except Exception:
        return False


class _StockWatch:
    """A FreeCAD pattern of a seed it cannot copy (odd_profile) becomes FreeWorks' own once its
    task panel has closed: the stock commands, scripts and files saved before."""

    def __init__(self):
        self.busy = False

    def slotRecomputedDocument(self, doc):
        if self.busy:
            return
        try:
            todo = [o for t in STOCK_PATTERNS for o in doc.findObjects(t)
                    if o.TypeId == t and any(odd_profile(f) for f in o.Originals)]
        except Exception:
            return
        if not todo:
            return
        from PySide import QtCore
        name = doc.Name
        QtCore.QTimer.singleShot(300, lambda: self._swap(name))

    def _swap(self, name, tries=0):
        try:
            doc = App.getDocument(name)
        except Exception:
            return
        todo = [o for o in doc.Objects if o.TypeId in STOCK_PATTERNS and any(odd_profile(f) for f in o.Originals)]
        if not todo:
            return
        if any(_in_edit(o) for o in todo):
            if tries < 240:
                from PySide import QtCore
                QtCore.QTimer.singleShot(500, lambda: self._swap(name, tries + 1))
            return
        self.busy = True
        try:
            for o in todo:
                try:
                    own_for_stock(o)
                except Exception as error:
                    App.Console.PrintWarning("FreeCAD: %s kept as FreeCAD's pattern: %s\n" % (o.Label, error))
            doc.recompute()
        finally:
            self.busy = False


_STOCK = []


def watch_stock():
    if not _STOCK:
        _STOCK.append(_StockWatch())
        App.addDocumentObserver(_STOCK[0])


def register():
    import FreeCADGui as Gui
    watch_colours()
    watch_stock()
    for spec in ALL:
        if spec is MIRROR:
            try:
                if spec.command not in Gui.listCommands():
                    Gui.addCommand(spec.command, MirrorCommand(spec))
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Mirror command not added (%s)\n" % error)
            continue
        sf.register(spec)


# pkg464: OK needs something to pattern on every pattern page (it made an empty Curve-Pattern / Sketch-Pattern
# feature and undo step before); Fill Pattern's "Create seed cut" makes its own seed
def _need_something(o):
    if getattr(o, "Seed", "") == "Create seed cut":
        return None
    if any(getattr(o, f, None) for f in ("Features", "Faces", "Bodies")):
        return None
    return "Select the features, faces or bodies to pattern."


def _same_body(obj, pairs, pick):
    """The pick in a Bodies box that is on the same body as this one, or None."""
    from .patternscope import body_of
    base = getattr(obj, "BaseFeature", None)
    if base is None:
        return None
    solids = base.Shape.Solids

    def number(pair):
        try:
            return body_of(solids, pair[0].Shape.getElement(pair[1]))
        except Exception:
            return None
    mine = number(pick)
    return next((p for p in pairs if number(p) == mine), None) if mine is not None else None


for _spec in (SKETCH_DRIVEN, CURVE_DRIVEN, TABLE_DRIVEN, FILL):
    for _f in _spec.fields:
        if _f.name == "Bodies":
            _f.same, _f.clicks_only = _same_body, True
        elif _f.name == "Faces":
            _f.same = _another_face


for _spec in (SKETCH_DRIVEN, CURVE_DRIVEN, FILL, LINEAR, CIRCULAR):
    if getattr(_spec, "need", None) is None:
        _spec.need = _need_something


def _settled(need, extra=None):
    """The page's last question before OK. Nothing missing: a box that lost its pick and is still empty
    (lostpicks) is empty on purpose from now on."""
    def ask(o):
        text = (extra(o) if extra is not None else None) or need(o) or open_faces(
            [shape for _o, shape in sf.elements(o, "Faces") if shape.ShapeType == "Face"], _older_faces(o))
        if not text:
            lostpicks.settle(o)
        return text
    return ask


def _second_curve(o):
    if o.UseDirection2 and not o.Curve2:
        return "Select the curve for Direction 2, or clear Direction 2."
    return None


def _some_points(o):
    if any(getattr(o, f, None) for f in ("Features", "Faces", "Bodies")) and len(_table(o.Points)) < 2:
        return "Type X and Y of at least one copy in the table."
    return None


CURVE_DRIVEN.need = _settled(CURVE_DRIVEN.need, _second_curve)
TABLE_DRIVEN.need = _settled(TABLE_DRIVEN.need, _some_points)
for _spec in (SKETCH_DRIVEN, FILL):
    _spec.need = _settled(_spec.need)
for _spec in (LINEAR, CIRCULAR, MIRROR, CURVE_DRIVEN, SKETCH_DRIVEN, TABLE_DRIVEN, FILL):
    _spec.compute = lostpicks.checked(_spec.compute)
    _spec.relisted = relisted


def _curve_route(obj, active, holder, element):
    """pkg464: Pattern Direction takes curves and edges; a face clicked while it is active (the seed, as
    SolidWorks' next box) goes to Features to pattern."""
    if active == "Curve" and element.startswith("Face"):
        return "Features"
    return active


if getattr(CURVE_DRIVEN, "route", None) is None:
    CURVE_DRIVEN.route = _curve_route
if getattr(FILL, "route", None) is None:
    from . import fillpm
    fillpm.install(FILL)


# FreeCAD 26.3+: plain Curve / Sketch Driven Patterns as FreeCAD's own PathPattern / PointPattern
# (patterns263; Mod/FreeWorks NativeCurveSketchPattern, off by default; nothing on 1.1.x)
try:
    from . import patterns263 as _p263
    _p263.install()
except Exception as _fw_err:
    _fw_log("patterns.py:patterns263", _fw_err)
