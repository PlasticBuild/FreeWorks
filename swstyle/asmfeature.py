# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Assembly Features (the Assembly tab's flyout before Reference Geometry): Extruded
Cut and Revolved Cut made in the assembly. A sketch in the assembly is the profile; the cut goes
through the components in its Feature Scope (Auto-select: every component it reaches) and lives
in the assembly only: the part files are not changed.

How: each cut component shows a copy of its part with the assembly's cuts taken out (a hidden
object in the assembly's document, named as the part). The component itself stays (its mates,
name and moves are its own); deleting the last cut puts its own part back."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import json
import math
import time
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import arcfillet
from . import asmcore as ac
from . import selguard

V = App.Vector
FEATURE_PROP = "FwAsmFeature"
BODY_PROP = "FwAsmCutBody"
KINDS = {"Extrude": "Cut-Extrude", "Revolve": "Cut-Revolve", "Hole": "Hole", "Fillet": "Fillet", "Chamfer": "Chamfer", "Sweep": "Cut-Sweep", "Wizard": "Hole Wizard", "Series": "Hole Series", "Weld": "Weld Bead", "Belt": "Belt"}
EDGE_KINDS = ("Fillet", "Chamfer")
ICONS = {"Extrude": "PartDesign_Pocket", "Revolve": "PartDesign_Groove", "Hole": "PartDesign_Hole",
         "Fillet": "PartDesign_Fillet", "Chamfer": "PartDesign_Chamfer", "Sweep": "PartDesign_SubtractivePipe",
         "Wizard": "PartDesign_Hole", "Series": "PartDesign_Hole",
         "Weld": "Part_Sweep", "Belt": "Assembly_CreateJointGears"}
EXTRA = (   # added to every assembly feature (older files get them when edited)
    ("App::PropertyVector", "Point", "Hole", "Hole center on the picked face, in the assembly"),
    ("App::PropertyVector", "Normal", "Hole", "The picked face's normal, in the assembly"),
    ("App::PropertyLength", "Diameter", "Hole", "Hole diameter"),
    ("App::PropertyLength", "Radius", "Edges", "Fillet radius or chamfer distance"),
    ("App::PropertyStringList", "Edges", "Edges", "component|x,y,z: a point of each edge on the component"),
    ("App::PropertyLink", "Path", "Sweep", "The path sketch of a Swept Cut"),
    ("App::PropertyString", "Spec", "Hole Wizard", "The Hole Wizard's Type tab choices (json)"),
    ("App::PropertyVectorList", "Points", "Hole Wizard", "Hole positions, in the assembly"),
    ("App::PropertyBool", "Tapped", "Hole Series", "Hole Series: the last part gets a tapped hole"),
    ("App::PropertyString", "SeriesMiddle", "Hole Series", "Middle Part tab (json): auto size, or its own clearance hole"),
    ("App::PropertyString", "SeriesLast", "Hole Series", "Last Part tab (json): Hole or Tap, auto size, end condition"),
    ("App::PropertyBool", "SeriesFasteners", "Hole Series", "Smart Fasteners tab: add fasteners to the series"),
    ("App::PropertyStringList", "WeldFrom", "Weld Bead", "component|x,y,z: a point on each Weld From face"),
    ("App::PropertyStringList", "WeldTo", "Weld Bead", "component|x,y,z: a point on each Weld To face"),
    ("App::PropertyLinkHidden", "Bead", "Weld Bead", "The bead (or belt) the assembly shows"),
    ("App::PropertyStringList", "Members", "Belt", "component|x,y,z: a point on each pulley's round face, in order"),
    ("App::PropertyBool", "UseThickness", "Belt", "Use belt thickness"),
    ("App::PropertyLength", "Thickness", "Belt", "Belt thickness"),
    ("App::PropertyBool", "Engage", "Belt", "Engage belt: the pulleys turn together"),
    ("App::PropertyBool", "BeltPart", "Belt", "Create belt part: a solid belt"),
    ("App::PropertyStringList", "FlipSides", "Belt", "Flip belt side: the members the belt goes round on the inside"),
    ("App::PropertyBool", "Driving", "Belt", "Driving: the belt length sets the distance to the last free pulley"),
    ("App::PropertyLength", "BeltLength", "Belt", "Driving: the belt length"),
    ("App::PropertyVector", "UpToPoint", "Cut", "Up To Vertex / Surface: the point picked, in the assembly"),
    ("App::PropertyVector", "UpToNormal", "Cut", "Up To Surface: the face's normal"),
    ("App::PropertyLength", "Offset", "Cut", "Offset From Surface: the offset"),
    ("App::PropertyBool", "ReverseOffset", "Cut", "Offset From Surface: Reverse offset"),
    ("App::PropertyBool", "Direction2", "Cut", "Direction 2 on"),
    ("App::PropertyBool", "Suppressed", "Base", "Suppressed (Suppress, per configuration with a configuration table)"),
    ("App::PropertyString", "End2", "Cut", "Direction 2 end condition (Blind, Through All)"),
    ("App::PropertyLength", "Depth2", "Cut", "Direction 2 depth"),
    ("App::PropertyAngle", "Angle2", "Cut", "Revolve Direction 2 angle"),
    ("App::PropertyString", "RevolveType", "Cut", "Revolve type: Blind or Mid-Plane"),
    ("App::PropertyBool", "Draft", "Cut", "Draft on/off"),
    ("App::PropertyAngle", "DraftAngle", "Cut", "Draft angle"),
    ("App::PropertyBool", "DraftOutward", "Cut", "Draft outward"),
    ("App::PropertyIntegerList", "Contours", "Cut", "Selected Contours: the profile's closed wires used (all when empty)"),
    ("App::PropertyBool", "Propagate", "Feature Scope", "Propagate feature to parts: the cut goes into the part files too"),
    ("App::PropertyString", "ChamferType", "Edges", "Angle Distance, Distance Distance"),
    ("App::PropertyAngle", "ChamferAngle", "Edges", "Angle Distance: the angle"),
    ("App::PropertyLength", "Distance2", "Edges", "Distance Distance: the second distance"),
    ("App::PropertyBool", "FlipChamfer", "Edges", "Flip direction"),
    ("App::PropertyString", "Orientation", "Sweep", "Swept Cut Options: Follow Path or Keep Normal Constant"),
    ("App::PropertyString", "Twist", "Sweep", "Profile Twist: None, Specify Twist Value, Specify Direction Vector"),
    ("App::PropertyString", "TwistUnit", "Sweep", "Twist control: Degrees, Radians, Turns"),
    ("App::PropertyFloat", "TwistValue", "Sweep", "Direction 1: the twist, in TwistUnit"),
    ("App::PropertyVector", "TwistVector", "Sweep", "Specify Direction Vector: the profile keeps this direction"),
    ("App::PropertyString", "FilletType", "Edges", "Fillet Type: Constant Size or Variable Size"),
    ("App::PropertyLength", "Radius2", "Edges", "Variable Size: the radius at each edge's end"),
    ("App::PropertyLength", "Distance3", "Edges", "Vertex chamfer: the third distance"),
    ("App::PropertyBool", "EqualDistance", "Edges", "Vertex chamfer: Equal distance"),
    ("App::PropertyBool", "Thin", "Thin Feature", "Thin Feature: the cut is a wall of the profile, open or closed"),
    ("App::PropertyString", "ThinType", "Thin Feature", "One-Direction, Mid-Plane, Two-Direction"),
    ("App::PropertyLength", "ThinT1", "Thin Feature", "Thickness (Direction 1)"),
    ("App::PropertyLength", "ThinT2", "Thin Feature", "Two-Direction: Direction 2 thickness"),
    ("App::PropertyBool", "ThinReverse", "Thin Feature", "Reverse Direction of the wall"),
)
FILLET_TYPES = ("Constant Size", "Variable Size", "Face Fillet", "Full Round Fillet")
FACE_FILLETS = ("Face Fillet", "Full Round Fillet")
SWEEP_ORIENTATIONS = ("Follow Path", "Keep Normal Constant")
SWEEP_TWISTS = ("None", "Specify Twist Value", "Specify Direction Vector")
TWIST_UNITS = ("Degrees", "Radians", "Turns")
BELT_PROP = "FwBeltOf"
BEAD_PROP = "FwWeldBead"
END = ("Blind", "Through All", "Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface", "Mid Plane")
END2 = ("Blind", "Through All")
REVOLVE_TYPES = ("Blind", "Mid-Plane")
UP_TO = ("Up To Vertex", "Up To Surface", "Offset From Surface")
HOLE_END = ("Blind", "Through All", "Up To Next")


# ---------------------------------------------------------------- objects
class Feature:
    def __init__(self, obj, kind):
        obj.Proxy = self
        obj.addProperty("App::PropertyString", FEATURE_PROP, "FreeCAD", "Assembly feature kind")
        obj.setPropertyStatus(FEATURE_PROP, "Hidden")
        setattr(obj, FEATURE_PROP, kind)
        obj.addProperty("App::PropertyLink", "Profile", "Cut", "The sketch")
        obj.addProperty("App::PropertyEnumeration", "EndCondition", "Cut", "Blind or Through All")
        obj.EndCondition = list(END)
        obj.addProperty("App::PropertyLength", "Depth", "Cut", "Blind depth").Depth = 10.0
        obj.addProperty("App::PropertyAngle", "Angle", "Cut", "Revolve angle").Angle = 360.0
        obj.addProperty("App::PropertyBool", "Reversed", "Cut", "Reverse direction")
        obj.addProperty("App::PropertyBool", "AutoSelect", "Feature Scope", "Every component the cut reaches").AutoSelect = True
        obj.addProperty("App::PropertyStringList", "Scope", "Feature Scope", "The components it cuts (names)")
        _extra(obj)

    def execute(self, obj):
        update(obj)
        why = _NOTHING.get((obj.Document.Name, obj.Name))
        if why:
            raise ValueError(why)       # a row in What's Wrong: the cut is missing from the parts

    def onDocumentRestored(self, obj):
        try:
            _extra(obj)         # older files: Suppressed and the later properties
        except Exception as _fw_err:
            _fw_log("asmfeature.py:126", _fw_err)

    def dumps(self):
        return None

    def loads(self, state):
        return None


_NOTHING = {}       # (document, feature) -> why it cuts nothing at the last rebuild


def _why_no_hole(feat):
    spec = json_spec(feat)
    normals = [V(*n) for n in spec.get("normals") or []] or [V(feat.Normal)] * len(feat.Points)
    try:
        for _one in wizard_holes(ac.assembly_of(feat.Document), spec, feat.Points, normals, feat.Reversed, _keep(feat)):
            pass
    except ValueError as error:
        return str(error)
    return ""


def _why_nothing(feat):
    """The message for a cut from a sketch that has no solid; "" for the other kinds."""
    kind = getattr(feat, FEATURE_PROP)
    if kind == "Sweep":
        if feat.Profile is None or getattr(feat, "Path", None) is None:
            return "The profile or the path sketch is missing."
        return sweep_why[-1] if sweep_why else "The profile cannot be swept along this path."
    if kind == "Wizard":
        return _why_no_hole(feat)
    if kind not in ("Extrude", "Revolve"):
        return ""
    if feat.Profile is None:
        return "The sketch is missing."
    if kind == "Revolve" and _axis(feat.Profile) is None:
        return "The sketch has no axis of revolution."
    from . import asmcutends
    if kind == "Extrude" and asmcutends.is_new(feat) and asmcutends.why(feat):
        return asmcutends.why(feat)
    return "The sketch has no closed contour to cut with."


def is_suppressed(feat):
    return bool(getattr(feat, "Suppressed", False))


def _extra(obj):
    for typ, name, group, tip in EXTRA:
        if not hasattr(obj, name):
            obj.addProperty(typ, name, group, tip)
    try:
        if hasattr(obj, "EndCondition") and not set(END) <= set(obj.getEnumerationsOfProperty("EndCondition")):
            now = obj.EndCondition
            obj.EndCondition = list(END)           # older files: the longer SolidWorks list
            obj.EndCondition = now if now in END else END[0]
    except Exception as _fw_err:
        _fw_log("asmfeature.py:149", _fw_err)
    if float(getattr(obj.Diameter, "Value", obj.Diameter)) == 0:
        obj.Diameter = 10.0
    if float(getattr(obj.Radius, "Value", obj.Radius)) == 0:
        obj.Radius = 2.0
    if float(getattr(obj.ThinT1, "Value", obj.ThinT1)) == 0:
        obj.ThinT1 = 1.0
    if float(getattr(obj.ThinT2, "Value", obj.ThinT2)) == 0:
        obj.ThinT2 = 1.0


# ----------------------------------------------------------------------------- Thin Feature
# SolidWorks' assembly Extruded Cut and Revolved Cut have the part's Thin Feature box: the cut is a wall of the
# profile (an open sketch too), One-Direction / Mid-Plane / Two-Direction with Reverse Direction. Off by default
# until the PC check passes: Preferences parameter "AssemblyCutThin" (FreeWorks params) = True. With it off the
# box is not shown and a feature's Thin is not used (the cut is the closed profile, as before).
THIN_PARAM = "AssemblyCutThin"
THIN_TYPES = ("One-Direction", "Mid-Plane", "Two-Direction")
THIN_KINDS = ("Extrude", "Revolve")


def thin_enabled():
    try:
        from . import paths
        return paths.params().GetBool(THIN_PARAM, False)
    except Exception:
        return False


def thin_on(feat):
    return thin_enabled() and getattr(feat, FEATURE_PROP, "") in THIN_KINDS and bool(getattr(feat, "Thin", False))


def thin_profile(feat, sketch):
    """The thin wall of the sketch's wires (open or closed), in the assembly, or None."""
    import Part
    from . import contours
    place = sketch.getGlobalPlacement()
    local = sketch.Shape.copy()
    local.Placement = App.Placement()           # the sketch's own plane: z = 0
    wires = list(local.Wires)
    if not wires:
        return None
    kind = getattr(feat, "ThinType", "") or THIN_TYPES[0]
    faces = contours.thin_faces(wires, kind if kind in THIN_TYPES else THIN_TYPES[0], _val(feat.ThinT1),
                                _val(feat.ThinT2), bool(getattr(feat, "ThinReverse", False)))
    if not faces:
        return None
    shape = faces[0] if len(faces) == 1 else Part.makeCompound(faces)
    shape.transformShape(place.toMatrix())
    return shape


class ViewProviderFeature:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        try:    # an empty picture: FreeCAD's tree greys an object it has none to show for
            from pivy import coin
            vobj.addDisplayMode(coin.SoGroup(), "Default")
        except Exception as _fw_err:
            _fw_log("asmfeature.py:166", _fw_err)

    def getIcon(self):
        kind = getattr(self.Object, FEATURE_PROP, "Extrude") if hasattr(self, "Object") else "Extrude"
        return ICONS.get(kind, "PartDesign_Pocket")

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def claimChildren(self):
        obj = getattr(self, "Object", None)     # (asked before attach while a file opens)
        return [o for o in (getattr(obj, "Profile", None), getattr(obj, "Path", None)) if o is not None]

    def doubleClicked(self, vobj):
        edit(vobj.Object)
        return True

    def setupContextMenu(self, vobj, menu):
        act = menu.addAction("Edit Feature")
        act.triggered.connect(lambda: edit(vobj.Object))

    def onDelete(self, vobj, subs):
        global _DELETED
        if _DELETED is None:
            from . import userstep
            _DELETED = userstep.Follow(lambda doc, items: _after_delete(doc.Name))
        _DELETED.add(vobj.Object.Document, "parts")
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


class CutBody:
    """The part as a cut component shows it: its shape is set by the assembly's cuts."""

    def __init__(self, obj):
        obj.Proxy = self

    def execute(self, obj):
        pass

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderCutBody:
    """Shows the part's own icon (the component keeps its part's look in the tree)."""

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            own = getattr(self.Object, BODY_PROP, None) or getattr(self.Object, "FwSpeedPakOf")
            icon = own.ViewObject.Icon
            if icon is not None and not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("asmfeature.py:233", _fw_err)
        return ":/icons/Tree_Part.svg"

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_feature(obj):
    return obj is not None and bool(getattr(obj, FEATURE_PROP, ""))


def is_body(obj):
    """A cut body of this assembly or of another one. (A link to such a body passes its properties on, but is none.)"""
    return obj is not None and getattr(obj, "TypeId", "") != "App::Link" and getattr(obj, BODY_PROP, None) is not None


def cut_body(comp):
    """The cut body a component shows, or None. A part in a subassembly can have a cut of the subassembly's own, which is in
    the subassembly's file: with that one it counts as whole here, and the cuts of this assembly are made in it."""
    target = getattr(comp, "LinkedObject", None)
    return target if is_body(target) and target.Document == comp.Document else None


def _links(asm):
    """The components an assembly feature can cut: the assembly's own parts and those in its subassemblies."""
    from . import asmsubcut
    return [c for c in ac.components(asm) if c.TypeId == "App::Link"] + asmsubcut.parts(asm)


def _shown(asm):
    """The assembly's components, and the parts in its subassemblies that show a cut."""
    from . import asmsubcut
    return ac.components(asm) + asmsubcut.cut(asm)


def _ref(joint, prop):
    """(component, names) of a mate's pick, or None; a part in a subassembly is a component here as well."""
    from . import asmsubcut
    ref = getattr(joint, prop, None)
    return asmsubcut.seen(ref[0], list(ref[1])) if ref and ref[0] is not None and ref[1] else None


def features(asm):
    return [o for o in asm.Group if is_feature(o)]


_FOLLOW = {}        # (document, feature) -> the components' placements its bead was last made for


def _part_stamp(comp):
    """The component's own part as it is built now: a part changed in its file (a longer plate)
    has a new shape, and the assembly's cut through it is made again, as SolidWorks rebuilds it."""
    try:
        if ac.is_subassembly(comp):     # its own Shape is a new one each time it is asked for
            return tuple((c.Name, _place(c), _part_stamp(c) if ac.is_subassembly(c) else
                          _shapes((own_part(c) or c).getLinkedObject(True)))
                         for c in ac.sub_components(comp))
        return own_part(comp).Shape.hashCode()
    except Exception:
        return None


def _place(comp, home=None):
    return tuple(round(x, 9) for x in (home or comp.Placement).toMatrix().A)


def _shapes(part):
    own = [part] if hasattr(part, "Shape") else [o for o in part.OutListRecursive if hasattr(o, "Shape")]
    return tuple(o.Shape.hashCode() for o in own)


def _stamp(asm):
    from . import asmexplode
    homes = asmexplode.homes(asm)       # an exploded component has not moved
    return tuple((c.Name, _place(c, homes.get(c.Name)), _part_stamp(c)) for c in ac.components(asm))


def follow(asm):
    """After a solve: the assembly features made again where a component moved. SolidWorks keeps
    an assembly cut, hole or fillet where it is in the assembly and rebuilds the weld beads and
    belts on the faces and pulleys they reference, so a moved component is cut in its new place
    and the bead or belt follows it. Nothing to do in an assembly without features."""
    from . import asmsubcut
    every = features(asm)
    feats = [f for f in every if not is_suppressed(f)]
    now, stale = _stamp(asm), _old_bodies(asm)
    # none active: a component that was cut still shows a body of its own, and that follows its part as well
    if not feats and not stale and not any(is_body(getattr(c, "LinkedObject", None)) for c in _shown(asm)):
        return False
    key = (asm.Document.Name, asm.Name)
    old = _FOLLOW.get(key)
    _FOLLOW[key] = now
    if old is None:
        # the first solve after it was made or opened: as it is, unless a part it cuts is not the
        # part the cut was made on (changed in its file, the assembly opened from a copy), or stands elsewhere (saved
        # after a move, without a rebuild)
        adopt(asm)
        if not _sources_changed(asm) and not _left_over(asm) and not _moved(asm) and not asmsubcut.not_passed(asm):
            return False
    elif old == now and stale == _VAIN.get(key, []) and not _left_over(asm) and not _moved(asm):
        # (stale, moved: Undo brings back an older cut)
        return False
    try:
        from . import asmgen
        structure = not asmgen.recomputing(asm.Document)
    except Exception:
        structure = False
    try:
        # every feature of the assembly, cuts first, then beads and belts (none active: Unsuppress needs the bodies)
        # (no feature at all: whole parts again, or those that a subassembly has cut)
        update((feats or every or [asm])[0], structure and bool(feats or asmsubcut.not_passed(asm)))
    except Exception as error:
        App.Console.PrintLog("FreeCAD: assembly features after a move: %s\n" % error)
        _FOLLOW[key] = ()       # tried in vain: again at the next rebuild
        return False
    finally:
        _VAIN[key] = _old_bodies(asm)
    _sources_changed(asm)
    return True


SRC_PROP = "FwAsmCutSource"
_CHANGED = set()     # (document, cut body): its part changed and its cut is not made again yet
_MADE = {}           # (document, cut body) -> _state_of its part when its cut was last made
_VAIN = {}           # (document, assembly) -> _old_bodies left when follow() last tried: not again at every solve


def _source_sig(body):
    """The cut body's own part as built: its volume and box."""
    return _sig(source(body))


def _sig(part):
    try:
        sh = part.Shape
        bb = sh.BoundBox
        return "%.6g %.6g %.6g %.6g %.6g %.6g %.6g" % (sh.Volume, bb.XMin, bb.YMin, bb.ZMin, bb.XMax, bb.YMax, bb.ZMax)
    except Exception:
        return ""


_STATE = {}          # (document, cut body) -> (its part's shape, _state_of it)


def _state_of(body):
    """The cut body's own part as built, finer than _source_sig: a hole that moved in the part keeps volume and box,
    and two equal holes that move against each other, or change places, keep the centre of mass too. So every face's
    centre counts, by its number (the weights are no round numbers: a sum never sits on the edge of two roundings)."""
    return _built(source(body), (body.Document.Name, body.Name))


def _built(part, key):
    try:
        sh = part.Shape
        kept = _STATE.get(key)
        if kept is not None and kept[0].isSame(sh):
            return kept[1]
        faces = sh.Faces
        at = [0.0, 0.0, 0.0]
        for i, face in enumerate(faces):
            weight = math.sqrt(i + 2.0)
            weight -= int(weight) - 0.5
            at = [x + weight * c for x, c in zip(at, face.CenterOfMass)]
        state = "%s %d %d %s" % (_sig(part), len(faces), len(sh.Edges), " ".join("%.3f" % (c + 0.0) for c in at))
        _STATE[key] = sh, state
        return state
    except Exception:
        return _sig(part)


def _src_prop(body):
    if SRC_PROP not in body.PropertiesList:
        body.addProperty("App::PropertyString", SRC_PROP, "FreeWorks", "The part the cut was made from")
        body.setEditorMode(SRC_PROP, 2)


def _note(body):
    """What body's cut was made from, as its file says it."""
    return getattr(body, SRC_PROP, "").partition(" #")[0]


def _write_note(body, state):
    """Each note ends in a number of its own. FreeCAD skips a text that is the same: Redo then keeps nothing of it for
    the next Undo, which gave back an older cut under the newer note."""
    setattr(body, SRC_PROP, "%s #%x" % (state, time.time_ns()))


def _sources_changed(asm):
    """True when a cut component's part is not what its cut was last made from; each cut body then
    keeps what it is made from now."""
    changed = False
    for c in _shown(asm):
        body = getattr(c, "LinkedObject", None)
        if not is_body(body):
            continue
        sig = _source_sig(body)
        if not sig:
            continue
        _src_prop(body)
        now, was, key = _state_of(body), _note(body), (body.Document.Name, body.Name)
        if was and was != now and (was != sig or _MADE.get(key, now) != now):       # (sig alone: a file from before 0.5.5)
            changed = True
            _CHANGED.add(key)
        if was != now and (was != sig or key in _CHANGED):
            _write_note(body, now)
    return changed


def source(obj):
    """What a component's linked object stands for: what a cut body is made from. That can be a cut body as well, one of the
    subassembly that the part is in."""
    if is_body(obj):
        from . import asmsubcut
        return asmsubcut.source(obj)
    return obj


def linked(comp):
    """What a component links in the end: its part, also when the component shows a cut copy of it. A subassembly: the
    assembly in its file (getLinkedObject gives the component itself)."""
    target = in_file(comp.getLinkedObject(True))
    while ac.is_subassembly(target) and target.LinkedObject is not None:
        target = target.LinkedObject
    return target


def in_file(obj):
    """The part itself, in its own file, that a component's linked object stands for: through every cut body."""
    from . import asmcutcfg
    while is_body(obj):
        obj = source(obj) if asmcutcfg.shown(obj) is None else getattr(obj, BODY_PROP)
    return obj


def own_part(comp):
    """A component's part without the cuts of this assembly."""
    if comp.TypeId != "App::Link":
        return comp
    body = cut_body(comp)
    return comp.LinkedObject if body is None else source(body)


def _own_file(comp):
    """The part of a component in its own file, or None: where a hole that goes to the parts is made."""
    return in_file(own_part(comp)) if comp.TypeId == "App::Link" else None


# ---------------------------------------------------------------- geometry
def _local(obj):
    shape = obj.Shape.copy()
    shape.Placement = App.Placement()
    return shape


def global_shape(comp):
    if ac.is_subassembly(comp):
        from . import asmsubcut
        whole = asmsubcut.shape(comp)
        if whole is not None:
            return whole
    shape = _local(own_part(comp))
    return shape.transformed(comp.Placement.toMatrix())


def profile_face(sketch, contours=None):
    """The sketch's closed profile; contours (Selected Contours) = the indices of the closed wires used."""
    import Part
    wires = [w for w in sketch.Shape.Wires if w.isClosed()]
    if contours:
        wires = [w for i, w in enumerate(wires) if i in set(contours)]
    if not wires:
        return None
    return Part.makeFace(wires, "Part::FaceMakerBullseye")


def contour_count(sketch):
    return len([w for w in sketch.Shape.Wires if w.isClosed()]) if sketch is not None else 0


def _axis(sketch):
    """The sketch's first construction line, in the assembly: (point, direction)."""
    place = sketch.getGlobalPlacement()
    for i, g in enumerate(sketch.Geometry):
        if g.TypeId == "Part::GeomLineSegment" and sketch.getConstruction(i):
            a, b = place.multVec(g.StartPoint), place.multVec(g.EndPoint)
            return a, (b - a)
    return None


def _length(feat, asm):
    if feat.EndCondition == "Through All":
        return 2.0 * _span(asm or ac.assembly_of(feat.Document)) + 1.0
    return float(getattr(feat.Depth, "Value", feat.Depth))


def _row_visible(w, on):
    """Shows or hides a box and its form label (SolidWorks shows only what applies; nothing greyed)."""
    if w.parentWidget() is None:
        return              # a box this kind of PM never lays out
    w.setVisible(bool(on))
    lays = [w.parentWidget().layout()] if w.parentWidget().layout() is not None else []
    while lays:
        lay = lays.pop()
        if isinstance(lay, QtWidgets.QFormLayout):
            label = lay.labelForField(w)
            if label is not None:
                label.setVisible(bool(on))
                return
        for i in range(lay.count()):
            item = lay.itemAt(i)
            if item is not None and item.layout() is not None:
                lays.append(item.layout())


def _takes_over(widget, option, value=True):
    """A box that belongs to an option stays live: using it sets the option (asmpattern)."""
    from .asmpattern import _takes_over as take
    return take(widget, option, value)


def _val(q):
    return float(getattr(q, "Value", q))


def _drafted(face, direction, length, angle, outward):
    """face swept length along direction, its outline growing (outward) or shrinking by the draft angle."""
    import math
    import Part
    if abs(angle) < 1e-9:
        return face.extrude(direction * length)
    grow = length * math.tan(math.radians(angle)) * (1 if outward else -1)
    solids = []
    for w in face.Wires[:1] if len(face.Wires) else []:
        try:
            far = w.makeOffset2D(grow, 2) if abs(grow) > 1e-9 else w.copy()
            far.translate(direction * length)
            solids.append(Part.makeLoft([w, far], True, True))
        except Exception:
            solids.append(face.extrude(direction * length))
    if not solids:
        return face.extrude(direction * length)
    out = solids[0]
    for inner in face.Wires[1:]:
        try:
            hole = Part.Face(inner).extrude(direction * length)
            out = out.cut(hole)
        except Exception as _fw_err:
            _fw_log("asmfeature.py:371", _fw_err)
    return out


def _on_plane(face):
    """A point in the plane of the outline. (Two outlines, or one with Flip Side to Cut, are a compound: FreeCAD
    gives that no CenterOfMass.)"""
    return face.Faces[0].CenterOfMass


def _up_to_next(face, direction, asm):
    """Up To Next: as far as the far side of the first component the cut reaches."""
    big = 2.0 * _span(asm) + 1.0
    probe = face.extrude(direction * big)
    origin = _on_plane(face)
    best = None
    for comp in ac.components(asm):
        try:
            shape = global_shape(comp)
        except Exception:
            continue
        if shape is None or shape.isNull() or not probe.BoundBox.intersect(shape.BoundBox):
            continue
        try:
            common = probe.common(shape)
        except Exception:
            continue
        if common.isNull() or common.Volume < 1e-6:
            continue
        near = min(direction.dot(v.Point - origin) for v in common.Vertexes)
        far = max(direction.dot(v.Point - origin) for v in common.Vertexes)
        if best is None or near < best[0]:
            best = (near, far)
    return best[1] if best else big


def cut_length(feat, asm, face, direction):
    """Direction 1's length from the end condition (Blind, Through All, Up To ..., Offset From Surface)."""
    end = feat.EndCondition
    asm = asm or ac.assembly_of(feat.Document)
    if end == "Through All":
        return 2.0 * _span(asm) + 1.0
    if end == "Up To Next":
        return _up_to_next(face, direction, asm)
    if end in UP_TO:
        p = V(feat.UpToPoint)
        d = direction.dot(p - _on_plane(face))
        if end == "Offset From Surface":
            d += _val(feat.Offset) * (1 if feat.ReverseOffset else -1)
        return max(1e-3, d)
    return _val(feat.Depth)


def tool(feat, asm=None):
    """The cut's solid in the assembly, or None (an edge feature has none)."""
    kind = getattr(feat, FEATURE_PROP)
    if kind in EDGE_KINDS or kind in ("Weld", "Belt"):
        return None
    if kind == "Hole":
        import Part
        normal = V(feat.Normal)
        if normal.Length < 1e-9:
            return None
        normal.normalize()
        direction = normal * (1 if feat.Reversed else -1)
        r = float(getattr(feat.Diameter, "Value", feat.Diameter)) / 2.0
        if r <= 0:
            return None
        if feat.EndCondition == "Up To Next":
            disk = Part.Face(Part.Wire(Part.makeCircle(r, V(feat.Point), direction)))
            return disk.extrude(direction * _up_to_next(disk, direction, asm or ac.assembly_of(feat.Document)))
        return Part.makeCylinder(r, _length(feat, asm), V(feat.Point), direction)
    if kind == "Sweep":
        return sweep_tool(feat.Profile, getattr(feat, "Path", None), getattr(feat, "Orientation", "") or "Follow Path",
                          twist_of(feat))
    if kind == "Wizard":
        return wizard_tool(feat, asm)
    sketch = feat.Profile
    if sketch is None:
        return None
    _extra(feat)
    thin = thin_on(feat)
    face = thin_profile(feat, sketch) if thin else profile_face(sketch, list(getattr(feat, "Contours", []) or []))
    if face is None or face.isNull():
        return None
    kind = getattr(feat, FEATURE_PROP)
    if kind == "Revolve":
        axis = _axis(sketch)
        if axis is None:
            return None
        ax = axis[1] * (-1 if feat.Reversed else 1)
        angle = _val(feat.Angle)
        if getattr(feat, "RevolveType", "") == "Mid-Plane":
            start = face.copy()
            start.rotate(axis[0], ax, -angle / 2.0)
            return start.revolve(axis[0], ax, angle)
        solid = face.revolve(axis[0], ax, angle)
        if feat.Direction2 and _val(feat.Angle2) > 0:
            solid = solid.fuse(face.revolve(axis[0], ax * -1, _val(feat.Angle2)))
        return solid
    normal = sketch.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
    direction = normal * (1 if feat.Reversed else -1)     # into the material, as SolidWorks' cut
    from . import asmcutends
    if asmcutends.is_new(feat):
        return asmcutends.tool(feat, asm or ac.assembly_of(feat.Document), face, direction)
    draft = _val(feat.DraftAngle) if feat.Draft and not thin else 0.0      # SolidWorks: no draft on a thin cut
    if feat.EndCondition == "Mid Plane":
        L = _val(feat.Depth)
        start = face.copy()
        start.translate(direction * (-L / 2.0))
        return _drafted(start, direction, L, draft, feat.DraftOutward)
    solid = _drafted(face, direction, cut_length(feat, asm, face, direction), draft, feat.DraftOutward)
    if feat.Direction2:
        L2 = 2.0 * _span(asm or ac.assembly_of(feat.Document)) + 1.0 if feat.End2 == "Through All" else _val(feat.Depth2)
        if L2 > 0:
            solid = solid.fuse(face.extrude(direction * -L2))
    return solid


# ---------------------------------------------------------------- mates kept on their faces
def _local_shape(obj):
    try:
        target = obj.getLinkedObject(True) if obj.TypeId == "App::Link" else obj
        return target.Shape
    except Exception as _fw_err:
        _fw_log("asmfeature.py:487", _fw_err)
        return None


def _snap_refs(asm):
    """Each mate reference to a component's plain FaceN/EdgeN, with its geometry in the component's
    own frame: a cut renames the elements (FreeCAD) and the mates would move to other faces."""
    out = []
    for j in ac.mates(asm) + list(ac.parts(asm)):
        for prop in ("Reference1", "Reference2"):
            ref = getattr(j, prop, None)
            if not ref or ref[0] is None or not ref[1]:
                continue
            sub = ref[1][0]
            if "." in sub or not sub.startswith(("Face", "Edge")):
                continue
            sh = _local_shape(ref[0])
            try:
                el = sh.getElement(sub)
            except Exception as _fw_err:
                _fw_log("asmfeature.py:507", _fw_err)
                continue
            out.append((j, prop, ref[0], sub, ac.geometry(el), V(el.CenterOfMass)))
    return out


def _same(g, h):
    if g is None or h is None or g[0] != h[0]:
        return False
    if g[0] == "plane":
        return abs(g[2].dot(h[2])) > 1 - 1e-9 and g[2].dot(h[2]) > 0 and abs(g[2].dot(h[1] - g[1])) < 1e-6
    if g[0] in ("axis", "line"):
        d = V(g[2]).normalize()
        return abs(abs(d.dot(V(h[2]).normalize())) - 1) < 1e-9 and (h[1] - g[1]).cross(d).Length < 1e-6 \
            and (len(g) < 4 or abs(g[3] - h[3]) < 1e-6)
    return (V(g[1]) - V(h[1])).Length < 1e-6


def _restore_refs(asm, snap):
    """Puts each reference back on the face with its old geometry; True when one changed."""
    changed = False
    for j, prop, obj, sub, geo, com in snap:
        sh = _local_shape(obj)
        if sh is None:
            continue
        try:
            if ac.geometry(sh.getElement(sub)) is not None and _same(geo, ac.geometry(sh.getElement(sub))):
                continue
        except Exception as _fw_err:
            _fw_log("asmfeature.py:533", _fw_err)
        kind = sub.rstrip("0123456789")
        items = sh.Faces if kind == "Face" else sh.Edges
        best = None
        for i, el in enumerate(items):
            if _same(geo, ac.geometry(el)):
                d = (V(el.CenterOfMass) - com).Length
                if best is None or d < best[0]:
                    best = (d, "%s%d" % (kind, i + 1))
        if best is not None and best[1] != sub:
            try:
                setattr(j, prop, [obj, [best[1], best[1]]])
                changed = True
            except Exception as error:
                App.Console.PrintLog("FreeCAD: mate reference kept: %s\n" % error)
    return changed


def keeping_mates(asm, fn):
    """Runs fn (an assembly feature made or changed); the mates stay on their faces."""
    snap = _snap_refs(asm)
    keep = {c.Name: App.Placement(c.Placement) for c in ac.components(asm)}
    out = fn()
    try:
        asm.Document.recompute()
        _restore_refs(asm, snap)
        # a cut changes the faces' frames and FreeCAD's solve may slide a part along its mate:
        # the components go back where they were and the mates solve from there (SolidWorks
        # does not move parts for an assembly feature)
        moved = [c for c in ac.components(asm) if c.Name in keep and not c.Placement.isSame(keep[c.Name], 1e-9)]
        if moved:
            for c in moved:
                c.Placement = keep[c.Name]
            if not ac.solve(asm):
                App.Console.PrintLog("FreeCAD: assembly feature: mates not solved where the parts were\n")
            for f in features(asm):         # cut again where the parts really are
                try:
                    update(f, True)
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: %s: %s\n" % (f.Label, error))
            asm.Document.recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mates kept: %s\n" % error)
    return out


_DIMS = {}
_hole_scratch = None
_sizing = False


def hole_dims(spec):
    """The Hole Wizard spec's sizes, as FreeCAD's PartDesign Hole works them out from its own
    fastener tables: {diameter, cut ("" / "cbore" / "csk"), cut_diameter, cut_depth, csk_angle,
    point_angle, depth, through}."""
    import json
    cache_key = json.dumps(spec, sort_keys=True)
    if cache_key in _DIMS:
        return _DIMS[cache_key].copy()
    from . import asmholekinds
    out = asmholekinds.own_dims(spec)
    if out is not None:
        _DIMS[cache_key] = out
        return out.copy()
    global _sizing
    if _sizing:
        raise RuntimeError("Another hole size is being calculated.")
    _sizing = True
    try:
        return _measure_hole(spec, cache_key)
    finally:
        _sizing = False


def _measure_hole(spec, cache_key):
    from . import asmholekinds, holespec, scratchdoc
    global _hole_scratch
    active = App.ActiveDocument
    # one hidden scratch document, kept: making and closing one at each call while a PropertyManager
    # commits crashed FreeCAD 1.1 (bench, asm_series edit)
    if not scratchdoc.contains_only(_hole_scratch):
        _hole_scratch = scratchdoc.new("SWAsmHoleScratch")
    else:
        scratchdoc.match_units(_hole_scratch, active, preview=True)
    doc = _hole_scratch
    made, origin_parts = [], ()

    def require_owned():
        if not scratchdoc.contains_only(doc, *made, *origin_parts):
            raise RuntimeError("The hole preview document changed.")

    require_owned()
    doc.UndoMode = 0        # pkg301: the scratch work takes no share of the Hole Series / Hole Wizard step
    try:
        require_owned()
        body = doc.addObject("PartDesign::Body", "Body")
        if not scratchdoc.is_temporary(doc) or doc.getObject("Body") is not body:
            raise RuntimeError("The hole preview body changed.")
        made.append(body)
        origin = body.Origin
        if origin is not None:
            origin_parts = (origin, *origin.OriginFeatures)
        require_owned()
        made.append(body.newObject("PartDesign::AdditiveBox", "Box"))
        # (a Hole is never deeper than twice the diagonal of its part: in a box of 10 mm a blind one ended at 35 mm)
        made[-1].Length = made[-1].Width = made[-1].Height = 1000.0 + float(spec.get("depth") or 0.0)
        require_owned()
        doc.recompute()
        require_owned()
        hole = body.newObject("PartDesign::Hole", "Hole")
        made.append(hole)
        require_owned()
        # up to 0.6.0 a depth above the tip of the head's cone was made deeper, and a size that FreeCAD's table lacks had a
        # made-up head whatever was typed: such a hole stays so until its page is closed with OK
        typed = bool(spec.get("depth_typed"))
        holespec.apply(hole, spec if typed else dict(spec, **{holespec.AS_BEFORE: True}))
        require_owned()
        kind = spec.get("kind")
        out = {"diameter": float(hole.Diameter.Value),
               "cut": "cbore" if kind == "Counterbore" else "csk" if kind == "Countersink" else "",
               "cut_diameter": float(hole.HoleCutDiameter.Value), "cut_depth": float(hole.HoleCutDepth.Value),
               "csk_angle": float(getattr(hole.HoleCutCountersinkAngle, "Value", hole.HoleCutCountersinkAngle)),
               "point_angle": float(getattr(hole.DrillPointAngle, "Value", hole.DrillPointAngle))
               if hole.DrillPoint == "Angled" else 0.0,
               "depth": float(hole.Depth.Value), "through": spec.get("end") == "Through All"}
        for key in ("near", "under", "far"):        # extapps106: the Options' countersinks (diameter, angle)
            out[key] = (float(spec.get(key + "_dia") or 0.0), float(spec.get(key + "_angle") or 90.0)) \
                if spec.get(key) and float(spec.get(key + "_dia") or 0.0) > 0 else None
        out = asmholekinds.finish(out, spec)
        if typed and spec.get("end") == "Blind" and out["cut"]:
            try:
                holespec._check_depth(hole, dict(spec, depth_to=None))      # (an assembly's hole has its depth at the shoulder)
            except ValueError as error:
                out["refused"] = str(error)
    finally:
        try:
            # Only remove the objects created here. Native Body removal owns
            # its Origin and the Origin's own datum features.
            while made:
                if not scratchdoc.may_discard(doc, *made, *origin_parts):
                    raise RuntimeError("Unexpected object or link in the hole preview. Cleanup stopped.")
                if len(made) == 1:
                    origin = made[0].Origin
                    parts = () if origin is None else (origin, *origin.OriginFeatures)
                    if (len(parts) != len(origin_parts)
                            or any(now is not old for now, old in zip(parts, origin_parts))):
                        raise RuntimeError("The preview body's origin changed.")
                obj = made[-1]
                name = obj.Name
                if doc.getObject(name) is not obj:
                    raise RuntimeError("The hole preview object was replaced.")
                doc.removeObject(name)
                made.pop()
            if not scratchdoc.contains_only(doc):
                raise RuntimeError("The hole preview was retained for review.")
        finally:
            restored = scratchdoc.restore_active(active, doc)
        if restored:
            if App.GuiUp:
                try:
                    Gui.setActiveDocument(active.Name)
                except Exception as _fw_err:
                    _fw_log("asmfeature.py:622", _fw_err)
    # The options loop ends at "far". Index by the complete specification
    # instead, and bound the number of sizes retained while users type.
    if len(_DIMS) >= 128:
        _DIMS.pop(next(iter(_DIMS)))
    _DIMS[cache_key] = out.copy()
    return out


def _widening(big, small, angle, z0, up):
    """A cone that widens to radius big at z0 (up: the cavity goes down from there; else up), narrowing to
    small over the countersink's depth. It starts a little outside z0 so the cut leaves no sliver."""
    import math
    import Part
    half = math.radians(max(1.0, min(angle, 179.0)) / 2.0)
    h = (big - small) / math.tan(half)
    lip = 0.02
    e = lip * math.tan(half)
    if up:
        return Part.makeCone(big + e, small, h + lip, V(0, 0, z0 + lip), V(0, 0, -1))
    return Part.makeCone(big + e, small, h + lip, V(0, 0, z0 - lip), V(0, 0, 1))


def hole_solid(dims, length, exit_depth=None):
    """The hole's cavity, its top centre at the origin, going down -z. The Options' countersinks are in
    it: near side at the top, under head on the counterbore's floor, far side where the hole comes out
    (exit_depth: how far down that is)."""
    import math
    import Part
    from . import asmholekinds
    r = dims["diameter"] / 2.0
    depth = length if dims["through"] else dims["depth"]
    solid = asmholekinds.solid(dims, length, exit_depth)
    if solid is not None and not dims.get("pipe"):
        return solid                    # (its head is in it)
    if solid is None:
        solid = Part.makeCylinder(r, depth, V(0, 0, -depth))
    if not dims["through"] and dims["point_angle"] > 0 and not dims.get("pipe"):
        tip = r / math.tan(math.radians(dims["point_angle"] / 2.0))
        solid = solid.fuse(Part.makeCone(r, 0, tip, V(0, 0, -depth), V(0, 0, -1)))
    rc = dims["cut_diameter"] / 2.0
    rim = r
    if dims["cut"] == "cbore" and rc > r and dims["cut_depth"] > 0:
        solid = solid.fuse(Part.makeCylinder(rc, dims["cut_depth"], V(0, 0, -dims["cut_depth"])))
        rim = rc
    elif dims["cut"] == "csk" and rc > r and dims["csk_angle"] > 0:
        h = (rc - r) / math.tan(math.radians(dims["csk_angle"] / 2.0))
        solid = solid.fuse(Part.makeCone(rc, r, h, V(0, 0, 0), V(0, 0, -1)))
        rim = rc
    near, under, far = dims.get("near"), dims.get("under"), dims.get("far")
    if near and near[0] / 2.0 > rim:
        solid = solid.fuse(_widening(near[0] / 2.0, rim, near[1], 0.0, True))
    if under and dims["cut"] == "cbore" and dims["cut_depth"] > 0 and under[0] / 2.0 > r:
        solid = solid.fuse(_widening(under[0] / 2.0, r, under[1], -dims["cut_depth"], True))
    if far and exit_depth is not None and far[0] / 2.0 > r:
        solid = solid.fuse(_widening(far[0] / 2.0, r, far[1], -exit_depth, False))
    return solid.removeSplitter()


def _keep(feat):
    """The names of the only components a feature cuts, or None: every one it reaches."""
    return None if getattr(feat, "AutoSelect", True) else set(getattr(feat, "Scope", []) or [])


def _intervals(asm, p, down, keep=None):
    """Where the line from p along down is inside the components (keep: their names, None: all): [(from, to)] distances,
    nearest first."""
    import Part
    from . import asmsubcut
    line = Part.LineSegment(p, p + down * (2.0 * _span(asm) + 1.0)).toShape()
    out = []
    for comp in _links(asm):
        if _fastener(comp) or keep is not None and not keep & {comp.Name, asmsubcut.top(comp).Name}:
            continue
        try:
            common = line.common(global_shape(comp))
        except Exception:
            continue
        for e in common.Edges:
            ds = sorted((v.Point - p).dot(down) for v in e.Vertexes)
            if len(ds) >= 2 and ds[-1] - ds[0] > 1e-6:
                out.append((ds[0], ds[-1]))
    return sorted(out)


def _end_target(asm, spec):
    """The picked vertex point or face of an Up To Vertex / Up To Surface / Offset From Surface end."""
    ref = spec.get("end_ref") or ""
    if not ref or not spec.get("end_target"):       # (the Type tab empties end_target when the end changes)
        return None
    if spec.get("end") == "Up To Vertex":
        name, _bar, xyz = ref.partition("|")
        comp = next((c for c in ac.components(asm) if c.Name == name), None)
        try:
            return comp.Placement.multVec(V(*(float(v) for v in xyz.split(",")))) if comp is not None else None
        except ValueError:
            return None
    faces = _faces_at(asm, [ref])
    return faces[0] if faces else None


def end_depth(asm, spec, p, down, strict=False):
    """How deep the hole goes from p, for an end condition worked out from the parts, or None (a plain
    Blind or Through All). Up To Next stops where the hole first comes out of its part. strict: None too when the
    picked face or vertex is not ahead of p (else a hole 0.1 mm deep, as up to 0.5.5)."""
    end = spec.get("end")
    if end == "Up To Next":
        for a, b in _intervals(asm, p, down):
            if a <= 0.05 and b > 0.05:
                return b
        return None
    target = _end_target(asm, spec) if end in ("Up To Vertex", "Up To Surface", "Offset From Surface") else None
    if target is None:
        return None
    if end == "Up To Vertex":
        depth = (target - p).dot(down)
    else:
        import Part
        depth = None
        try:
            hit = Part.LineSegment(p - down * 1e4, p + down * 1e4).toShape().common(target)
            if hit.Vertexes:
                depth = (hit.Vertexes[0].Point - p).dot(down)
        except Exception:
            depth = None
        if depth is None and target.Surface.TypeId == "Part::GeomPlane":
            u, v = target.Surface.parameter(p)
            q, n = target.Surface.value(u, v), target.normalAt(u, v)
            if abs(down.dot(n)) > 1e-9:
                depth = (q - p).dot(n) / down.dot(n)
        if depth is None:
            return None
        if end == "Offset From Surface":
            off = float(spec.get("end_offset") or 0.0)
            depth = depth + off if spec.get("end_reverse") else depth - off
    return None if strict and depth < 1e-6 else max(depth, 0.1)


def wizard_tool(feat, asm=None):
    spec, points = json_spec(feat), list(getattr(feat, "Points", None) or [])
    normal = V(feat.Normal)
    if not spec or not points or normal.Length < 1e-9:
        return None
    normals = [V(*n) for n in (spec.get("normals") or [])]      # extapps106: each hole its own way (round faces)
    if len(normals) != len(points):
        normals = [normal] * len(points)
    out = None
    try:
        for one in wizard_holes(asm or ac.assembly_of(feat.Document), spec, points, normals, feat.Reversed, _keep(feat)):
            out = one if out is None else out.fuse(one)
    except ValueError:
        return None                     # (_why_nothing says it)
    return out


def wizard_holes(asm, spec, points, normals, reverse=False, keep=None):
    """The cavity of each of the holes, one after the other. keep: see _intervals. ValueError: one can't be made there,
    and why."""
    from . import asmholekinds
    dims = hole_dims(spec)
    if dims.get("refused"):
        raise ValueError(dims["refused"])
    length = 2.0 * _span(asm) + 1.0
    worked_out = spec.get("end") in asmholekinds.WORKED_OUT
    tip = bool(spec.get("end_tip"))             # Up To Vertex / Surface, Offset: with the drill point, as in a part
    tapers = dims["through"] and dims.get("taper")
    base = {}
    for p, normal in zip(points, normals):
        normal = V(normal).normalize()
        out = normal * -1 if reverse else normal
        down = out * -1
        p = V(p)
        depth = end_depth(asm, spec, p, down, tip) if worked_out else None
        if tip and depth is None:
            raise ValueError("A hole does not reach the face or vertex it goes up to.")
        exit_depth = None
        d = dims
        if depth is not None:       # a depth worked out from the parts: as a hole of that depth
            d = dict(dims, through=False, depth=depth, limited=True) if tip or "slot" in dims or "legacy" in dims \
                else dict(dims, through=True)
            if spec.get("end") == "Up To Next":
                exit_depth = depth
        elif dims["through"] and (dims.get("far") or tapers):
            ends = [b for _a, b in _intervals(asm, p, down, keep)]
            exit_depth = max(ends) if ends else None
        key = (depth, exit_depth)
        if key not in base:
            base[key] = hole_solid(d, depth if depth is not None else length, exit_depth)
        one = base[key].copy()
        one.Placement = App.Placement(p, asmholekinds.turned(spec, normal, out))
        yield one


def _faces_at(asm, items):
    """[global face] for "component|x,y,z" items (a point on the face in the component's frame)."""
    import Part
    comps = {c.Name: c for c in ac.components(asm)}
    out = []
    for item in items or []:
        name, _bar, xyz = item.partition("|")
        comp = comps.get(name)
        try:
            p = V(*(float(v) for v in xyz.split(",")))
        except ValueError:
            continue
        if comp is None:
            continue
        shape = global_shape(comp)
        g = comp.Placement.multVec(p)
        v = Part.Vertex(g)
        best = min(shape.Faces, key=lambda f: f.distToShape(v)[0], default=None)
        if best is not None and best.distToShape(v)[0] < 1e-5:
            out.append(best)
    return out


def weld_path(feat, asm):
    """The edges where the Weld From faces meet the Weld To faces."""
    edges = []
    for a in _faces_at(asm, feat.WeldFrom):
        for b in _faces_at(asm, feat.WeldTo):
            try:
                sec = a.section(b)
            except Exception as _fw_err:
                _fw_log("asmfeature.py:704", _fw_err)
                continue
            edges += [e for e in sec.Edges if e.Length > 1e-6]
    return edges


def bead_shape(edges, size):
    """A round bead of diameter size along each edge (SolidWorks shows weld beads as a cosmetic body)."""
    import Part
    out = None
    for e in edges:
        u = e.FirstParameter
        t = e.tangentAt(u)
        circle = Part.Wire(Part.makeCircle(size / 2.0, e.valueAt(u), t))
        try:
            pipe = Part.Wire([e]).makePipeShell([circle], True, False)
        except Exception:
            continue
        out = pipe if out is None else out.fuse(pipe)
    return out


def _bead_for(feat):
    bead = getattr(feat, "Bead", None)
    if bead is not None:
        return bead
    doc = feat.Document
    bead = doc.addObject("Part::FeaturePython", "WeldBead")
    CutBody(bead)
    if App.GuiUp and bead.ViewObject is not None:
        ViewProviderCutBody(bead.ViewObject)
    bead.addProperty("App::PropertyString", BEAD_PROP, "FreeCAD", "The weld bead of an assembly Weld Bead")
    setattr(bead, BEAD_PROP, feat.Name)
    bead.Label = feat.Label + " bead"
    if App.GuiUp and bead.ViewObject is not None:
        try:
            bead.ViewObject.ShowInTree = False
            bead.ViewObject.ShapeAppearance = [App.Material(DiffuseColor=(0.55, 0.45, 0.35))]
        except Exception as _fw_err:
            _fw_log("asmfeature.py:739", _fw_err)
    feat.Bead = bead
    return bead


def update_weld(feat, asm, structure=False):
    bead = getattr(feat, "Bead", None)
    if bead is None:
        if not structure:
            return
        bead = _bead_for(feat)
    edges = weld_path(feat, asm)
    shape = bead_shape(edges, float(getattr(feat.Radius, "Value", feat.Radius))) if edges else None
    import Part
    bead.Shape = shape if shape is not None else Part.Shape()
    try:
        bead.purgeTouched()
    except Exception as _fw_err:
        _fw_log("asmfeature.py:757", _fw_err)


def _face_ref(asm, item):
    """(component, "FaceN", global face) for a "component|x,y,z" item, or None."""
    import Part
    name, _bar, xyz = item.partition("|")
    comp = next((c for c in ac.components(asm) if c.Name == name), None)
    try:
        p = V(*(float(v) for v in xyz.split(",")))
    except ValueError:
        return None
    if comp is None:
        return None
    shape = global_shape(comp)
    v = Part.Vertex(comp.Placement.multVec(p))
    for i, f in enumerate(shape.Faces):
        if f.distToShape(v)[0] < 1e-5:
            return comp, "Face%d" % (i + 1), f
    return None


def pulleys(asm, items):
    """[(component, "FaceN", centre, axis, radius, face)] for the round faces picked."""
    out = []
    for item in items or []:
        ref = _face_ref(asm, item)
        if ref is None:
            continue
        g = ac.geometry(ref[2])
        if g is None or g[0] != "axis" or len(g) < 4 or g[3] <= 0:
            continue
        axis = V(g[2]).normalize()
        centre = V(g[1]) + axis * (ref[2].CenterOfMass - V(g[1])).dot(axis)    # mid height
        out.append((ref[0], ref[1], centre, axis, g[3], ref[2]))
    return out


def flips_of(items, flipped):
    """[True for each member the belt goes round on the inside] (Flip belt side)."""
    flipped = set(flipped or [])
    return [i in flipped for i in items or []]


def belt_wire(members, offset=0.0, flips=None):
    """The belt around the pulleys in order, outside each (inside the ones in flips: SolidWorks'
    Flip belt side), as one closed wire in the first pulley's plane (SolidWorks' Belt sketch)."""
    import math
    import Part
    if len(members) < 2:
        return None
    c0, n = members[0][2], members[0][3]
    flips = list(flips or [])
    circles = []
    for k, m in enumerate(members):
        c = m[2] - n * (m[2] - c0).dot(n)       # into the first pulley's plane
        r = m[4] + offset
        circles.append((c, -r if k < len(flips) and flips[k] else r))     # inside: a signed radius
    area = V()
    for i in range(len(circles)):
        area += circles[i][0].cross(circles[(i + 1) % len(circles)][0])
    if len(circles) > 2 and area.dot(n) < 0:
        circles.reverse()                       # the belt goes round anticlockwise
    tangents = []
    for i in range(len(circles)):
        (c1, r1), (c2, r2) = circles[i], circles[(i + 1) % len(circles)]
        d = c2 - c1
        L = d.Length
        if L <= abs(r1 - r2) + 1e-9 or (r1 * r2 < 0 and L <= abs(r1) + abs(r2) + 1e-9):
            return None
        d = d * (1.0 / L)
        a = (r1 - r2) / L
        m = d * a + d.cross(n) * math.sqrt(max(0.0, 1 - a * a))
        tangents.append((c1 + m * r1, c2 + m * r2))
    edges = []
    for i, (c, r) in enumerate(circles):
        arrive, leave = tangents[i - 1][1], tangents[i][0]
        circle = Part.Circle(c, n if r > 0 else n * -1, abs(r))     # inside: round the other way
        a1, a2 = circle.parameter(arrive), circle.parameter(leave)
        while a2 <= a1 + 1e-9:
            a2 += 2 * math.pi
        if a2 - a1 > 1e-7:
            edges.append(Part.Edge(circle, a1, a2))
        if (tangents[i][1] - leave).Length > 1e-7:
            edges.append(Part.LineSegment(leave, tangents[i][1]).toShape())
    try:
        return Part.Wire(Part.__sortEdges__(edges))
    except Exception:
        return Part.Wire(edges)


def belt_solid(wire, members, thickness):
    """Create belt part: the belt as a solid, thickness by the first pulley's face width."""
    import Part
    face = members[0][5]
    n = members[0][3]
    heights = [v.Point.dot(n) for v in face.Vertexes] or [0.0]
    width = max(heights) - min(heights) if len(heights) > 1 else 5.0
    width = width if width > 1e-6 else 5.0
    e = wire.OrderedEdges[0]
    u = e.FirstParameter
    p, t = e.valueAt(u), e.tangentAt(u)
    out = t.cross(n).normalize()               # away from the pulley (the belt goes anticlockwise)
    if (p - members[0][2]).dot(out) < 0:
        out = out * -1
    mid = members[0][2] + n * ((max(heights) + min(heights)) / 2.0 - members[0][2].dot(n))
    p = p + n * (mid - p).dot(n)
    th = max(thickness, 0.1)
    corners = [p, p + out * th, p + out * th + n * width, p + n * width]
    corners = [q - n * (width / 2.0) for q in corners]
    section = Part.makePolygon(corners + [corners[0]])
    w = Part.Wire(Part.__sortEdges__([edge.translated(n * 0) for edge in wire.Edges]))
    return w.makePipeShell([section], True, False)


def drive_length(asm, items, flips, offset, target):
    """SolidWorks' Driving belt length: the last member that is not fixed slides along the line from
    the member before it until the belt is target long. True when it got there."""
    import FreeCAD as App
    fixed = set(ac.grounded(asm))
    members = pulleys(asm, items)
    k = next((i for i in range(len(members) - 1, 0, -1) if members[i][0] not in fixed), None)
    if k is None or target <= 0:
        return False
    comp = members[k][0]
    start = App.Placement(comp.Placement)
    d = members[k][2] - members[k - 1][2]
    if d.Length < 1e-9:
        return False
    d = d * (1.0 / d.Length)

    def length_at(t):
        comp.Placement = App.Placement(start.Base + d * t, start.Rotation)
        w = belt_wire(pulleys(asm, items), offset, flips)
        return w.Length if w is not None else None

    lo, hi = -0.0, 0.0
    now = length_at(0.0)
    if now is None:
        comp.Placement = start
        return False
    step = max(1.0, abs(target - now))
    if target > now:
        hi = step
        while (length_at(hi) or 0.0) < target and hi < 1e6:
            hi *= 2.0
    else:
        lo = -step
        while True:
            v = length_at(lo)
            if v is None or v <= target or lo < -1e6:
                break
            lo *= 2.0
        if length_at(lo) is None:           # the pulleys would overlap first: as close as they go
            a, b = lo, 0.0
            for _i in range(50):
                m = (a + b) / 2.0
                a, b = (m, b) if length_at(m) is None else (a, m)
            lo = b
    for _i in range(60):
        m = (lo + hi) / 2.0
        v = length_at(m)
        if v is None or v < target:
            lo = m
        else:
            hi = m
    got = length_at(hi)
    if got is None or abs(got - target) > 1e-3:
        comp.Placement = start
        return False
    return True


def _feat_flips(feat, asm):
    return flips_of([i for i in feat.Members if _face_ref(asm, i) is not None], getattr(feat, "FlipSides", []))


def belt_length(feat, asm):
    members = pulleys(asm, feat.Members)
    off = float(getattr(feat.Thickness, "Value", feat.Thickness)) / 2.0 if feat.UseThickness else 0.0
    w = belt_wire(members, off, _feat_flips(feat, asm))
    return w.Length if w is not None else 0.0


def update_belt(feat, asm, structure=False):
    import Part
    shown = getattr(feat, "Bead", None)
    if shown is None:
        if not structure:
            return
        shown = _bead_for(feat)
        if App.GuiUp and shown.ViewObject is not None:
            try:
                shown.ViewObject.LineWidth = 2.0
                shown.ViewObject.LineColor = (0.2, 0.4, 0.9)
                shown.ViewObject.ShapeAppearance = [App.Material(DiffuseColor=(0.15, 0.15, 0.15))]
            except Exception as _fw_err:
                _fw_log("asmfeature.py:884", _fw_err)
    members = pulleys(asm, feat.Members)
    th = float(getattr(feat.Thickness, "Value", feat.Thickness))
    flips = _feat_flips(feat, asm)
    wire = belt_wire(members, th / 2.0 if feat.UseThickness else 0.0, flips)
    shape = Part.Shape()
    if wire is not None:
        shape = wire
        if feat.BeltPart:
            try:
                inner = belt_wire(members, 0.0, flips)
                shape = belt_solid(inner, members, th if feat.UseThickness else 1.0)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: belt part: %s\n" % error)
    shown.Shape = shape
    try:
        shown.purgeTouched()
    except Exception as _fw_err:
        _fw_log("asmfeature.py:901", _fw_err)


def belt_mates(feat):
    asm = ac.assembly_of(feat.Document)
    if asm is None:
        return []
    return [j for j in ac.joint_items(asm) if getattr(j, BELT_PROP, "") == feat.Name]


def engage(feat):
    """Engage belt: each pulley turns with the next, as a belt makes them (FreeCAD's Belt joint,
    the ratio from the diameters). Remade on each OK."""
    asm = ac.assembly_of(feat.Document)
    doc = feat.Document
    for j in belt_mates(feat):
        doc.removeObject(j.Name)
    if asm is None or not feat.Engage:
        return []
    members = pulleys(asm, feat.Members)
    flips = _feat_flips(feat, asm)
    out = []
    for k, (a, b) in enumerate(zip(members, members[1:])):
        if a[0] is b[0]:
            continue
        same = (flips[k] if k < len(flips) else False) == (flips[k + 1] if k + 1 < len(flips) else False)
        # a pulley the belt goes round on the inside turns the other way (Flip belt side)
        j = ac.add_mate(asm, "Gear", (a[0], a[1]), (b[0], b[1]), value=(2 * a[4], 2 * b[4], same),
                        name="BeltMate%d" % (len(out) + 1) if len(out) else _belt_name(asm, feat))
        j.addProperty("App::PropertyString", BELT_PROP, "FreeCAD", "Made by this Belt/Chain")
        setattr(j, BELT_PROP, feat.Name)
        out.append(j)
    return out


def _belt_name(asm, feat):
    return "BeltMate" + feat.Label[len("Belt"):] if feat.Label.startswith("Belt") else "BeltMate1"


def _series_json(feat, name):
    import json
    try:
        return json.loads(getattr(feat, name, "") or "{}")
    except ValueError:
        return {}


def series_parts(feat):
    """The Hole Series' Middle Part and Last Part tabs, with older files' Tapped read as SolidWorks'
    defaults (middle: auto size; last: tapped when Tapped, Through All)."""
    middle = dict({"auto": True}, **_series_json(feat, "SeriesMiddle"))
    last = _series_json(feat, "SeriesLast")
    if not last:
        last = {"kind": "Straight Tap" if getattr(feat, "Tapped", False) else "Hole", "auto": True, "end": "Through All"}
    last.setdefault("auto", True)
    last.setdefault("end", "Through All")
    return middle, last


def _series_comps(feat, asm):
    """The components a Hole Series may go through, also the parts in subassemblies. Its pieces go into the part files: a
    series from before it could do that (no "subs" in its Spec) leaves those parts alone until its page is closed with OK."""
    from . import asmsubcut
    comps = [c for c in ac.components(asm) if c.TypeId == "App::Link"]
    if json_spec(feat).get("subs"):
        comps += asmsubcut.parts(asm)
    return [c for c in comps if not _fastener(c)]


def series_spots(feat):
    """[(point, normal, hole)] of a Hole Series: hole is the name of the component whose own hole the series goes on from
    there (Use existing hole), or "". Up to 0.5.5 that was not kept: such a series takes its first part as a new one."""
    holes = json_spec(feat).get("existing") or []
    points = [V(p) for p in getattr(feat, "Points", None) or []]
    return [(p, V(feat.Normal), holes[i] if len(holes) == len(points) else "") for i, p in enumerate(points)]


def series_tools(feat, asm, places=None, among=None, pattern=None):
    """SolidWorks' Hole Series: one hole through a stack of components, each part getting its own
    piece: the first the First Part tab's hole (its head, counterbore or countersink), the middle
    ones the Middle Part tab's clearance (auto: the first part's), the last one the Last Part tab's
    hole or tap drill, Through All or Blind from where it enters that part. [(component, solid)].
    Where it goes on from a hole that is there, that hole's component is the first one and is not cut.
    For the copies a pattern makes: places = theirs as series_spots, among = the components they may go through."""
    import json
    import Part
    try:
        spec = json.loads(feat.Spec or "{}")
    except ValueError:
        return []
    for key in ("existing", "subs"):
        spec.pop(key, None)
    if places is None:
        places = series_spots(feat)
    if not spec or not places or V(feat.Normal).Length < 1e-9:
        return []
    span = 2.0 * _span(asm) + 1.0
    first = hole_dims(dict(spec, end="Through All"))
    head = hole_solid(first, span)
    middle, last = series_parts(feat)
    mid_d = first["diameter"]
    if not middle.get("auto"):
        try:
            mid_d = hole_dims(dict(spec, **dict(middle, kind="Hole", end="Through All")))["diameter"]
        except Exception as _fw_err:
            _fw_log("asmfeature.py:983", _fw_err)
    last_d = first["diameter"]          # auto: sized from the start part, as the middle ones
    try:
        if last.get("kind") == "Straight Tap":
            tap = dict(spec, kind="Straight Tap", type="Tapped hole") if last.get("auto") else dict(spec, **last)
            last_d = hole_dims(dict(tap, kind="Straight Tap", end="Through All"))["diameter"]
        elif not last.get("auto"):
            last_d = hole_dims(dict(spec, **dict(last, kind="Hole", end="Through All")))["diameter"]
    except Exception as _fw_err:
        _fw_log("asmfeature.py:992", _fw_err)
    blind = last.get("end") == "Blind"
    depth = float(last.get("depth", 10.0) or 10.0)
    comps = _series_comps(feat, asm)
    kept = set(getattr(feat, "Scope", []) or [])
    if among is not None:
        comps = list(among)
    elif kept:      # SolidWorks keeps the parts the series was made through: a part put in the hole later is not drilled
        comps = [c for c in comps if c.Name in kept]
    out = []
    shapes = {}
    for p, normal, hole in places:
        p, normal = V(p), V(normal).normalize()
        down = normal * -1
        rot = App.Rotation(V(0, 0, 1), normal)
        if hole:        # (a part that only touches the start of the hole from outside is not behind it)
            inside = 2e-3
            hits = [(start + inside, c) for start, c in _through(feat, comps, p + down * inside, normal, span, pattern, shapes)
                    if c.Name != hole]
        else:
            hits = _through(feat, comps, p, normal, span, pattern, shapes)
        for i, (start, comp) in enumerate(hits):
            at = App.Placement(V(p), rot)
            if i == 0 and not hole:
                solid = head.copy()
            elif i == len(hits) - 1:
                if blind:
                    solid = Part.makeCylinder(last_d / 2.0, depth, V(0, 0, -depth))
                    at = App.Placement(V(p) + down * max(start, 0.0), rot)
                else:
                    solid = Part.makeCylinder(last_d / 2.0, span, V(0, 0, -span))
            else:
                solid = Part.makeCylinder(mid_d / 2.0, span, V(0, 0, -span))
            solid.Placement = at
            out.append((comp, solid))
    return out


def _through(feat, comps, point, normal, span, pattern=None, shapes=None):
    """[(how far in it starts, component)]: the components a Hole Series goes through at a place, the first one first."""
    import Part
    shapes = {} if shapes is None else shapes
    line = Part.LineSegment(V(point) + normal * 1e-3, V(point) - normal * span).toShape()
    hits = []
    for comp in comps:
        try:
            if comp.Name not in shapes:
                shapes[comp.Name] = _before_series(feat, comp, pattern)
            common = line.common(shapes[comp.Name])
        except Exception as _fw_err:
            _fw_log("asmfeature.py:1013", _fw_err)
            continue
        if common.Edges:
            hits.append((min((V(point) - v.Point).dot(normal) for e in common.Edges for v in e.Vertexes), comp))
    return sorted(hits, key=lambda h: h[0])


def copied_series_tools(feat, asm, places, pattern):
    """series_tools for the copies a pattern makes at places. They go through the components the pattern may cut and those
    of the series itself, not through one that was put in the series' own hole later (a bolt)."""
    comps = _series_comps(feat, asm)
    kept = set(getattr(feat, "Scope", []) or [])
    if kept and V(feat.Normal).Length > 1e-9:
        def part(comp):
            body = own_part(comp)
            return (body.Document.Name, body.Name) if body is not None else comp.Name
        normal = V(feat.Normal).normalize()
        others = [c for c in comps if c.Name not in kept]
        span = 2.0 * _span(asm) + 1.0
        inside = {part(c) for p in feat.Points for _start, c in _through(feat, others, p, normal, span)}
        inside -= {part(c) for c in comps if c.Name in kept}
        comps = [c for c in comps if c.Name in kept or part(c) not in inside]
    if getattr(pattern, "AutoSelect", True):
        return series_tools(feat, asm, places, comps, pattern)
    chosen = set(getattr(pattern, "Scope", []) or [])
    comps = [c for c in comps if _chosen(c, chosen) or not kept or c.Name in kept]
    return [(c, s) for c, s in series_tools(feat, asm, places, comps, pattern) if _chosen(c, chosen)]


def _fastener(comp):
    """A Toolbox fastener (a Smart Fastener in the series' own hole is never drilled)."""
    try:
        from . import toolbox
        return toolbox.is_fastener(comp)
    except Exception:
        return False


def _before_series(feat, comp, pattern=None):
    """The component's shape without this Hole Series' own piece in its part (the part carries it
    as a feature, so the hole would hide where the series goes through), nor its pattern's."""
    try:
        body = own_part(comp) if comp.TypeId == "App::Link" else None
        made = propagated(body.Document) if body is not None else {}
        cuts = [c for c in (_cut_in(made, f) for f in (feat, pattern) if f is not None) if c is not None]
        cut = min(cuts, key=lambda c: body.Group.index(c) if c in body.Group else -1, default=None)
        base = getattr(cut, "BaseFeature", None) if cut is not None else None
        if base is not None and not base.Shape.isNull():
            shape = base.Shape.copy()
            shape.Placement = _gplacement(comp).multiply(shape.Placement)
            return shape
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Hole Series: %s\n" % error)
    return global_shape(comp)


def series_components(feat, asm):
    """The components the series goes through, first to last, once each; one whose own hole it goes on from comes first."""
    holes = {hole for _p, _n, hole in series_spots(feat)}
    out = [c for c in _links(asm) if c.Name in holes]
    for comp, _solid in series_tools(feat, asm):
        if comp not in out:
            out.append(comp)
    return out


def twist_of(feat):
    """(kind, radians or vector) of a Swept Cut's Profile Twist."""
    import math
    kind = getattr(feat, "Twist", "") or "None"
    if kind == "Specify Twist Value":
        v = float(getattr(feat, "TwistValue", 0.0) or 0.0)
        unit = getattr(feat, "TwistUnit", "") or "Degrees"
        return kind, math.radians(v) if unit == "Degrees" else v * 2 * math.pi if unit == "Turns" else v
    if kind == "Specify Direction Vector":
        return kind, V(getattr(feat, "TwistVector", V(0, 0, 1)))
    return "None", None


def _twisted(spine, outline, angle):
    """The outline carried along the spine (turning with it) and turned about the path by angle (radians) in all: Profile
    Twist, Specify Twist Value. Made as a part's sweep makes it. Up to 0.5.4 it was a loft through copies: a circle could
    not be made or came out far too small without a message, above all one beside the path."""
    import Part
    from . import loftsweep, surfacepms
    plane = outline.findPlane()
    normal = V(plane.Axis) if plane is not None else V(spine.OrderedEdges[0].tangentAt(0))
    skin = surfacepms.sections_sweep(outline, spine, None, normal, False, math_deg(angle), [])
    ends = [Part.Wire(es) for es in Part.sortEdges(loftsweep._open_edges(skin))]
    if spine.isClosed() and ends:
        raise ValueError("On a closed path the twist must bring the profile round to where it started, for example by 360 "
                         "degrees.")
    return loftsweep._solid(skin, ends)


def _moved(wire, plc):
    w = wire.copy()
    w.transformShape(plc.toMatrix())
    return w


def math_deg(rad):
    import math
    return math.degrees(rad)


def sweep_tool(profile, path, orientation="Follow Path", twist=("None", None)):
    """The profile's closed loops swept along the path sketch, solid in the assembly: a loop inside another is a hole.
    Options' Orientation: Follow Path (the profile turns with the path) or Keep Normal Constant (it stays
    parallel to where it started). Profile Twist: Specify Twist Value turns the profile about the
    path by the value over its length; Specify Direction Vector keeps the profile's up along it."""
    import Part
    del sweep_why[:]
    if profile is None or path is None:
        return None
    wires = [w for w in profile.Shape.Wires if w.isClosed()]
    edges = path.Shape.Edges
    if not wires or not edges:
        return None
    try:
        spine = Part.Wire(Part.__sortEdges__(edges))
        if any(a.distToShape(b)[0] < 1e-6 for i, a in enumerate(wires) for b in wires[i + 1:]):
            raise ValueError("The loops of the profile must not touch or cross each other.")
        faces = (Part.makeFace(wires, "Part::FaceMakerBullseye") if len(wires) > 1 else Part.Face(wires[0])).Faces
        pieces = []
        for face in faces:
            outer = face.OuterWire
            loops = [outer] + [w for w in face.Wires if not w.isSame(outer)]
            swept = [_swept(spine, w, orientation, twist) for w in loops]
            if None in swept:
                return None
            pieces.append(_hollow(swept[0], swept[1:]) if swept[1:] else swept[0])
        return Part.makeCompound(pieces) if pieces[1:] else pieces[0]
    except Exception as error:
        if type(error) is ValueError:       # said here in plain words
            sweep_why.append(str(error))
        App.Console.PrintWarning("FreeCAD: Swept Cut: %s\n" % error)
        return None


def _turns_over(spine):
    """Whether the path bends one way and then the other within one curve, an S. A profile that turns with the path's own
    curvature goes over by half a turn there, so it is carried along without that turn, as a part's sweep does."""
    for e in spine.OrderedEdges:
        if type(e.Curve).__name__ in ("Line", "LineSegment", "Circle", "ArcOfCircle"):
            continue
        a, b = e.ParameterRange
        last = None
        for i in range(401):
            u = a + (b - a) * i / 400.0
            try:
                if e.curvatureAt(u) * e.Length < 1e-6:
                    continue
                normal = e.normalAt(u)
            except Exception:                   # no normal where the curve is straight
                continue
            if last is not None and normal.dot(last) < 0.7:
                return True
            last = normal
    return False


def _hollow(outer, holes):
    """The swept solid outer with the swept solids holes taken out. They meet at the flat ends only, so the faces are put
    together: FreeCAD's own cut of two swept solids can come out wrong along a curve, without a message."""
    import Part
    flat = [[f for f in h.Faces if type(f.Surface).__name__ == "Plane"] for h in holes]
    ends, taken, faces = 0, [], []
    for f in outer.Faces:
        plane, inner = f.Surface, []
        if type(plane).__name__ == "Plane":
            for hole in flat:
                inner += [g for g in hole if abs(plane.Axis.dot(g.Surface.Axis)) > 1 - 1e-9
                          and all(abs(plane.Axis.dot(v.Point - plane.Position)) < 1e-5 for v in g.Vertexes)
                          and f.isInside(g.Vertexes[0].Point, 1e-6, True)]
        if inner:
            ends += 1
            taken += inner
            old, f = f, Part.makeFace([f.OuterWire] + [g.OuterWire for g in inner], "Part::FaceMakerBullseye").Faces[0]
            if old.normalAt(0, 0).dot(f.normalAt(0, 0)) < 0:
                f.reverse()
        faces.append(f)
    want = abs(outer.Volume) - sum(abs(h.Volume) for h in holes)
    if ends in (0, 2) and len(taken) == ends * len(holes):
        if ends:
            faces += [f.reversed() for hole in holes for f in hole.Faces if not any(f.isSame(g) for g in taken)]
            solid = Part.makeSolid(Part.makeShell(faces))
            if solid.Volume < 0:
                solid.reverse()
        else:                                   # a closed path: every hole is a hollow of its own
            solid = Part.makeSolid(Part.makeCompound([outer.Shells[0]] + [h.Shells[0].reversed() for h in holes]))
        if solid.isValid() and abs(solid.Volume - want) < 1e-4 * abs(outer.Volume):
            return solid
    out = outer.cut(holes)
    if not out.isValid() or not out.Solids or abs(out.Volume - want) > 1e-2 * abs(outer.Volume):
        raise ValueError("The loops of the profile run into each other along the path.")
    return out


def without(shape, tool):
    """shape with the tool cut out. A profile of several loops beside each other makes a tool of several solids. They go
    in one by one: they may run into each other along the path."""
    several = tool.ShapeType == "Compound" and len(tool.Solids) > 1
    return shape.cut(tool.Solids if several else tool)


def _swept(spine, outline, orientation, twist):
    """One loop of the profile along the path."""
    from . import surfacepms
    kind, value = twist or ("None", None)
    corner = surfacepms._sharp_corner(spine.OrderedEdges)
    if kind == "Specify Twist Value" and value:
        if corner:
            raise ValueError("The profile cannot be twisted round a sharp corner of the path. Round that corner, or use "
                             "another Profile Twist.")
        pipe = _twisted(spine, outline, value)
    elif kind == "Specify Direction Vector" and value is not None and value.Length > 1e-9:
        pipe = _along_vector(spine, outline, V(value).normalize())
    elif orientation == "Keep Normal Constant":
        _no_fold(spine, outline)
        pipe = _pipe(spine, outline)
    else:
        pipe = _pipe(spine, outline, follow=True) if corner or _turns_over(spine) else \
            spine.makePipeShell([outline], True, True)
        return _closed(pipe) if pipe.Volume > 1e-9 else None
    if pipe.ShapeType != "Solid" and pipe.Solids:
        pipe = pipe.Solids[0]
    return _closed(pipe)


sweep_why = []      # why the last sweep_tool made nothing, for the page


def _closed(pipe):
    """The swept solid, or None. FreeCAD can leave its corners open by millimetres and count it as valid: the cut made
    with it is wrong, without a message."""
    import Part
    if not pipe.isValid() or abs(pipe.Volume) <= 1e-9:
        return None
    if pipe.getTolerance(1, Part.Vertex) > 0.1:
        raise ValueError("The faces do not meet at the corners. Change the profile, the path or the Profile Twist.")
    return pipe


def _pipe(spine, outline, vector=None, follow=False):
    """The outline along the path: turning about vector, or parallel to where it started without one, or with the path."""
    import Part
    from . import surfacepms
    mk = Part.BRepOffsetAPI.MakePipeShell(spine)
    if vector is None and surfacepms._sharp_corner(spine.OrderedEdges):
        mk.setTransitionMode(1)         # a mitred corner, as in a part: without it the run after the corner is too thin
    if follow:
        pass
    elif vector is None:
        mk.setTrihedronMode(outline.CenterOfMass, Part.Face(outline).normalAt(0, 0))
    else:
        mk.setBiNormalMode(vector)
    mk.add(outline, False, False)
    mk.build()
    mk.makeSolid()
    return mk.shape()


def _no_fold(spine, outline, vector=None, turns=()):
    """The path runs in the profile's own plane for a while, or goes back through it: FreeCAD folds the faces onto each
    other and the cut is too small, without a message."""
    import Part
    from . import surfacepms
    normal = Part.Face(outline).normalAt(0, 0)
    if surfacepms._slides(spine, normal, vector or normal, turns):
        raise ValueError("The path runs along the profile's own plane there, and the faces fold onto each other. " +
                         ("Pick another direction vector, or turn the profile." if vector else
                          "Use Follow Path, or turn the profile."))


def _along_vector(spine, outline, vector):
    """Specify Direction Vector. Where the path runs along the vector FreeCAD turned the profile over or left the faces
    apart by millimetres: there it is made as in a part (surfacepms.SurfaceSweep, 0.5.5)."""
    import math
    import Part
    from . import loftsweep, surfacepms
    if all(e.tangentAt(u).cross(vector).Length < 1e-6 for e in spine.Edges
           for u in (e.FirstParameter, (e.FirstParameter + e.LastParameter) / 2, e.LastParameter)):
        return _pipe(spine, outline)            # straight along the vector: nothing to turn about
    turns = surfacepms._turns_about(spine, vector)
    if turns is not None:
        _no_fold(spine, outline, vector, turns)
    try:
        pipe = _pipe(spine, outline, vector)
    except Exception:
        if turns is None:
            raise
        pipe = None
    if turns is None or (pipe is not None and pipe.getTolerance(1, Part.Vertex) <= 0.01 and
                         surfacepms._follows(pipe, outline, spine, vector, turns)):
        return pipe
    if not turns:
        return _pipe(spine, outline)
    if surfacepms._sharp_corner(spine.OrderedEdges) or \
            spine.isClosed() and abs(math.sin(turns[-1][-1][2] / 2)) > 1e-6:
        raise ValueError("The path runs along the direction vector. Pick another direction vector.")
    skin = surfacepms._turned_sweep(outline, vector, turns)
    if spine.isClosed():
        return loftsweep._solid(skin, [])
    _place, point, turn = turns[-1][-1]
    end, turned = outline.copy(), App.Rotation(vector, math.degrees(turn))
    end.transformShape(App.Placement(point - turned.multVec(turns[0][0][1]), turned).Matrix)
    return loftsweep._solid(skin, [outline, end])


def _span(asm):
    box = None
    for comp in ac.components(asm):
        try:
            b = global_shape(comp).BoundBox
        except Exception:
            continue
        if box is None:
            box = b
        else:
            box.add(b)
    return box.DiagonalLength if box is not None else 1000.0


def reaches(solid, comp):
    """The cut takes something from the component. The copies of a pattern are tried one by one: together, those that run
    into each other have nothing in common with any shape, and the pattern cut nothing without a word."""
    try:
        shape = global_shape(comp)
        if not solid.BoundBox.intersect(shape.BoundBox):
            return False
        return any(one.common(shape).Volume > 1e-9 for one in (solid.Solids if len(solid.Solids) > 1 else [solid])
                   if one.BoundBox.intersect(shape.BoundBox))
    except Exception:
        return False


def edge_points(feat):
    """{component name: [points on its edges, in the component's own frame]}."""
    out = {}
    for item in getattr(feat, "Edges", None) or []:
        name, _bar, xyz = item.partition("|")
        try:
            x, y, z = (float(v) for v in xyz.split(","))
        except ValueError:
            continue
        out.setdefault(name, []).append(V(x, y, z))
    return out


def edges_at(shape, points, tol=1e-5):
    import Part
    out = []
    for p in points:
        v = Part.Vertex(p)
        near = [(d, i) for i, d in enumerate(e.distToShape(v)[0] for e in shape.Edges) if d < tol]
        if len(near) > 1:       # it is where one edge ends on another: a hole's wall has a seam that ends on the round edge
            near = [(d, i) for d, i in near if not _ends_at(shape.Edges[i], p, tol)] or near
        best = shape.Edges[min(near)[1]] if near else None
        if best is not None and not any(best.isSame(e) for e in out):
            out.append(best)
    return out


def _ends_at(edge, p, tol):
    return not edge.isClosed() and any((v.Point - p).Length < tol for v in edge.Vertexes)


def vertex_corner(shape, point, distances, tol=1e-5):
    """Vertex chamfer: the corner at point cut off through the points that far along its edges
    (the first three edges at the vertex, in the shape's order). None when no such vertex."""
    import Part
    vert = min(shape.Vertexes, key=lambda v: (v.Point - point).Length, default=None)
    if vert is None or (vert.Point - point).Length > tol:
        return None
    p0 = vert.Point
    ends = []
    for e in shape.Edges:
        if len(ends) == 3:
            break
        if not any((v.Point - p0).Length < tol for v in e.Vertexes):
            continue
        d = distances[len(ends)]
        if d <= 0 or d >= e.Length:
            return None
        if (e.valueAt(e.FirstParameter) - p0).Length < tol:
            ends.append(e.valueAt(e.getParameterByLength(d)))
        else:
            ends.append(e.valueAt(e.getParameterByLength(e.Length - d)))
    if len(ends) != 3:
        return None
    a, b, c = ends
    faces = [Part.Face(Part.makePolygon([p0, a, b, p0])), Part.Face(Part.makePolygon([p0, b, c, p0])),
             Part.Face(Part.makePolygon([p0, c, a, p0])), Part.Face(Part.makePolygon([a, b, c, a]))]
    try:
        solid = Part.Solid(Part.Shell(faces))
        if solid.Volume < 0:
            solid.reverse()
        return solid
    except Exception as _fw_err:
        _fw_log("asmfeature.py:1249", _fw_err)
        return None


def scope_of(feat, asm, solid=None):
    comps = _links(asm)
    if getattr(feat, FEATURE_PROP) in EDGE_KINDS:
        names = set(edge_points(feat))
        if not getattr(feat, "AutoSelect", True):
            names &= set(getattr(feat, "Scope", []) or [])
        return [c for c in comps if c.Name in names]
    if feat.AutoSelect:
        solid = solid if solid is not None else tool(feat, asm)
        # a fastener put into the hole is not cut by it (the hole is what it sits in; extapps105)
        return [c for c in comps if solid is not None and not _fastener(c) and reaches(solid, c)]
    return [c for c in comps if _chosen(c, set(feat.Scope)) and not _fastener(c)]


def _chosen(comp, names):
    """Is it in a Feature Scope: itself, or the subassembly it stands in?"""
    from . import asmsubcut
    return comp.Name in names or asmsubcut.top(comp).Name in names


# ---------------------------------------------------------------- applying
def _body_for(comp):
    from . import asmcfginst, asmcutcfg, asmsubcut
    body = cut_body(comp)
    if body is None and hasattr(comp, "way") and asmsubcut.heal(comp.Document):
        body = cut_body(comp)       # it was there, for a link that FreeCAD has made anew
    if body is not None:
        return body
    target, doc = comp.LinkedObject, comp.Document
    body = _parked(comp, target)
    new = body is None
    if new:
        body = doc.addObject("Part::FeaturePython", "AsmCutBody")
    key = (doc.Name, body.Name)     # an earlier cut body, gone with Undo, can have had this name
    _CHANGED.discard(key)
    for d in (_MADE, _STATE):
        d.pop(key, None)
    if not new:
        if asmcfginst.has_copy(comp):
            asmcfginst.free(comp, _in_step(doc))
        comp.LinkedObject = body
        return body
    if asmcfginst.has_copy(comp):
        target = asmcfginst.source(comp)
    CutBody(body)
    body.addProperty("App::PropertyXLink", BODY_PROP, "FreeCAD", "The part this cut body stands for")
    setattr(body, BODY_PROP, asmsubcut.own(comp, target))
    asmsubcut.begin(comp, body)
    body.Label = ac.part_name(comp)
    if App.GuiUp and body.ViewObject is not None:
        ViewProviderCutBody(body.ViewObject)
        try:
            body.ViewObject.ShowInTree = False
        except Exception as _fw_err:
            _fw_log("asmfeature.py:1277", _fw_err)
        body.ViewObject.Visibility = False
    asmcutcfg.take(comp, body)
    comp.LinkedObject = body
    return body


# (document, component) -> the cut body it showed before Edit Part. FreeCAD makes a step "Delete" of its own when an
# object is removed outside a step, and that empties Redo: such a body stays, hidden and linked by nothing, until it is
# wanted again or a step can take it away
_PARKED = {}


def _in_step(doc):
    from . import asmsteps
    return bool(doc.UndoMode == 0 or asmsteps._busy(doc))


def _spare(doc):
    """The cut bodies that no component shows."""
    shown = {o.LinkedObject.Name for o in doc.findObjects("App::Link")
             if o.LinkedObject is not None and o.LinkedObject.Document is doc}
    from . import asmsubcut
    return [o for o in doc.findObjects("Part::FeaturePython") if is_body(o) and o.Name not in shown and
            not asmsubcut.is_away(o)]


def _parked(comp, own):
    """The cut body that comp showed before Edit Part, or one left in the file since. None: a new one is needed."""
    from . import asmcutcfg, asmsubcut
    doc = comp.Document
    name = _PARKED.pop((doc.Name, comp.Name), None)
    others = {b for (d, _comp), b in _PARKED.items() if d == doc.Name}
    cut_of = lambda o: source(o) is own if isinstance(comp, asmsubcut.Inner) else asmcutcfg.same(o, comp)
    spare = [o for o in _spare(doc) if cut_of(o) and o.Name not in others and asmsubcut.fits(o, comp)]
    return next((o for o in spare if o.Name == name), spare[0] if spare else None)


def _sweep(doc):
    """Inside a step: the cut bodies left over from Edit Part go."""
    from . import asmcutcfg, asmtools
    keep = {_PARKED.get((doc.Name, c.Name)) for c in asmtools.uncut() if c.Document is doc}
    for body in _spare(doc):
        if body.Name not in keep and not body.InList:
            asmcutcfg.drop(body)
            doc.removeObject(body.Name)


def _release(comp):
    target = cut_body(comp)
    if target is None:
        return
    own, part = getattr(target, BODY_PROP), source(target)
    asm = ac.assembly_of(comp.Document)
    same = _same_part(target)
    plan = _plan(asm, comp, _local(target), _local(part), same, True, own=part) if asm is not None else []
    from . import asmcutcfg, asmcutsketch
    sketches = asmcutsketch.look(comp)
    names = {j.Name for j, _p, _v in plan}
    try:
        _hush()
    except Exception as _fw_err:
        _fw_log("asmfeature.py:1294", _fw_err)
    _QUIET.update(names)
    try:
        comp.LinkedObject = own
        asmcutcfg.give(comp, target)
    finally:
        _QUIET.difference_update(names)
    _apply(plan, same)
    asmcutsketch.settle(comp, sketches)
    _CHANGED.discard((target.Document.Name, target.Name))
    _MADE.pop((target.Document.Name, target.Name), None)
    if not _in_step(comp.Document):
        _PARKED[(comp.Document.Name, comp.Name)] = target.Name
        return
    try:
        asmcutcfg.drop(target)
        comp.Document.removeObject(target.Name)
    except Exception as _fw_err:
        _fw_log("asmfeature.py:1304", _fw_err)


def _same_surface(a, b, tol=1e-6):
    sa, sb = a.Surface, b.Surface
    if sa.TypeId != sb.TypeId:
        return False
    if sa.TypeId == "Part::GeomPlane":
        na, nb = a.normalAt(0, 0), b.normalAt(0, 0)
        return (na - nb).Length < tol and abs((b.CenterOfMass - a.CenterOfMass).dot(na)) < 1e-5
    if sa.TypeId == "Part::GeomCylinder":
        return abs(sa.Radius - sb.Radius) < tol and sa.Axis.cross(sb.Axis).Length < tol and \
            (sb.Center - sa.Center).cross(sa.Axis).Length < 1e-5
    return a.distToShape(b)[0] < 1e-6 and abs(a.Area - b.Area) < 1e-3 * max(a.Area, 1.0)


def _covers(a, b):
    """The two faces of one surface surely share an area: they have the same edges, or a point well inside one of them
    lies on the other. False says nothing (common() costs 10 ms, this one a tenth of it)."""
    if a.isPartner(b) and a.Placement.isSame(b.Placement, 1e-9):
        return True
    if abs(a.Area - b.Area) > 1e-9 * a.Area or len(a.Edges) != len(b.Edges):
        return False
    ends = sorted(tuple(round(x, 6) for x in e.CenterOfMass) + (round(e.Length, 6),) for e in a.Edges)
    return ends == sorted(tuple(round(x, 6) for x in e.CenterOfMass) + (round(e.Length, 6),) for e in b.Edges)


def match(old_shape, name, new_shape):
    """The name in new_shape of old_shape's element name (the same face, edge or vertex after a cut
    renumbered them), or None."""
    try:
        return _match(old_shape.getElement(name), name.rstrip("0123456789"), new_shape)
    except Exception:
        return None


def _match(old, kind, new_shape):
    if kind == "Face":
        best, area = None, 1e-9
        same = [(i, f) for i, f in enumerate(new_shape.Faces) if _same_surface(old, f)]
        if len(same) == 1 and _covers(old, same[0][1]):
            return "Face%d" % (same[0][0] + 1)
        for i, f in same:
            common = 0.0
            try:
                common = old.common(f).Area
            except Exception as _fw_err:
                _fw_log("asmfeature.py:1337", _fw_err)
            if common > area:
                best, area = "Face%d" % (i + 1), common
        return best
    items = new_shape.Edges if kind == "Edge" else new_shape.Vertexes if kind == "Vertex" else []
    for i, e in enumerate(items):
        if kind == "Vertex" and (e.Point - old.Point).Length < 1e-6:
            return "Vertex%d" % (i + 1)
        if kind == "Edge" and e.Curve.TypeId == old.Curve.TypeId and abs(e.Length - old.Length) < 1e-6 and \
                (e.CenterOfMass - old.CenterOfMass).Length < 1e-6:
            return "Edge%d" % (i + 1)
    return None


class _Same(tuple):
    """A mate's reference whose every element was found again (_plan). uncut: as in _Lost. sure: found by what the
    element is in its part, not by where it was. back: it was missing before."""
    uncut, sure, back = None, False, False


class _Lost(tuple):
    """A mate's reference to an element that is not there now: a cut took it away, or the part no longer has it (_plan).
    uncut: what it is on the part without cuts (_pick_of). made: what _keep_made keeps of an element a cut made."""
    uncut, sure, made = None, True, None


# on a mate with a cut component: {property: [the part's state, the elements' names on the part without its cuts,
# what they are there (_history), the mate's own names for them]}. Written with the cut, so Undo and Redo bring it too,
# and before a save: FreeCAD drops these references when it opens the file. A cut shape has no history. When the part
# changes, a pick is found again by its history in the part; a hole of the assembly is never taken for it.
PICK_PROP = "FwAsmCutPicks"


def _picks(joint):
    try:
        return {p: r for p, r in json.loads(getattr(joint, PICK_PROP, "") or "{}").items() if len(r) == 4}
    except ValueError:
        return {}


def _keep_picks(joint, picks):
    if PICK_PROP not in joint.PropertiesList:
        if not picks:
            return
        joint.addProperty("App::PropertyString", PICK_PROP, "FreeWorks",
                          "What the mate's faces are on the part without the assembly's cuts")
        joint.setPropertyStatus(PICK_PROP, ["Hidden", "Output", "NoRecompute"])
    text = json.dumps(picks) if picks else ""
    if getattr(joint, PICK_PROP) != text:
        setattr(joint, PICK_PROP, text)


# on a mate with a cut component: {property: [the mate's names, the shape of each]} of a face or edge that a cut itself
# made (the wall of a hole) while that cut is gone, for example suppressed. The part knows nothing of it, so without this
# the mate was lost for good once the assembly was saved, closed and opened. Written in the Undo step of the cut.
MADE_PROP = "FwAsmCutMade"


def _made(joint, prop, subs, new_shape):
    """The names in new_shape of the lost elements subs, by what they were when their cut went; None: nothing is kept."""
    import Part
    try:
        was = json.loads(getattr(joint, MADE_PROP, "") or "{}").get(prop)
        if not was or [s.lstrip("?") for s in was[0]] != [s.lstrip("?") for s in subs]:
            return None
        out = []
        for name, text in zip(was[0], was[1]):
            shape, kind = Part.Shape(), name.lstrip("?").rstrip("0123456789")
            shape.importBrepFromString(text)
            out.append(_match({"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind][0], kind, new_shape))
        return out
    except Exception as _fw_err:
        _fw_log("asmfeature.py:made", _fw_err)
        return None


def _keep_made(joint, prop, value):
    """value: [names, BREP texts] of a lost pick, or None (it is on its element)."""
    text = getattr(joint, MADE_PROP, "")
    if not value and not text:
        return
    try:
        every = json.loads(text or "{}")
    except ValueError:
        every = {}
    if value:
        every[prop] = value
    else:
        every.pop(prop, None)
    if MADE_PROP not in joint.PropertiesList:
        joint.addProperty("App::PropertyString", MADE_PROP, "FreeWorks", "The mate's hole while its cut is suppressed")
        joint.setPropertyStatus(MADE_PROP, ["Hidden", "Output", "NoRecompute"])
    now = json.dumps(every) if every else ""
    if now != text:
        setattr(joint, MADE_PROP, now)


def _in_bodies(part, path="", top=None):
    """[(path, shape)]: the bodies of a part that holds several, where they are in it; [] for any other part."""
    out, top = [], top or part
    if is_body(part) or not part.isDerivedFrom("App::Part"):
        return out
    for o in part.Group:
        if o.isDerivedFrom("App::Part"):
            out += _in_bodies(o, path + o.Name + ".", top)
            continue
        s = None if o.isDerivedFrom("App::Origin") else top.getSubObject(path + o.Name + ".")
        if s is not None and not s.isNull() and s.Faces:
            out.append((path + o.Name + ".", s.transformed(top.Placement.inverse().toMatrix())))
    return out


def _in_part(part, sub):
    """The element that a mate names through a body of its part ("Body.Face8"), in the part's own axes, or None. Its
    number counts in that body; in the shape of the whole part, and of a cut component, the faces of all bodies
    count."""
    if "." not in sub or is_body(part):
        return None
    try:
        s = part.getSubObject(sub)
        return None if s is None or s.isNull() else s.transformed(part.Placement.inverse().toMatrix())
    except Exception:
        return None


def _by_body(bodies, shape, names):
    """Elements of the whole part's shape as a pick names them: "Body.Face8" in a part that holds several bodies. All in
    one body: a corner can belong to two that touch."""
    for path, body in bodies:
        found = [match(shape, name, body) for name in names]
        if None not in found:
            return [path + name for name in found]
    return names


def _uncut(part, whole, name, shape):
    """The name in shape of an element of the uncut part ("Face8", or "Body.Face8" in a part of several bodies)."""
    there = _in_part(part, name)
    if there is None:
        return match(whole, name, shape)
    return _match(there, name.split(".")[-1].rstrip("0123456789"), shape)


def _holder(part, names):
    """(the object whose history tells what the elements are, their names in it): the part, or the body
    that has them."""
    path = names[0].rpartition(".")[0]
    if not path or any(n.rpartition(".")[0] != path for n in names):
        return part, names
    return part.getSubObject(path + ".", 1), [n.rpartition(".")[2] for n in names]


def _kind_of(shape, name):
    el = shape.getElement(name)
    return el.Surface.TypeId if el.ShapeType == "Face" else el.Curve.TypeId if el.ShapeType == "Edge" else el.ShapeType


def _history(comp, own, whole, names):
    """What elements of the uncut part are: [asmtrail's record as text, [[FreeCAD's history name, kind] of each]]."""
    from . import asmtrail
    text = ""
    own, names = _holder(own, names)
    if not own.isDerivedFrom("App::Part"):
        whole = own.Shape
    try:
        if asmtrail.on():
            text = asmtrail._text(asmtrail._learn("Reference1", comp, names, own, own.Shape), names, "Reference1")
    except Exception as _fw_err:
        _fw_log("asmfeature.py:history", _fw_err)
    return [text, [[asmtrail._raw(own.Shape, n), _kind_of(whole, n)] for n in names]]


def _pick_of(comp, shape, subs, wholes=None, was=None):
    """What the elements subs of comp's cut shape are on its own part as it is now, or None (a face the cut made).
    wholes: _wholes(body), for a mate."""
    if not subs or any("." in sub or "?" in sub or not sub for sub in subs):
        return None
    body = comp.LinkedObject
    for own, whole in wholes or [(source(body), _local(source(body)))]:
        names = [match(shape, sub, whole) for sub in subs]
        if None not in names:
            break
    else:
        return None
    names = _by_body(_in_bodies(own), whole, names)
    state = _state_on(body, own)
    known = was is not None and was[:2] == [state, names]
    return [state, names, was[2] if known else _history(comp, own, whole, names), list(subs)]


def _wholes(body):
    """[(object, its shape in its own axes)] that a mate's pick on a cut copy can be kept on. The part in its own file
    comes first, also when the subassembly has cut it: the next cut there gives the faces of the subassembly's copy other
    numbers, and no history. The copy is for the walls that only the subassembly's cut has.
    A component in a configuration of its own: only that copy of the part (asmhome knows its faces by the part's)."""
    from . import asmcutcfg
    near = source(body)
    own = near if asmcutcfg.shown(body) is not None else in_file(body)
    return [(x, _local(x)) for x in ([own] if own == near else [own, near])]


def _state_on(body, own):
    """_state_of(body), for a pick that is kept on own."""
    if own == source(body):
        return _state_of(body)
    return "file " + _built(own, (own.Document.Name, own.Name))


def _kept_on(body, pick, wholes):
    """Which of _wholes(body) a mate's stored pick names the elements of. (One from before the subassembly's cut is on the
    part, one from a file of 0.5.5 can be on the subassembly's copy.)"""
    from . import asmtrail
    if len(wholes) > 1 and not pick[0].startswith("file "):
        try:
            e = asmtrail._parse(pick[2][0]) if pick[2][0] else None
            if e is None or list(asmtrail._part_id(_holder(wholes[0][0], pick[1])[0])) != e["part"]:
                return wholes[1]
        except Exception as _fw_err:
            _fw_log("asmfeature.py:kept on", _fw_err)
            return wholes[1]
    return wholes[0]


def _known_pick(joint, prop, subs):
    """The mate's stored pick, when it is the one the mate has now (not one from before the user picked anew)."""
    was = _picks(joint).get(prop)
    return was if was and [s.lstrip("?") for s in was[3]] == [s.lstrip("?") for s in subs] else None


def _on_part(comp, pick):
    """The names a stored pick has on comp's own part as it is now, or None when the part has it no more."""
    body = comp.LinkedObject
    return _names_on(source(body), pick[1:], pick[0] == _state_of(body))


def _names_on(part, pick, unchanged=False):
    """The names that [names, _history of them] have on the part as it is now, or None. unchanged: the part is the one
    it was."""
    from . import asmtrail
    text, plain = pick[1]
    own, was = _holder(part, pick[0])
    if own is None:
        return None             # the body is gone
    shape, path = own.Shape, pick[0][0][:-len(was[0])]
    if unchanged and [asmtrail._raw(shape, n) for n in was] == [raw for raw, _kind in plain]:
        return pick[0]
    names = [asmtrail._named(shape, raw, old) for (raw, _kind), old in zip(plain, was)]
    try:
        e = asmtrail._parse(text) if text else None
        if e is not None:
            now = [name or old for name, old in zip(names, was)]
            found = asmtrail._sure(e, own, shape, asmtrail._look(e, own, shape, now))
            return None if any(x[0] == "gone" for x in found) else [path + x[1] for x in found]
    except Exception as _fw_err:
        _fw_log("asmfeature.py:on part", _fw_err)
    if None in names or any(_kind_of(shape, n) != kind for n, (_raw, kind) in zip(names, plain)):
        return None
    return [path + n for n in names]


def store_picks(joint):
    """With a new pick, and before the assembly is saved: what the mate's faces on a cut component are on the part
    without its cuts."""
    picks, kept = {}, _picks(joint)
    for prop in ("Reference1", "Reference2"):
        ref = _ref(joint, prop)
        body = cut_body(ref[0]) if ref else None
        if body is None:
            continue
        subs = list(ref[1])
        pick = _known_pick(joint, prop, subs)
        if pick is None and _same_part(body):
            pick = _pick_of(ref[0], _local(body), subs, _wholes(body))
        if pick is not None:
            picks[prop] = pick
    if picks != kept:
        _keep_picks(joint, picks)


def show_part(comp, part):
    """comp shows part, in the configuration that it showed. One with a hole or cut of the assembly shows its cut body: that
    is made from part from now on."""
    from . import asmcfginst, asmcutcfg
    link = asmcutcfg.holder(comp)           # the one with the copy, when it shows another configuration than its part does
    own = asmcfginst.configuration(comp) if link is not None and asmcfginst.has_copy(link) else None
    if own:
        asmcfginst.free(link)
    for each in (comp, link):           # or the old part would come back with a configuration, or stay behind in the file
        if getattr(each, "LinkCopyOnChangeSource", None) is not None:
            each.LinkCopyOnChangeSource = part
    body = cut_body(comp)
    if body is not None:
        setattr(body, BODY_PROP, part)
    if link is not None:
        link.LinkedObject = part
    if own and own in asmcfginst.names(comp):
        asmcfginst.set_configuration(comp, own, recompute=False)


def part_moved(asm, comps):
    """The part that these components show stands in another file now, just as it was (Save Part in External File, Make
    Virtual). What the mates, holes and cuts keep of its faces is learnt from there: the names in the old one mean nothing
    in it."""
    from . import asmholeface, asmitemface
    for joint in ac.mates(asm):
        picks = _picks(joint)
        for prop in list(picks):
            ref = _ref(joint, prop)
            body = cut_body(ref[0]) if ref and ref[0] in comps else None
            new = _pick_of(ref[0], _local(body), list(ref[1]), _wholes(body)) if body is not None else None
            if new is not None:
                picks[prop] = new
        _keep_picks(joint, picks)
    names = {c.Name for c in comps}
    for kept in (asmholeface, asmitemface):
        kept.part_moved(asm, names)


def _shown_as(comp, pick, shape, wholes):
    """The names in shape (of comp's cut copy) of a mate's stored pick; None for an element that is not there."""
    body = comp.LinkedObject
    own, whole = _kept_on(body, pick, wholes)
    names = _names_on(own, pick[1:], pick[0] == _state_on(body, own))
    return [_uncut(own, whole, name, shape) for name in names] if names else [None] * len(pick[1])


def bring_back(joint, prop):
    """A mate's lost (or doubted) pick on a cut component: True when it is on its face again, False when that face is
    not there now, None when nothing is known of it here."""
    ref = _ref(joint, prop)
    body = cut_body(ref[0]) if ref else None
    if body is None:
        return None
    was = _known_pick(joint, prop, list(ref[1]))
    if was is None:
        return None
    wholes, shape = _wholes(body), _local(body)
    names = _shown_as(ref[0], was, shape, wholes)
    if None in names:
        return False
    value = _Same((ref[0], names))
    value.uncut, value.sure = _pick_of(ref[0], shape, names, wholes, was), True
    _apply([(joint, prop, value)], True)
    return True


def _plan(asm, comp, old_shape, new_shape, same_part=False, cut=False, first=False, own=None):
    """[(joint, property, references)] that keep comp's mates on the same faces when its shape
    changes from old_shape to new_shape. Read before the shape changes, set after (FreeCAD's own
    renaming on a shape change must not run on top of ours). cut: comp is a cut body that is made again, the names are
    looked for by what they are in the part. A face the cuts took away, or the part no longer has, is then missing
    (_Lost), and one missing before can be back. same_part: only the cuts changed. first: comp shows a cut body from
    then on, which has no bodies in it; own: it shows its own part again, which can have them."""
    out = []
    body = cut_body(comp) if cut else None
    wholes = _wholes(body) if body is not None else None
    bodies = _in_bodies(own) if own is not None else []
    for joint in ac.joint_items(asm):
        for prop in ("Reference1", "Reference2"):
            ref = _ref(joint, prop)
            if not ref or ref[0].Name != comp.Name:
                continue
            subs = list(ref[1])
            pick = made = None
            if body is not None:
                pick = _known_pick(joint, prop, subs) or (_pick_of(comp, old_shape, subs, wholes) if same_part else None)
                if pick is None and any(sub.startswith("?") for sub in subs):
                    made = _made(joint, prop, subs, new_shape)
            if pick is not None:
                found = _shown_as(comp, pick, new_shape, wholes)
            elif made is not None:
                found = made
            else:
                found = []
                for sub in subs:
                    elem = sub.rpartition(".")[2]
                    there = _in_part(comp.LinkedObject, sub) if first else None
                    if there is not None:
                        found.append(_match(there, elem.rstrip("0123456789"), new_shape))
                    else:
                        found.append(match(old_shape, elem or sub, new_shape) if elem or sub else None)
            if len(found) == 2 and found[0] and not found[1] and \
                    getattr(joint, "JointType", "Distance") != "Distance" and \
                    not subs[0].lstrip("?").startswith("Vertex"):
                # the point of the face the mate was placed by went with the cut, the face is still there
                found = [found[0]] * 2
                subs = [subs[0]] * 2
            if found and None not in found:
                heads = [sub.rpartition(".")[0] for sub in subs]
                if first or is_body(comp.LinkedObject):     # (a cut body has no bodies in it)
                    heads, found = [""] * len(subs), _by_body(bodies, new_shape, found)
                value = _Same((ref[0], [(head + "." if head else "") + got for head, got in zip(heads, found)]))
                if body is not None:
                    value.uncut = _pick_of(comp, new_shape, value[1], wholes, pick)
                value.sure = pick is not None
                value.back = any(sub.startswith("?") for sub in subs)
            elif body is not None and not any("." in sub or not sub for sub in subs):
                value = _Lost((ref[0], ["?" + sub.lstrip("?") for sub in subs]))
                value.uncut = pick and pick[:3] + [list(value[1])]
                if pick is None and same_part and not any(sub.startswith("?") for sub in subs):
                    try:
                        value.made = [list(value[1]), [old_shape.getElement(sub).exportBrepToString() for sub in subs]]
                    except Exception as _fw_err:
                        _fw_log("asmfeature.py:made by the cut", _fw_err)
            else:
                value = (ref[0], [(sub.rpartition(".")[0] + "." if "." in sub else "") + got if got else sub
                                  for sub, got in zip(subs, found)])
            out.append((joint, prop, value))
    return out


_QUIET = set()


def _hush():
    """FreeCAD renames a mate's references when the shape under them changes (to "?Face5" when it
    loses track) and solves the mate at once, which posts a "Broken link" error before we name the
    face again. A mate named in _QUIET skips that solve; ours follows once its faces are named."""
    import JointObject
    cls = JointObject.Joint
    from . import fcupdate
    if getattr(cls, "_fw_hushed", False) or not fcupdate.fits("Mates wait for a cut to be finished"):
        return
    original = cls.onChanged

    def onChanged(self, joint, prop):
        if prop in ("Reference1", "Reference2") and getattr(joint, "Name", None) in _QUIET:
            return
        return original(self, joint, prop)
    cls.onChanged = onChanged
    cls._fw_hushed = True


def behind(target):
    """What a component stands for: a cut one shows its cut body. (In a subassembly: the component in its file.)"""
    return getattr(target, BODY_PROP) if target is not None and is_body(target) else target


def _same_part(body):
    """True when a cut body's own part is what its cut was last made from: only the cuts change."""
    key, was, now = (body.Document.Name, body.Name), _note(body), _state_of(body)
    if not was:         # a file from before 0.5.5, until its cut is made anew (and after an Undo back to there)
        return key not in _CHANGED and key not in _MADE
    # (it starts with _source_sig's seven numbers, and is kept: the volume of a part of many faces takes long)
    return key not in _CHANGED and was in (now, " ".join(now.split(" ")[:7])) and _MADE.get(key, now) == now


def old_cut(asm):
    """True when the part under one of the assembly's cuts has changed since: until the assembly is rebuilt the component
    shows its old shape, and FreeCAD marks nothing. Only looks."""
    return bool(_old_bodies(asm))


def _old_bodies(asm):
    """[(name, what its cut was made from, its part now)] of the cut bodies whose cut is not of their part as it is now,
    and of the parts that a subassembly has cut and that have no cut body here yet."""
    from . import asmsubcut
    bodies = [getattr(c, "LinkedObject", None) for c in _shown(asm)]
    return [(b.Name, getattr(b, SRC_PROP, ""), _state_of(b)) for b in bodies if is_body(b) and not _same_part(b)] + \
        [(c.Name, "", "") for c in asmsubcut.not_passed(asm)]


_LIFTED = []        # the components Edit Part has just given back: see recut()


def recut(feat, comps):
    """At the end of Edit Part: the cuts made again on the edited part. comps: the components whose cut body
    the edit took off. Each gets one again, also when all its cuts are suppressed now (then it shows the whole
    part): Unsuppress runs in a recompute and can't make one, so the cut stayed away until the next Rebuild."""
    _LIFTED[:] = comps
    try:
        update(feat, True)
    finally:
        del _LIFTED[:]


def waits(asm):
    """The same, and when a part without a cut has changed: it can have grown into one. Only looks."""
    from . import asmreach
    if old_cut(asm) or _left_over(asm) or _moved(asm) or asmreach.waits(asm):
        return True
    was = _FOLLOW.get((asm.Document.Name, asm.Name))
    if was is None or all(is_suppressed(f) for f in features(asm)):
        return False
    now = _parts(asm)       # (asked twice: a part whose shape is made anew each time tells nothing)
    return [(name, part) for name, _at, part in was] != now and now == _parts(asm)


PLACES_PROP = "FwAsmCutPlaces"      # where the components stood when the cuts were made
SUBS = "#sub"       # in it: the cuts go through the parts in subassemblies (not in a file from before 0.5.5)


def _places(asm, stamp):
    """[(name, place)] of the components, and of the parts that are cut in a subassembly: in that, it can have moved."""
    from . import asmsubcut
    return [(name, at) for name, at, _part in stamp] + \
        ([(c.Name, _place(c, c.within())) for c in asmsubcut.cut(asm)] if stamp else [])


def _write_places(asm, stamp, structure=False):
    """The cuts are made for the components where they stand now. It goes with the cuts through Undo, Redo and the file:
    what we remember here does not, and took a cut from before a move, back by Undo, for the one made after it.
    stamp: _stamp(asm), or () when a cut is still to come. A number of its own at the end, as in _write_note, and SUBS
    when the parts in subassemblies are cut too (structure: this time)."""
    from . import asmsubcut
    subs = asmsubcut.on() and (structure or SUBS in getattr(asm, PLACES_PROP, ()))
    if PLACES_PROP not in asm.PropertiesList:
        if not stamp:
            return
        # (Hidden, Output and NoRecompute: writing it does not make the assembly one to recompute)
        asm.addProperty("App::PropertyStringList", PLACES_PROP, "FreeWorks", "Where the components were cut", 4 | 8 | 16)
    setattr(asm, PLACES_PROP, ["%s %s" % (name, " ".join("%.15g" % (x + 0.0) for x in at)) for name, at in _places(asm, stamp)]
            + ["#%x" % time.time_ns()] + [SUBS] * subs)


def _moved(asm):
    """True when a component stands elsewhere than where the cuts were made for. Only looks."""
    lines = getattr(asm, PLACES_PROP, None)
    if not lines:
        return False            # a file from before 0.5.5
    if not any(getattr(f, FEATURE_PROP) not in EDGE_KINDS and not is_suppressed(f) for f in features(asm)):
        return False            # nothing here depends on where a component stands
    was = {line.split(" ")[0]: [float(x) for x in line.split(" ")[1:]] for line in lines if not line.startswith("#")}
    now = dict(_places(asm, _stamp(asm)))
    if now and not was:
        return True             # a cut was still to come
    # (a solve moves a part by a hair each time)
    went = {name: at for name, at in now.items() if name in was and any(abs(a - b) > 1e-6 for a, b in zip(at, was[name]))}
    return bool(went) and _in_the_way(asm, lines, went)


_FREE = {}          # (document, assembly) -> the last move that _in_the_way() found to be of no account
_WHOLE = {}         # (document, assembly) -> the parts, places and cuts for which _grown_into() last found nothing


def _in_the_way(asm, lines, went):
    """False when the cuts are the same with the moved components ({name: place}) where they stand: none is cut or comes
    to be, and no feature is placed on one or ends at one. A free part that was dragged, and the file saved: the cuts
    were made again at the next opening, and that marked the assembly as changed."""
    from . import asmsubcut
    key, move = (asm.Document.Name, asm.Name), (tuple(lines), tuple(sorted((n, tuple(at)) for n, at in went.items())))
    if _FREE.get(key) == move:
        return False
    try:
        comps = [c for c in _links(asm) if c.Name in went or asmsubcut.top(c).Name in went]
        if any(is_body(getattr(c, "LinkedObject", None)) for c in comps):
            return True
        names = re.compile(r"(?<!\w)(%s)(?!\w)" % "|".join(re.escape(n) for n in went))
        for feat in features(asm):
            if is_suppressed(feat) or getattr(feat, FEATURE_PROP) in EDGE_KINDS:
                continue
            if _named(feat, names) or any(c in comps for c in scope_of(feat, asm)):
                return True
    except Exception as err:
        _fw_log("asmfeature.py:in the way", err)
        return True
    _FREE[key] = move
    return False


def _named(feat, names):
    """True when the feature, or its sketch, is on or up to one of these components, or up to whatever comes next."""
    for obj in (feat, getattr(feat, "Profile", None)):
        if obj is None:
            continue
        if any(names.fullmatch(o.Name) for o in obj.OutList):
            return True
        for prop in obj.PropertiesList:
            if prop in ("Label", "Label2"):
                continue
            value = getattr(obj, prop, None)
            texts = [value] if isinstance(value, str) else value if isinstance(value, (list, tuple)) else ()
            if any(isinstance(t, str) and (t == "Up To Next" or names.search(t)) for t in texts):
                return True
    return False


def ask(asm):
    """Rebuild was pressed: the parts in subassemblies that a file from before 0.5.5 has uncut are cut now."""
    from . import asmreach
    if asmreach.waits(asm) or _grown_into(asm):
        _FOLLOW[(asm.Document.Name, asm.Name)] = ()


def _grown_into(asm):
    """True when a cut now reaches a part that it hasn't cut: the part was changed in its own file while the assembly
    was closed, and stayed whole, also after Rebuild."""
    from . import asmexplode
    try:
        feats = [f for f in features(asm) if f.AutoSelect and not is_suppressed(f)
                 and getattr(f, FEATURE_PROP) not in EDGE_KINDS]
        whole = [c for c in _links(asm) if not is_body(getattr(c, "LinkedObject", None))]
        if not feats or not whole:
            return False
        key = (asm.Document.Name, asm.Name)
        now = (_stamp(asm), [f.Name for f in feats], [c.Name for c in whole])
        if _WHOLE.get(key) == now:      # looked at already: in a large assembly it takes seconds
            return False
        with asmexplode.mated(asm):
            if any(c in whole for f in feats for c in scope_of(f, asm)):
                return True
        _WHOLE[key] = now
    except Exception as err:
        _fw_log("asmfeature.py:grown", err)
    return False


def _left_over(asm):
    """True when no feature is left and a component still shows a cut one made: Undo and Redo of a deleted hole take
    the feature and its cut away one by one."""
    if features(asm):
        return False
    for body in (getattr(c, "LinkedObject", None) for c in _shown(asm)):
        if is_body(body):
            cut, whole = _local(body), _local(source(body))
            if len(cut.Faces) != len(whole.Faces) or abs(cut.Volume - whole.Volume) > 1e-9 * max(1.0, whole.Volume):
                return True
    return False


def _parts(asm):
    return [(c.Name, _part_stamp(c)) for c in ac.components(asm)]


def _set_shape(body, shape, plan, same_part=False):
    """body gets shape; the mates in plan are named again without FreeCAD solving them half way."""
    try:
        _hush()
    except Exception as _fw_err:
        _fw_log("asmfeature.py:1397", _fw_err)
    names = {j.Name for j, _p, _v in plan}
    _QUIET.update(names)
    try:
        body.Shape = shape
    finally:
        _QUIET.difference_update(names)
    if is_body(body):
        from . import asmcutlook
        try:
            asmcutlook.paint(body)
        except Exception as _fw_err:
            _fw_log("asmfeature.py:colours", _fw_err)
    _apply(plan, same_part)
    _CHANGED.discard((body.Document.Name, body.Name))
    now = _MADE[(body.Document.Name, body.Name)] = _state_of(body)
    _src_prop(body)             # the file says what the cut was made from
    _write_note(body, now)


def _apply(plan, same_part=False):
    """The mates' references as planned. same_part: the part itself did not change, so an element found again is the
    one that was picked (also when value.sure). asmpersist still knows the shape before the cut, which has another
    history: it took the face for another one and dropped the mate, so it is told to learn the face anew."""
    from . import asmpersist, asmsubcut
    found, back = [], []
    for joint, prop, value in plan:
        ours = isinstance(value, (_Lost, _Same)) and (same_part or value.sure)
        if ours:
            asmpersist._setting.append(1)       # not a new pick
        try:
            now = asmsubcut.pick(*value)
            if list(getattr(joint, prop)[1]) != now[1]:
                setattr(joint, prop, now)
        finally:
            if ours:
                asmpersist._setting.pop()
        if not ours:
            continue
        try:
            picks = _picks(joint)
            if value.uncut and cut_body(value[0]) is not None:
                picks[prop] = value.uncut
            elif not isinstance(value, _Lost):
                picks.pop(prop, None)
            if not isinstance(value, _Lost):
                _keep_made(joint, prop, None)
                asmpersist.matched(joint, prop)
                if joint not in found:
                    found.append(joint)
                if value.back:
                    back.append(joint)
            elif value.made:
                _keep_made(joint, prop, value.made)
            _keep_picks(joint, picks)
        except Exception as _fw_err:
            _fw_log("asmfeature.py:matched", _fw_err)
    # learned now, not when the assembly is next solved: a hole of the assembly is known only by the mate's own memory,
    # and its copies can be gone or somewhere else before that (Suppress, another spacing)
    for joint in found:
        try:
            if not asmpersist.keep_joint(joint) and joint in back:
                joint.touch()           # it still has the error of the missing face
                joint.recompute()
        except Exception as _fw_err:
            _fw_log("asmfeature.py:learned", _fw_err)


def update(feat, structure=False):
    """Every cut component of the assembly shows its part less the cuts that reach it. structure
    (never while recomputing): also makes the cut bodies a newly cut component needs and gives an
    uncut one its own part back."""
    asm = ac.assembly_of(feat.Document)
    if asm is None:
        return
    from . import asmcutsketch, asmexplode, asmholeface, asmitemface, asmthreads
    with asmexplode.mated(asm):         # (an exploded view: the cuts missed the parts and were gone)
        asmcutsketch.place(asm)
        for follow_ in (asmholeface, asmitemface):
            follow_.place(asm)
            follow_.store(asm, structure)   # before the parts get a new hole of their own (Hole Series, Propagate)
        try:
            _update(asm, structure)
        finally:
            asmcutsketch.settle_left()
        asmthreads.keep(asm)


def _update(asm, structure):
    from . import asmcutsketch, asmitemface, asmreach, asmsubcut
    cuts = {}       # component name -> [("cut", tool in the assembly) or (kind, size, local points, other size, feature)]
    lost = asmitemface.Lost(asm)
    asmreach.start(asm)
    welds = []      # weld beads go on after the cuts, on the faces the cuts leave
    for f in features(asm):
        kind = getattr(f, FEATURE_PROP)
        if is_suppressed(f):
            _NOTHING.pop((f.Document.Name, f.Name), None)
            # SolidWorks' Suppress: the feature does nothing (its bead or belt not shown)
            bead = getattr(f, "Bead", None)
            if bead is not None and not bead.Shape.isNull():
                import Part
                bead.Shape = Part.Shape()
            continue
        if kind in EDGE_KINDS:
            _extra(f)
            lost.expect(f)
            size = float(getattr(f.Radius, "Value", f.Radius))
            other = size
            if kind == "Chamfer":
                import math
                if f.ChamferType == "Distance Distance":
                    other = _val(f.Distance2) or size
                else:
                    other = size * math.tan(math.radians(_val(f.ChamferAngle) or 45.0))
                if f.FlipChamfer:
                    size, other = other, size
            elif (getattr(f, "FilletType", "") or "") == "Variable Size":
                other = _val(f.Radius2) or size
            if kind == "Chamfer" and f.ChamferType == "Vertex":
                d1 = size
                ds = (d1, d1, d1) if f.EqualDistance else (d1, _val(f.Distance2) or d1, _val(f.Distance3) or d1)
                keep = None if getattr(f, "AutoSelect", True) else set(getattr(f, "Scope", []) or [])
                for name, pts in edge_points(f).items():
                    if keep is None or name in keep:
                        cuts.setdefault(name, []).append(("Vertex", d1, pts, ds, f))
                continue
            keep = None if getattr(f, "AutoSelect", True) else set(getattr(f, "Scope", []) or [])
            for name, pts in edge_points(f).items():
                if keep is not None and name not in keep:
                    continue        # Feature Scope: not one of the selected components
                cuts.setdefault(name, []).append((kind, size, pts, other, f))
            continue
        if kind in ("Weld", "Belt"):
            welds.append(f)
            continue
        if kind == "Series":
            # SolidWorks' Hole Series is the assembly feature that goes into the parts: each part
            # gets its own piece as a feature (Hole Series1->), as Propagate does
            pieces = {}
            for comp, solid in series_tools(f, asm):
                cuts.setdefault(comp.Name, []).append(("cut", solid))
                pieces.setdefault(comp.Name, (comp, []))[1].append(solid)
            # one feature per part holds every position's piece (it held only the last one)
            for comp, solid in _by_part([(comp, solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:]))
                                         for comp, solids in pieces.values()]):
                propagate(f, comp, solid)
            asmreach.look(f, asm, None, (), pieces)
            continue
        from . import asmfpattern
        own = []        # a pattern of a Hole Series: the pieces of each component
        if asmfpattern.has_series(f):
            own, solid = asmfpattern.series_pieces(f, asm), asmfpattern.pattern_tool(f, asm, False)
        else:
            solid = tool(f, asm)
        _NOTHING.pop((f.Document.Name, f.Name), None)
        if solid is None and not own:
            _NOTHING[(f.Document.Name, f.Name)] = _why_nothing(f)
            asmreach.quiet(f)
            if getattr(f, "Propagate", False) and asmfpattern.has_series(f):
                _into_parts(f, asm, [], None)       # its copies missed every part: the ones it had go
            continue
        reached = scope_of(f, asm, solid) if solid is not None else []
        asmreach.look(f, asm, solid, reached, own)
        for comp, piece in [(c, solid) for c in reached] + own:
            cuts.setdefault(comp.Name, []).append(("cut", piece))
        if getattr(f, "Propagate", False):
            _into_parts(f, asm, reached, solid, own)
    _clear_stale_propagated(asm)
    if structure and _in_step(asm.Document):
        _sweep(asm.Document)
    off = any(is_suppressed(f) and getattr(f, FEATURE_PROP) not in ("Weld", "Belt") for f in features(asm))
    late = ask_first = False
    from . import asmtools
    edited = (asmtools.editing() or (None, None))[1]
    if edited is not None and not asmtools.there(edited):
        edited = None
    for comp in _links(asm):
        solids = cuts.get(comp.Name)
        if not solids and comp in _LIFTED and cut_body(comp) is None and \
                (off or (asm.Document.Name, comp.Name) in _PARKED) or not solids and asmsubcut.passed(comp) is not None:
            solids = []         # a body of its own, still whole (or as a subassembly has cut it)
        elif not solids:
            # (its cut can be a suppressed one: Unsuppress needs the body. Outside a step the body shows the whole part)
            if structure and not off and _in_step(asm.Document):
                _release(comp)
            elif cut_body(comp) is not None:
                # nothing cuts it now (a cut suppressed while recomputing): its part's own shape
                body = cut_body(comp)
                old = _local(body)
                whole = _local(source(body))
                same = _same_part(body)
                plan = _plan(asm, comp, old, whole, same, True)
                # (two equal bores or bosses that changed places leave the same solid: only the names of the faces that
                # mates and sketches are on tell it)
                if abs(old.Volume - whole.Volume) > 1e-9 or len(old.Faces) != len(whole.Faces) or not same or \
                        any(list(getattr(joint, prop)[1]) != asmsubcut.pick(*value)[1] for joint, prop, value in plan) or \
                        asmcutsketch.renamed(comp):
                    sketches = asmcutsketch.look(comp)
                    _set_shape(body, whole, plan, same)
                    asmcutsketch.settle(comp, sketches)
                    _redraw(body)
            continue
        if edited is not None and comp == asmsubcut.part(edited) and cut_body(comp) is None:
            if comp not in asmtools._UNCUT:     # a cut that reaches the part only since it is edited
                asmtools._UNCUT.append(comp)
            continue            # Edit Part shows the whole part until it ends: asmtools._recut makes the cut then
        if not structure and cut_body(comp) is None:
            if solids and isinstance(comp, asmsubcut.Inner) and SUBS not in getattr(asm, PLACES_PROP, ()):
                ask_first = True    # a file from before 0.5.5: as it was, until Rebuild is pressed or something changes
            else:
                late = True     # it gets its body after the recompute: follow(), at the latest at the next Rebuild
            continue
        old = _local(comp.LinkedObject)
        sketches = asmcutsketch.look(comp)
        plan0 = _plan(asm, comp, old, old, first=True)      # the references as they stand
        body = _body_for(comp)
        _apply(plan0)
        shape = _local(source(body))
        inv = comp.Placement.inverse().toMatrix()
        for op in solids:
            if op[0] == "cut":
                shape = without(shape, op[1].transformed(inv))
                continue
            lost.found(op[4], shape, op[2])
            if op[0] == "Vertex":
                for pt in op[2]:
                    corner = vertex_corner(shape, pt, op[3])
                    if corner is not None:
                        shape = shape.cut(corner)
                continue
            edges = edges_at(shape, op[2])
            if not edges or op[1] <= 0:
                continue
            try:
                if op[0] == "Fillet" and abs(op[3] - op[1]) > 1e-9:
                    shape = arcfillet.make(shape, op[1], edges, op[3])      # Variable Size: start to end
                elif op[0] == "Fillet":
                    shape = arcfillet.make(shape, op[1], edges)
                elif abs(op[3] - op[1]) < 1e-9:
                    shape = arcfillet.fitting_chamfer(shape, op[1], edges)
                else:
                    shape = arcfillet.fitting_chamfer(shape, op[1], op[3], edges)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: %s on %s: %s\n" % (op[0], comp.Label, error))
                lost.failed.add(op[4].Name)
        same = _same_part(body)
        _set_shape(body, shape, _plan(asm, comp, old, shape, same, True), same)
        asmcutsketch.settle(comp, sketches)
        _redraw(body)
        try:
            body.purgeTouched()
        except Exception as _fw_err:
            _fw_log("asmfeature.py:1533", _fw_err)
    for f in welds:
        if getattr(f, FEATURE_PROP) == "Belt":
            update_belt(f, asm, structure)
        else:
            update_weld(f, asm, structure)
            lost.weld(f)
    lost.tell()
    now = _FOLLOW[(asm.Document.Name, asm.Name)] = () if late else _stamp(asm)      # what follow() compares with
    _write_places(asm, now, structure)
    if ask_first:
        asmreach.forget(asm.Document)       # its warning says that a rebuild will cut them


def _redraw(body):
    """A hidden object's picture is not rebuilt when its shape changes, and the component shows
    that picture: shown for a moment, it is rebuilt."""
    vo = getattr(body, "ViewObject", None) if App.GuiUp else None
    if vo is None:
        return
    try:
        vo.Visibility = True
        vo.Visibility = False
    except Exception as _fw_err:
        _fw_log("asmfeature.py:1552", _fw_err)


_DELETED = None     # (userstep.Follow) the parts lose their cut in the Undo step that deletes the feature. Done after that step
                    # it was a step of its own, or in none: Undo gave the feature back, but its part stayed whole


def _after_delete(doc_name):
    try:
        doc = App.getDocument(doc_name)
    except Exception:
        return
    asm = ac.assembly_of(doc)
    if asm is None:
        return
    rest = features(asm)
    live = {f.Name for f in rest}
    for o in list(doc.Objects):        # beads of deleted Weld Beads (belts, belt mates) go with them
        if getattr(o, BEAD_PROP, None) and getattr(o, BEAD_PROP) not in live:
            doc.removeObject(o.Name)
        elif getattr(o, BELT_PROP, None) and getattr(o, BELT_PROP) not in live:
            doc.removeObject(o.Name)
    from . import asmsubcut
    if rest or any(asmsubcut.passed(c) is not None for c in asmsubcut.parts(asm)):
        update((rest or [asm])[0], True)
    else:
        for comp in _links(asm):
            _release(comp)
    doc.recompute()


def make(asm, kind, sketch, end="Blind", depth=10.0, angle=360.0, reversed_=False, auto=True, scope=(), extras=None):
    feat = asm.newObject("App::FeaturePython", "AsmCut")
    Feature(feat, kind)
    if App.GuiUp and feat.ViewObject is not None:
        ViewProviderFeature(feat.ViewObject)
        feat.ViewObject.Visibility = True
    feat.Label = _next_label(asm, KINDS[kind])
    if kind == "Extrude":
        from . import asmcutends
        asmcutends.ready(feat)
    _set(feat, sketch, end, depth, angle, reversed_, auto, scope)
    if extras:
        set_values(feat, extras)
    update(feat, True)
    asm.Document.recompute()
    return feat


def _set(feat, sketch, end, depth, angle, reversed_, auto, scope):
    feat.Profile = sketch
    feat.EndCondition = end
    feat.Depth = depth
    feat.Angle = angle
    feat.Reversed = bool(reversed_)
    feat.AutoSelect = bool(auto)
    feat.Scope = [c.Name for c in scope]
    if sketch is not None and App.GuiUp and sketch.ViewObject is not None:
        sketch.ViewObject.Visibility = False


def make_feature(asm, kind, values):
    """A Hole, Fillet or Chamfer: values = {property: value}."""
    feat = asm.newObject("App::FeaturePython", "AsmCut")
    Feature(feat, kind)
    if App.GuiUp and feat.ViewObject is not None:
        ViewProviderFeature(feat.ViewObject)
        feat.ViewObject.Visibility = True
    base = KINDS[kind]
    if kind == "Wizard" and values.get("Spec"):
        try:
            import json
            from . import holespec
            base = holespec.tree_name(json.loads(values.get("Spec") or "{}"))
        except Exception as _fw_err:
            _fw_log("asmfeature.py:1619", _fw_err)
    feat.Label = _next_label(asm, base)
    set_values(feat, values)
    update(feat, True)
    asm.Document.recompute()
    return feat


# ----------------------------------------------------------------------------- Propagate feature to parts
PROPAGATED_PROP = "FwPropagatedFrom"


ASSEMBLY_KEY = "FwAssemblyKey"
_KEYS = {}          # (document, assembly) -> its key, also after Undo took the property away
_ADOPTED = {}       # (part document, cut) -> the key of the assembly feature it is of; written with its next change


def forget(doc):
    """A document was closed: another one may get its name."""
    from . import asmcutends, asmcutsketch, asmholeface, asmitemface, asmreach, asmthreads
    for part in (asmcutends, asmcutsketch, asmholeface, asmitemface, asmreach, asmthreads):
        part.forget(doc)
    for d in (_KEYS, _ADOPTED, _FOLLOW, _VAIN, _MADE, _STATE, _NOTHING, _PARKED):
        for k in [k for k in d if k[0] == doc.Name]:
            del d[k]
    _CHANGED.difference_update([k for k in _CHANGED if k[0] == doc.Name])


def assembly_key(asm, make=False, write=True):
    """What a part's cut knows this assembly by. Up to 0.5.4 that was the document's name: it is another one once the
    assembly has been saved under a name and opened again, and the part then got every cut a second time. make: gives
    it one; write: and keeps it in the file."""
    at = (asm.Document.Name, asm.Name)
    key = getattr(asm, ASSEMBLY_KEY, "") or _KEYS.get(at, "")
    if make and not key:
        # a file on the disk gets the same key each time: the part can be saved with it and the assembly not
        import os
        import uuid
        doc = asm.Document
        key = (uuid.uuid5(uuid.NAMESPACE_URL, doc.Uid + os.path.normcase(doc.FileName)) if doc.FileName else uuid.uuid4()).hex
    if make and write and not getattr(asm, ASSEMBLY_KEY, ""):
        if ASSEMBLY_KEY not in asm.PropertiesList:
            asm.addProperty("App::PropertyString", ASSEMBLY_KEY, "FreeCAD", "What the cuts in its parts know it by")
            asm.setPropertyStatus(ASSEMBLY_KEY, "Hidden")
        setattr(asm, ASSEMBLY_KEY, key)
    if key:
        _KEYS[at] = key
    return key


def _cut_key(feat, make=False, write=True):
    asm = ac.assembly_of(feat.Document)
    return "%s#%s" % (assembly_key(asm, make, write) if asm is not None else "", feat.Name)


def propagated(part_doc):
    """{assembly feature key: cut feature} in a part document."""
    out = {}
    for o in part_doc.Objects:
        key = _ADOPTED.get((part_doc.Name, o.Name)) or getattr(o, PROPAGATED_PROP, "")
        if key:
            out[key] = o
    return out


def _same_tool(a, b):
    """The same cut; a Through All one is longer or shorter once the parts have another size."""
    if a.isNull() or b.isNull():
        return False
    if abs(a.Volume - b.Volume) <= 1e-6 * max(1.0, abs(b.Volume)) and (a.BoundBox.Center - b.BoundBox.Center).Length <= 1e-6:
        return True
    return a.common(b).Volume > 0.99 * min(a.Volume, b.Volume) > 0


def _older_cut(feat, doc, local):
    """The cut this feature made in the part before 0.5.5, by its name: under this document's name, or the same cut
    under a name no open document has."""
    cuts = propagated(doc)
    cut = cuts.get("%s#%s" % (feat.Document.Name, feat.Name))
    if cut is not None:
        return cut
    for key, cut in cuts.items():
        name, _sep, of = key.partition("#")
        if of == feat.Name and _by_name(key) and name not in App.listDocuments() and _same_tool(cut.Tool, local):
            return cut
    return None


def _cut_in(cuts, feat):
    """The cut of feat among a part's propagated ones, also one made before 0.5.5 and not taken over yet: the hole of an
    older Hole Series hid where the series goes, and suppressing it left the hole in the part."""
    cut = cuts.get(_cut_key(feat)) or cuts.get("%s#%s" % (feat.Document.Name, feat.Name))
    if cut is None:
        cut = next((c for key, c in cuts.items() if key.partition("#")[2] == feat.Name and _by_name(key) and
                    key.partition("#")[0] not in App.listDocuments()), None)
    return cut


def _pieces(f, asm):
    """[(component, solid)]: what a feature that goes into the parts can have cut out of them. The hole is in the part
    already: that the solid does not meet it any more says nothing."""
    if getattr(f, FEATURE_PROP) == "Series":
        # one feature per part holds every position's piece (it held only the last one)
        found = {}
        for comp, solid in series_tools(f, asm):
            found.setdefault(comp.Name, (comp, []))[1].append(solid)
        return [(comp, solids[0] if len(solids) == 1 else solids[0].fuse(solids[1:])) for comp, solids in found.values()]
    solid = tool(f, asm) if getattr(f, "Propagate", False) else None
    return [(comp, solid) for comp in ac.components(asm)] if solid is not None else []


def _same_cut(a, b):
    """The same cut in the same place, face by face. The volume and the box of all of it stay the same when two holes
    move apart, or when the hole of a turned copy of the part moves the other way."""
    if a.isNull() or b.isNull() or len(a.Faces) != len(b.Faces):
        return False
    return all(abs(x.Area - y.Area) <= 1e-7 * max(1.0, y.Area) and (x.CenterOfMass - y.CenterOfMass).Length <= 1e-7
               for x, y in zip(a.Faces, b.Faces))


def _same_place(a, b):
    """Two solids that fill the same space, also when one is the other turned over."""
    return abs(a.Volume - b.Volume) <= 1e-6 * max(1.0, b.Volume) and (a.CenterOfMass - b.CenterOfMass).Length <= 1e-6 \
        and a.common(b).Volume >= (1 - 1e-6) * b.Volume


def _by_part(pieces):
    """[(component, solid)] with one entry for each part file, solid in the assembly. Two components of the same part (the
    two flanges of a joint) have their pieces cut out of one file: the last piece took the place of the ones before it,
    and their holes were missing in the part."""
    import Part
    found = {}
    for comp, solid in pieces:
        body = _own_file(comp)
        found.setdefault((body.Document.Name, body.Name) if body is not None else comp.Name, []).append((comp, solid))
    out = []
    for same in found.values():
        comp, solid = same[0]
        if same[1:]:
            parts = []
            for other, piece in same:
                moved = piece if other is comp else piece.transformed(
                    comp.Placement.multiply(other.Placement.inverse()).toMatrix())
                for one in moved.Solids:
                    if not any(_same_cut(one, p) or _same_place(one, p) for p in parts):
                        parts.append(one)
            solid = parts[0] if len(parts) == 1 else Part.makeCompound(parts)
        out.append((comp, solid))
    return out


def _by_name(key):
    """The key of a cut made before 0.5.5: "<document name>#<feature>"."""
    name, sep, _of = key.partition("#")
    return bool(sep) and not re.fullmatch("[0-9a-f]{32}", name)


def adopt(asm):
    """An assembly just opened: which cuts its features made in the parts, before one of them changes."""
    from . import asmcutsketch, asmholeface, asmitemface
    asmcutsketch.store(asm, False)
    asmholeface.store(asm, False)
    asmitemface.store(asm, False)
    bodies = [own_part(c) for c in ac.components(asm) if c.TypeId == "App::Link"]
    if not any(_by_name(key) for b in bodies if b is not None for key in propagated(b.Document)):
        return
    for f in features(asm):
        if is_suppressed(f) or not (getattr(f, FEATURE_PROP) == "Series" or getattr(f, "Propagate", False)):
            continue
        for comp, solid in _pieces(f, asm):
            body = _own_file(comp)
            if body is None:
                continue
            key = _cut_key(f, True, False)
            if key in propagated(body.Document):
                continue
            cut = _older_cut(f, body.Document, solid.transformed(comp.Placement.inverse().toMatrix()))
            if cut is not None:
                _ADOPTED[(body.Document.Name, cut.Name)] = key


class PropagatedCut:
    """A cut in the part's body that came from an assembly feature (Propagate feature to parts):
    the body so far, less the tool kept in the part's coordinates."""

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("Part::PropertyPartShape", "Tool", "Propagated", "The assembly feature's cut, in the part")
        obj.addProperty("App::PropertyString", PROPAGATED_PROP, "FreeCAD", "The assembly feature this cut comes from")
        obj.setEditorMode(PROPAGATED_PROP, 2)

    def execute(self, obj):
        base = obj.BaseFeature
        shape = base.Shape.copy() if base is not None and not base.Shape.isNull() else None
        if shape is None:
            return
        tool = obj.Tool
        if tool is not None and not tool.isNull():
            try:
                shape = without(shape, tool)
                solids = shape.Solids
                if len(solids) == 1:
                    shape = solids[0]
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: propagated cut %s: %s\n" % (obj.Label, error))
        from . import simplefeature
        simplefeature.take(obj, shape)      # with its Placement: a part begun on the Front Plane was turned
        try:
            obj.AddSubShape = tool
        except Exception as _fw_err:
            _fw_log("asmfeature.py:1669", _fw_err)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _clear_stale_propagated(asm):
    """A part's cut from an assembly feature that is gone (deleted, or no longer propagated): its
    tool is emptied, so the part is whole again (the feature row stays; nothing is deleted)."""
    import Part
    prefix = assembly_key(asm) + "#"
    if prefix == "#":
        return
    live = set()
    for f in features(asm):
        if is_suppressed(f):
            continue        # a suppressed Hole Series leaves the parts whole
        if getattr(f, FEATURE_PROP, "") == "Series" or getattr(f, "Propagate", False):
            live.add(prefix + f.Name)
    seen = set()
    for comp in _links(asm):
        try:
            body = _own_file(comp)
        except Exception:
            body = None
        if body is None or body.Document.Name in seen:
            continue
        seen.add(body.Document.Name)
        for key, cut in propagated(body.Document).items():
            if key.startswith(prefix) and key not in live:
                try:
                    if not cut.Tool.isNull():
                        cut.Tool = Part.Shape()
                        body.Document.recompute()
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: propagated cut: %s\n" % error)


def propagate(feat, comp, solid):
    """Propagate feature to parts: the cut goes into the part's own body as a feature at the end
    (named after the assembly feature, marked -> as an external reference); it follows the
    assembly feature when that changes (the tool is put again on each update)."""
    body = _own_file(comp)
    if body is None or body.TypeId != "PartDesign::Body":
        return None
    doc = body.Document
    key = _cut_key(feat, True)
    local = solid.transformed(comp.Placement.inverse().toMatrix())
    cut = propagated(doc).get(key) or _older_cut(feat, doc, local)
    if cut is None:
        cut = body.newObject("PartDesign::FeaturePython", "PropagatedCut")
        PropagatedCut(cut)
        setattr(cut, PROPAGATED_PROP, key)
        cut.Tool = local
        cut.Label = "%s->" % feat.Label         # SolidWorks marks it as an external reference
        try:
            if App.GuiUp and cut.ViewObject is not None:
                cut.ViewObject.Proxy = 0
        except Exception as _fw_err:
            _fw_log("asmfeature.py:1729", _fw_err)
        doc.recompute()
        return cut
    try:
        if not _same_cut(cut.Tool, local):
            cut.Tool = local
            if getattr(cut, PROPAGATED_PROP) != key:
                setattr(cut, PROPAGATED_PROP, key)
            _ADOPTED.pop((doc.Name, cut.Name), None)
            doc.recompute()
        elif getattr(cut, PROPAGATED_PROP) != key:
            _ADOPTED[(doc.Name, cut.Name)] = key        # the part is not changed for it
    except Exception as error:
        App.Console.PrintLog("FreeCAD: propagated cut: %s\n" % error)
    return cut


def _into_parts(feat, asm, reached, solid, own=()):
    """The cut goes into the part file of each component it reaches, for every selected copy of that part at once: the
    file got the cut of one copy only, and the holes of the others were missing in it. A cut made earlier in the part of
    a component that is not reached any more is moved off it too (it stayed where it was), and is empty in a part that
    is no longer selected. own: [(component, solid)] that only that component gets."""
    import Part
    chosen = None if getattr(feat, "AutoSelect", True) else set(getattr(feat, "Scope", []) or [])
    links = [c for c in _links(asm) if _own_file(c) is not None]
    done = []
    for comp in links:
        body = _own_file(comp)
        if body in done:
            continue
        done.append(body)
        cut = propagated(body.Document).get(_cut_key(feat))
        copies = [c for c in links if _own_file(c) == body]
        if cut is None and not any(c in reached or any(c == o for o, _s in own) for c in copies):
            continue
        ours = [c for c in copies if chosen is None or _chosen(c, chosen)]
        if not ours:
            if not cut.Tool.isNull():
                cut.Tool = Part.Shape()
                body.Document.recompute()
            continue
        whole = getattr(cut, "BaseFeature", None) or body       # the part before this cut
        pieces = [(c, s) for c in ours for s in ([solid] if solid is not None else []) + [s for o, s in own if o == c]]
        near = [(c, s) for c, s in pieces if s.transformed(c.Placement.inverse().toMatrix()).BoundBox.intersect(
            whole.Shape.BoundBox)]
        for first, tool_ in _by_part(near or pieces[:1]):
            propagate(feat, first, tool_)
        if not pieces and cut is not None and not cut.Tool.isNull():
            cut.Tool = Part.Shape()
            body.Document.recompute()


def _gplacement(comp):
    try:
        from .asmexplode import gplacement
        return gplacement(comp)
    except Exception:
        return comp.Placement


def set_values(feat, values):
    _extra(feat)
    for key, value in values.items():
        if key == "Scope":
            value = [c.Name for c in value]
        setattr(feat, key, value)


def _next_label(asm, base):
    taken = {o.Label for o in asm.Document.Objects}
    n = 1
    while "%s%d" % (base, n) in taken:
        n += 1
    return "%s%d" % (base, n)


# ---------------------------------------------------------------- PropertyManager
class CutPanel:
    def __init__(self, asm, kind, sketch=None, feat=None):
        from . import asmcutends, asmcutpage, asmpm
        self.asm, self.kind, self.feat, self.doc = asm, kind, feat, asm.Document
        self.sketch = feat.Profile if feat is not None else sketch
        self.scope = []
        title = "Cut-Extrude" if kind == "Extrude" else "Cut-Revolve"
        icon = "FEATURES_EXTRUDE_CUT" if kind == "Extrude" else "FEATURES_REVOLVED_CUT"
        fbox, flay = asmpm._box("From", title, icon)
        box, lay = asmpm._box("Direction 1") if kind == "Extrude" else asmpm._box("Revolve Parameters", title, icon)
        lay.addWidget(QtWidgets.QLabel("Sketch:"))
        self.sketch_box = QtWidgets.QLineEdit()
        self.sketch_box.setObjectName("FW_AsmCutSketch")
        self.sketch_box.setReadOnly(True)
        self.sketch_box.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
        lay.addWidget(self.sketch_box)
        form = QtWidgets.QFormLayout()
        self.end = QtWidgets.QComboBox()
        self.end.setObjectName("FW_AsmCutEnd")
        self.end.addItems(list(asmcutends.ENDS if kind == "Extrude" else END))
        self.depth = QtWidgets.QDoubleSpinBox()
        self.depth.setObjectName("FW_AsmCutDepth")
        self.depth.setRange(0.001, 1.0e6)
        self.depth.setDecimals(2)
        self.depth.setSuffix("mm")
        self.depth.setValue(10.0)
        self.angle = QtWidgets.QDoubleSpinBox()
        self.angle.setObjectName("FW_AsmCutAngle")
        self.angle.setRange(0.01, 360.0)
        self.angle.setDecimals(2)
        self.angle.setSuffix("deg")
        self.angle.setValue(360.0)
        def spin(name, lo, hi, val, suffix):
            w = QtWidgets.QDoubleSpinBox()
            w.setObjectName(name)
            w.setRange(lo, hi)
            w.setDecimals(2)
            w.setSuffix(suffix)
            w.setValue(val)
            return w

        self.auto = QtWidgets.QCheckBox("Auto-select")
        self.auto.setObjectName("FW_AsmCutAuto")
        self.auto.setChecked(True)
        self.boxes = asmcutpage.Boxes(asm, self.auto)
        self.start_box = self.boxes.add("FW_AsmCutFromRef", "Pick the face, plane or vertex to start from.")
        self.up_box = self.boxes.add("FW_AsmCutUpTo", "Pick the vertex, face or body to cut up to.")
        self.up_box2 = self.boxes.add("FW_AsmCutUpTo2", "Direction 2: pick the vertex, face or body to cut up to.")
        self.up_to, self.up_to2 = self.up_box.edit, self.up_box2.edit
        self.start = QtWidgets.QComboBox()
        self.start.setObjectName("FW_AsmCutFrom")
        self.start.addItems(list(asmcutends.FROM))
        self.start_offset = spin("FW_AsmCutFromOffset", 0.0, 1.0e6, 10.0, "mm")
        self.start_rev = QtWidgets.QCheckBox("Reverse Direction")
        self.start_rev.setObjectName("FW_AsmCutFromReverse")
        if kind == "Extrude":
            sform = QtWidgets.QFormLayout()
            sform.addRow("Start Condition:", self.start)
            sform.addRow("Start from:", self.start_box.edit)
            sform.addRow("Offset:", self.start_offset)
            sform.addRow("", self.start_rev)
            flay.addLayout(sform)
        self.offset = spin("FW_AsmCutOffset", 0.0, 1.0e6, 0.0, "mm")
        self.rev_offset = QtWidgets.QCheckBox("Reverse offset")
        self.rev_offset.setObjectName("FW_AsmCutReverseOffset")
        self.rtype = QtWidgets.QComboBox()
        self.rtype.setObjectName("FW_AsmCutRevolveType")
        self.rtype.addItems(list(REVOLVE_TYPES))
        self.axis_box = QtWidgets.QLineEdit()
        self.axis_box.setObjectName("FW_AsmCutAxis")
        self.axis_box.setReadOnly(True)
        if kind == "Extrude":
            form.addRow("End Condition:", self.end)
            form.addRow("Depth:", self.depth)
            form.addRow("Up to:", self.up_to)
            form.addRow("Offset:", self.offset)
            form.addRow("", self.rev_offset)
        else:
            form.addRow("Axis of Revolution:", self.axis_box)
            form.addRow("Revolve Type:", self.rtype)
            form.addRow("Angle:", self.angle)
        lay.addLayout(form)
        self.flip = QtWidgets.QCheckBox("Reverse Direction")
        from . import pmvalues
        self.flip.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
        self.flip.setObjectName("FW_AsmCutFlip")
        lay.addWidget(self.flip)
        self.side = QtWidgets.QCheckBox("Flip side to cut")
        self.side.setObjectName("FW_AsmCutFlipSide")
        self.side.setToolTip("Takes away what is outside the profile instead of what is inside")
        if kind == "Extrude":
            lay.addWidget(self.side)
        self.draft = QtWidgets.QCheckBox("Draft On/Off")
        self.draft.setObjectName("FW_AsmCutDraft")
        self.draft_angle = spin("FW_AsmCutDraftAngle", 0.0, 89.0, 1.0, "deg")
        self.draft_out = QtWidgets.QCheckBox("Draft outward")
        self.draft_out.setObjectName("FW_AsmCutDraftOutward")
        if kind == "Extrude":
            drow = QtWidgets.QHBoxLayout()
            drow.addWidget(self.draft)
            drow.addWidget(self.draft_angle)
            lay.addLayout(drow)
            lay.addWidget(self.draft_out)
        _takes_over(self.draft_angle, self.draft, True)      # live: using it turns Draft on
        _takes_over(self.draft_out, self.draft, True)
        d2, d2lay = asmpm._box("Direction 2")
        self._d2box = d2
        self.dir2 = QtWidgets.QCheckBox("Direction 2")
        self.dir2.setObjectName("FW_AsmCutDirection2")
        d2lay.addWidget(self.dir2)
        f2 = QtWidgets.QFormLayout()
        self.end2 = QtWidgets.QComboBox()
        self.end2.setObjectName("FW_AsmCutEnd2")
        self.end2.addItems(list(asmcutends.ENDS2 if kind == "Extrude" else END2))
        self.depth2 = spin("FW_AsmCutDepth2", 0.001, 1.0e6, 10.0, "mm")
        self.offset2 = spin("FW_AsmCutOffset2", 0.0, 1.0e6, 0.0, "mm")
        self.rev_offset2 = QtWidgets.QCheckBox("Reverse offset")
        self.rev_offset2.setObjectName("FW_AsmCutReverseOffset2")
        self.angle2 = spin("FW_AsmCutAngle2", 0.01, 360.0, 360.0, "deg")
        self.draft2 = QtWidgets.QCheckBox("Draft On/Off")
        self.draft2.setObjectName("FW_AsmCutDraft2")
        self.draft_angle2 = spin("FW_AsmCutDraftAngle2", 0.0, 89.0, 1.0, "deg")
        self.draft_out2 = QtWidgets.QCheckBox("Draft outward")
        self.draft_out2.setObjectName("FW_AsmCutDraftOutward2")
        _takes_over(self.draft_angle2, self.draft2, True)
        _takes_over(self.draft_out2, self.draft2, True)
        if kind == "Extrude":
            f2.addRow("End Condition:", self.end2)
            f2.addRow("Depth:", self.depth2)
            f2.addRow("Up to:", self.up_to2)
            f2.addRow("Offset:", self.offset2)
            f2.addRow("", self.rev_offset2)
            f2.addRow(self.draft2, self.draft_angle2)
            f2.addRow("", self.draft_out2)
        else:
            f2.addRow("Angle:", self.angle2)
        d2lay.addLayout(f2)
        self.dir2.toggled.connect(self._dir2)
        self.end2.currentTextChanged.connect(lambda *_a: self._dir2(self.dir2.isChecked()))
        tbox, tlay = asmpm._box("Thin Feature")
        self._thinbox = tbox
        self.thin = QtWidgets.QCheckBox("Thin Feature")
        self.thin.setObjectName("FW_AsmCutThin")
        tlay.addWidget(self.thin)
        tf = QtWidgets.QFormLayout()
        self.thin_type = QtWidgets.QComboBox()
        self.thin_type.setObjectName("FW_AsmCutThinType")
        self.thin_type.addItems(list(THIN_TYPES))
        self.thin_t1 = spin("FW_AsmCutThinT1", 0.001, 1.0e6, 1.0, "mm")
        self.thin_t2 = spin("FW_AsmCutThinT2", 0.001, 1.0e6, 1.0, "mm")
        self.thin_rev = QtWidgets.QCheckBox("Reverse Direction")
        self.thin_rev.setObjectName("FW_AsmCutThinReverse")
        tf.addRow("Type:", self.thin_type)
        tf.addRow("Thickness:", self.thin_t1)
        tf.addRow("Direction 2:", self.thin_t2)
        tf.addRow("", self.thin_rev)
        tlay.addLayout(tf)
        self.thin.toggled.connect(lambda *_a: self._thin())
        self.thin_type.currentTextChanged.connect(lambda *_a: self._thin())
        tbox.setVisible(thin_enabled())
        cbox, clay = asmpm._box("Selected Contours")
        self.contours = QtWidgets.QListWidget()
        self.contours.setObjectName("FW_AsmCutContours")
        self.contours.setStyleSheet(asmpm.PICK_STYLE)
        self.contours.setFixedHeight(asmpm._rows(self.contours, 3))
        clay.addWidget(self.contours)
        self.end.currentTextChanged.connect(self._end)
        self.rtype.currentTextChanged.connect(lambda t: self._mid(t == "Mid-Plane"))
        sbox, slay = asmpm._box("Feature Scope")
        slay.addWidget(self.auto)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmCutScope")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 3))
        slay.addWidget(self.list)
        self.propagate = QtWidgets.QCheckBox("Propagate feature to parts")
        self.propagate.setObjectName("FW_AsmCutPropagate")
        self.propagate.setToolTip("The cut is added to the parts' own files too, as a feature that follows this one")
        slay.addWidget(self.propagate)
        self.auto.toggled.connect(self._auto)
        self.error = QtWidgets.QLabel("")
        self.error.setObjectName("FW_AsmCutError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #d04040;")
        self.error.hide()
        lay.addWidget(self.error)
        self.form = [box, d2, tbox, cbox, sbox] if thin_enabled() else [box, d2, cbox, sbox]
        if kind == "Extrude":
            self.form.insert(0, fbox)
        self.start.currentTextChanged.connect(self._start)
        self._start(self.start.currentText())
        if feat is not None:
            _extra(feat)
            self.end.setCurrentText(feat.EndCondition)
            self.offset.setValue(_val(feat.Offset))
            self.rev_offset.setChecked(feat.ReverseOffset)
            if feat.EndCondition in asmcutends.TAKES:
                self.up_box.put(getattr(feat, "UpToRef", "") or
                                asmcutends.item_at(asm, V(feat.UpToPoint), V(feat.UpToNormal)))
            self.side.setChecked(bool(getattr(feat, "FlipSide", False)))
            self.draft2.setChecked(bool(getattr(feat, "Draft2", False)))
            self.draft_angle2.setValue(_val(getattr(feat, "DraftAngle2", 0.0)) or 1.0)
            self.draft_out2.setChecked(bool(getattr(feat, "DraftOutward2", False)))
            self.dir2.setChecked(feat.Direction2)
            self.end2.setCurrentText(feat.End2 or "Blind")
            self.depth2.setValue(_val(feat.Depth2) or 10.0)
            if feat.End2 in asmcutends.TAKES:
                self.up_box2.put(getattr(feat, "UpToRef2", ""))
            self.offset2.setValue(_val(getattr(feat, "Offset2", 0.0)))
            self.rev_offset2.setChecked(bool(getattr(feat, "ReverseOffset2", False)))
            self.start.setCurrentText(getattr(feat, "From", "") or asmcutends.FROM[0])
            self.start_offset.setValue(abs(getattr(feat, "FromOffset", 0.0)) or 10.0)
            self.start_rev.setChecked(getattr(feat, "FromOffset", 0.0) < 0)
            self.start_box.put(getattr(feat, "FromRef", "") if self.start_box.what else "")
            self.angle2.setValue(_val(feat.Angle2) or 360.0)
            self.rtype.setCurrentText(feat.RevolveType or "Blind")
            self.draft.setChecked(feat.Draft)
            self.draft_angle.setValue(_val(feat.DraftAngle) or 1.0)
            self.draft_out.setChecked(feat.DraftOutward)
            self.depth.setValue(float(getattr(feat.Depth, "Value", feat.Depth)))
            self.angle.setValue(float(getattr(feat.Angle, "Value", feat.Angle)))
            self.flip.setChecked(feat.Reversed)
            self.auto.setChecked(feat.AutoSelect)
            self.propagate.setChecked(bool(getattr(feat, "Propagate", False)))
            self.thin.setChecked(bool(feat.Thin))
            self.thin_type.setCurrentText(feat.ThinType or THIN_TYPES[0])
            self.thin_t1.setValue(_val(feat.ThinT1) or 1.0)
            self.thin_t2.setValue(_val(feat.ThinT2) or 1.0)
            self.thin_rev.setChecked(bool(feat.ThinReverse))
            for c in scope_of(feat, asm):
                self._add(c)
            self.doc.openTransaction("Edit " + feat.Label)
        self._auto(self.auto.isChecked())
        self._show_sketch(list(getattr(feat, "Contours", []) or []) if feat is not None else None)
        self._end(self.end.currentText())
        self._dir2(self.dir2.isChecked())
        self._thin()
        if self.kind == "Revolve":
            self._mid(self.rtype.currentText() == "Mid-Plane")
        _takes_over(self.list, self.auto, False)        # picking scope turns Auto-select off
        self.list.itemClicked.connect(lambda *_a: self.boxes.use(None))
        Gui.Selection.addObserver(self, 0)

    def _thin(self):
        """Thin Feature: its sizes show while it is on; Direction 2 only for Two-Direction; no Draft on a thin cut
        and no Selected Contours (the wall follows every wire), as SolidWorks shows it."""
        on = self.thin.isChecked() and thin_enabled()
        two = self.thin_type.currentText() == "Two-Direction"
        _row_visible(self.thin_type, on)
        _row_visible(self.thin_t1, on)
        _row_visible(self.thin_t2, on and two)
        _row_visible(self.thin_rev, on and not self.thin_type.currentText() == "Mid-Plane")
        if self.kind == "Extrude":
            for w in (self.draft, self.draft_angle, self.draft_out):
                w.setVisible(not on)
            self._dir2(self.dir2.isChecked())
        try:
            self.contours.parentWidget().setVisible(not on)
        except Exception as _fw_err:
            _fw_log("asmfeature:thin-contours", _fw_err)

    def _mid(self, mid):
        """Mid Plane cuts both ways: no Direction 2 (SolidWorks hides its box)."""
        self._no_dir2 = mid
        self._d2box.setVisible(not mid)
        self._dir2(self.dir2.isChecked())

    def _start(self, text):
        from . import asmcutends
        self.start_box.takes(asmcutends.TAKES.get(text))
        _row_visible(self.start_box.edit, text in asmcutends.TAKES)
        _row_visible(self.start_offset, text == "Offset")
        _row_visible(self.start_rev, text == "Offset")
        self.boxes.show()

    def _end(self, text):
        from . import asmcutends
        self.up_box.takes(asmcutends.TAKES.get(text))
        _row_visible(self.depth, text in ("Blind", "Mid Plane"))
        _row_visible(self.up_to, text in asmcutends.TAKES)
        _row_visible(self.offset, text == "Offset From Surface")
        _row_visible(self.rev_offset, text == "Offset From Surface")
        if self.kind != "Revolve":
            self._mid(text in ("Mid Plane", asmcutends.BOTH))
        self.boxes.show()

    def _dir2(self, on):
        on = on and not getattr(self, "_no_dir2", False)
        _row_visible(self.end2, on)
        end = self.end2.currentText()
        _row_visible(self.depth2, on and end == "Blind")
        if self.kind == "Extrude":
            from . import asmcutends
            self.up_box2.takes(asmcutends.TAKES.get(end))
            _row_visible(self.up_to2, on and end in asmcutends.TAKES)
            _row_visible(self.offset2, on and end == "Offset From Surface")
            _row_visible(self.rev_offset2, on and end == "Offset From Surface")
            self.boxes.show()
        _row_visible(self.angle2, on)
        for w in (self.draft_angle2, self.draft_out2):
            _row_visible(w, on and self.kind == "Extrude" and not (self.thin.isChecked() and thin_enabled()))

    def _show_sketch(self, chosen=None):
        self.sketch_box.setText(self.sketch.Label if self.sketch is not None else "")
        axis = _axis(self.sketch) if self.sketch is not None else None
        self.axis_box.setText("Centerline of %s" % self.sketch.Label if axis else "")
        self.contours.clear()
        for i in range(contour_count(self.sketch)):
            it = QtWidgets.QListWidgetItem("Contour %d" % (i + 1))
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            on = chosen is None or not chosen or i in chosen
            it.setCheckState(QtCore.Qt.Checked if on else QtCore.Qt.Unchecked)
            self.contours.addItem(it)

    def chosen_contours(self):
        """[] = all (every contour ticked)."""
        on = [i for i in range(self.contours.count()) if self.contours.item(i).checkState() == QtCore.Qt.Checked]
        return [] if len(on) == self.contours.count() else on

    def extras(self):
        from . import asmcutends
        offset = self.start_offset.value() * (-1 if self.start_rev.isChecked() else 1)
        more = {"FlipSide": self.side.isChecked(), "UpToRef": self.up_box.ref, "UpToRef2": self.up_box2.ref,
                "Offset2": self.offset2.value(), "ReverseOffset2": self.rev_offset2.isChecked(),
                "From": self.start.currentText(), "FromRef": self.start_box.ref,
                "FromOffset": offset if self.start.currentText() == "Offset" else 0.0,
                "Draft2": self.draft2.isChecked(), "DraftAngle2": self.draft_angle2.value(),
                "DraftOutward2": self.draft_out2.isChecked()} if self.kind == "Extrude" else {}
        point, normal = asmcutends.spot(self.asm, self.up_box.ref, self.up_box.what)
        return {**more, "UpToPoint": point, "UpToNormal": normal, "Offset": self.offset.value(),
                "ReverseOffset": self.rev_offset.isChecked(), "Direction2": self.dir2.isChecked() and not getattr(self, "_no_dir2", False),
                "End2": self.end2.currentText(), "Depth2": self.depth2.value(), "Angle2": self.angle2.value(),
                "RevolveType": self.rtype.currentText(), "Draft": self.draft.isChecked(),
                "DraftAngle": self.draft_angle.value(), "DraftOutward": self.draft_out.isChecked(),
                "Contours": self.chosen_contours(), "Propagate": self.propagate.isChecked(),
                "Thin": self.thin.isChecked(), "ThinType": self.thin_type.currentText(),
                "ThinT1": self.thin_t1.value(), "ThinT2": self.thin_t2.value(), "ThinReverse": self.thin_rev.isChecked()}

    def _auto(self, on):
        if on:
            self.list.clear()
            self.scope = []

    def _add(self, comp):
        if comp in self.scope:
            return
        self.scope.append(comp)
        self.list.addItem(comp.Label)

    def addSelection(self, doc, obj, sub, pnt):
        from . import safe_later as _sl; _sl.later(0, self._route, self, "auto")

    def removeSelection(self, *args):
        pass

    def clearSelection(self, *args):
        pass

    def setPreselection(self, *args):
        pass

    def _route(self):
        picks = [(sel.Object, sub) for sel in Gui.Selection.getSelectionEx("", 0) for sub in sel.SubElementNames or [""]]
        taken = False
        for obj, sub in picks:
            try:
                path = obj.getSubObjectList(sub) if sub else [obj]
                sketch = next((o for o in reversed(path) if o.isDerivedFrom("Sketcher::SketchObject")), None)
                if sketch is not None:
                    if sketch is not self.sketch:
                        self.sketch = sketch
                        self._show_sketch()
                    continue
                if self.boxes.take(obj, sub):
                    taken = True
                    continue
            except Exception as _fw_err:
                _fw_log("asmfeature.py:2019", _fw_err)
                continue
            if not self.auto.isChecked():
                ref = ac.reference(self.asm, obj, sub) if sub else None
                comp = ref[0] if ref else (obj if obj in ac.components(self.asm) else None)
                if comp is not None:
                    self._add(comp)
        if taken:
            Gui.Selection.clearSelection()      # the next box must not get it too

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("asmfeature.py:2031", _fw_err)

    def accept(self):
        if self.sketch is None or profile_face(self.sketch) is None:
            self.error.setText("Pick a sketch with a closed profile.")
            self.error.show()
            return False
        if self.kind == "Revolve" and _axis(self.sketch) is None:
            self.error.setText("The sketch needs a centerline to revolve about.")
            self.error.show()
            return False
        if not self.auto.isChecked() and not self.scope:
            self.error.setText("Pick the components to cut, or use Auto-select.")
            self.error.show()
            return False
        if self.kind == "Extrude" and self.boxes.lacking():
            self.error.setText(self.boxes.lacking())
            self.error.show()
            return False
        if self.contours.count() and not any(self.contours.item(i).checkState() == QtCore.Qt.Checked
                                             for i in range(self.contours.count())):
            self.error.setText("Tick at least one contour.")
            self.error.show()
            return False
        if self.kind == "Extrude":
            from . import asmcutends
            why = asmcutends.trial(dict(self.extras(), Profile=self.sketch, EndCondition=self.end.currentText(),
                                        Depth=self.depth.value(), Reversed=self.flip.isChecked(),
                                        AutoSelect=self.auto.isChecked(), Scope=[c.Name for c in self.scope],
                                        **{FEATURE_PROP: "Extrude"}), self.asm)
            if why:
                self.error.setText(why)
                self.error.show()
                return False
        self._close()
        args = (self.sketch, self.end.currentText(), self.depth.value(), self.angle.value(),
                self.flip.isChecked(), self.auto.isChecked(), list(self.scope))
        if self.feat is None:
            self.doc.openTransaction(KINDS[self.kind])
            self.feat = make(self.asm, self.kind, *args, extras=self.extras())
        else:
            if self.kind == "Extrude":
                asmcutends.ready(self.feat)
            _set(self.feat, *args)
            set_values(self.feat, self.extras())
            update(self.feat, True)
            self.feat.touch()
            self.doc.recompute()
        self.doc.commitTransaction()
        Gui.Control.closeDialog()
        _refresh()
        return True

    def reject(self):
        self._close()
        if self.feat is not None:
            self.doc.abortTransaction()
            self.doc.recompute()
        Gui.Control.closeDialog()
        return True

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


class _FeaturePanel:
    """Shared by the Simple Hole and Fillet/Chamfer PMs: picks, OK/Cancel, edit transaction."""

    def _start(self, asm, kind, feat):
        self.asm, self.kind, self.feat, self.doc = asm, kind, feat, asm.Document
        if feat is not None:
            _extra(feat)
            self.doc.openTransaction("Edit " + feat.Label)

    def _error_label(self, lay):
        self.error = QtWidgets.QLabel("")
        self.error.setObjectName("FW_AsmFeatError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #d04040;")
        self.error.hide()
        lay.addWidget(self.error)

    def _fail(self, text):
        self.error.setText(text)
        self.error.show()
        return False

    def addSelection(self, doc, obj, sub, pnt):
        point = V(*pnt) if pnt else None
        self.doc.Name      # its document closed: this raises here and selguard drops the observer
        QtCore.QTimer.singleShot(0, lambda: selguard.quiet(lambda: self._pick(self.doc.getObject(obj), sub, point)))

    def removeSelection(self, *args):
        pass

    def clearSelection(self, *args):
        pass

    def setPreselection(self, *args):
        pass

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("asmfeature.py:2124", _fw_err)

    def _commit(self, values):
        self._close()
        if self.feat is None:
            self.doc.openTransaction(KINDS[self.kind])
            self.feat = keeping_mates(self.asm, lambda: make_feature(self.asm, self.kind, values))
        else:
            set_values(self.feat, values)
            def _again():
                update(self.feat, True)
                self.feat.touch()
                self.doc.recompute()
            keeping_mates(self.asm, _again)
        self.doc.commitTransaction()
        Gui.Control.closeDialog()
        _refresh()
        return True

    def reject(self):
        self._close()
        if self.feat is not None:
            self.doc.abortTransaction()
            self.doc.recompute()
        Gui.Control.closeDialog()
        return True

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


class HolePanel(_FeaturePanel):
    """SolidWorks' Simple Hole in an assembly: pick a flat face where the hole goes."""

    def __init__(self, asm, feat=None):
        from . import asmpm
        self._start(asm, "Hole", feat)
        self.point = V(feat.Point) if feat is not None else None
        self.normal = V(feat.Normal) if feat is not None else None
        box, lay = asmpm._box("Direction 1", "Hole", "FEATURES_HOLE_WIZARD")
        lay.addWidget(QtWidgets.QLabel("Placement face:"))
        self.face_box = QtWidgets.QLineEdit()
        self.face_box.setObjectName("FW_AsmHoleFace")
        self.face_box.setReadOnly(True)
        self.face_box.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
        lay.addWidget(self.face_box)
        form = QtWidgets.QFormLayout()
        self.end = QtWidgets.QComboBox()
        self.end.setObjectName("FW_AsmHoleEnd")
        self.end.addItems(list(HOLE_END))
        self.depth = _spin("FW_AsmHoleDepth", 10.0)
        self.diameter = _spin("FW_AsmHoleDiameter", 10.0)
        form.addRow("End Condition:", self.end)
        form.addRow("Depth:", self.depth)
        form.addRow("Diameter:", self.diameter)
        lay.addLayout(form)
        self.flip = QtWidgets.QCheckBox("Reverse Direction")
        from . import pmvalues
        self.flip.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
        self.flip.setObjectName("FW_AsmHoleFlip")
        lay.addWidget(self.flip)
        self.end.currentTextChanged.connect(lambda t: _row_visible(self.depth, t == "Blind"))
        sbox, slay = asmpm._box("Feature Scope")
        self.auto = QtWidgets.QCheckBox("Auto-select")
        self.auto.setObjectName("FW_AsmHoleAuto")
        self.auto.setChecked(True)
        slay.addWidget(self.auto)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmHoleScope")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 3))
        slay.addWidget(self.list)
        self.auto.toggled.connect(lambda on: on and self._clear_scope())
        _takes_over(self.list, self.auto, False)
        self.scope = []
        self._error_label(lay)
        self.form = [box, sbox]
        if feat is not None:
            self.end.setCurrentText(feat.EndCondition)
            self.depth.setValue(float(getattr(feat.Depth, "Value", feat.Depth)))
            self.diameter.setValue(float(getattr(feat.Diameter, "Value", feat.Diameter)))
            self.flip.setChecked(feat.Reversed)
            self.auto.setChecked(feat.AutoSelect)
            if not feat.AutoSelect:
                for c in scope_of(feat, asm):
                    self._add(c)
            self.face_box.setText("(%.2f, %.2f, %.2f)" % tuple(self.point))
        _row_visible(self.depth, self.end.currentText() == "Blind")
        Gui.Selection.addObserver(self, 0)

    def _clear_scope(self):
        self.list.clear()
        self.scope = []

    def _add(self, comp):
        if comp not in self.scope:
            self.scope.append(comp)
            self.list.addItem(comp.Label)

    def _pick(self, root, sub, point):
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        if ref is None:
            return
        shape = ac.element(*ref)
        if not self.auto.isChecked() and self.point is not None:
            self._add(ref[0])
            return
        if shape is None or shape.ShapeType != "Face" or shape.Surface.TypeId != "Part::GeomPlane":
            return
        p = point if point is not None else shape.CenterOfMass
        u, v = shape.Surface.parameter(p)
        self.point = shape.Surface.value(u, v)
        self.normal = shape.normalAt(u, v)
        self.face_box.setText("%s@%s" % (ref[1].split(".")[-1], ref[0].Label))
        self.error.hide()

    def accept(self):
        if self.point is None:
            return self._fail("Pick the flat face where the hole goes.")
        if not self.auto.isChecked() and not self.scope:
            return self._fail("Pick the components to cut, or use Auto-select.")
        return self._commit({"Point": self.point, "Normal": self.normal, "Diameter": self.diameter.value(),
                             "EndCondition": self.end.currentText(), "Depth": self.depth.value(),
                             "Reversed": self.flip.isChecked(), "AutoSelect": self.auto.isChecked(),
                             "Scope": list(self.scope)})


def _mid(e):
    return e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))


def shared_edges(f1, f2, tol=1e-6):
    """Edges of face f1 that lie on face f2 (where the two meet)."""
    out = []
    for e in f1.Edges:
        try:
            if f2.distToShape(Part_vertex(_mid(e)))[0] < tol:
                out.append(e)
        except Exception as _fw_err:
            _fw_log("asmfeature.py:2270", _fw_err)
            continue
    return out


def Part_vertex(p):
    import Part
    return Part.Vertex(p)


def face_fillet_edges(set1, set2):
    """Face Fillet: the edges where the faces of set 1 meet those of set 2 (same component)."""
    out = []
    for c1, f1 in set1:
        for c2, f2 in set2:
            if c1 is c2:
                out += [(c1, e) for e in shared_edges(f1, f2)]
    return out


def full_round(side1, center, side2):
    """Full Round Fillet: the edges of the center faces on the side faces and the radius that
    rounds the whole center face (half the distance between the sides)."""
    edges, widths = [], []
    for cc, fc in center:
        for sides in (side1, side2):
            for cs, fs in sides:
                if cs is cc:
                    edges += [(cc, e) for e in shared_edges(fc, fs)]
        for c1, f1 in side1:
            for c2, f2 in side2:
                if c1 is cc and c2 is cc:
                    try:
                        widths.append(f1.distToShape(f2)[0])
                    except Exception as _fw_err:
                        _fw_log("asmfeature.py:2298", _fw_err)
    r = min(widths) / 2.0 * 0.995 if widths else 0.0      # (exactly half leaves OpenCASCADE nothing to keep)
    return edges, r


class EdgePanel(_FeaturePanel):
    """SolidWorks' assembly Fillet / Chamfer (weld preparation): edges of components, one size."""

    def __init__(self, asm, kind, feat=None):
        from . import asmpm
        self._start(asm, kind, feat)
        fillet = kind == "Fillet"
        box, lay = asmpm._box("Items To Fillet" if fillet else "Chamfer Parameters",
                              "Fillet" if fillet else "Chamfer", "FEATURES_FILLET" if fillet else "FEATURES_CHAMFER")
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmEdgeList")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 3))
        lay.addWidget(self.list)
        form = QtWidgets.QFormLayout()
        self.ctype = QtWidgets.QComboBox()
        self.ctype.setObjectName("FW_AsmChamferType")
        self.ctype.addItems(["Angle Distance", "Distance Distance", "Vertex"])
        self.size = _spin("FW_AsmEdgeSize", 2.0)
        self.cangle = QtWidgets.QDoubleSpinBox()
        self.cangle.setObjectName("FW_AsmChamferAngle")
        self.cangle.setRange(0.1, 89.9)
        self.cangle.setDecimals(2)
        self.cangle.setSuffix("deg")
        self.cangle.setValue(45.0)
        self.size2 = _spin("FW_AsmChamferDistance2", 2.0)
        self.flip_c = QtWidgets.QCheckBox("Flip direction")
        self.flip_c.setObjectName("FW_AsmChamferFlip")
        self.ftype = QtWidgets.QComboBox()
        self.ftype.setObjectName("FW_AsmFilletType")
        self.ftype.addItems(list(FILLET_TYPES))
        self.size_end = _spin("FW_AsmFilletRadius2", 4.0)
        self.face_sets = [[], [], []]       # Face Fillet: sets 1, 2; Full Round: side 1, center, side 2
        self.face_lists = []
        self.face_labels = []
        self.active_set = 0
        for i in range(3):
            lbl = QtWidgets.QLabel("")
            fl = QtWidgets.QListWidget()
            fl.setObjectName("FW_AsmFaceSet%d" % (i + 1))
            fl.setStyleSheet(asmpm.PICK_STYLE)
            fl.setFixedHeight(asmpm._rows(fl, 2))
            fl.itemSelectionChanged.connect(lambda i=i: self._activate(i))
            self.face_labels.append(lbl)
            self.face_lists.append(fl)
        if fillet:
            form.addRow("Fillet Type:", self.ftype)
            form.addRow("Radius:", self.size)
            form.addRow("End radius:", self.size_end)
            self.ftype.currentTextChanged.connect(self._ftype)
            for lbl, fl in zip(self.face_labels, self.face_lists):
                lay.addWidget(lbl)
                lay.addWidget(fl)
        else:
            form.addRow("Chamfer Type:", self.ctype)
            form.addRow("Distance:", self.size)
            form.addRow("Angle:", self.cangle)
            form.addRow("Distance 2:", self.size2)
            self.size3 = _spin("FW_AsmChamferDistance3", 2.0)
            form.addRow("Distance 3:", self.size3)
            self.equal = QtWidgets.QCheckBox("Equal distance")
            self.equal.setObjectName("FW_AsmChamferEqual")
            self.equal.toggled.connect(lambda *_a: self._ctype(self.ctype.currentText()))
            form.addRow("", self.equal)
            form.addRow("", self.flip_c)
            self.ctype.currentTextChanged.connect(self._ctype)
        lay.addLayout(form)
        self._error_label(lay)
        sbox, slay = asmpm._box("Feature Scope")
        self.auto = QtWidgets.QCheckBox("Auto-select")
        self.auto.setObjectName("FW_AsmEdgeAuto")
        self.auto.setChecked(getattr(feat, "AutoSelect", True) if feat is not None else True)
        slay.addWidget(self.auto)
        self.scope_list = QtWidgets.QListWidget()
        self.scope_list.setObjectName("FW_AsmEdgeScope")
        self.scope_list.setFixedHeight(asmpm._rows(self.scope_list, 3))
        slay.addWidget(self.scope_list)
        self.auto.toggled.connect(self._scope)
        self.form = [box, sbox]
        self.edges = []        # (component, local point, text)
        self.off = set()       # Feature Scope: components unchecked
        if feat is not None and fillet:
            _extra(feat)
            self.ftype.setCurrentText(feat.FilletType or "Constant Size")
            self.size_end.setValue(_val(feat.Radius2) or 4.0)
        if fillet:
            self._ftype(self.ftype.currentText())
        if feat is not None and not getattr(feat, "AutoSelect", True):
            keep = set(feat.Scope or [])
            self.off = {n for n in edge_points(feat) if n not in keep}
        if feat is not None and not fillet:
            _extra(feat)
            self.ctype.setCurrentText(feat.ChamferType or "Angle Distance")
            self.cangle.setValue(_val(feat.ChamferAngle) or 45.0)
            self.size2.setValue(_val(feat.Distance2) or 2.0)
            self.size3.setValue(_val(feat.Distance3) or 2.0)
            self.equal.setChecked(bool(feat.EqualDistance))
            self.flip_c.setChecked(feat.FlipChamfer)
        if not fillet:
            self._ctype(self.ctype.currentText())
        if feat is not None:
            self.size.setValue(float(getattr(feat.Radius, "Value", feat.Radius)))
            comps = {c.Name: c for c in ac.components(asm)}
            self._loading = True
            for name, pts in edge_points(feat).items():
                for p in pts:
                    if name in comps:
                        self._add(comps[name], p, "Edge@%s" % comps[name].Label)
            self._loading = False
        self._scope()
        Gui.Selection.addObserver(self, 0)

    def _ftype(self, text):
        _row_visible(self.size_end, text == "Variable Size")
        faces = text in FACE_FILLETS
        names = ("Face Set 1:", "Face Set 2:", "") if text == "Face Fillet" else \
            ("Side Face Set 1:", "Center Face Set:", "Side Face Set 2:")
        for i, (lbl, fl) in enumerate(zip(self.face_labels, self.face_lists)):
            on = faces and bool(names[i])
            lbl.setText(names[i])
            lbl.setVisible(on)
            fl.setVisible(on)
        self.list.setVisible(not faces)
        _row_visible(self.size, text != "Full Round Fillet")     # its radius comes from the center face
        self.active_set = 0

    def _activate(self, i):
        self.active_set = i

    def face_mode(self):
        return self.kind == "Fillet" and self.ftype.currentText() in FACE_FILLETS

    def _pick_face(self, comp, elem, shape):
        n = 2 if self.ftype.currentText() == "Face Fillet" else 3
        i = min(self.active_set, n - 1)
        name = elem.split(".")[-1]
        if any(c is comp and e == name for c, e, _s in self.face_sets[i]):
            return
        self.face_sets[i].append((comp, name, shape))
        self.face_lists[i].addItem("%s@%s" % (name, comp.Label))
        if i < n - 1 and len(self.face_sets[i]) == 1 and not self.face_sets[i + 1]:
            self.active_set = i + 1           # the next set, as SolidWorks moves on

    def face_edges(self):
        """The edges (and for Full Round the radius) the face sets give."""
        sets = [[(c, sh) for c, _n, sh in fs] for fs in self.face_sets]
        if self.ftype.currentText() == "Face Fillet":
            return face_fillet_edges(sets[0], sets[1]), self.size.value()
        return full_round(sets[0], sets[1], sets[2])

    def _scope(self, *_a):
        """Feature Scope: the components of the picked edges, each with a check (off with Auto-select)."""
        self.scope_list.clear()
        seen = []
        for c, _p, _t in self.edges:
            if c not in seen:
                seen.append(c)
        for c in seen:
            it = QtWidgets.QListWidgetItem(c.Label)
            it.setData(QtCore.Qt.UserRole, c.Name)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Unchecked if c.Name in self.off else QtCore.Qt.Checked)
            self.scope_list.addItem(it)
        if not hasattr(self.scope_list, "_fw_take_over"):
            _takes_over(self.scope_list, self.auto, False)

    def scope_names(self):
        out = []
        for i in range(self.scope_list.count()):
            it = self.scope_list.item(i)
            if it.checkState() == QtCore.Qt.Checked:
                out.append(it.data(QtCore.Qt.UserRole))
        return out

    def _add(self, comp, local, text):
        for c, p, _t in self.edges:
            if c is comp and (p - local).Length < 1e-6:
                return
        self.edges.append((comp, local, text))
        self.list.addItem(text)
        if hasattr(self, "scope_list") and not getattr(self, "_loading", False):
            self.off = {n for n in self.off if n != comp.Name} | set(
                self.scope_list.item(i).data(QtCore.Qt.UserRole) for i in range(self.scope_list.count())
                if self.scope_list.item(i).checkState() != QtCore.Qt.Checked)
            self._scope()

    def _pick(self, root, sub, point):
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        if ref is None:
            return
        comp, elem = ref
        shape = ac.element(comp, elem)
        if shape is None:
            return
        if self.face_mode():
            if shape.ShapeType == "Face":
                self._pick_face(comp, elem, shape)
                Gui.Selection.clearSelection()
                self.error.hide()
            return
        inv = comp.Placement.inverse()
        if self.kind == "Chamfer" and self.ctype.currentText() == "Vertex":
            if shape.ShapeType == "Vertex":
                self._add(comp, inv.multVec(shape.Point), "%s@%s" % (elem.split(".")[-1], comp.Label))
                Gui.Selection.clearSelection()
                self.error.hide()
            return
        if shape.ShapeType == "Edge":
            edges = [shape]
        elif shape.ShapeType == "Face":
            edges = list(shape.Edges)       # a face: all its edges, as SolidWorks
        else:
            return
        for e in edges:
            mid = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
            self._add(comp, inv.multVec(mid), "%s@%s" % (elem.split(".")[-1], comp.Label))
        Gui.Selection.clearSelection()
        self.error.hide()

    def accept(self):
        radius = self.size.value()
        ftype = self.ftype.currentText() if self.kind == "Fillet" else ""
        if self.face_mode():
            found, radius = self.face_edges()
            if not found or radius <= 0:
                return self._fail("Pick faces that meet: Face Set 1 and Face Set 2." if ftype == "Face Fillet" else
                                  "Pick the side faces and the center face between them.")
            self.edges = []
            for comp, e in found:
                self._add(comp, comp.Placement.inverse().multVec(_mid(e)), "Edge@%s" % comp.Label)
            ftype = "Constant Size"       # stored as the edges it rounds, as SolidWorks shows the result
        if not self.edges:
            return self._fail("Pick the edges (or faces) of the components.")
        items = ["%s|%.9g,%.9g,%.9g" % (c.Name, p.x, p.y, p.z) for c, p, _t in self.edges]
        values = {"Radius": radius, "Edges": items, "AutoSelect": self.auto.isChecked()}
        if not self.auto.isChecked():
            names = self.scope_names()
            if not names:
                return self._fail("Check the components the feature changes, or use Auto-select.")
            values["Scope"] = [c for c in ac.components(self.asm) if c.Name in names]
        if self.kind == "Fillet":
            values.update({"FilletType": ftype, "Radius2": self.size_end.value()})
        if self.kind == "Chamfer":
            values.update({"ChamferType": self.ctype.currentText(), "ChamferAngle": self.cangle.value(),
                           "Distance2": self.size2.value(), "FlipChamfer": self.flip_c.isChecked(),
                           "Distance3": self.size3.value(), "EqualDistance": self.equal.isChecked()})
        return self._commit(values)

    def _ctype(self, text):
        vertex = text == "Vertex"
        _row_visible(self.cangle, text == "Angle Distance")
        _row_visible(self.size2, text == "Distance Distance" or (vertex and not self.equal.isChecked()))
        _row_visible(self.size3, vertex and not self.equal.isChecked())
        _row_visible(self.equal, vertex)
        _row_visible(self.flip_c, not vertex)


class SweepPanel(_FeaturePanel):
    """SolidWorks' Swept Cut in an assembly: a profile sketch along a path sketch."""

    def __init__(self, asm, feat=None, profile=None, path=None):
        from . import asmpm
        self._start(asm, "Sweep", feat)
        self.profile = feat.Profile if feat is not None else profile
        self.path = getattr(feat, "Path", None) if feat is not None else path
        box, lay = asmpm._box("Profile and Path", "Cut-Sweep", "FEATURES_SWEPT_CUT")
        self.profile_box = self._line("FW_AsmSweepProfile")
        self.path_box = self._line("FW_AsmSweepPath")
        lay.addWidget(QtWidgets.QLabel("Profile:"))
        lay.addWidget(self.profile_box)
        lay.addWidget(QtWidgets.QLabel("Path:"))
        lay.addWidget(self.path_box)
        obox, olay = asmpm._box("Options")
        oform = QtWidgets.QFormLayout()
        self.orientation = QtWidgets.QComboBox()
        self.orientation.setObjectName("FW_AsmSweepOrientation")
        self.orientation.addItems(list(SWEEP_ORIENTATIONS))
        if feat is not None and getattr(feat, "Orientation", "") in SWEEP_ORIENTATIONS:
            self.orientation.setCurrentText(feat.Orientation)
        oform.addRow("Profile orientation:", self.orientation)
        self.twist = QtWidgets.QComboBox()
        self.twist.setObjectName("FW_AsmSweepTwist")
        self.twist.addItems(list(SWEEP_TWISTS))
        oform.addRow("Profile Twist:", self.twist)
        self.twist_unit = QtWidgets.QComboBox()
        self.twist_unit.setObjectName("FW_AsmSweepTwistUnit")
        self.twist_unit.addItems(list(TWIST_UNITS))
        oform.addRow("Twist control:", self.twist_unit)
        self.twist_value = QtWidgets.QDoubleSpinBox()
        self.twist_value.setObjectName("FW_AsmSweepTwistValue")
        self.twist_value.setRange(-1e5, 1e5)
        self.twist_value.setDecimals(2)
        self.twist_value.setValue(90.0)
        self.twist_value.setToolTip("Direction 1")
        oform.addRow("Direction 1:", self.twist_value)
        self.twist_vector = QtWidgets.QComboBox()
        self.twist_vector.setObjectName("FW_AsmSweepTwistVector")
        self.twist_vector.addItems(["X", "Y", "Z"])
        self.twist_vector.setCurrentText("Z")
        self.twist_vector.setToolTip("Direction Vector: the profile keeps this direction")
        oform.addRow("Direction Vector:", self.twist_vector)
        if feat is not None:
            _extra(feat)
            if feat.Twist in SWEEP_TWISTS:
                self.twist.setCurrentText(feat.Twist)
            if feat.TwistUnit in TWIST_UNITS:
                self.twist_unit.setCurrentText(feat.TwistUnit)
            if feat.TwistValue:
                self.twist_value.setValue(feat.TwistValue)
            tv = feat.TwistVector
            self.twist_vector.setCurrentText("X" if abs(tv.x) > 0.5 else "Y" if abs(tv.y) > 0.5 else "Z")

        def _twist_rows(*_a):
            k = self.twist.currentText()
            for w in (self.twist_unit, self.twist_value):
                _row_visible(w, k == "Specify Twist Value")
            _row_visible(self.twist_vector, k == "Specify Direction Vector")
            _row_visible(self.orientation, k == "None")
        self.twist.currentTextChanged.connect(_twist_rows)
        _twist_rows()
        olay.addLayout(oform)
        sbox, slay = asmpm._box("Feature Scope")
        self.auto = QtWidgets.QCheckBox("Auto-select")
        self.auto.setObjectName("FW_AsmSweepAuto")
        self.auto.setChecked(feat.AutoSelect if feat is not None else True)
        slay.addWidget(self.auto)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmSweepScope")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 3))
        slay.addWidget(self.list)
        self.scope = []
        self.auto.toggled.connect(lambda on: on and self._clear_scope())
        _takes_over(self.list, self.auto, False)
        self._error_label(lay)
        self.form = [box, obox, sbox]
        if feat is not None and not feat.AutoSelect:
            for c in scope_of(feat, asm):
                self._add(c)
        self._show()
        Gui.Selection.addObserver(self, 0)

    def _line(self, name):
        from . import asmpm
        box = QtWidgets.QLineEdit()
        box.setObjectName(name)
        box.setReadOnly(True)
        box.setStyleSheet(asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit"))
        return box

    def _show(self):
        self.profile_box.setText(self.profile.Label if self.profile is not None else "")
        self.path_box.setText(self.path.Label if self.path is not None else "")

    def _clear_scope(self):
        self.list.clear()
        self.scope = []

    def _add(self, comp):
        if comp not in self.scope:
            self.scope.append(comp)
            self.list.addItem(comp.Label)

    def take_sketch(self, sketch):
        """The first sketch picked is the profile, the next the path (a closed one is a profile)."""
        if sketch is self.profile or sketch is self.path:
            return
        closed = any(w.isClosed() for w in sketch.Shape.Wires)
        if self.profile is None and closed:
            self.profile = sketch
        elif self.path is None:
            self.path = sketch
        elif closed:
            self.profile = sketch
        else:
            self.path = sketch
        self._show()

    def _pick(self, root, sub, point):
        if root is None:
            return
        try:
            path = root.getSubObjectList(sub) if sub else [root]
        except Exception:
            path = [root]
        sketch = next((o for o in reversed(path) if o.isDerivedFrom("Sketcher::SketchObject")), None)
        if sketch is not None:
            self.take_sketch(sketch)
            return
        if not self.auto.isChecked():
            ref = ac.reference(self.asm, root, sub) if sub else None
            comp = ref[0] if ref else (root if root in ac.components(self.asm) else None)
            if comp is not None:
                self._add(comp)

    def accept(self):
        if self.profile is None or self.path is None:
            return self._fail("Pick a closed profile sketch and a path sketch.")
        if sweep_tool(self.profile, self.path, self.orientation.currentText(), self._twist()) is None:
            return self._fail(sweep_why[-1] if sweep_why else "The profile cannot be swept along this path.")
        if not self.auto.isChecked() and not self.scope:
            return self._fail("Pick the components to cut, or use Auto-select.")
        for sk in (self.profile, self.path):
            if App.GuiUp and sk.ViewObject is not None:
                sk.ViewObject.Visibility = False
        return self._commit({"Profile": self.profile, "Path": self.path, "AutoSelect": self.auto.isChecked(),
                             "Scope": list(self.scope), "Orientation": self.orientation.currentText(),
                             "Twist": self.twist.currentText(), "TwistUnit": self.twist_unit.currentText(),
                             "TwistValue": self.twist_value.value(), "TwistVector": self._vector()})

    def _vector(self):
        return {"X": V(1, 0, 0), "Y": V(0, 1, 0)}.get(self.twist_vector.currentText(), V(0, 0, 1))

    def _twist(self):
        import math
        k = self.twist.currentText()
        if k == "Specify Twist Value":
            v, unit = self.twist_value.value(), self.twist_unit.currentText()
            return k, math.radians(v) if unit == "Degrees" else v * 2 * math.pi if unit == "Turns" else v
        if k == "Specify Direction Vector":
            return k, self._vector()
        return "None", None


class WizardPositionsPanel(_FeaturePanel):
    """The Hole Wizard's Positions tab in an assembly: each click on a flat face adds a hole there."""

    def __init__(self, asm, spec, first=None, feat=None, kind="Wizard"):
        from . import asmpm, holespec
        kind = getattr(feat, FEATURE_PROP) if feat is not None else kind
        self._start(asm, kind, feat)
        self.spec = dict(spec)
        self.points = [V(p) for p in feat.Points] if feat is not None else []
        self.normal = V(feat.Normal) if feat is not None else None
        # extapps106: a Hole Wizard hole on a round face goes square to it where it was clicked, each its own way
        self.normals = [V(*n) for n in (self.spec.get("normals") or [])] if kind == "Wizard" else []
        if len(self.normals) != len(self.points):
            self.normals = [self.normal] * len(self.points) if self.normal is not None else []
        box, lay = asmpm._box("Hole Position", "Hole Position", holespec.ICON)
        note = QtWidgets.QLabel("Click faces of the components to place the holes (on a round face the hole goes square to it)."
                                if kind == "Wizard" else "Click flat faces of the components to place the holes.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmWizardPoints")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 4))
        lay.addWidget(self.list)
        self.what = QtWidgets.QLabel(holespec.tree_name(self.spec) if hasattr(holespec, "tree_name") else "")
        self.what.setObjectName("FW_AsmWizardSpec")
        lay.addWidget(self.what)
        self.tapped = QtWidgets.QCheckBox("Last Part: tapped hole")
        self.tapped.setObjectName("FW_AsmSeriesTapped")
        self.tapped.setChecked(bool(getattr(feat, "Tapped", True)) if feat is not None else True)
        self.tapped.setVisible(kind == "Series")
        lay.addWidget(self.tapped)
        if kind == "Series":
            hint = QtWidgets.QLabel("First Part: the hole above. Middle Parts: its clearance. Last Part: tapped, or the clearance.")
            hint.setWordWrap(True)
            lay.addWidget(hint)
        sbox, slay = asmpm._box("Feature Scope")
        sbox.setVisible(kind != "Series")
        self.auto = QtWidgets.QCheckBox("Auto-select")
        self.auto.setObjectName("FW_AsmWizardAuto")
        self.auto.setChecked(feat.AutoSelect if feat is not None else True)
        slay.addWidget(self.auto)
        self._error_label(lay)
        self.form = [box, sbox]
        for p in self.points:
            self.list.addItem("(%.2f, %.2f, %.2f)" % tuple(p))
        if first is not None:
            self._pick(*first)
        Gui.Selection.addObserver(self, 0)

    def _pick(self, root, sub, point):
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        shape = ac.element(*ref) if ref else None
        wizard = self.kind_is_wizard()
        if shape is None or shape.ShapeType != "Face" or (shape.Surface.TypeId != "Part::GeomPlane" and not wizard):
            return
        p = point if point is not None else shape.CenterOfMass
        u, v = shape.Surface.parameter(p)
        n = shape.normalAt(u, v)
        n.normalize()
        if not wizard and self.normal is not None and n.cross(self.normal).Length > 1e-6:
            return self._fail("All the holes of one Hole Series go the same way: pick a face parallel to the first.")
        if self.normal is None:
            self.normal = n
        q = shape.Surface.value(u, v)
        self.points.append(q)
        self.normals.append(n)
        self.list.addItem("%s@%s (%.2f, %.2f, %.2f)" % (ref[1].split(".")[-1], ref[0].Label, q.x, q.y, q.z))
        self.error.hide()
        Gui.Selection.clearSelection()

    def kind_is_wizard(self):
        return not isinstance(self, HoleSeriesPanel)

    def accept(self):
        import json
        if not self.points:
            return self._fail("Click a face to place a hole." if self.kind_is_wizard() else "Click a flat face to place a hole.")
        from . import holeends
        need = holeends.needs(self.spec.get("end"))
        if need and not (self.spec.get("end_target") and self.spec.get("end_ref")):
            return self._fail("Pick the %s the hole goes up to (on the Type tab)." % ("vertex" if need == "Vertex" else "face"))
        spec = dict(self.spec)
        spec.pop("normals", None)
        if self.kind_is_wizard() and len(self.normals) == len(self.points) and \
                any(n.cross(self.normals[0]).Length > 1e-6 for n in self.normals):
            spec["normals"] = [[round(n.x, 9), round(n.y, 9), round(n.z, 9)] for n in self.normals]
        return self._commit({"Spec": json.dumps(spec, sort_keys=True), "Points": self.points,
                             "Normal": self.normals[0] if self.normals else self.normal, "EndCondition": "Through All" if self.spec.get("end") == "Through All" else "Blind",
                             "AutoSelect": self.auto.isChecked(), "Tapped": self.tapped.isChecked()})


class _SpecBox(QtWidgets.QWidget):
    """One part's hole on a Hole Series tab: hole type, Standard, Type, Size, Fit (holespec's tables);
    with auto, "Auto size based on start part" and the size controls off while it is on."""

    def __init__(self, name, kinds, spec, auto=None, end=False):
        from . import holespec
        super().__init__()
        self.setObjectName("FW_Series%s" % name)
        self.hs = holespec
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.auto = None
        if auto is not None:
            self.auto = QtWidgets.QCheckBox("Auto size based on start part")
            self.auto.setObjectName("FW_Series%sAuto" % name)
            self.auto.setChecked(bool(auto))
            lay.addWidget(self.auto)
        form = QtWidgets.QFormLayout()
        lay.addLayout(form)
        self.kind = QtWidgets.QComboBox()
        self.kind.setObjectName("FW_Series%sKind" % name)
        self.kind.addItems(list(kinds))
        self.kind.setVisible(len(kinds) > 1)
        if len(kinds) > 1:
            form.addRow("Hole type:", self.kind)
        self.standard, self.type, self.size, self.fit = (QtWidgets.QComboBox() for _i in range(4))
        for w, label in ((self.standard, "Standard"), (self.type, "Type"), (self.size, "Size"), (self.fit, "Fit")):
            w.setObjectName("FW_Series%s%s" % (name, label))
            form.addRow(label + ":", w)
        self.fit_label = form.labelForField(self.fit)
        self.end = self.depth = None
        if end:
            self.end = QtWidgets.QComboBox()
            self.end.setObjectName("FW_Series%sEnd" % name)
            self.end.addItems(["Through All", "Blind"])
            form.addRow("End Condition:", self.end)
            self.depth = QtWidgets.QDoubleSpinBox()
            self.depth.setObjectName("FW_Series%sDepth" % name)
            self.depth.setRange(0.01, 1e6)
            self.depth.setSuffix(" mm")
            self.depth.setValue(10.0)
            form.addRow("Depth:", self.depth)
            self.end.currentTextChanged.connect(lambda *_a: self._state())
        self._busy = False
        self.set_spec(spec)
        self.kind.currentTextChanged.connect(lambda *_a: self._fill("kind"))
        self.standard.currentTextChanged.connect(lambda *_a: self._fill("standard"))
        self.type.currentTextChanged.connect(lambda *_a: self._fill("type"))
        if self.auto is not None:
            self.auto.toggled.connect(lambda *_a: self._state())
        self._state()

    def set_spec(self, spec):
        spec = dict(self.hs.DEFAULT, **(spec or {}))
        self._busy = True
        if self.kind.findText(spec.get("kind", "")) >= 0:
            self.kind.setCurrentText(spec["kind"])
        self._spec = spec
        self._busy = False
        self._fill(None)
        if self.end is not None:
            self.end.setCurrentText(spec.get("end", "Through All") if spec.get("end") in ("Through All", "Blind") else "Through All")
            self.depth.setValue(float(spec.get("depth", 10.0) or 10.0))

    def _set(self, combo, items, want):
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(list(items))
        if want in items:
            combo.setCurrentText(want)
        combo.blockSignals(False)
        return combo.currentText()

    def _fill(self, changed):
        if self._busy:
            return
        sp = dict(self._spec)
        if changed is not None:
            sp.update(kind=self.kind.currentText(), standard=self.standard.currentText(),
                      type=self.type.currentText(), size=self.size.currentText())
        sp["kind"] = self.kind.currentText()
        sp["standard"] = self._set(self.standard, self.hs.standards(sp["kind"]), sp.get("standard"))
        sp["type"] = self._set(self.type, self.hs.types(sp["kind"], sp["standard"]), sp.get("type"))
        try:
            sizes = self.hs.sizes(sp)
        except Exception:
            sizes = []
        sp["size"] = self._set(self.size, sizes, sp.get("size"))
        self._set(self.fit, self.hs.FIT_NAMES, sp.get("fit", "Normal"))
        has = self.hs.has_fit(sp)
        self.fit.setVisible(has)
        if self.fit_label is not None:
            self.fit_label.setVisible(has)
        self._spec = sp
        self._state()

    def _state(self):
        on = self.auto is None or not self.auto.isChecked()
        for w in (self.standard, self.type, self.size, self.fit):
            if self.auto is not None and not hasattr(w, "_fw_take_over"):
                _takes_over(w, self.auto, False)     # choosing a size turns the automatic size off
        if self.depth is not None:
            _row_visible(self.depth, self.end.currentText() == "Blind")

    def spec(self):
        out = dict(self._spec, kind=self.kind.currentText(), standard=self.standard.currentText(),
                   type=self.type.currentText(), size=self.size.currentText(), fit=self.fit.currentText())
        if self.end is not None:
            out.update(end=self.end.currentText(), depth=self.depth.value())
        if self.auto is not None:
            out["auto"] = self.auto.isChecked()
        return out


class HoleSeriesPanel(WizardPositionsPanel):
    """SolidWorks' Hole Series PM: its five tabs, Hole Position (Create new hole / Use existing
    hole), First Part (the head: Counterbore, Countersink or Hole), Middle Part (auto size based
    on the start part, or its own clearance), Last Part (Hole or Tap, auto size, Through All or
    Blind) and Smart Fasteners (add fasteners to the series when it is made)."""

    TABS = ("Hole Position", "Hole Start", "Hole Middle", "Hole End", "Smart Fasteners")     # SolidWorks 2024

    def __init__(self, asm, spec=None, first=None, feat=None):
        from . import asmpm, holespec
        spec = dict(holespec.DEFAULT, **dict(spec or (json_spec(feat) if feat is not None else {}) or
                                             {"kind": "Counterbore", "type": "Socket Head Cap Screw ISO 4762", "size": "M6"}))
        if spec.get("kind") not in ("Counterbore", "Countersink", "Hole"):
            spec["kind"] = "Counterbore"
        super().__init__(asm, spec, first=None, feat=feat, kind="Series")
        pos_box = self.form[0]
        self.tapped.hide()
        for w in pos_box.findChildren(QtWidgets.QLabel):
            if w.text().startswith("First Part:"):
                w.hide()
        self.what.hide()
        self.existing = False
        mode = QtWidgets.QWidget()
        ml = QtWidgets.QVBoxLayout(mode)
        ml.setContentsMargins(0, 0, 0, 0)
        self.new_hole = QtWidgets.QRadioButton("Create new hole")
        self.new_hole.setObjectName("FW_SeriesNewHole")
        self.old_hole = QtWidgets.QRadioButton("Use existing hole")
        self.old_hole.setObjectName("FW_SeriesExistingHole")
        self.new_hole.setChecked(True)
        ml.addWidget(self.new_hole)
        ml.addWidget(self.old_hole)
        pos_box.layout().insertWidget(0, mode)
        self.new_hole.toggled.connect(self._mode)
        middle, last = series_parts(feat) if feat is not None else ({"auto": True}, {"kind": "Straight Tap", "auto": True, "end": "Through All"})
        self.first_box = _SpecBox("First", ("Counterbore", "Countersink", "Hole"), spec)
        self.middle_box = _SpecBox("Middle", ("Hole",), dict(spec, **dict(middle, kind="Hole", type="Screw Clearances")),
                                   auto=middle.get("auto", True))
        self.last_box = _SpecBox("Last", ("Hole", "Straight Tap"), dict(spec, **dict(
            last, type=last.get("type") or ("Tapped hole" if last.get("kind") == "Straight Tap" else "Screw Clearances"))),
            auto=last.get("auto", True), end=True)
        fbox = QtWidgets.QWidget()
        fl = QtWidgets.QVBoxLayout(fbox)
        self.fasteners = QtWidgets.QCheckBox("Add fasteners (Smart Fasteners)")
        self.fasteners.setObjectName("FW_SeriesFasteners")
        self.fasteners.setChecked(bool(getattr(feat, "SeriesFasteners", False)) if feat is not None else False)
        fl.addWidget(self.fasteners)
        from . import toolbox
        fform = QtWidgets.QFormLayout()
        self.fastener_kind = QtWidgets.QComboBox()
        self.fastener_kind.setObjectName("FW_SeriesFastenerType")
        self.fastener_kind.addItem("Default (from the Hole Start)", None)
        for k in toolbox.SCREWS:
            self.fastener_kind.addItem(toolbox.TYPES[k][1], k)
        fform.addRow("Fastener:", self.fastener_kind)
        self.fastener_top = QtWidgets.QComboBox()
        self.fastener_top.setObjectName("FW_SeriesTopStack")
        self.fastener_top.addItem("None", None)
        for k in toolbox.WASHERS:
            self.fastener_top.addItem(toolbox.TYPES[k][1], k)
        fform.addRow("Top Stack:", self.fastener_top)
        self.fastener_bottom = QtWidgets.QComboBox()
        self.fastener_bottom.setObjectName("FW_SeriesBottomStack")
        for label, stack in (("Washer and nut", ("plain-washer", "hex-nut")), ("Nut", ("hex-nut",)),
                             ("Spring washer and nut", ("spring-washer", "hex-nut")), ("None", ())):
            self.fastener_bottom.addItem(label, stack)
        fform.addRow("Bottom Stack:", self.fastener_bottom)
        self.fastener_auto = QtWidgets.QCheckBox("Auto size to mated geometry")
        self.fastener_auto.setObjectName("FW_SeriesFastenerAuto")
        self.fastener_auto.setChecked(True)
        fform.addRow(self.fastener_auto)
        fl.addLayout(fform)
        for w in (self.fastener_kind, self.fastener_top, self.fastener_bottom, self.fastener_auto):
            _takes_over(w, self.fasteners, True)       # choosing one turns Add fasteners on
        note = QtWidgets.QLabel("A fastener sized from the series goes through every part (a tapped last part takes no nut).")
        note.setWordWrap(True)
        fl.addWidget(note)
        fl.addStretch(1)
        box, lay = asmpm._box("Hole Series", "Hole Series", holespec.ICON)
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.setObjectName("FW_HoleSeriesTabs")
        self.tabs.setDocumentMode(True)
        pos_page = QtWidgets.QWidget()
        pl = QtWidgets.QVBoxLayout(pos_page)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.addWidget(pos_box)
        for title, page in zip(self.TABS, (pos_page, self.first_box, self.middle_box, self.last_box, fbox)):
            wrap = page
            if page is not pos_page:
                wrap = QtWidgets.QWidget()
                wl = QtWidgets.QVBoxLayout(wrap)
                wl.addWidget(page)
                wl.addStretch(1)
            self.tabs.addTab(wrap, title)
            self.tabs.setTabToolTip(self.tabs.count() - 1, title)
        # five tabs in the narrow PM: Qt's scroll arrows would show, the left one greyed. SolidWorks
        # shows every tab, so they share the width (names shortened, the whole name as a tooltip)
        bar = self.tabs.tabBar()
        bar.setUsesScrollButtons(False)
        bar.setElideMode(QtCore.Qt.ElideRight)
        bar.setExpanding(True)
        lay.addWidget(self.tabs)
        self.form = [box]
        if first is not None:
            self._pick(*first)

    def _mode(self, *_a):
        self.existing = self.old_hole.isChecked()

    def _pick(self, root, sub, point):
        if not getattr(self, "existing", False):
            return super()._pick(root, sub, point)
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        shape = ac.element(*ref) if ref else None
        if shape is None or shape.ShapeType != "Face" or "Cylinder" not in shape.Surface.TypeId:
            return self._fail("Use existing hole: click the round face of a hole.")
        axis = V(shape.Surface.Axis)
        axis.normalize()
        if self.normal is not None:
            if axis.dot(self.normal) < 0:
                axis = axis * -1
        elif axis.z < 0 or (abs(axis.z) < 1e-9 and axis.x + axis.y < 0):
            axis = axis * -1
        if self.normal is not None and axis.cross(self.normal).Length > 1e-6:
            return self._fail("All the holes of one Hole Series go the same way: pick a hole parallel to the first.")
        c = V(shape.Surface.Center)
        top = max((v.Point - c).dot(axis) for v in shape.Vertexes) if shape.Vertexes else 0.0
        q = c + axis * top
        self.normal = axis
        self.points.append(q)
        self.list.addItem("hole@%s (%.2f, %.2f, %.2f)" % (ref[0].Label, q.x, q.y, q.z))
        self.error.hide()
        Gui.Selection.clearSelection()

    def values(self):
        import json
        first = self.first_box.spec()
        first.pop("auto", None)
        first["end"] = "Through All"
        first["subs"] = True        # (see _series_comps)
        middle = self.middle_box.spec()
        last = self.last_box.spec()
        keep = ("auto", "standard", "type", "size", "fit")
        return {"Spec": json.dumps(first, sort_keys=True), "Points": self.points, "Normal": self.normal,
                "EndCondition": "Through All", "AutoSelect": False,
                "Tapped": last["kind"] == "Straight Tap",
                "SeriesMiddle": json.dumps({k: middle[k] for k in keep}, sort_keys=True),
                "SeriesLast": json.dumps({k: last[k] for k in keep + ("kind", "end", "depth")}, sort_keys=True),
                "SeriesFasteners": self.fasteners.isChecked(), "Scope": []}

    def accept(self):
        if not self.points:
            self.tabs.setCurrentIndex(0)
            return self._fail("Click a flat face to place a hole (or the round face of an existing hole).")
        add = self.fasteners.isChecked()       # (the PM's widgets go when it closes)
        opts = dict(kind=self.fastener_kind.currentData(), top_stack=self.fastener_top.currentData(),
                    bottom_stack=tuple(self.fastener_bottom.currentData() or ()),
                    auto_length=self.fastener_auto.isChecked())
        out = self._commit(self.values())
        if self.feat is not None:
            try:
                self.feat.Scope = [c.Name for c in series_components(self.feat, self.asm)]
            except Exception as error:
                App.Console.PrintLog("FreeCAD: Hole Series parts: %s\n" % error)
        if add and self.feat is not None:
            add_series_fasteners(self.feat, self.asm, **opts)
        return out


def json_spec(feat):
    import json
    try:
        return json.loads(feat.Spec or "{}")
    except (ValueError, AttributeError):
        return {}


def _tell_fasteners(error):
    from . import designlib
    designlib._tell("Hole Series", "The holes are there, but not all fasteners were put in.\n\n%s" % error)


def add_series_fasteners(feat, asm, kind=None, top_stack=None, bottom_stack=("plain-washer", "hex-nut"),
                         auto_length=True):
    """The Smart Fasteners tab: a fastener in each hole of the series (FreeWorks' Toolbox), its
    type, top stack, bottom stack and Auto size as the tab says."""
    try:
        from . import asmsubcut, toolbox
        comps = list(dict.fromkeys(asmsubcut.top(c) for c in series_components(feat, asm)))
        if comps:
            return toolbox.smart_fasteners(asm, comps, kind=kind, top_stack=top_stack,
                                           bottom_stack=bottom_stack, auto_length=auto_length)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Hole Series fasteners: %s\n" % error)
        _tell_fasteners(error)
    return {}


def hole_series(asm, first=None):
    """SolidWorks' Hole Series PM, its own tabs (not the Hole Wizard's)."""
    from . import asmholepage
    return _show((asmholepage.SeriesPage if asmholepage.enabled() else HoleSeriesPanel)(asm, first=first))


def hole_wizard(asm, first=None, kind="Wizard"):
    """Type tab (FreeWorks' own Hole Specification), then Positions in the assembly."""
    from . import asmholepage, holespec
    if kind == "Wizard" and asmholepage.enabled():
        return asmholepage.show(asm, first)

    class AsmSpecPanel(holespec.HoleSpecPanel):
        def _end_pick(self, sel, sub, ref, shape):
            """extapps106: the vertex or face that Up To Vertex / Up To Surface / Offset From Surface goes up to
            (a vertex or face of a component; its place is kept in the component's own frame)."""
            from . import holeends
            need = holeends.needs(self.spec.get("end"))
            if (self.tabs.currentIndex() != 0 or not need or self.spec.get("end_target") or shape is None
                    or shape.ShapeType != need):
                return False
            comp = ref[0]
            if need == "Vertex":
                point = shape.Point
            else:
                (u0, u1, v0, v1) = shape.ParameterRange
                point = shape.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
            local = comp.Placement.inverse().multVec(point)
            self.spec["end_target"] = "%s:%s" % (comp.Label, ref[1].split(".")[-1])
            self.spec["end_ref"] = "%s|%.6f,%.6f,%.6f" % (comp.Name, local.x, local.y, local.z)
            Gui.Selection.clearSelection()
            self._load()
            return True

        def picked(self):
            if self.done:
                return
            for sel in Gui.Selection.getSelectionEx("", 0):
                for sub, pnt in zip(sel.SubElementNames, sel.PickedPoints):
                    ref = ac.reference(asm, sel.Object, sub) if sub else None
                    shape = ac.element(*ref) if ref else None
                    if self._end_pick(sel, sub, ref, shape):
                        return
                    if shape is not None and shape.ShapeType == "Face" and shape.Surface.TypeId == "Part::GeomPlane":
                        self.first = (sel.Object, sub, V(*pnt))
                        self.face = (ref[0], ref[1].split(".")[-1])
                        self._note_face()
                        if self.tabs.currentIndex() == 1:
                            self._go(*self.face)
                        return

    def positions(obj, sub, spec):
        _show(WizardPositionsPanel(asm, spec, getattr(panel, "first", None), kind=kind))

    panel = AsmSpecPanel(None, None, positions)
    if first is not None:
        panel.first = first
        ref = ac.reference(asm, first[0], first[1])
        if ref is not None:
            panel.face = (ref[0], ref[1].split(".")[-1])
            panel._note_face()
    OPEN[:] = [panel]
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    Gui.Control.showDialog(panel)
    return panel


class WeldPanel(_FeaturePanel):
    """SolidWorks' assembly Weld Bead: Weld From faces, Weld To faces, Bead size."""

    def __init__(self, asm, feat=None):
        from . import asmpm
        self._start(asm, "Weld", feat)
        box, lay = asmpm._box("Weld Path", "Weld Bead", "WELDMENTS_WELD_BEAD")
        lay.addWidget(QtWidgets.QLabel("Weld From:"))
        self.from_list = self._list("FW_AsmWeldFrom")
        lay.addWidget(self.from_list)
        lay.addWidget(QtWidgets.QLabel("Weld To:"))
        self.to_list = self._list("FW_AsmWeldTo")
        lay.addWidget(self.to_list)
        form = QtWidgets.QFormLayout()
        self.size = _spin("FW_AsmWeldSize", 3.0)
        form.addRow("Bead size:", self.size)
        lay.addLayout(form)
        self.length = QtWidgets.QLabel("")
        self.length.setObjectName("FW_AsmWeldLength")
        lay.addWidget(self.length)
        self._error_label(lay)
        self.form = [box]
        self.items = {"from": [], "to": []}
        self.active = "from"
        if feat is not None:
            self.size.setValue(float(getattr(feat.Radius, "Value", feat.Radius)))
            comps = {c.Name: c for c in ac.components(asm)}
            for key, prop, lst in (("from", feat.WeldFrom, self.from_list), ("to", feat.WeldTo, self.to_list)):
                for item in prop:
                    self.items[key].append(item)
                    lst.addItem("Face@%s" % comps.get(item.split("|")[0], feat).Label)
            self.active = "to"
        self._focus()
        self._show_length()
        Gui.Selection.addObserver(self, 0)

    def _list(self, name):
        from . import asmpm
        lst = QtWidgets.QListWidget()
        lst.setObjectName(name)
        lst.setProperty("swpickbox", True)      # a selection box (Weld From / Weld To / edges): its colour strip
        lst.setFixedHeight(asmpm._rows(lst, 2))
        panel = self

        class F(QtCore.QObject):
            def eventFilter(self, w, e):
                if not isinstance(e, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                if e.type() == QtCore.QEvent.MouseButtonPress:
                    panel.active = "from" if w is panel.from_list else "to"
                    panel._focus()
                return False
        lst._fw_filter = F(lst)
        lst.installEventFilter(lst._fw_filter)
        return lst

    def _focus(self):
        from . import asmpm
        self.from_list.setStyleSheet(asmpm.PICK_STYLE if self.active == "from" else "")
        self.to_list.setStyleSheet(asmpm.PICK_STYLE if self.active == "to" else "")

    def _show_length(self):
        class F:
            pass
        f = F()
        f.WeldFrom, f.WeldTo = self.items["from"], self.items["to"]
        try:
            n = sum(e.Length for e in weld_path(f, self.asm))
        except Exception:
            n = 0.0
        self.length.setText("Weld length: %.2fmm" % n if n else "")

    def _pick(self, root, sub, point):
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        shape = ac.element(*ref) if ref else None
        if shape is None or shape.ShapeType != "Face":
            return
        comp = ref[0]
        p = comp.Placement.inverse().multVec(shape.CenterOfMass if point is None else point)
        item = "%s|%.9g,%.9g,%.9g" % (comp.Name, p.x, p.y, p.z)
        self.items[self.active].append(item)
        (self.from_list if self.active == "from" else self.to_list).addItem(
            "%s@%s" % (ref[1].split(".")[-1], comp.Label))
        if self.active == "from" and not self.items["to"]:
            self.active = "to"          # SolidWorks goes on to Weld To
            self._focus()
        self._show_length()
        self.error.hide()
        Gui.Selection.clearSelection()

    def accept(self):
        if not self.items["from"] or not self.items["to"]:
            return self._fail("Pick the Weld From and the Weld To faces.")
        return self._commit({"WeldFrom": list(self.items["from"]), "WeldTo": list(self.items["to"]),
                             "Radius": self.size.value()})


class BeltPanel(_FeaturePanel):
    """SolidWorks' Belt/Chain: Belt Members (the pulleys' round faces in order), Properties: Use belt
    thickness, Engage belt, Create belt part, and the belt length."""

    def __init__(self, asm, feat=None):
        from . import asmpm
        self._start(asm, "Belt", feat)
        box, lay = asmpm._box("Belt Members", "Belt/Chain", "ASSEMBLIES_BELT_CHAIN")
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("FW_AsmBeltMembers")
        self.list.setStyleSheet(asmpm.PICK_STYLE)
        self.list.setFixedHeight(asmpm._rows(self.list, 4))
        lay.addWidget(self.list)
        row = QtWidgets.QHBoxLayout()
        self.up = QtWidgets.QPushButton("Up")
        self.up.setObjectName("FW_AsmBeltUp")
        self.down = QtWidgets.QPushButton("Down")
        self.down.setObjectName("FW_AsmBeltDown")
        row.addWidget(self.up)
        row.addWidget(self.down)
        lay.addLayout(row)
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        # SolidWorks' Flip belt side: the picked member's belt goes round its other side
        self.flip_side = QtWidgets.QPushButton("Flip belt side")
        self.flip_side.setObjectName("FW_AsmBeltFlipSide")
        self.flip_side.clicked.connect(self._flip_side)
        lay.addWidget(self.flip_side, 0, QtCore.Qt.AlignLeft)
        self.flipped = set()
        pbox, play = asmpm._box("Properties")
        self.length = QtWidgets.QLabel("")
        self.length.setObjectName("FW_AsmBeltLength")
        play.addWidget(self.length)
        # SolidWorks' Driving: the typed belt length sets how far apart the pulleys go
        self.driving = QtWidgets.QCheckBox("Driving")
        self.driving.setObjectName("FW_AsmBeltDriving")
        play.addWidget(self.driving)
        dform = QtWidgets.QFormLayout()
        self.drive_length = _spin("FW_AsmBeltDriveLength", 100.0)
        self.drive_length.setRange(0.01, 1.0e7)
        dform.addRow("Belt length:", self.drive_length)
        play.addLayout(dform)
        self.use = QtWidgets.QCheckBox("Use belt thickness")
        self.use.setObjectName("FW_AsmBeltUseThickness")
        play.addWidget(self.use)
        form = QtWidgets.QFormLayout()
        self.thick = _spin("FW_AsmBeltThickness", 1.0)
        form.addRow("Belt thickness:", self.thick)
        play.addLayout(form)
        self.engage = QtWidgets.QCheckBox("Engage belt")
        self.engage.setObjectName("FW_AsmBeltEngage")
        self.engage.setChecked(True)
        play.addWidget(self.engage)
        self.part = QtWidgets.QCheckBox("Create belt part")
        self.part.setObjectName("FW_AsmBeltPart")
        play.addWidget(self.part)
        self._error_label(lay)
        self.form = [box, pbox]
        self.items = []
        if feat is not None:
            self.use.setChecked(feat.UseThickness)
            self.thick.setValue(float(getattr(feat.Thickness, "Value", feat.Thickness)) or 1.0)
            self.engage.setChecked(feat.Engage)
            self.part.setChecked(feat.BeltPart)
            self.flipped = set(getattr(feat, "FlipSides", []) or [])
            self.driving.setChecked(bool(getattr(feat, "Driving", False)))
            bl = getattr(feat, "BeltLength", 0)
            bl = float(getattr(bl, "Value", bl) or 0)
            if bl > 0:
                self.drive_length.setValue(bl)
            for item in feat.Members:
                ref = _face_ref(asm, item)
                self.items.append(item)
                self.list.addItem("%s@%s" % (ref[1], ref[0].Label) if ref else item)
        _takes_over(self.thick, self.use, True)          # typing a thickness turns Use belt thickness on
        _takes_over(self.drive_length, self.driving, True)      # typing a length turns Driving on
        self.use.toggled.connect(lambda on: self._show_length())
        self.thick.valueChanged.connect(lambda *_: self._show_length())
        self._show_length()
        Gui.Selection.addObserver(self, 0)

    def _move(self, step):
        i = self.list.currentRow()
        j = i + step
        if i < 0 or j < 0 or j >= len(self.items):
            return
        self.items[i], self.items[j] = self.items[j], self.items[i]
        a, b = self.list.item(i).text(), self.list.item(j).text()
        self.list.item(i).setText(b)
        self.list.item(j).setText(a)
        self.list.setCurrentRow(j)
        self._show_length()

    def _flip_side(self):
        i = self.list.currentRow()
        if i < 0 or i >= len(self.items):
            i = len(self.items) - 1         # none picked in the list: the last member (SolidWorks: the one picked)
        if i < 0:
            return
        item = self.items[i]
        self.flipped.symmetric_difference_update({item})
        text = self.list.item(i).text().replace(" (inside)", "")
        self.list.item(i).setText(text + (" (inside)" if item in self.flipped else ""))
        self._show_length()

    def _flips(self):
        return flips_of([i for i in self.items if _face_ref(self.asm, i) is not None], self.flipped)

    def _show_length(self):
        members = pulleys(self.asm, self.items)
        off = self.thick.value() / 2.0 if self.use.isChecked() else 0.0
        w = belt_wire(members, off, self._flips())
        self.length.setText("Belt length: %.2fmm" % w.Length if w is not None else "Belt length:")
        if w is not None and hasattr(self, "driving") and not self.driving.isChecked():
            self.drive_length.blockSignals(True)
            self.drive_length.setValue(w.Length)     # Driving's box starts at the belt as it is
            self.drive_length.blockSignals(False)

    def _pick(self, root, sub, point):
        if root is None or not sub:
            return
        ref = ac.reference(self.asm, root, sub)
        shape = ac.element(*ref) if ref else None
        g = ac.geometry(shape)
        if shape is None or shape.ShapeType not in ("Face", "Edge") or g is None or g[0] != "axis":
            return
        comp = ref[0]
        if shape.ShapeType == "Edge":       # a round edge: its face
            whole = global_shape(comp)
            face = next((f for f in whole.Faces if f.Surface.TypeId == "Part::GeomCylinder"
                         and any(e.isSame(shape) for e in f.Edges)), None)
            if face is None:
                return
            shape = face
        p = comp.Placement.inverse().multVec(shape.CenterOfMass if point is None else point)
        if shape.ShapeType == "Face":
            # a point ON the face (picked in the tree there is no point: a cylinder's centre of
            # mass is on its axis, not on the face, and the member was lost)
            import Part
            near = shape.distToShape(Part.Vertex(shape.CenterOfMass if point is None else point))[1][0][0]
            p = comp.Placement.inverse().multVec(near)
        item = "%s|%.9g,%.9g,%.9g" % (comp.Name, p.x, p.y, p.z)
        if any(i.split("|")[0] == comp.Name for i in self.items):
            return
        self.items.append(item)
        self.list.addItem("%s@%s" % (ref[1].split(".")[-1], comp.Label))
        self._show_length()
        self.error.hide()
        Gui.Selection.clearSelection()

    def accept(self):
        if len(pulleys(self.asm, self.items)) < 2:
            return self._fail("Pick the round faces of two or more pulleys.")
        if belt_wire(pulleys(self.asm, self.items), 0.0, self._flips()) is None:
            return self._fail("The pulleys overlap: the belt cannot go round them.")
        if self.driving.isChecked():
            off = self.thick.value() / 2.0 if self.use.isChecked() else 0.0
            if not drive_length(self.asm, self.items, self._flips(), off, self.drive_length.value()):
                return self._fail("The belt cannot be %.2fmm: the pulleys would overlap or no pulley is free to move."
                                  % self.drive_length.value())
            self.doc.recompute()
        ok = self._commit({"Members": list(self.items), "UseThickness": self.use.isChecked(),
                           "Driving": self.driving.isChecked(), "BeltLength": self.drive_length.value(),
                           "Thickness": self.thick.value(), "Engage": self.engage.isChecked(),
                           "BeltPart": self.part.isChecked(),
                           "FlipSides": [i for i in self.items if i in self.flipped]})
        if self.feat is not None:
            self.doc.openTransaction("Engage belt")
            try:
                engage(self.feat)
            except BaseException:
                try:
                    self.doc.abortTransaction()
                except Exception:
                    pass
                raise
            self.doc.commitTransaction()
            self.doc.recompute()
            _refresh()
        return ok


def _spin(name, value):
    box = QtWidgets.QDoubleSpinBox()
    box.setObjectName(name)
    box.setRange(0.001, 1.0e6)
    box.setDecimals(2)
    box.setSuffix("mm")
    box.setValue(value)
    return box


def _refresh():
    try:
        from . import asmtools
        asmtools._refresh()
    except Exception as _fw_err:
        _fw_log("asmfeature.py:3379", _fw_err)


OPEN = []


def _show(panel):
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    OPEN[:] = [panel]
    Gui.Control.showDialog(panel)
    return panel


def edit(feat):
    asm = ac.assembly_of(feat.Document)
    if asm is None:
        return None
    kind = getattr(feat, FEATURE_PROP)
    if kind == "Hole":
        return _show(HolePanel(asm, feat=feat))
    if kind in EDGE_KINDS:
        return _show(EdgePanel(asm, kind, feat=feat))
    if kind == "Sweep":
        return _show(SweepPanel(asm, feat=feat))
    if kind == "Weld":
        return _show(WeldPanel(asm, feat=feat))
    if kind == "Belt":
        return _show(BeltPanel(asm, feat=feat))
    if kind == "Series":
        from . import asmholepage
        return _show((asmholepage.SeriesPage if asmholepage.enabled() else HoleSeriesPanel)(asm, feat=feat))
    if kind == "Wizard":
        import json
        from . import asmholepage
        if asmholepage.enabled():
            return asmholepage.show(asm, feat=feat)
        return _show(WizardPositionsPanel(asm, json.loads(feat.Spec or "{}"), feat=feat))
    return _show(CutPanel(asm, kind, feat=feat))


def _picked_sketch():
    for sel in Gui.Selection.getSelectionEx("", 0):
        if sel.Object.isDerivedFrom("Sketcher::SketchObject"):
            return sel.Object
        for sub in sel.SubElementNames:
            try:
                path = sel.Object.getSubObjectList(sub)
            except Exception as _fw_err:
                _fw_log("asmfeature.py:3438", _fw_err)
                continue
            sk = next((o for o in reversed(path) if o.isDerivedFrom("Sketcher::SketchObject")), None)
            if sk is not None:
                return sk
    return None


def _from_sketch(command, asm):
    """A feature started while a sketch is open: the sketch closes first and the feature starts with it, as in
    SOLIDWORKS. True: a sketch was open, and the command runs again once the sketch's panel is gone."""
    from . import featureflow
    sketch = featureflow.editing_sketch()
    if sketch is None:
        return False
    doc = asm.Document
    # an empty new sketch goes when it closes; the other features have no use for a sketch picked first
    use = isinstance(command, _CutCommand) and sketch in asm.Group and not featureflow._is_empty(sketch)
    name = next(n for n, kind in COMMANDS if kind is type(command))
    Gui.runCommand("Sketcher_LeaveSketch", 0)
    if featureflow.editing_sketch() is not None:
        return True                 # it did not close: everything stays as it is
    Gui.Selection.clearSelection()
    if use:
        Gui.Selection.addSelection(doc.Name, sketch.Name)

    def go(tries=80):
        if App.ActiveDocument is not doc or featureflow.editing_sketch() is not None:
            return
        if Gui.Control.activeDialog():
            if tries:
                QtCore.QTimer.singleShot(25, lambda: go(tries - 1))
            return
        Gui.runCommand(name, 0)
    QtCore.QTimer.singleShot(0, go)
    return True


class _CutCommand:
    KIND = "Extrude"
    RES = {}

    def GetResources(self):
        return dict(self.RES)

    def Activated(self):
        from . import asmtools, asmui
        asm = asmtools._assembly()
        if asm is None or _from_sketch(self, asm):
            return
        sketch = _picked_sketch()
        asmui.activate(asm)
        _show(CutPanel(asm, self.KIND, sketch))

    def IsActive(self):
        return App.ActiveDocument is not None and ac.assembly_of(App.ActiveDocument) is not None


class ExtrudedCutCommand(_CutCommand):
    KIND = "Extrude"
    RES = {"MenuText": "Extruded Cut", "Pixmap": "PartDesign_Pocket",
           "ToolTip": "Cuts the components with an extruded sketch, in the assembly only."}


class RevolvedCutCommand(_CutCommand):
    KIND = "Revolve"
    RES = {"MenuText": "Revolved Cut", "Pixmap": "PartDesign_Groove",
           "ToolTip": "Cuts the components by revolving a sketch about its centerline, in the assembly only."}


class _PanelCommand:
    KIND = "Hole"
    RES = {}

    def GetResources(self):
        return dict(self.RES)

    def Activated(self):
        from . import asmtools, asmui
        asm = asmtools._assembly()
        if asm is None or _from_sketch(self, asm):
            return
        picks = [(s.Object, sub, V(*p) if p else None) for s in Gui.Selection.getSelectionEx("", 0)
                 for sub, p in zip(s.SubElementNames, list(s.PickedPoints) + [None] * len(s.SubElementNames))]
        asmui.activate(asm)
        panel = HolePanel(asm) if self.KIND == "Hole" else SweepPanel(asm) if self.KIND == "Sweep" \
            else WeldPanel(asm) if self.KIND == "Weld" else BeltPanel(asm) if self.KIND == "Belt" \
            else EdgePanel(asm, self.KIND)
        _show(panel)
        for obj, sub, p in picks:       # pick first, tool second
            panel._pick(obj, sub, p)

    def IsActive(self):
        return App.ActiveDocument is not None and ac.assembly_of(App.ActiveDocument) is not None


class HoleWizardCommand:
    def GetResources(self):
        return {"MenuText": "Hole Wizard", "Pixmap": "PartDesign_Hole",
                "ToolTip": "Holes from the Hole Wizard's types and sizes, through the components, in the assembly only."}

    def Activated(self):
        from . import asmtools, asmui
        asm = asmtools._assembly()
        if asm is None or _from_sketch(self, asm):
            return
        first = None
        for sel in Gui.Selection.getSelectionEx("", 0):
            for sub, p in zip(sel.SubElementNames, sel.PickedPoints):
                first = (sel.Object, sub, V(*p))
        asmui.activate(asm)
        hole_wizard(asm, first)

    def IsActive(self):
        return App.ActiveDocument is not None and ac.assembly_of(App.ActiveDocument) is not None


class HoleSeriesCommand(HoleWizardCommand):
    def GetResources(self):
        return {"MenuText": "Hole Series", "Pixmap": "PartDesign_Hole",
                "ToolTip": "One hole through a stack of parts: the head in the first, clearance in the middle, "
                           "tapped in the last."}

    def Activated(self):
        from . import asmtools, asmui
        asm = asmtools._assembly()
        if asm is None or _from_sketch(self, asm):
            return
        first = None
        for sel in Gui.Selection.getSelectionEx("", 0):
            for sub, p in zip(sel.SubElementNames, sel.PickedPoints):
                first = (sel.Object, sub, V(*p))
        asmui.activate(asm)
        hole_series(asm, first)


class SimpleHoleCommand(_PanelCommand):
    KIND = "Hole"
    RES = {"MenuText": "Simple Hole", "Pixmap": "PartDesign_Hole",
           "ToolTip": "A round hole through the components from a picked flat face, in the assembly only."}


class SweptCutCommand(_PanelCommand):
    KIND = "Sweep"
    RES = {"MenuText": "Swept Cut", "Pixmap": "PartDesign_SubtractivePipe",
           "ToolTip": "Cuts the components with a profile swept along a path, in the assembly only."}


class WeldBeadCommand(_PanelCommand):
    KIND = "Weld"
    RES = {"MenuText": "Weld Bead", "Pixmap": "Part_Sweep",
           "ToolTip": "A weld bead where the Weld From faces meet the Weld To faces."}


class BeltChainCommand(_PanelCommand):
    KIND = "Belt"
    RES = {"MenuText": "Belt/Chain", "Pixmap": "Assembly_CreateJointGears",
           "ToolTip": "A belt or chain round the pulleys picked; Engage belt makes them turn together."}


class FilletCommand(_PanelCommand):
    KIND = "Fillet"
    RES = {"MenuText": "Fillet", "Pixmap": "PartDesign_Fillet",
           "ToolTip": "Rounds edges of components, in the assembly only."}


class ChamferCommand(_PanelCommand):
    KIND = "Chamfer"
    RES = {"MenuText": "Chamfer", "Pixmap": "PartDesign_Chamfer",
           "ToolTip": "Bevels edges of components, in the assembly only."}


COMMANDS = (("SWStyle_AsmHoleSeries", HoleSeriesCommand), ("SWStyle_AsmHoleWizard", HoleWizardCommand), ("SWStyle_AsmSimpleHole", SimpleHoleCommand), ("SWStyle_AsmExtrudedCut", ExtrudedCutCommand),
            ("SWStyle_AsmRevolvedCut", RevolvedCutCommand), ("SWStyle_AsmSweptCut", SweptCutCommand),
            ("SWStyle_AsmFillet", FilletCommand),
            ("SWStyle_AsmChamfer", ChamferCommand), ("SWStyle_AsmWeldBead", WeldBeadCommand),
            ("SWStyle_AsmBeltChain", BeltChainCommand))
CATALOG = (("AsmHoleSeries", "Hole Series", "SWStyle_AsmHoleSeries", "FEATURES_HOLE_SERIES",
            "One hole through a stack of parts: the head in the first, clearance in the middle, tapped in the last."),
           ("AsmHoleWizard", "Hole Wizard", "SWStyle_AsmHoleWizard", "FEATURES_HOLE_WIZARD",
            "Holes from the Hole Wizard's types and sizes, through the components, in the assembly only."),
           ("AsmSimpleHole", "Simple Hole", "SWStyle_AsmSimpleHole", "FW_SimpleHole",
            "A round hole through the components from a picked flat face, in the assembly only."),
           ("AsmExtrudedCut", "Extruded Cut", "SWStyle_AsmExtrudedCut", "FEATURES_EXTRUDE_CUT",
            "Cuts the components with an extruded sketch, in the assembly only."),
           ("AsmRevolvedCut", "Revolved Cut", "SWStyle_AsmRevolvedCut", "FEATURES_REVOLVED_CUT",
            "Cuts the components by revolving a sketch about its centerline, in the assembly only."),
           ("AsmSweptCut", "Swept Cut", "SWStyle_AsmSweptCut", "FEATURES_SWEPT_CUT",
            "Cuts the components with a profile swept along a path, in the assembly only."),
           ("AsmFillet", "Fillet", "SWStyle_AsmFillet", "FEATURES_FILLET", "Rounds edges of components, in the assembly only."),
           ("AsmChamfer", "Chamfer", "SWStyle_AsmChamfer", "FEATURES_CHAMFER", "Bevels edges of components, in the assembly only."),
           ("AsmWeldBead", "Weld Bead", "SWStyle_AsmWeldBead", "WELDMENTS_WELD_BEAD",
            "A weld bead where the Weld From faces meet the Weld To faces."),
           ("AsmBeltChain", "Belt/Chain", "SWStyle_AsmBeltChain", "ASSEMBLIES_BELT_CHAIN",
            "A belt or chain round the pulleys picked; Engage belt makes them turn together."))


try:    # before any mate exists: FreeCAD keeps a proxy's methods as they were when it was made
    _hush()
except Exception as _fw_err:
    _fw_log("asmfeature.py:3593", _fw_err)


try:    # Insert > Assembly Feature > Linear / Circular Pattern, Mirror, Table / Sketch Driven Pattern
    from . import asmfpattern as _fpattern
    _fpattern.install()
    COMMANDS = COMMANDS + _fpattern.COMMANDS
    CATALOG = CATALOG + _fpattern.CATALOG
except Exception as _error:
    App.Console.PrintWarning("FreeCAD: assembly feature patterns: %s\n" % _error)


try:    # Weld Bead: the part Weld Bead PM's controls (paths, intermittent, other side, symbol, smart selection)
    from . import asmweld as _weld
    _weld.install()
except Exception as _error:
    App.Console.PrintWarning("FreeCAD: assembly weld bead: %s\n" % _error)
