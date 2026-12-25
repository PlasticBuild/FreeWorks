# SPDX-License-Identifier: LGPL-2.1-or-later
"""Picks in the coordinates of the feature that reads them.

FreeCAD gives a shape in the coordinates of the container its object is in: a pad in its body's, a body in
its group's, a surface beside the bodies in the document's. getGlobalPlacement() is always in the document's.
While every body stands at the origin these are the same. In a moved or turned body, or in a turned group,
they are not, and a feature that mixes them builds in the wrong place without a message.

Here every pick is handed over in one set of coordinates, the reading feature's own:
- a feature of a body works in the body's coordinates;
- a surface, curve or mid-surface beside the bodies works in the coordinates of what it was made from (its
  first pick), and its Placement puts the result there. It comes out the same however the part stands, and
  it goes along when the part is moved (mustExecute).

One exception: FreeCAD's own features (an extrude Up To Surface, a sketch on a face) read an object beside the body
as if its shape were given in the body's coordinates. A surface one of them uses directly gets the Placement that
makes this come out right (none, for a surface made from the same body), and stands away from a moved part.

FwFrame, a hidden property, keeps the placement this module gave such a surface. A move made by hand is what
its Placement has on top of that, and it is kept. FwPlace, hidden too, is the Placement the surface was left with,
that move included: a surface that is moved together with its part, or put in a group without moving in the view,
stands where the part takes it anyway, and that is no move by hand. A surface without FwFrame was made by an
earlier version: its shape is in its first pick's coordinates while its Placement does not say so. shape() reads
it where it belongs.
"""

import functools

import FreeCAD as App
import Part

FRAME = "FwFrame"
IN_DOCUMENT = "FwInDocument"      # hidden, on a 3D sketch: its points were solved where the model stands in the document
PLACE = "FwPlace"
MADE_AT = "FwMadeAt"      # hidden: where a part stood when its first feature was made from something outside it
NEAR = 1e-9
MOVED = 1e-7        # two places further apart than this are two places
# the links FreeCAD's own body features, datums and sketches are worked out from
NATIVE_LINKS = ("UpToFace", "UpToFace2", "UpToShape", "UpToShape2", "AttachmentSupport", "Support", "Profile", "Spine",
                "AuxiliarySpine", "Sections", "ReferenceAxis", "Axis", "Direction", "Direction2", "MirrorPlane",
                "NeutralPlane", "PullDirection")
NOT_NATIVE = ("PartDesign::Body", "PartDesign::FeatureBase", "PartDesign::SubShapeBinder")

_FW_SEEN = set()
_reading = []
_handed = {}        # the last shapes handed over: the source's own, the move, the shape given
_stood = {}         # how a feature's picks stood to it when it was worked out (this session)


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


# --------------------------------------------------------------------------- where things stand
def _placed(obj):
    return obj is not None and hasattr(obj, "Placement") and hasattr(obj, "getGlobalPlacement")


def holder(obj):
    """The document place of the coordinates obj's shape is given in (its body's, its group's)."""
    if not _placed(obj):
        return App.Placement()
    return obj.getGlobalPlacement().multiply(obj.Placement.inverse())


def _from(obj):
    """The names of the pick properties a surface beside the bodies takes its coordinates from, in order, or
    None for an object that has a container's coordinates. The feature's class gives them as FRAME_FROM."""
    names = getattr(getattr(obj, "Proxy", None), "FRAME_FROM", None)
    return names(obj) if callable(names) else names


def picks_of(spec):
    """FRAME_FROM of a simplefeature Spec: its pick boxes, the ones it cannot do without first."""
    picks = [f for f in spec.fields if f.kind == "pick"]
    return tuple(f.name for f in sorted(picks, key=lambda f: bool(f.optional))) or None


def _links_to(value, obj):
    """True when a link property's value (a link, a list, with or without element names) holds obj."""
    if isinstance(value, (list, tuple)):
        return any(_links_to(v, obj) for v in value)
    return value is obj


def _native_reader(obj):
    """A feature FreeCAD itself works out from obj, a surface or curve beside its body, or None. FreeCAD reads such
    an object as if it were given in the body's coordinates, wherever the body stands."""
    for other in obj.InList:
        if (not other.TypeId.startswith(("PartDesign::", "Sketcher::")) or other.TypeId in NOT_NATIVE
                or hasattr(other, "Proxy")):
            continue
        body = other.getParentGeoFeatureGroup()
        if body is None or body.TypeId != "PartDesign::Body":
            continue
        if any(_links_to(getattr(other, name, None), obj) for name in NATIVE_LINKS):
            return other
    return None


def _older_base(obj):
    """True for a surface body closed to a solid (a knit) that an earlier version made and started a part from. What it
    is worked out in must not change: the part would jump."""
    return FRAME not in obj.PropertiesList and any(
        body.TypeId == "PartDesign::Body" and body.BaseFeature is obj for body in obj.InList)


def _start(obj, src):
    """The first feature of obj's part when the part was made from src, else None. FreeCAD gives it the geometry of src
    with a Placement of its own: the place src had when the part was made, wherever src or the part goes later."""
    body = obj.getParentGeoFeatureGroup() if _from(obj) is None else None
    if body is None or getattr(body, "BaseFeature", None) is not src:
        return None
    return next((o for o in body.Group if o.TypeId == "PartDesign::FeatureBase"), None)


def _first(obj):
    """The first object picked."""
    for name in _from(obj) or ():
        value = getattr(obj, name, None)
        while isinstance(value, (list, tuple)):
            value = value[0] if value else None
        if value is not None:
            return value
    return None


def _source(src):
    """The document place of the coordinates that what is made from src stays in."""
    if _from(src) is not None:
        return own(src).multiply(_by_hand(src))
    if getattr(src, "TypeId", "") == "PartDesign::Body" or (_placed(src) and src.TypeId.startswith("Part::")):
        return src.getGlobalPlacement()         # goes along when the body, or the imported surface, is moved
    return holder(src)


def _before(src):
    """The same as an earlier version had it: the coordinates src's container gave its shape in."""
    first = _first(src)
    return holder(src) if first is None or FRAME in src.PropertiesList else _before(first)


def own(obj):
    """The document place of the coordinates obj is worked out in."""
    if _from(obj) is None:
        return holder(obj)
    first = _first(obj)
    if first is None:
        return holder(obj)
    return _before(first) if _older_base(obj) else _source(first)


def _given(obj):
    return getattr(obj, FRAME) if FRAME in obj.PropertiesList else App.Placement()


def _frame(obj):
    """The placement obj gets from what it was made from. With one of FreeCAD's own features made from it, obj
    stands where that feature reads it right, as it always did."""
    frame = holder(_native_reader(obj) or obj).inverse().multiply(own(obj))
    return App.Placement() if frame.isIdentity(NEAR) else frame


def _by_hand(obj):
    """The move someone gave the surface on top of the place it was put in."""
    given, now = _given(obj), obj.Placement
    last = getattr(obj, PLACE) if PLACE in obj.PropertiesList else given
    kept = given.inverse().multiply(last)
    if now.isSame(last, NEAR) or now.isSame(_frame(obj).multiply(kept), MOVED):
        return kept             # nobody moved it, or it was taken along
    return given.inverse().multiply(now)


def _where(src):
    """The document place that takes Part.getShape(src) to where src belongs."""
    if _from(src) is None or _first(src) is None:
        return holder(_model_of(src) or src)
    if FRAME not in src.PropertiesList:
        return _before(_first(src))
    return own(src).multiply(_given(src).inverse())


def _model_of(src):
    """What a 3D sketch in no body, not solved since an earlier version made it, is tied to; None for anything else.
    That version took the corners it is on in the coordinates of their own body. Solved once, its points are in the
    document's (Sketch3D.execute adds IN_DOCUMENT)."""
    if not hasattr(src, "SketchState") or IN_DOCUMENT in src.PropertiesList or holder(src) != App.Placement():
        return None
    return next(iter(getattr(src, "References", None) or ()), None)


def _same_place(obj, src):
    """True without any arithmetic for the usual pick: a feature of the same body."""
    if _from(obj) is not None or _from(src) is not None:
        return False
    try:
        mine = obj.getParentGeoFeatureGroup()
        return mine is not None and mine is src.getParentGeoFeatureGroup()
    except Exception:
        return False


def _begins(obj):
    """The part that obj is the first feature of, or None. A part that starts from a solid begins with that solid."""
    body = obj.getParentGeoFeatureGroup()
    if body is None or body.TypeId != "PartDesign::Body" or body.BaseFeature is not None:
        return None
    return body if next((o for o in body.Group if o.isDerivedFrom("PartDesign::Feature")), None) is obj else None


def _read_in(obj):
    """own(obj), except for the feature a part begins with: a part moved by hand afterwards stays moved, so the move is
    not taken out of what that feature is made from."""
    if _from(obj) is None:
        body = _begins(obj)
        if body is not None:
            at = getattr(obj, MADE_AT) if MADE_AT in obj.PropertiesList else App.Placement()
            return body.getGlobalPlacement().multiply(body.Placement.inverse()).multiply(at)
    return own(obj)


def made_at(obj, body):
    """Called for a new feature: notes where its part stands, if it begins a part that was moved already."""
    if not body.Placement.isIdentity(NEAR) and _begins(obj) is not None:
        obj.addProperty("App::PropertyPlacement", MADE_AT, "Base", "Where the part stood when it was begun")
        obj.setPropertyStatus(MADE_AT, "Hidden")
        setattr(obj, MADE_AT, body.Placement)


def between(obj, src):
    """The placement that takes Part.getShape(src) into obj's own coordinates, or None when they agree."""
    if obj is None or src is None or _same_place(obj, src):
        return None
    try:
        start = _start(obj, src)
        if start is not None:           # the solid the part was made from
            move = start.Placement.multiply(src.Placement.inverse())
        else:
            move = _read_in(obj).inverse().multiply(_where(src))
    except Exception as error:
        _fw_log("ownframe.py:between", error)
        return None
    return None if move.isIdentity(NEAR) else move


# --------------------------------------------------------------------------- reading picks
class reading:
    """with reading(obj): shape() and placement() answer in obj's own coordinates."""

    def __init__(self, obj):
        self.obj = obj

    def __enter__(self):
        _reading.append(self.obj)
        return self.obj

    def __exit__(self, *_error):
        _reading.pop()
        return False


def worked(run):
    """Decorator for a feature's execute(self, obj): its picks are read in obj's own coordinates."""
    @functools.wraps(run)
    def execute(self, obj, *args):
        with reading(obj):
            return run(self, obj, *args)
    return execute


def _reader(obj):
    return obj if obj is not None else (_reading[-1] if _reading else None)


def moved(shape, move):
    """shape with move on top of its own placement."""
    if move is None or shape is None or shape.isNull():
        return shape
    shape = shape.copy(False)
    shape.Placement = move.multiply(shape.Placement)
    return shape


def _alike(a, b):
    """The same geometry at the same place. isSame is False for two answers of Part.getShape."""
    return a.isPartner(b) and a.Orientation == b.Orientation and a.Placement.isSame(b.Placement, 1e-12)


def shape(src, obj=None):
    """src's shape in the coordinates of obj (else of the feature being worked out, else its container's).
    Asked for again it is the same shape, so its faces and edges are the same ones (isSame)."""
    move = between(_reader(obj), src)
    if src.isDerivedFrom("Part::Feature"):
        whole = src.Shape
        if move is None or whole.isNull():
            return whole
    else:
        whole = Part.getShape(src)
        if whole.isNull():
            return whole
    key = (src.Document.Name, src.Name)
    kept = _handed.get(key)
    if (kept is not None and _alike(kept[0], whole)
            and (move is None) == (kept[1] is None) and (move is None or kept[1].isSame(move, 1e-12))):
        return kept[2]
    if len(_handed) >= 16:
        _handed.pop(next(iter(_handed)))
    _handed[key] = (whole, move, moved(whole, move))
    return _handed[key][2]


def placement(src, obj=None):
    """src's place in the same coordinates as shape(src)."""
    obj = _reader(obj)
    if obj is None or _same_place(obj, src):
        return src.Placement
    start = _start(obj, src)
    return start.Placement if start is not None else _read_in(obj).inverse().multiply(_where(src)).multiply(src.Placement)


def from_document(obj, point):
    """A point clicked in the view, in obj's own coordinates."""
    return own(obj).inverse().multVec(App.Vector(point))


# --------------------------------------------------------------------------- placing the result
def baked(result):
    """result with its own placement worked into its geometry: FreeCAD drops a computed shape's placement
    and puts the object's in its stead."""
    if result.isNull() or result.Placement.isIdentity(NEAR):
        return result
    matrix = result.Placement.toMatrix()
    plain = result.copy()
    plain.Placement = App.Placement()
    return plain.transformed(matrix, True)


def mark(obj):
    """Adds FwFrame: from here on what obj keeps (its shape, its stored points) is in its own coordinates."""
    if _older_base(obj):
        return
    if FRAME not in obj.PropertiesList:
        obj.addProperty("App::PropertyPlacement", FRAME, "Base", "The place the feature was given by what it was made from")
        obj.setPropertyStatus(FRAME, "Hidden")
    if PLACE not in obj.PropertiesList:
        obj.addProperty("App::PropertyPlacement", PLACE, "Base", "The place the feature was left at")
        obj.setPropertyStatus(PLACE, "Hidden")
        setattr(obj, PLACE, getattr(obj, FRAME))


def carried_over(obj):
    """For a feature that stores points: marks one made by an earlier version and returns the placement that
    takes its points into its own coordinates. None for one that has them already, or has no picks yet."""
    first = _first(obj)
    if FRAME in obj.PropertiesList or first is None:
        return None
    move = own(obj).inverse().multiply(_before(first))
    mark(obj)
    return None if move.isIdentity(NEAR) else move


def put(obj, result):
    """Gives a surface beside the bodies its result, worked out in its own coordinates."""
    if result is None or result.isNull() or _first(obj) is None:
        result = result if result is not None else Part.Shape()
        if obj.TypeId.startswith("PartDesign::"):
            from . import simplefeature        # Delete Face in a part: with the part's Placement, see there
            simplefeature.take(obj, result)
        else:
            obj.Shape = result
        return
    frame = _frame(obj)
    place = frame.multiply(_by_hand(obj))
    mark(obj)
    for name, value in (("Placement", place), (FRAME, frame), (PLACE, place)):
        if name in obj.PropertiesList and not getattr(obj, name).isSame(value, NEAR):
            setattr(obj, name, value)
    obj.Shape = baked(result)
    stands(obj)


# --------------------------------------------------------------------------- what moves later
def _standing(obj):
    """How the things obj is worked out from stand to it, without those that share its coordinates."""
    moves = {src.FullName: between(obj, src) for src in obj.OutList if _placed(src)}
    return {name: move for name, move in moves.items() if move is not None}


def stands(obj):
    """Notes how obj's picks stand to it as it is worked out, or as its file is opened."""
    _stood[obj.FullName] = _standing(obj)


def _shifted(obj):
    """True when one of obj's picks stands another way to it than when it was worked out: only one of two parts
    was moved. FreeCAD does not work obj out again for that, and the next rebuild would change it unasked."""
    was = _stood.get(obj.FullName)
    if was is None:
        return False
    now = _standing(obj)
    return was.keys() != now.keys() or any(not move.isSame(was[name], MOVED) for name, move in now.items())


def left_behind(obj):
    """True when what obj was made from has been moved since: it is worked out again and goes along."""
    try:
        if not obj.isValid() or obj.Shape.isNull():
            return False
        if FRAME in obj.PropertiesList and _first(obj) is not None and not _frame(obj).isSame(getattr(obj, FRAME), MOVED):
            return True
        return _shifted(obj)
    except Exception as error:
        _fw_log("ownframe.py:left_behind", error)
        return False


def _opened(doc):
    """A file was opened: its features stand to their picks as they were worked out."""
    for obj in doc.Objects:
        try:
            if FRAME in obj.PropertiesList or hasattr(obj, "SWStyleKind"):
                stands(obj)
        except Exception as error:
            _fw_log("ownframe.py:opened", error)


from . import restorehook  # noqa: E402
restorehook.on_restored(_opened)
