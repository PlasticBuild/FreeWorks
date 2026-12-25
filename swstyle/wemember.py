# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Weldment and Structural Member (Weldments tab), on the FrameForge add-on.

Structural Member: pick a profile (Standard, Type, Size) and sketch segments; each segment gets a
member. Segments are in groups; a group's connected segments get the corner treatment (End Miter,
End Butt1, End Butt2). Per group: Mirror profile (horizontal or vertical axis), Rotation angle and
Locate Profile (where the path pierces the profile). The feature is Structural Member1 in the
tree; its members are FrameForge profiles (trimmed with FrameForge's trimmed profiles at the
corners), named Structural Member1[1], [2]... as SolidWorks names the bodies.

The first Structural Member adds the Weldment feature, as SolidWorks does; Weldment on the tab
adds it on its own.

Profiles come from FrameForge's tables: the "iso" standard groups its EN sections under
SolidWorks' type names (angle iron, c channel, pipe, rectangular tube, sb beam, s section, square
tube, and the bars); aluminium extrusion and wood are FrameForge's other tables. Your own profiles come
from the Weldment Profiles folder, as in SolidWorks: Standard and Type are its folders, each Size a part
whose sketch is the profile. The path runs through the sketch's origin, or through the point Pierce Point
predefined for the pierce point picked (else that spot of the profile's box).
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

import json
import math
import os

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import naming, paths, weplace, werebuild
from . import pmboxes

COMMAND = "SWStyle_WEStructuralMember"
WELDMENT_COMMAND = "SWStyle_WEWeldment"
TITLE = "Structural Member"
LABEL = "Structural Member"
PARAMS = paths.PARAM_PATH + "/Weldments"
CORNERS = ("End Miter", "End Butt1", "End Butt2")
BUTT_CUTS = ("Simple cut", "Coped cut")      # how a butting member's end meets the member it ends on


def _coped(group):
    """True when the group's butting ends are coped (fitted to the other member's shape), not cut flat.
    A group saved before the choice existed keeps its flat cut."""
    return group.get("cut", "Simple cut") == "Coped cut"


def _protrude(group):
    """Allow protrusion: at an End Butt corner the through member runs on past the path's end to cover the
    butting member (on, the default); off, it stops at the end of its path segment."""
    return bool(group.get("protrude", True))
NOT_YET = "Not available: FrameForge has no equivalent yet"
MESSAGE = "Select a profile type and size for the Structural Member."        # SolidWorks 2024's words
MESSAGE_PATH = "Select sketch segments for defining path. You can rotate the profile by a specified angle."
# SolidWorks' iso types -> FrameForge metal families
ISO_TYPES = (("angle iron", ("Equal Leg Angles", "Unequal Leg Angles")),
             ("c channel", ("UPN", "UPE")),
             ("pipe", ("Pipe",)),
             ("rectangular tube", ("Rectangular Hollow",)),
             ("sb beam", ("IPE", "HEA", "HEB", "HEM")),
             ("s section", ("IPN",)),
             ("square tube", ("Square Hollow",)),
             ("flat bar", ("Flat Sections",)),
             ("square bar", ("Square",)),
             ("round bar", ("Round Bar",)))
DEFAULT = ("ansi inch", "square tube", "2 x 2 x 0.25")        # extapps117: the Structural Member PM opens on these in SolidWorks 2024
GROUP = "Structural Member"
TOL = 1e-6
# FrameForge's table materials as FreeCAD library materials (Transfer material from profile)
PROFILE_MATERIALS = {"Metal": "Steel", "Aluminium extrusion": "Aluminum-Generic", "Aluminium": "Aluminum-Generic",
                     "Wood": "SoftWood", "Aluminium_extrusion": "Aluminum-Generic", "Ansi_inch": "Steel"}
NO_MATERIAL = "Material <not specified>"


def _weicon(name):
    from . import weprofile
    return weprofile.icon(name)



_tables = {}
_legacy = {}      # profiles no longer listed that older members use: {(standard, type): rows}
CUSTOM = "Custom"           # a row's material for a profile from the Weldment Profiles folder (family: its file)
PROFILES_FOLDER = "Weldment Profiles"
# Pierce Point names of the anchors (x: left, centre, right; y: bottom, centre, top)
PIERCE_NAMES = {(1, 1): "Center", (1, 2): "Top Center", (1, 0): "Bottom Center", (0, 2): "Top Left",
                (2, 2): "Top Right", (0, 1): "Center Left", (2, 1): "Center Right", (0, 0): "Bottom Left",
                (2, 0): "Bottom Right"}
PIERCE_PROPERTY = "PiercePoints"


def profiles_folder():
    folder = App.ParamGet(PARAMS).GetString("WeldmentProfiles", "")
    return folder or os.path.join(App.getUserAppDataDir(), "FreeWorks", PROFILES_FOLDER)


def _folder_profiles():
    """{standard: {type: [rows]}} of the Weldment Profiles folder."""
    out = {}
    root = profiles_folder()
    try:
        standards = sorted(os.listdir(root))
    except OSError as _fw_err:
        _fw_log("wemember.py:102", _fw_err)
        return out
    for std in standards:
        sdir = os.path.join(root, std)
        if not os.path.isdir(sdir):
            continue
        for kind in sorted(os.listdir(sdir)):
            kdir = os.path.join(sdir, kind)
            if not os.path.isdir(kdir):
                continue
            rows = [(os.path.splitext(f)[0], CUSTOM, os.path.join(kdir, f), os.path.splitext(f)[0])
                    for f in sorted(os.listdir(kdir)) if f.lower().endswith(".fcstd")]
            if rows:
                out.setdefault(std, {})[kind] = rows
    return out


FAVORITES = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Weldments"


def favorites():
    """The profile favorites: [(standard, type, size)], as SolidWorks' Favorites in the Profile box."""
    try:
        return [tuple(x) for x in json.loads(App.ParamGet(FAVORITES).GetString("ProfileFavorites", "[]"))]
    except Exception:
        return []


def set_favorites(rows):
    App.ParamGet(FAVORITES).SetString("ProfileFavorites", json.dumps([list(r) for r in rows]))


def favorite_name(row):
    return "%s / %s / %s" % row


def favorites_row(panel, form, label=True):
    """Favorites (a list of profiles) with Add Favorite and Remove Favorite, under Standard/Type/Size.
    Picking one sets the three boxes; panel needs standard, kind, size, busy, _fill_types and _changed."""
    combo = QtWidgets.QComboBox()
    combo.setObjectName("SWWEFavorites")
    combo.setToolTip("Favorites: profiles you use often")
    add = QtWidgets.QPushButton("Add Favorite")
    add.setObjectName("SWWEFavoriteAdd")
    add.setToolTip("Adds the Standard, Type and Size above to the favorites")
    remove = QtWidgets.QPushButton("Remove Favorite")
    remove.setObjectName("SWWEFavoriteRemove")
    row = QtWidgets.QHBoxLayout()
    row.addWidget(add)
    row.addWidget(remove)

    def fill(select=None):
        combo.blockSignals(True)
        combo.clear()
        combo.addItem("")
        for r in favorites():
            combo.addItem(favorite_name(r), list(r))
        combo.setCurrentIndex(max(0, combo.findText(select)) if select else 0)
        combo.blockSignals(False)
        remove.setVisible(combo.currentIndex() > 0)    # shown once a favorite is picked: never greyed

    def picked(k):
        remove.setVisible(k > 0)
        data = combo.itemData(k)
        if not data:
            return
        std, kind, size = data
        if std not in catalog() or kind not in catalog()[std]:
            return
        panel.busy = True
        try:
            panel.standard.setCurrentText(std)
            panel._fill_types(kind, size)
        finally:
            panel.busy = False
        panel._changed()

    def do_add():
        r = (panel.standard.currentText(), panel.kind.currentText(), panel.size.currentText())
        if not all(r):
            return
        rows = favorites()
        if r not in rows:
            rows.append(r)
            set_favorites(rows)
        fill(favorite_name(r))

    def do_remove():
        data = combo.itemData(combo.currentIndex())
        if data:
            set_favorites([r for r in favorites() if list(r) != list(data)])
        fill()

    combo.currentIndexChanged.connect(picked)
    add.clicked.connect(do_add)
    remove.clicked.connect(do_remove)
    fill()
    if label:
        form.addRow("Favorites:", combo)
    else:
        form.addRow(QtWidgets.QLabel("Favorites:"))
        form.addRow(combo)
    form.addRow(row)
    panel.favorites = combo
    return combo


def catalog():
    """{standard: {type: [(size label, material, family, size)]}} from FrameForge's tables and the Weldment
    Profiles folder."""
    out = {std: dict(kinds) for std, kinds in _frameforge_catalog().items()}
    for std, kinds in _folder_profiles().items():
        out.setdefault(std, {}).update(kinds)
    return out


def _spaced(label):
    """SolidWorks' size text: numbers separated by " x " (20 x 20 x 3), as the stock library lists them."""
    import re
    return re.sub(r"(?<=[\d.])\s*x\s*(?=[\d.])", " x ", label)


def _plain(label):
    """A size label reduced to its numbers and words, so an older label (20x2.0, C3 x 4.1, 12 in sch 40) finds its row."""
    import re
    toks = re.findall(r"\d+(?:\.\d+)?|[a-z]+", str(label).lower())
    return tuple(("%g" % float(t)) if t[0].isdigit() else t for t in toks if t not in ("in", "c", "s", "w"))


def _iso_label(fam, key, dims):
    """The size text of an iso row: tubes W x H x T and pipes OD x wall as SolidWorks lists them, the rest spaced."""
    try:
        if fam == "Square Hollow":
            return "%g x %g x %g" % (dims["Width"], dims["Height"], dims["Thickness"])
        if fam == "Pipe" and dims.get("Height"):
            wall = dims["Thickness"]
            return "%g x %s" % (dims["Height"], ("%.1f" % wall) if float(wall).is_integer() else ("%g" % wall))
    except Exception as _fw_err:
        _fw_log("wemember.py:iso_label", _fw_err)
    return _spaced(key)


def _ansi_label(kind, key):
    """ansi inch sizes as SolidWorks lists them: c channel and s section by depth x weight (3 x 5), pipes 1.0 sch 40."""
    import re
    if kind in ("c channel", "s section"):
        return re.sub(r"^[A-Za-z]+(?=\d)", "", key)
    if kind == "pipe":
        m = re.match(r"^([\d.]+) in (sch \d+)$", key)
        if m:
            nominal = float(m.group(1))
            return "%s %s" % (("%.1f" % nominal) if nominal.is_integer() else ("%g" % nominal), m.group(2))
    return key


def _frameforge_catalog():
    """The standard profiles: FreeWorks' own tables (profiledata), plus FrameForge's extra tables when it
    is installed (FreeWorks does not need it)."""
    if _tables:
        return _tables
    from . import weprofile
    data = weprofile.tables()
    metal = data.pop("metal", {})
    iso = {}
    for sw_type, families in ISO_TYPES:
        families = [fam for fam in families if fam in metal]
        rows = []
        for fam in families:
            for size in metal[fam]["sizes"]:
                label = _iso_label(fam, size, metal[fam]["sizes"][size])      # extapps117
                if len(families) > 1 and sw_type != "angle iron":        # equal and unequal angles never share a size text
                    label = "%s %s" % (fam, label)
                rows.append((label, "Metal", fam, size))
        if rows:
            iso[sw_type] = rows
    _tables["iso"] = iso
    for material, families in data.items():
        std = material.replace("_", " ")
        _tables[std] = {
            fam.lower(): [(_ansi_label(fam.lower(), size) if std == "ansi inch" else size, material.capitalize(), fam, size)
                          for size in spec["sizes"]]
            for fam, spec in families.items()
            if not (std == "ansi inch" and fam.lower() == "sb beam")}      # extapps117: SolidWorks' ansi inch has no sb beam
        if std == "ansi inch" and "sb beam" in {f.lower() for f in families}:
            fam = next(f for f in families if f.lower() == "sb beam")      # not listed, but a member made with one still builds
            _legacy[(std, "sb beam")] = [(size, material.capitalize(), fam, size) for size in families[fam]["sizes"]]
    return _tables


_custom = {}


def custom_profile(path):
    """(the profile face in its sketch's own coordinates, {pierce point name: (x, y)}) of a profile part:
    its sketch with predefined pierce points, else its first closed sketch."""
    try:
        stamp = os.path.getmtime(path)
    except OSError:
        raise ValueError("The profile %s is gone." % path)
    hit = _custom.get(path)
    if hit is not None and hit[0] == stamp:
        return hit[1], dict(hit[2])
    active = App.ActiveDocument
    doc = App.openDocument(path, hidden=True)
    try:
        sketches = [o for o in doc.Objects if o.TypeId == "Sketcher::SketchObject"]
        sketches.sort(key=lambda o: PIERCE_PROPERTY not in o.PropertiesList)
        face, points = None, {}
        for sk in sketches:
            wires = [w for w in sk.Shape.Wires if w.isClosed()]
            if not wires:
                continue
            local = sk.Placement.inverse()
            wires = [w.copy() for w in wires]
            for w in wires:
                w.transformShape(local.toMatrix())
            wires.sort(key=lambda w: -w.BoundBox.DiagonalLength)
            face = Part.Face(wires[0])
            for w in wires[1:]:
                face = face.cut(Part.Face(w)) if face.BoundBox.isInside(w.BoundBox) else face.fuse(Part.Face(w))
            if face.ShapeType != "Face":
                face = face.Faces[0] if len(face.Faces) == 1 else Part.Face(wires[0])
            try:
                points = {k: tuple(v) for k, v in json.loads(getattr(sk, PIERCE_PROPERTY, "") or "{}").items()}
            except Exception:
                points = {}
            break
        if face is None:
            raise ValueError("The profile %s has no closed sketch." % os.path.basename(path))
    finally:
        App.closeDocument(doc.Name)
        if active is not None and active.Name in App.listDocuments():
            App.setActiveDocument(active.Name)
    _custom[path] = (stamp, face, points)
    return face, dict(points)


def pierce_point(face, points, anchor):
    """Where the path runs through a custom profile: the predefined point of that name, else the sketch's
    origin for Center, else that spot of the profile's box."""
    ax, ay = anchor
    name = PIERCE_NAMES.get((ax, ay), "Center")
    if name in points:
        return App.Vector(points[name][0], points[name][1], 0)
    if (ax, ay) == (1, 1):
        return App.Vector()
    b = face.BoundBox
    return App.Vector(b.XMin + b.XLength * ax / 2, b.YMin + b.YLength * ay / 2, 0)


def _spec(material, family, size):
    if material == CUSTOM:
        face, _points = custom_profile(family)
        b = face.BoundBox
        return {"Width": b.XLength, "Height": b.YLength}, False
    from . import weprofile
    table = weprofile.tables()[material.lower().replace(" ", "_")][family]
    return table["sizes"][size], table.get("fillet", False)


# iso sizes whose text was wrong in older versions: a member saved with one finds the size it was meant to be
RENAMED = {("80", "x", "90", "x", "3"): ("90", "x", "90", "x", "3"), ("92", "x", "8"): ("90", "x", "8"),
           ("250", "x", "150", "x", "15"): ("200", "x", "150", "x", "15")}


def find_size(standard, kind, label):
    rows = catalog().get(standard, {}).get(kind, []) or _legacy.get((standard, kind), [])
    for row in rows:
        if row[0] == label:
            return row
    for row in rows:        # extapps117: a member made with an older size text (20x2.0, C3 x 4.1) finds its row
        if row[3] == label or _plain(row[3]) == _plain(label):
            return row
    new = RENAMED.get(_plain(label)) if standard == "iso" else None
    return next((row for row in rows if new and _plain(row[0]) == new), None)


# ---------------------------------------------------------------- geometry
def _ends(sketch, edge):
    """The ends of a path segment, in the document's coordinates."""
    e = weplace.shape_of(sketch, edge)
    return e.Vertexes[0].Point, e.Vertexes[-1].Point


def _there(sketch, edge):
    try:
        return sketch.Shape.getElement(edge) is not None
    except Exception:
        return False            # the line was deleted from the sketch


def corners(segments, tol=1e-6):
    """Connected pairs (i, j, end_i, end_j, point): end 0 = the segment's start, 1 = its end."""
    out = []
    ends = [_ends(s, e) for s, e in segments]
    for i in range(len(segments)):
        for j in range(i + 1, len(segments)):
            for a in (0, 1):
                for b in (0, 1):
                    if ends[i][a].distanceToPoint(ends[j][b]) < tol:
                        out.append((i, j, a, b, ends[i][a]))
    return out


ARC_CORNER = "Where an arc meets another segment at an angle, the members aren't trimmed: the bodies run into each other. " \
             "Trim one at the other with Trim/Extend, End Trim."


def arc_corner(obj):
    """ARC_CORNER when an arc meets another segment at an angle: in a group with corner treatment, or with one of another
    group (those are trimmed without it), else ""."""
    row = find_size(obj.Standard, obj.Type, obj.Size)
    if row is None:
        return ""
    found = []              # (group, whether it has corner treatment, edge, whether it is an arc)
    for g, group in enumerate(groups(obj)):
        treated = group.get("kind", "Planar") != "Parallel" and bool(group.get("corner", "End Miter"))
        for name, e in group["segments"]:
            sketch = obj.Document.getObject(name)
            if sketch is not None and _there(sketch, e):
                found.append((g, treated, weplace.shape_of(sketch, e), is_arc(sketch, e)))
    for i, (g, treated, one, arc) in enumerate(found):
        for h, _treated, other, bent in found[i + 1:]:
            if (arc or bent) and (treated if g == h else True):
                p = _at_an_angle(one, other, 1e-6 if g == h else _size_of(row) / 2)
                if p is not None and _overlap(obj, p, _size_of(row)):
                    return ARC_CORNER
    return ""


def _at_an_angle(one, other, reach):
    """Where one of two edges ends within reach of the other and doesn't go on smoothly there, or None."""
    def ends(e):
        if e.isClosed():
            return []
        return [(e.valueAt(e.FirstParameter), -e.tangentAt(e.FirstParameter)), (e.valueAt(e.LastParameter), e.tangentAt(e.LastParameter))]
    for a, b in ((one, other), (other, one)):
        for p, way in ends(a):
            if b.distToShape(Part.Vertex(p))[0] > reach:
                continue
            if not any((p - q).Length <= reach and way.getAngle(-out) < math.radians(1.0) for q, out in ends(b)):
                return p
    return None


def _overlap(obj, p, reach):
    """Whether two of a Structural Member's bodies run into each other near p, as Trim/Extend left them."""
    from . import wetrim
    near = Part.Vertex(p)
    shapes = [t.Shape for t in (wetrim.current_tip(obj.Document, ref) for ref in wetrim.refs_of(obj)) if t is not None]
    shapes = [x for x in shapes if not x.isNull() and x.distToShape(near)[0] <= reach]
    return any(a.common(b).Volume > 1e-3 for i, a in enumerate(shapes) for b in shapes[i + 1:])


def _outer_face(shape, point, outward, axis=None):
    """The planar face of shape across outward: the side face that looks that way most, the farthest of those
    side by side. At a corner that is not square (SolidWorks butts members at any angle) no face is exactly
    across. axis is the member's own path: its end faces are not sides. Taking them for sides left a stub past
    a corner of 120 degrees and more."""
    best, best_key = None, None
    for i, f in enumerate(shape.Faces, 1):
        if f.Surface.TypeId != "Part::GeomPlane":
            continue
        n = f.normalAt(0, 0)
        if axis is not None and abs(n.dot(axis)) > (1 - 1e-6) * axis.Length:
            continue
        c = n.dot(outward)
        n = n if c > 0 else n * -1
        if abs(c) < 0.05:
            continue
        key = (round(abs(c), 5), (f.CenterOfMass - point).dot(n))
        if best_key is None or key > best_key:
            best, best_key = "Face%d" % i, key
    return best


def corner_reach(theta, own, other, butt=False):
    """How far a member must go on past the corner to be cut there. theta is the angle between the two members,
    own and other are their sizes (a profile may lie wholly on one side of its path)."""
    import math
    s = max(math.sin(theta), 0.02)
    if butt:                    # to the outer face of the other member
        return (other + own * abs(math.cos(theta))) / s
    return max(own, other) / max(math.tan(theta / 2), 0.02)


_GLOBAL = {"App::PropertyLink": "App::PropertyLinkGlobal", "App::PropertyLinkSub": "App::PropertyLinkSubGlobal",
           "App::PropertyLinkList": "App::PropertyLinkListGlobal",
           "App::PropertyLinkSubList": "App::PropertyLinkSubListGlobal"}


def globalize_links(obj):
    """A member outside the part's Body links the path sketch inside it: FreeCAD warns "Link(s) to
    object(s) go out of the allowed scope" for each. SolidWorks has no such scope, so the member's own
    (added) link properties become global ones, with their values."""
    for prop in list(obj.PropertiesList):
        try:
            kind = obj.getTypeIdOfProperty(prop)
            if kind not in _GLOBAL or prop not in obj.PropertiesList:
                continue
            if "Dynamic" not in obj.getPropertyStatus(prop):
                continue                        # a built-in property (AttachmentSupport is global already)
            value = getattr(obj, prop)
            group, doc_ = obj.getGroupOfProperty(prop), obj.getDocumentationOfProperty(prop)
            mode = obj.getEditorMode(prop)
            obj.removeProperty(prop)
            try:
                obj.addProperty(_GLOBAL[kind], prop, group, doc_)
            except Exception:
                obj.addProperty(kind, prop, group, doc_)        # put back as it was
            setattr(obj, prop, value)
            if mode:
                obj.setEditorMode(prop, mode)
        except Exception as error:
            App.Console.PrintLog("FreeCAD member link %s.%s: %s\n" % (obj.Name, prop, error))


def _filled(doc, member, axis):
    """The member's outline solid along axis (a tube with its hollow filled): what a coped end is fitted to, so
    nothing of the coped member is left inside the other's hollow."""
    werebuild.recompute(doc, [member])
    shape = member.Shape
    axis = App.Vector(axis).normalize()
    ends = [f for f in shape.Faces if f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(axis)) - 1) < 1e-6]
    out = member
    if ends:
        # measured on the shape, not on its corners: an angled end of a pipe has one corner only
        zero = App.Vector()
        low, high = -farthest(shape, zero, axis * -1), farthest(shape, zero, axis)
        # the whole end face (a coped end leaves small flat wall pieces across the axis too: in a closed
        # frame of End Butt corners the fill was one wall strip, so a butting member was not cut at all)
        start = max(ends, key=lambda f: (round(f.Area, 6), -f.CenterOfMass.dot(axis)))
        at = start.CenterOfMass.dot(axis)
        length = high - low
        try:
            outline = Part.Face(start.OuterWire)
            outline.translate(axis * (low - at))
            solid = outline.extrude(axis * length)
            out = doc.addObject("Part::Feature", "MemberFill")
            out.Shape = solid
            if App.GuiUp:
                out.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("wemember.py:_filled", _fw_err)
    return out


def farthest(shape, point, direction):
    """How far shape reaches from point along direction, exactly (a round one too)."""
    far = 10.0 * (shape.BoundBox.DiagonalLength + (shape.BoundBox.Center - point).Length + 1.0)
    probe = Part.makePlane(4 * far, 4 * far, App.Vector(-2 * far, -2 * far, 0))
    probe.Placement = App.Placement(point + direction * far, App.Rotation(App.Vector(0, 0, 1), direction))
    return far - shape.distToShape(probe)[0]


def square_to(direction, axis):
    """direction without its part along axis: the way a round member's side faces, seen from direction.
    Measured along direction itself, a pipe that leans that way reaches as far as its other end."""
    if axis is None or axis.Length < 1e-9:
        return direction
    a = App.Vector(axis).normalize()
    d = direction - a * direction.dot(a)
    return d.normalize() if d.Length > 1e-6 else direction


def _flat_end(doc, member, point, direction, axis, gap=0.0):
    """A flat face on the side of member that looks along direction (plus gap): the flat cut against a
    member with no flat face there (a pipe, or a round bar). axis is that member's path."""
    werebuild.recompute(doc, [member])
    direction = square_to(direction, axis)
    reach = farthest(member.Shape, point, direction) + gap
    face = doc.addObject("Part::Feature", "MemberEnd")
    face.Shape = Part.makePlane(1000, 1000)
    face.Placement = App.Placement(point + direction * reach, App.Rotation(App.Vector(0, 0, 1), direction)) \
        .multiply(App.Placement(App.Vector(-500, -500, 0), App.Rotation()))
    if App.GuiUp:
        face.ViewObject.Visibility = False
    return face


def _profile(doc, sketch, edge, row, group, off_start, off_end):
    from . import weprofile
    _label, material, family, size = row
    Profile, ViewProviderProfile = weprofile.profile_classes(material if material != CUSTOM else "metal")
    dims, fillet = _spec(material, family, size)
    g = lambda k: float(dims.get(k, 0) or 0)
    obj = doc.addObject("Part::FeaturePython", "Member")
    obj.addExtension("Part::AttachExtensionPython")
    obj.MapMode = "NormalToEdge"
    obj.AttachmentSupport = (sketch, edge)
    obj.MapPathParameter = 1
    ax, ay = group.get("anchor", (1, 1))
    mirror = group.get("mirror", "")
    if material == CUSTOM:
        return _custom_member(doc, obj, sketch, edge, row, group, off_start, off_end)
    # FrameForge's OffsetA extends the path's end, OffsetB its start
    Profile(obj, g("Width"), g("Height"), g("Thickness"), g("Flange Thickness"), g("Radius1"), g("Radius2"), 0.0,
            g("Weight"), 0.0, bool(fillet), ax, ay, material, family, size, False, (sketch, edge),
            init_mirror_h=mirror == "Horizontal", init_mirror_v=mirror == "Vertical",
            init_rotation=float(group.get("rotation", 0.0)), init_offset_a=off_end, init_offset_b=off_start)
    globalize_links(obj)
    if App.GuiUp:
        ViewProviderProfile(obj.ViewObject)
    return obj


def corrected(obj, shown):
    """True when a size of the table was put right since obj's members were made: they still have
    the old section, or its old text. shown = the size on the page."""
    row = find_size(obj.Standard, obj.Type, obj.Size)
    if row is None or row[1] == CUSTOM or row[0] != shown:
        return False
    if obj.Size != shown:
        return True
    dims, _fillet = _spec(*row[1:])
    want = [float(dims.get(k, 0) or 0) for k in ("Width", "Height", "Thickness", "Flange Thickness", "Radius1")]
    for m in obj.Members:
        if hasattr(m, "ProfileWidth") and hasattr(m, "ThicknessFlange") and hasattr(m, "RadiusLarge"):
            have = (m.ProfileWidth, m.ProfileHeight, m.Thickness, m.ThicknessFlange, m.RadiusLarge)
            if any(abs(float(a) - b) > 1e-6 for a, b in zip(have, want)):
                return True
    return False


def _custom_member(doc, obj, sketch, edge, row, group, off_start, off_end):
    """A member of a profile from the Weldment Profiles folder: a FrameForge custom profile on a hidden copy of
    the profile, moved so its pierce point is on the path."""
    from .weprofile import Profile, ViewProviderProfile
    label, _material, path, size = row
    face, points = custom_profile(path)
    face = face.copy()
    pierce = group.get("pierce")
    face.translate((App.Vector(pierce[0], pierce[1], 0) if pierce else
                    pierce_point(face, points, tuple(group.get("anchor", (1, 1))))) * -1)
    src = doc.addObject("Part::Feature", "MemberProfile")
    src.Shape = face
    src.Label = "%s (%s)" % (label, src.Name)
    if App.GuiUp:
        src.ViewObject.Visibility = False
        if "ShowInTree" in src.ViewObject.PropertiesList:
            src.ViewObject.ShowInTree = False
    b = face.BoundBox
    mirror = group.get("mirror", "")
    Profile(obj, b.XLength, b.YLength, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, False, 1, 1, "", "Custom Profile", size,
            False, (sketch, edge), custom_profile=src, init_mirror_h=mirror == "Horizontal",
            init_mirror_v=mirror == "Vertical", init_rotation=float(group.get("rotation", 0.0)),
            init_offset_a=off_end, init_offset_b=off_start)
    globalize_links(obj)
    if App.GuiUp:
        ViewProviderProfile(obj.ViewObject)
    return obj


def _sweep_profiles(doc):
    """Removes the hidden profile copies no member uses any more."""
    used = {getattr(o, "CustomProfile", None) for o in doc.Objects if hasattr(o, "CustomProfile")}
    for o in list(doc.Objects):
        if o.Name.startswith("MemberProfile") and o.TypeId == "Part::Feature" and o not in used:
            try:
                doc.removeObject(o.Name)
            except Exception as _fw_err:
                _fw_log("wemember.py:451", _fw_err)


def _trim(doc, body, boundary, kind, cut="Perfect fit"):
    from .weprofile import TrimmedProfile, ViewProviderTrimmedProfile
    obj = doc.addObject("Part::FeaturePython", "MemberTrim")
    TrimmedProfile(obj)
    if App.GuiUp:
        ViewProviderTrimmedProfile(obj.ViewObject)
    obj.TrimmedBody = body
    obj.TrimmingBoundary = boundary
    obj.TrimmedProfileType = kind
    if kind == "End Trim":
        obj.CutType = cut
    return obj


def _size_of(row):
    dims, _fillet = _spec(*row[1:])
    return max(float(dims.get("Width", 0) or 0), float(dims.get("Height", 0) or 0), 1.0)


class MergedMembers:
    """Merge miter trimmed bodies: the members of a mitered chain as one body."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyLinkList", "Parts", GROUP, "The mitered members merged")
        obj.addProperty("App::PropertyLink", "TrimmedBody", GROUP, "The first of them (for its path)")
        obj.addProperty("App::PropertyBool", "Merged", GROUP, "Made by Merge miter trimmed bodies")
        obj.Merged = True
        obj.Proxy = self

    def execute(self, obj):
        shapes = [p.Shape for p in obj.Parts if not p.Shape.isNull()]
        if not shapes:
            return
        shape = shapes[0].fuse(shapes[1:]) if len(shapes) > 1 else shapes[0].copy()
        try:
            shape = shape.removeSplitter()
        except Exception as _fw_err:
            _fw_log("wemember.py:491", _fw_err)
        obj.Shape = shape

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ArcMember:
    """A structural member on an arc: the profile swept along the arc (FrameForge makes straight members only).
    Source is the FrameForge profile placed at the arc's start; its end face there is swept."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyLinkGlobal", "Source", GROUP, "The profile at the arc's start")
        obj.addProperty("App::PropertyLinkSubGlobal", "Path", GROUP, "The arc")
        obj.Proxy = self

    @staticmethod
    def start(obj):
        """(the profile's end face that is swept, the arc from that end on, the arc's end there); None without a profile."""
        src, path = obj.Source, obj.Path
        if src is None or src.Shape.isNull() or not path:
            return None
        edge = weplace.placed(path[0].Shape.getElement(path[1][0]), weplace.path_place(src))
        # FrameForge stands the profile at one end of the arc (pointing along its tangent there): sweep that
        # end face along the arc from that end
        best = None
        for p, t, spine_edge in ((edge.Vertexes[0].Point, edge.tangentAt(edge.FirstParameter), edge),
                                 (edge.Vertexes[-1].Point, edge.tangentAt(edge.LastParameter), edge.reversed())):
            t = t.normalize()
            for f in src.Shape.Faces:
                if f.Surface.TypeId != "Part::GeomPlane" or abs(abs(f.normalAt(0, 0).dot(t)) - 1) > 1e-6:
                    continue
                d = abs((f.CenterOfMass - p).dot(t)) + (f.CenterOfMass - p).Length * 1e-3
                if best is None or d < best[0]:
                    best = (d, f, spine_edge, p)
        if best is None:
            raise RuntimeError("Arc member: the profile has no end face across the arc")
        return best[1:]

    def execute(self, obj):
        found = self.start(obj)
        if found is None:
            return
        face, edge, p = found
        tight = too_tight(face, edge, p)
        if tight and not _ON_PAGE[0]:       # the page says it and refuses OK
            raise ValueError(tight)
        spine = Part.Wire([edge])
        try:
            solid = spine.makePipe(face)
        except Exception:
            solid = None
        if solid is None or solid.isNull() or not solid.Solids:
            # sweep each wire of the profile (Frenet: a planar arc keeps the profile square to it)
            shells = [spine.makePipeShell([w], True, True) for w in face.Wires]
            solid = shells[0]
            for inner in shells[1:]:
                solid = solid.cut(inner)
        if edge.isClosed() and not solid.isValid():
            # a swept full circle isn't joined where it closes; the same ring turned about its axis is
            ring = face.revolve(edge.Curve.Center, edge.Curve.Axis, 360)
            if ring.isValid() and abs(ring.Volume - solid.Volume) <= 1e-6 * abs(solid.Volume):
                solid = ring
        obj.Shape = solid

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_arc(sketch, edge):
    try:
        return sketch.Shape.getElement(edge).Curve.TypeId == "Part::GeomCircle"
    except Exception as _fw_err:
        _fw_log("wemember.py:557", _fw_err)
        return False


def is_path_curve(sketch, edge):
    """True for a line or an arc: the segments a member can follow."""
    try:
        e = sketch.Shape.getElement(edge)
        return e.Curve.TypeId in ("Part::GeomLine", "Part::GeomCircle") or \
            e.Length - (e.Vertexes[0].Point - e.Vertexes[-1].Point).Length < 1e-6      # drawn as a spline, but straight
    except Exception:
        return True             # not there: said elsewhere


NOT_A_PATH = "A structural member follows lines and arcs only, not a spline or an ellipse. Draw that part of the path with arcs."


_ON_PAGE = [False]          # Structural Member's own page is rebuilding


def tight_arc(obj):
    """too_tight of the first of a Structural Member's arcs that has it, else ""."""
    for m in obj.Members:
        if isinstance(getattr(m, "Proxy", None), ArcMember):
            found = ArcMember.start(m)
            text = too_tight(*found) if found else ""
            if text:
                return text
    return ""


def too_tight(face, edge, start):
    """Why a profile can't be swept along an arc: it reaches the arc's centre, so the member would run into itself, else ""."""
    centre, radius = edge.Curve.Center, edge.Curve.Radius
    out = (start - centre).normalize()
    points = [v.Point for v in face.OuterWire.Vertexes]
    for e in face.OuterWire.Edges:
        if e.Curve.TypeId != "Part::GeomLine":
            points += e.discretize(33)
    reach = radius - min((p - centre).dot(out) for p in points)
    if reach < radius - 1e-4:
        return ""
    return ("The arc of radius %.6g mm is too tight for this size: the member would run into itself. Use a radius of more than "
            "%.6g mm, or a smaller size." % (radius, reach))


def _arc_member(doc, profile, sketch, edge):
    obj = doc.addObject("Part::FeaturePython", "ArcMember")
    ArcMember(obj)
    obj.Source = profile
    obj.Path = (sketch, [edge])
    if App.GuiUp:
        obj.ViewObject.Proxy = 0
        profile.ViewObject.Visibility = False
    return obj


def _merge(doc, parts):
    obj = doc.addObject("Part::FeaturePython", "MergedMember")
    MergedMembers(obj)
    obj.Parts = parts
    obj.TrimmedBody = parts[0]
    if App.GuiUp:
        obj.ViewObject.Proxy = 0
    return obj


def _ensure(obj):
    """Properties added since the feature was first made."""
    if "TransferMaterial" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "TransferMaterial", GROUP, "Transfer material from profile")
        obj.TransferMaterial = True


def material_of(sm, base):
    """The member's material: the profile's (as FreeCAD's library names it) with Transfer material from
    profile on, else none, as SolidWorks' cut list shows it."""
    if sm is not None and not getattr(sm, "TransferMaterial", True):
        return NO_MATERIAL
    raw = str(getattr(base, "Material", "") or "")
    return PROFILE_MATERIALS.get(raw, raw)


def _library(name):
    try:
        import Materials
        manager = Materials.MaterialManager()
        return next((m for m in manager.Materials.values() if m.Name == name), None)
    except Exception:
        return None


def _align_direction(doc, align):
    """The direction a group's Alignment pick gives (along an edge, square to a plane or face)."""
    if not align:
        return None
    obj = doc.getObject(align[0])
    if obj is None:
        return None
    from .westructure import direction_of
    try:
        return direction_of(obj, align[1] if len(align) > 1 else "")
    except Exception:
        return None


def rebuild(obj):
    """Recreates the weldment's members and trims (see refresh)."""
    refresh(obj.Document)


def structural_members(doc):
    from . import wetrim
    return sorted((o for o in doc.Objects if is_structural_member(o) and o not in wetrim._LEAVING), key=lambda o: o.ID)


_REFRESHING = [0]


def refreshing():
    """True while refresh rebuilds the members: a feature on them (Gusset, End Cap) that recomputes
    then may find its member gone for a moment and must not fail (pkg123: Gusset1 "a supporting face
    is gone" and the Stop and Repair box each time End Cap or Trim/Extend opened)."""
    return _REFRESHING[0] > 0


def refresh(doc):
    """Rebuilds every Structural Member, then every Trim/Extend, in tree order: a Trim/Extend works on
    the bodies as the features before it left them."""
    _REFRESHING[0] += 1
    try:
        _refresh(doc)
    finally:
        _REFRESHING[0] -= 1
    if not _REFRESHING[0]:
        werebuild.settle(doc)
        werebuild.solids(doc)
        werebuild.flag(doc)


def after_cancel(doc):
    """After a weldment page's Cancel. The abort put the members back as they were: rebuilding them anyway
    removed and remade the trim objects outside any step, which FreeCAD kept as a "Delete" Undo step.
    SolidWorks: Cancel leaves no Undo step. Only the error marks are put right."""
    werebuild.flag(doc)


def _refresh(doc):
    from . import weattach, wecopies, wecut, wecutlist, wesuppress, wetrim
    wecopies.remember(doc)
    wecutlist.remember(doc)
    weplace.adopt(doc)
    weattach.hold(doc)
    weattach.tidy(doc)
    wetrim.clear_all(doc)
    on_faces = weattach.stays(doc)
    for sm in structural_members(doc):
        if on_faces and wetrim.order(sm) > weattach._at(on_faces[0]):       # its paths can be sketched on a member's face
            werebuild.recompute(doc)
            weattach.follow(doc, on_faces, sm)
        before = werebuild.members_on(sm)
        _rebuild_members(sm)
        werebuild.renumber(sm, before)
    _sweep_profiles(doc)
    weattach.quiet(doc)
    wecopies.relink(doc)
    werebuild.recompute(doc)
    wecut.keep_tools(True)
    try:
        wetrim.build_all(doc)
    finally:
        wecut.keep_tools(False)
    wecopies.relink(doc)
    wesuppress.settle(doc)
    finish(doc)
    werebuild.built(doc)


def finish(doc):
    """Names and shows each body's newest shape (Structural Member1[1]...); the shapes it was made
    from are hidden and left out of the tree."""
    from . import weplates, wetrim
    made = []
    final = []
    for sm in structural_members(doc):
        made.extend(sm.Members)
        final += [(sm, ref, wetrim.current_tip(doc, ref)) for ref in wetrim.refs_of(sm)]
    for te in wetrim.chain(doc):
        made.extend(te.Created)
    plates = weplates.show(doc)
    tips = [t for _sm, _k, t in final] + plates
    for m in made:
        if m not in tips:
            m.Label = "%s (%s)" % (LABEL, m.Name)
    pieces = {}
    for sm, ref, t in final:
        if t is not None:
            k = wetrim.member_of(ref)[1]
            pieces[sm.Name, k] = n = pieces.get((sm.Name, k), 0) + 1
            t.Label = "%s[%d]" % (sm.Label, k + 1) + ("[%d]" % n if n > 1 else "")
            _transfer(sm, t)
    for m in made:
        try:
            vo = m.ViewObject
            vo.Visibility = m in tips
            if "ShowInTree" in vo.PropertiesList:
                vo.ShowInTree = m in tips
            if m not in plates and (
                    m.TypeId != "Part::FeaturePython" or hasattr(m, "TrimmedBody") or hasattr(m, "Target")):
                vo.Transparency = 0
                vo.ShapeColor = (0.62, 0.65, 0.70)
                _grey_later(m)
        except Exception as _fw_err:
            _fw_log("wemember.py:688", _fw_err)
    from . import wecutlist
    wecutlist.update(doc)


def _grey_later(obj):
    """Transfer material gives a tip the library material, whose appearance (Steel has no diffuse colour)
    lands after the grey above and leaves the member black. The grey is put back once it has landed."""
    name, docname = obj.Name, obj.Document.Name

    def again():
        try:
            doc = App.getDocument(docname)
            o = doc.getObject(name) if doc is not None else None
            if o is not None and o.ViewObject is not None:
                o.ViewObject.ShapeColor = (0.62, 0.65, 0.70)
        except Exception as _fw_err:
            _fw_log("wemember.py:grey_later", _fw_err)
    try:
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, again)
    except Exception as _fw_err:
        _fw_log("wemember.py:grey_later2", _fw_err)


def _look(obj):
    try:
        return obj.ViewObject.ShapeAppearance if obj.ViewObject is not None else None
    except Exception:
        return None


def _keep_look(obj, before):
    """pkg448: a library material with no diffuse colour (Steel) turns the member black when it lands, now
    or a moment later (a refresh after an End Cap or Gusset pick did it to every member): the look the
    member had stays."""
    if not before:
        return
    name, docname = obj.Name, obj.Document.Name

    def back():
        try:
            doc = App.getDocument(docname)
            o = doc.getObject(name) if doc is not None else None
            vo = o.ViewObject if o is not None else None
            if vo is not None and max(vo.ShapeAppearance[0].DiffuseColor[:3]) < 0.02 \
                    and max(before[0].DiffuseColor[:3]) >= 0.02:
                vo.ShapeAppearance = before
        except Exception as _fw_err:
            _fw_log("wemember.py:keep_look", _fw_err)
    back()
    try:
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, back)
    except Exception as _fw_err:
        _fw_log("wemember.py:keep_look2", _fw_err)


def _transfer(sm, body):
    """Transfer material from profile: the body takes the profile's material from FreeCAD's library."""
    if not getattr(sm, "TransferMaterial", True) or "ShapeMaterial" not in body.PropertiesList:
        return
    from . import wetrim
    mat = _library(material_of(sm, wetrim.base_of(body)))
    try:
        if mat is not None and body.ShapeMaterial.UUID != mat.UUID:
            before = _look(body)
            body.ShapeMaterial = mat
            _keep_look(body, before)       # pkg448
    except Exception as _fw_err:
        _fw_log("wemember.py:703", _fw_err)


def _trimmers(obj, built, gi, point, reach):
    """The groups a member of group gi ending at point is trimmed on: the earlier groups (SolidWorks' default
    trim order); wetrimorder-050 (switch): the corner's Trim order."""
    try:
        from . import wetrimorder
        if wetrimorder.enabled():
            return wetrimorder.trimmers(obj, built, gi, point, reach, _ends)
    except Exception as _fw_err:
        _fw_log("wemember.py:trimorder", _fw_err)
    return built[:gi]


def _corner_mitre(obj, built, gi, point, reach):
    """wetrimorder-050 (switch): the member of another group with the same trim order that ends at point too."""
    try:
        from . import wetrimorder
        if wetrimorder.enabled():
            return wetrimorder.mitre_with(obj, built, gi, point, reach, _ends)
    except Exception as _fw_err:
        _fw_log("wemember.py:trimorder-mitre", _fw_err)
    return None


def _rebuild_members(obj):
    """Recreates one Structural Member's members: profiles on every segment, then the corner trims."""
    if type(obj.Proxy).__name__ in ("PrimaryMember", "SecondaryMember"):
        from . import westructure
        return westructure.rebuild(obj)
    doc = obj.Document
    _ensure(obj)
    for m in reversed(list(obj.Members)):
        try:
            doc.removeObject(m.Name)
        except Exception as _fw_err:
            _fw_log("wemember.py:717", _fw_err)
    row = find_size(obj.Standard, obj.Type, obj.Size)
    members, tips = [], []
    if row is None:
        obj.Members = obj.Bodies = []
        return
    from .wetrim import _trim_plane
    built = []          # per group: (group, segments, profiles, tip, miter pairs)
    for group in groups(obj):
        segments = [(doc.getObject(s), e) for s, e in group["segments"]]
        segments = [(s, e) for s, e in segments if s is not None and _there(s, e)]
        corner = group.get("corner", "End Miter") if group.get("kind", "Planar") != "Parallel" else ""
        arcs = {k for k, (s, e) in enumerate(segments) if is_arc(s, e)}
        touching = corners(segments)
        pairs = [p for p in touching if p[0] not in arcs and p[1] not in arcs] if corner else []
        off = {}
        for i, j, a, b, _p in pairs:
            # a sharp or a shallow corner needs more than twice the size
            ways = [(q1 - q0) * (1 if end == 0 else -1) for (q0, q1), end in ((_ends(*segments[i]), a), (_ends(*segments[j]), b))]
            extend = max(2 * _size_of(row), corner_reach(ways[0].getAngle(ways[1]), _size_of(row), _size_of(row),
                                                         corner != "End Miter") + 1.0)
            if corner == "End Miter":
                off[(i, a)] = off[(j, b)] = extend
            else:
                through = i if corner == "End Butt1" else j
                if _protrude(group):
                    off[(through, a if through == i else b)] = extend
                if _coped(group):        # the butting member reaches into the other, then is cut to its shape
                    off[(j if through == i else i, b if through == i else a)] = extend
        profiles = [_profile(doc, s, e, row, group, off.get((k, 0), 0.0), off.get((k, 1), 0.0))
                    for k, (s, e) in enumerate(segments)]
        members.extend(profiles)
        direction = _align_direction(doc, group.get("align"))
        if direction is not None:           # Alignment: the profile's axis lines up with the pick; before an arc is swept
            from .westructure import _align
            werebuild.recompute(doc, profiles)
            _align(profiles, direction, "VerticalAxis" if group.get("align_axis") == "Vertical" else "HorizontalAxis",
                   float(group.get("rotation", 0.0)))
            werebuild.recompute(doc, profiles)
        if arcs:
            werebuild.recompute(doc, [profiles[k] for k in arcs])
            for k in sorted(arcs):
                a = _arc_member(doc, profiles[k], *segments[k])
                members.append(a)
                profiles[k] = a
        tip = list(profiles)
        gap_in = float(group.get("gap_in", 0.0) or 0.0)
        if pairs:
            werebuild.recompute(doc, profiles)
        miters = []
        for i, j, a, b, point in pairs:
            if corner == "End Miter":
                if gap_in > TOL:            # Gap within group: each mitered end stands back half the gap
                    pi = _trim_plane(doc, "miter", A=profiles[i], B=profiles[j], Gap=gap_in / 2, Keep=profiles[i])
                    pj = _trim_plane(doc, "miter", A=profiles[i], B=profiles[j], Gap=gap_in / 2, Keep=profiles[j])
                    werebuild.recompute(doc, [pi, pj])
                    ti = _trim(doc, tip[i], [(pi, ["Face1"])], "End Trim", "Simple fit")
                    tj = _trim(doc, tip[j], [(pj, ["Face1"])], "End Trim", "Simple fit")
                    members.extend((pi, pj))
                else:
                    ti = _trim(doc, tip[i], [(profiles[j], ["Edge1"])], "End Miter")
                    tj = _trim(doc, tip[j], [(profiles[i], ["Edge1"])], "End Miter")
                tip[i], tip[j] = ti, tj
                members.extend((ti, tj))
                miters.append((i, j))
                continue
            through, butt = (i, j) if corner == "End Butt1" else (j, i)
            end = a if through == i else b
            s, e = segments[through]
            p0, p1 = _ends(s, e)
            outward = (p1 - p0).normalize() if end == 1 else (p0 - p1).normalize()
            if _protrude(group):
                q0, q1 = _ends(*segments[butt])
                face = _outer_face(profiles[butt].Shape, point, outward, q1 - q0)
                if face is not None:
                    tt = _trim(doc, tip[through], [(profiles[butt], [face])], "End Trim", "Simple fit")
                else:                       # a round member has no flat face across: stop at its far side
                    far = _flat_end(doc, profiles[butt], point, outward, q1 - q0)
                    tt = _trim(doc, tip[through], [(far, ["Face1"])], "End Trim", "Simple fit")
                    members.append(far)
                members.append(tt)
            else:
                tt = tip[through]           # no protrusion: it ends where its path segment ends
            if _coped(group):
                fill = _filled(doc, tt, p1 - p0)
                tb = _trim(doc, tip[butt], [(fill, ["Face1"])], "End Trim", "Perfect fit")   # coped to its shape
                tip[through], tip[butt] = tt, tb
                members.extend((fill, tb) if fill is not tt else (tb,))
                continue
            from .wetrim import _trim_plane      # the butting member stops flat on the other's face
            s2, e2 = segments[butt]
            q0, q1 = _ends(s2, e2)
            away = (q1 - q0).normalize() if (q0 - point).Length < (q1 - point).Length else (q0 - q1).normalize()
            if _outer_face(profiles[through].Shape, point, away, p1 - p0) is None:
                # a round member has no flat face: the flat cut touches its side (less the gap)
                plane = _flat_end(doc, profiles[through], point, away, p1 - p0, gap_in)
            else:
                plane = _trim_plane(doc, "near", Body=profiles[through], Trimmed=profiles[butt],
                                    End=b if through == i else a, Unbounded=True, Gap=gap_in, Keep=profiles[butt])
                werebuild.recompute(doc, [plane])
            tb = _trim(doc, tip[butt], [(plane, ["Face1"])], "End Trim", "Simple fit")
            tip[through], tip[butt] = tt, tb
            members.extend((plane, tb))
        if group.get("merge_arcs") and arcs:
            # Merge arc segment bodies: an arc and the members it touches become one body
            arc_pairs = [(i, j) for i, j, _a, _b, _p in touching if i in arcs or j in arcs]
            group = dict(group, _arc_pairs=arc_pairs)
        built.append((group, segments, profiles, tip, miters))
    # members of a later group that end on (or in) a member of an earlier group stop at its face, less the
    # group's Gap with other groups, as SolidWorks trims between groups
    reach = _size_of(row) / 2
    for gi, (group, segments, profiles, tip, _m) in enumerate(built):
        gap_out = float(group.get("gap_out", 0.0) or 0.0)
        for k, (s, e) in enumerate(segments):
            if is_arc(s, e):
                continue            # an arc member is a sweep: not trimmed between groups
            ends = _ends(s, e)
            for end in (0, 1):
                hit = None
                mate = _corner_mitre(obj, built, gi, ends[end], reach)
                if mate is not None:        # wetrimorder-050: same trim order, both end here: mitred together
                    werebuild.recompute(doc, [tip[k], mate])
                    t = _trim(doc, tip[k], [(mate, ["Edge1"])], "End Miter")
                    tip[k] = t
                    members.append(t)       # then trimmed on the lower trim orders, as any other end
                for _g, other_segments, other_profiles, _t, _mm in _trimmers(obj, built, gi, ends[end], reach):
                    for n, (os_, oe) in enumerate(other_segments):
                        a0, a1 = _ends(os_, oe)
                        if Part.LineSegment(a0, a1).toShape().distToShape(Part.Vertex(ends[end]))[0] <= reach:
                            hit = other_profiles[n]         # it ends on (or in) that member
                            hit_axis = a1 - a0
                            break
                    if hit is not None:
                        break
                if hit is None:
                    continue
                if _coped(group) and gap_out <= TOL:
                    # coped: the member's end is fitted to the shape of the member it ends on
                    werebuild.recompute(doc, [tip[k]])
                    fill = _filled(doc, hit, hit_axis)
                    t = _trim(doc, tip[k], [(fill, ["Face1"])], "End Trim", "Perfect fit")
                    tip[k] = t
                    members.extend((fill, t) if fill is not hit else (t,))
                    continue
                away = (ends[1 - end] - ends[end]).normalize()
                if _outer_face(hit.Shape, ends[end], away, hit_axis) is None:
                    plane = _flat_end(doc, hit, ends[end], away, hit_axis, gap_out)     # a round member: flat on its side
                else:
                    plane = _trim_plane(doc, "near", Body=hit, Trimmed=profiles[k], End=end, Unbounded=True,
                                        Gap=gap_out, Keep=profiles[k])
                    werebuild.recompute(doc, [plane])
                t = _trim(doc, tip[k], [(plane, ["Face1"])], "End Trim", "Simple fit")
                tip[k] = t
                members.extend((plane, t))
    for group, segments, profiles, tip, miters in built:
        joins = list(miters) if group.get("merge") and group.get("corner", "End Miter") == "End Miter" else []
        joins += group.get("_arc_pairs", [])
        if joins:
            # Merge miter trimmed bodies: each mitered chain becomes one body
            parent = list(range(len(tip)))

            def root(x):
                while parent[x] != x:
                    x = parent[x]
                return x
            for i, j in joins:
                parent[root(i)] = root(j)
            chains = {}
            for k in range(len(tip)):
                chains.setdefault(root(k), []).append(k)
            out = []
            for k in range(len(tip)):
                chain = chains[root(k)]
                if len(chain) == 1:
                    out.append(tip[k])
                elif k == chain[0]:
                    werebuild.recompute(doc, [tip[c] for c in chain])
                    merged = _merge(doc, [tip[c] for c in chain])
                    members.append(merged)
                    out.append(merged)
            tip = out
        tips.extend(tip)
    obj.Members = members
    obj.Bodies = tips


def groups(obj):
    try:
        return json.loads(obj.Groups or "[]")
    except Exception:
        return []


# ---------------------------------------------------------------- features
class Weldment:
    """SolidWorks' Weldment feature: marks the part as a weldment."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyBool", "SWWeldment", "Weldment", "This part is a weldment").SWWeldment = True
        obj.Proxy = self

    def execute(self, obj):
        pass

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _empty_mode(vobj):
    """An empty display mode: the feature counts as shown, so the tree writes it black (SolidWorks)."""
    from pivy import coin
    vobj.addDisplayMode(coin.SoGroup(), "Default")


class ViewProviderWeldment:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        _empty_mode(vobj)

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def getIcon(self):
        try:
            return _weicon("metalwb.svg")
        except Exception:
            return ""

    def dumps(self):
        return None

    def loads(self, state):
        return None


def weldment(doc, create=True):
    found = next((o for o in doc.Objects if "SWWeldment" in o.PropertiesList), None)
    if found is None and create:
        from . import wecutlist
        wecutlist.folder(doc, create=True)          # Cut list sits above the weldment's features
        found = doc.addObject("App::FeaturePython", "Weldment")
        Weldment(found)
        if App.GuiUp:
            ViewProviderWeldment(found.ViewObject)
        found.Label = "Weldment"
        try:
            from . import weldprops
            weldprops.on_new_weldment(doc)      # Document Properties > Weldments: derived configurations
        except Exception as error:
            App.Console.PrintLog("FreeCAD: %s\n" % error)
    return found


class StructuralMember:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyString", "Standard", GROUP, "Profile standard")
        add("App::PropertyString", "Type", GROUP, "Profile type")
        add("App::PropertyString", "Size", GROUP, "Profile size")
        add("App::PropertyString", "Groups", GROUP, "Groups: segments and settings (JSON)")
        add("App::PropertyLinkList", "Members", GROUP, "FrameForge objects made by this feature")
        add("App::PropertyLinkList", "Bodies", GROUP, "The member bodies")
        add("App::PropertyLinkListGlobal", "PathSketches", GROUP, "Sketches holding the path segments")
        _ensure(obj)
        for name in ("Groups", "Members", "Bodies"):
            obj.setEditorMode(name, 2)
        obj.Proxy = self

    def execute(self, obj):
        werebuild.check_path(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderStructuralMember:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        _empty_mode(vobj)

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def getIcon(self):
        try:
            return _weicon("profile.svg")
        except Exception:
            return ""

    def tips(self):
        from . import wetrim
        obj = self.Object
        tips = [wetrim.current_tip(obj.Document, ref) for ref in wetrim.refs_of(obj)]
        return [t for t in tips if t is not None]

    def claimChildren(self):
        if not hasattr(self, "Object"):     # asked before attach() on a reopened file (pkg123)
            return []
        from . import wecutlist          # the bodies sit in the Cut list, as in SolidWorks
        return [] if wecutlist.folder(self.Object.Document) is not None else self.tips()

    def onChanged(self, vobj, prop):
        if prop == "Visibility":        # Hide/Show on the feature hides/shows its bodies
            try:
                if vobj.Object.Document.Restoring or vobj.Object.isRestoring():
                    return          # reopening: each body keeps the visibility it was saved with
            except Exception:
                pass
            for b in self.tips():
                try:
                    b.ViewObject.Visibility = vobj.Visibility
                except Exception as _fw_err:
                    _fw_log("wemember.py:992", _fw_err)

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
        obj.Document.openTransaction("Edit " + TITLE)
        try:
            Gui.Control.showDialog(Panel(obj, False))
        except BaseException:
            try:
                obj.Document.abortTransaction()
            except Exception:
                pass
            raise
        return True

    def unsetEdit(self, vobj, mode=0):
        return False

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def onDelete(self, vobj, subelements):
        from . import wetrim
        wetrim.delete(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_structural_member(obj):
    """A Structural Member, or a Structure System's Primary Member (built the same way)."""
    return type(getattr(obj, "Proxy", None)).__name__ in ("StructuralMember", "PrimaryMember", "SecondaryMember")


def make(doc):
    doc.openTransaction(TITLE)
    try:
        weldment(doc)
        obj = doc.addObject("App::FeaturePython", "StructuralMember")
        StructuralMember(obj)
        if App.GuiUp:
            ViewProviderStructuralMember(obj.ViewObject)
        p = App.ParamGet(PARAMS)
        obj.Standard = p.GetString("Standard", DEFAULT[0])
        obj.Type = p.GetString("Type", DEFAULT[1])
        obj.Size = p.GetString("Size", DEFAULT[2])
        if find_size(obj.Standard, obj.Type, obj.Size) is None:
            obj.Standard, obj.Type, obj.Size = DEFAULT
            if find_size(*DEFAULT) is None:
                std = next(iter(catalog()))
                kind = next(iter(catalog()[std]))
                obj.Standard, obj.Type, obj.Size = std, kind, catalog()[std][kind][0][0]
        obj.Groups = json.dumps([new_group()])
        obj.Label = naming.next_label(doc, LABEL)
        return obj
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise


def new_group():
    return {"segments": [], "kind": "Planar", "corner": "End Miter", "mirror": "", "rotation": 0.0, "anchor": [1, 1], "merge": False,
            "merge_arcs": False, "cut": "Coped cut", "protrude": True, "gap_in": 0.0, "gap_out": 0.0, "align": None, "align_axis": "Horizontal"}


# ---------------------------------------------------------------- PropertyManager
def _box(title):
    box = QtWidgets.QWidget()
    box.setWindowTitle(title)
    QtWidgets.QFormLayout(box)
    return box


def _box_visible(box, on):
    """Show or hide a page's group with its header (FreeCAD wraps each form widget in a task box)."""
    def apply():
        try:
            w = box
            while w is not None and w.metaObject().className() not in ("Gui::TaskView::TaskBox", "QSint::ActionGroup"):
                w = w.parentWidget()
            if w is None:
                box.setVisible(on)
            else:
                box.setVisible(True)            # hidden by a call made before the page was wrapped
                w.setVisible(on)
        except RuntimeError:
            return
    apply()
    QtCore.QTimer.singleShot(0, apply)          # the page may not be shown (wrapped) yet


def _radio(name, text):
    b = QtWidgets.QRadioButton(text)
    b.setObjectName(name)
    return b


class Panel:
    def __init__(self, obj, new):
        self.obj = obj
        self.new = new
        self.tight = ""
        self.busy = True
        _ensure(obj)
        self.groups = groups(obj) or [new_group()]
        for g in self.groups:
            for k, v in new_group().items():
                g.setdefault(k, v)
        self.current = 0
        self.active = "segments"

        message = _box("Message")
        hint = QtWidgets.QLabel(MESSAGE)
        self.hint = hint
        hint.setObjectName("SWWEMessage")
        hint.setWordWrap(True)
        hint.setStyleSheet("QLabel { background: #fff8c4; color: #000; padding: 4px; }")
        message.layout().addRow(hint)

        selections = _box("Selections")
        f = selections.layout()
        self.standard = QtWidgets.QComboBox()
        self.standard.setObjectName("SWWEStandard")
        self.kind = QtWidgets.QComboBox()
        self.kind.setObjectName("SWWEType")
        self.size = QtWidgets.QComboBox()
        self.size.setObjectName("SWWESize")
        self.standard.addItems(list(catalog()))
        self.standard.setCurrentText(obj.Standard)
        self._fill_types(obj.Type, obj.Size)
        f.addRow("Standard:", self.standard)
        f.addRow("Type:", self.kind)
        f.addRow("Size:", self.size)
        favorites_row(self, f)
        self.transfer = QtWidgets.QCheckBox("Transfer Material from Profile")
        self.transfer.setObjectName("SWWETransfer")
        self.transfer.setChecked(bool(obj.TransferMaterial))
        self.transfer.setToolTip("The members take the profile's material (cut list and mass)")
        f.addRow(self.transfer)

        groups_box = _box("Groups")
        f = groups_box.layout()
        self.group_list = QtWidgets.QListWidget()
        self.group_list.setObjectName("SWWEGroups")
        self.group_list.setMaximumHeight(70)
        f.addRow(self.group_list)
        self.new_group = QtWidgets.QPushButton("New Group")
        self.new_group.setObjectName("SWWENewGroup")
        f.addRow(self.new_group)
        # SolidWorks' group types: a Planar group's segments lie in one plane and meet at corners; a Parallel
        # group's segments are parallel to each other and get no corner treatment
        self.kinds = QtWidgets.QButtonGroup(groups_box)
        row = QtWidgets.QHBoxLayout()
        for i, text in enumerate(("Planar group", "Parallel group")):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWWE" + text.replace(" ", ""))
            b.setText(text)
            b.setCheckable(True)
            b.setAutoRaise(True)
            self.kinds.addButton(b, i)
            row.addWidget(b)
        row.addStretch(1)
        f.addRow(row)

        settings = _box("Settings")
        self.settings_box = settings
        f = settings.layout()
        f.addRow(QtWidgets.QLabel("Path segments:"))
        self.segments = QtWidgets.QListWidget()
        self.segments.setObjectName("SWWESegments")
        self.segments.setMaximumHeight(90)
        pmboxes.mark(self.segments, True)
        self.segments.setToolTip("Sketch segments of this group. Delete removes one.")
        self.segments.installEventFilter(self._delete_filter())
        self.segments.installEventFilter(self._focus_filter("segments"))
        f.addRow(self.segments)
        # SolidWorks 2024 order: Apply corner treatment and its three buttons, then Merge miter trimmed bodies
        self.corner_on = QtWidgets.QCheckBox("Apply corner treatment")
        self.corner_on.setObjectName("SWWECornerOn")
        f.addRow(self.corner_on)
        self.corners = QtWidgets.QButtonGroup(settings)
        row = QtWidgets.QHBoxLayout()
        for i, text in enumerate(CORNERS):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWWECorner" + text.replace(" ", ""))
            b.setText(text)
            b.setCheckable(True)
            b.setAutoRaise(True)
            from . import pmpics
            pmpics.picture(b, "corner", text)      # SolidWorks shows the three corner treatments as pictures (O5)
            self.corners.addButton(b, i)
            row.addWidget(b)
        row.addStretch(1)
        f.addRow(row)
        # SolidWorks: how a butting member's end is cut (Simple cut or Coped cut), then the gaps, then Allow
        # protrusion
        self.cuts = QtWidgets.QButtonGroup(settings)
        self.cut_row = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(self.cut_row)
        row.setContentsMargins(0, 0, 0, 0)
        for i, text in enumerate(BUTT_CUTS):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWWE" + text.replace(" ", ""))
            b.setText(text)
            b.setToolTip(text + (": the end is cut flat on the face it meets" if i == 0 else
                                 ": the end is fitted to the shape of the member it meets"))
            b.setCheckable(True)
            b.setAutoRaise(True)
            self.cuts.addButton(b, i)
            row.addWidget(b)
        row.addStretch(1)
        self.protrude = QtWidgets.QCheckBox("Allow protrusion")
        self.protrude.setObjectName("SWWEProtrude")
        self.protrude.setToolTip("At an End Butt corner the through member runs past the end of its path to cover "
                                 "the butting member; off, it stops at the end of its path")
        self.merge = QtWidgets.QCheckBox("Merge miter trimmed bodies")
        self.merge.setObjectName("SWWEMerge")
        self.merge.setToolTip("Each mitered chain of members becomes one body")
        f.addRow(self.merge)
        self.merge_arcs = QtWidgets.QCheckBox("Merge arc segment bodies")
        self.merge_arcs.setObjectName("SWWEMergeArcs")
        self.merge_arcs.setToolTip("An arc segment's body and the members it touches become one body")
        f.addRow(self.merge_arcs)
        self.gap_in = QtWidgets.QDoubleSpinBox()
        self.gap_in.setObjectName("SWWEGapIn")
        self.gap_out = QtWidgets.QDoubleSpinBox()
        self.gap_out.setObjectName("SWWEGapOut")
        for w in (self.gap_in, self.gap_out):
            w.setKeyboardTracking(False)     # rebuilt on Enter / Tab, so "0.5in" is read whole
            w.setSuffix(" mm")
            w.setRange(0.0, 1000.0)
            w.setDecimals(10)        # the value keeps its own digits (3.175 mm); the page shows the part's decimals (pmlength)
        self.gap_in.setToolTip("Gap within group: the gap left at the corners between this group's members")
        self.gap_out.setToolTip("Gap with other groups: the gap left where this group's members end on another group's")
        f.addRow(self.cut_row)
        f.addRow("Gap within group", self.gap_in)
        f.addRow("Gap with other groups", self.gap_out)
        f.addRow(self.protrude)
        self.mirror = QtWidgets.QCheckBox("Mirror Profile")
        self.mirror.setObjectName("SWWEMirror")
        f.addRow(self.mirror)
        self.mirror_axes = QtWidgets.QButtonGroup(settings)
        for i, (text, value) in enumerate((("Horizontal axis", "Horizontal"), ("Vertical axis", "Vertical"))):
            b = _radio("SWWEMirror" + value, text)
            self.mirror_axes.addButton(b, i)
            f.addRow(b)
        self.align = QtWidgets.QListWidget()
        self.align.setObjectName("SWWEAlign")
        self.align.setMaximumHeight(28)
        self.align.setToolTip("Alignment: an edge, axis, plane or face the profile lines up with. Delete clears it.")
        self.align.installEventFilter(self._focus_filter("align"))
        f.addRow("Alignment", self.align)
        self.align_axes = QtWidgets.QButtonGroup(settings)
        for i, (text, value) in enumerate((("Align horizontal axis", "Horizontal"), ("Align vertical axis", "Vertical"))):
            b = _radio("SWWEAlign" + value, text)
            self.align_axes.addButton(b, i)
            f.addRow(b)
        self.rotation = QtWidgets.QDoubleSpinBox()
        self.rotation.setObjectName("SWWERotation")
        self.rotation.setDecimals(10)       # the value keeps its own digits; the page shows the part's decimals (pmlength)
        self.rotation.setRange(-360.0, 360.0)
        self.rotation.setKeyboardTracking(False)
        self.rotation.setSuffix(" deg")
        self.rotation.setSingleStep(90.0)
        f.addRow("Rotation Angle", self.rotation)
        self.locate = QtWidgets.QPushButton("Locate Profile")
        self.locate.setObjectName("SWWELocate")
        self.locate.setCheckable(True)
        f.addRow(self.locate)
        self.anchor_box = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(self.anchor_box)
        grid.setContentsMargins(0, 0, 0, 0)
        self.anchors = QtWidgets.QButtonGroup(self.anchor_box)
        for ay in range(3):
            for ax in range(3):
                b = _radio("SWWEAnchor%d%d" % (ax, ay), "")
                b.setToolTip("Path through the profile's %s %s" % (("bottom", "centre", "top")[ay],
                                                                   ("left", "centre", "right")[ax]))
                self.anchors.addButton(b, ay * 3 + ax)
                grid.addWidget(b, 2 - ay, ax)
        f.addRow(self.anchor_box)
        self.anchor_box.setVisible(False)
        self.error = QtWidgets.QLabel("")
        self.error.setObjectName("SWWEError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c00000;")
        from . import pickprompt
        pickprompt.style(self.error)     # look audit AI1: the start prompt in the yellow box
        self.error.hide()
        groups_box.layout().addRow(self.error)      # Settings is hidden until there is a path, and would hide it too

        message.setProperty("swstyle_pm_title", TITLE)
        message.setProperty("swstyle_pm_icon", "SWStyle_WEStructuralMember")
        self.form = [message, selections, groups_box, settings]
        self._show_groups()
        self._show_group()
        self.set_active("segments")
        try:        # wetrimorder-050: the corner nodes (switch, off by default)
            from . import wetrimorder
            wetrimorder.attach(self)
        except Exception as _fw_err:
            _fw_log("wemember.py:trimorder-attach", _fw_err)

        self.standard.currentIndexChanged.connect(self._standard_changed)
        self.kind.currentIndexChanged.connect(self._type_changed)
        self.size.currentIndexChanged.connect(self._changed)
        self.new_group.clicked.connect(self._add_group)
        pmboxes.bind(self.group_list, remove=self._drop_group)     # Delete takes a group out (SolidWorks)
        self.group_list.currentRowChanged.connect(self._group_picked)
        self.corner_on.toggled.connect(self._settings_changed)
        self.kinds.buttonClicked.connect(self._kind_changed)
        self.corners.buttonClicked.connect(self._settings_changed)
        self.cuts.buttonClicked.connect(self._settings_changed)
        self.protrude.toggled.connect(self._settings_changed)
        self.mirror.toggled.connect(self._settings_changed)
        self.mirror_axes.buttonClicked.connect(self._settings_changed)
        self.rotation.valueChanged.connect(self._settings_changed)
        self.anchors.buttonClicked.connect(self._settings_changed)
        self.locate.toggled.connect(self.anchor_box.setVisible)
        self.transfer.toggled.connect(self._changed)
        self.merge.toggled.connect(self._settings_changed)
        self.merge_arcs.toggled.connect(self._settings_changed)
        self.gap_in.valueChanged.connect(self._settings_changed)
        self.gap_out.valueChanged.connect(self._settings_changed)
        self.align_axes.buttonClicked.connect(self._settings_changed)
        self.busy = False
        if not new:
            try:
                self._say()
            except Exception as _fw_err:
                _fw_log("wemember.py:say", _fw_err)
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    # ---------------------------------------------------------------- lists
    def _delete_filter(self):
        panel = self

        class _Keys(QtCore.QObject):
            def eventFilter(self, watched, event):
                if not isinstance(event, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                if event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Delete:
                    panel.remove_current()
                    return True
                return False
        self._keys = _Keys()
        return self._keys

    def _focus_filter(self, which):
        panel = self

        class _Focus(QtCore.QObject):
            def eventFilter(self, watched, event):
                if not isinstance(event, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                t = event.type()
                if t in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
                    panel.set_active(which)
                elif which == "align" and t == QtCore.QEvent.KeyPress and event.key() in (
                        QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
                    panel.groups[panel.current]["align"] = None
                    panel._show_group()
                    panel._changed()
                    return True
                return False
        f = _Focus()
        self.__dict__.setdefault("_focus", []).append(f)
        return f

    def _say(self):
        """What is wrong with the members as they stand, in the page's message box."""
        self.tight = tight_arc(self.obj)
        picked = [(self.obj.Document.getObject(n), e) for g in self.groups for n, e in g["segments"]]
        if not picked:
            return                      # why nothing could be picked stays to be read
        curved = any(not is_path_curve(sketch, e) for sketch, e in picked)       # in a file from before
        said = self.tight or (NOT_A_PATH if curved else "") or arc_corner(self.obj)
        self.error.setText(said)
        self.error.setVisible(bool(said))

    def set_active(self, which):
        """The box picks go to (pink-blue as SolidWorks shows the active box)."""
        self.active = which
        for name, w in (("segments", self.segments), ("align", self.align)):
            pmboxes.mark(w, name == which)

    def _fill_types(self, kind=None, size=None):
        busy, self.busy = self.busy, True
        types = catalog().get(self.standard.currentText(), {})
        self.kind.clear()
        self.kind.addItems(list(types))
        if kind in types:
            self.kind.setCurrentText(kind)
        self._fill_sizes(size)
        self.busy = busy

    def _fill_sizes(self, size=None):
        busy, self.busy = self.busy, True
        rows = catalog().get(self.standard.currentText(), {}).get(self.kind.currentText(), [])
        self.size.clear()
        self.size.addItems([r[0] for r in rows])
        row = find_size(self.standard.currentText(), self.kind.currentText(), size) if size else None
        if row is not None:         # an older size text too: the list must show the member's own size
            self.size.setCurrentText(row[0])
        self.busy = busy

    def _show_groups(self):
        busy, self.busy = self.busy, True
        self.group_list.clear()
        for i in range(len(self.groups)):
            self.group_list.addItem("Group%d" % (i + 1))
        self.group_list.setCurrentRow(self.current)
        self.busy = busy

    def _show_group(self):
        busy, self.busy = self.busy, True
        g = self.groups[self.current]
        self.segments.clear()
        for s, e in g["segments"]:
            sk = self.obj.Document.getObject(s)
            self.segments.addItem("%s@%s" % (e.replace("Edge", "Line"), sk.Label if sk else s))
        # SolidWorks: Settings shows once the group has a path segment, and the message turns to the path
        has_path = any(gr["segments"] for gr in self.groups)
        self.hint.setText(MESSAGE_PATH if has_path else MESSAGE)
        _box_visible(self.settings_box, has_path)
        parallel = g.get("kind", "Planar") == "Parallel"
        self.kinds.button(1 if parallel else 0).setChecked(True)
        corner = g.get("corner", "End Miter") if not parallel else ""
        self.corner_on.setChecked(bool(corner))
        from . import smlive            # no greyed boxes: what does not apply is hidden (drawings-land281)
        smlive.row(self.corner_on, not parallel)
        for i, text in enumerate(CORNERS):
            self.corners.button(i).setChecked(text == (corner or "End Miter"))
            self.corners.button(i).setVisible(bool(corner))
        mirror = g.get("mirror", "")
        self.mirror.setChecked(bool(mirror))
        self.mirror_axes.button(0).setChecked(mirror != "Vertical")
        self.mirror_axes.button(1).setChecked(mirror == "Vertical")
        for b in self.mirror_axes.buttons():
            b.setVisible(bool(mirror))
        self.rotation.setValue(float(g.get("rotation", 0.0)))
        miter = (corner or "") == "End Miter"
        self.merge.setChecked(bool(g.get("merge")) and miter)
        smlive.row(self.merge, miter)
        arcs = any(is_arc(self.obj.Document.getObject(sn), e) for sn, e in g["segments"]
                   if self.obj.Document.getObject(sn) is not None)
        self.merge_arcs.setChecked(bool(g.get("merge_arcs")))
        smlive.row(self.merge_arcs, arcs)        # shown once the group has an arc
        self.gap_in.setValue(float(g.get("gap_in", 0.0) or 0.0))
        smlive.row(self.gap_in, bool(corner))
        self.gap_out.setValue(float(g.get("gap_out", 0.0) or 0.0))
        butt = (corner or "").startswith("End Butt")
        self.cuts.button(1 if _coped(g) else 0).setChecked(True)
        self.cut_row.setVisible(butt or len(self.groups) > 1)    # shown where a member's end butts on another
        self.protrude.setChecked(_protrude(g))
        smlive.row(self.protrude, butt)
        self.align.clear()
        align = g.get("align")
        if align:
            o = self.obj.Document.getObject(align[0])
            sub = align[1] if len(align) > 1 else ""
            label = o.Label if o else align[0]
            self.align.addItem("%s@%s" % (sub, label) if sub else label)
        self.align_axes.button(0).setChecked(g.get("align_axis", "Horizontal") != "Vertical")
        self.align_axes.button(1).setChecked(g.get("align_axis") == "Vertical")
        ax, ay = g.get("anchor", (1, 1))
        self.anchors.button(ay * 3 + ax).setChecked(True)
        self.busy = busy

    # ---------------------------------------------------------------- changes
    def _standard_changed(self, *args):
        if self.busy:
            return
        self._fill_types()
        self._changed()

    def _type_changed(self, *args):
        if self.busy:
            return
        self._fill_sizes()
        self._changed()

    def _add_group(self):
        self.groups.append(new_group())
        self.current = len(self.groups) - 1
        self._show_groups()
        self._show_group()

    def _group_picked(self, row):
        if self.busy or row < 0:
            return
        self.current = row
        self._show_group()

    def _drop_group(self, row):
        """Delete on a group: it and its members go (one group always stays, as in SolidWorks)."""
        if len(self.groups) < 2 or not 0 <= row < len(self.groups):
            return
        del self.groups[row]
        self.current = min(self.current if self.current < row else max(0, self.current - 1), len(self.groups) - 1)
        self._show_groups()
        self._show_group()
        self._changed()

    def _kind_changed(self, *args):
        if self.busy:
            return
        problem = self._check_kind(self.groups[self.current]["segments"], self.kinds.checkedId() == 1)
        if problem:
            self.kinds.button(0).setChecked(True)
            self.error.setText(problem)
            self.error.show()
        self._settings_changed()

    def _check_kind(self, segments, parallel):
        """Why these segments cannot make the group type, else ""."""
        dirs = []
        for s, e in segments:
            sk = self.obj.Document.getObject(s)
            if sk is None:
                continue
            a, b = _ends(sk, e)
            if (b - a).Length > 1e-9:
                dirs.append((b - a).normalize())
        if parallel:
            if any(d.cross(dirs[0]).Length > 1e-6 for d in dirs[1:]):
                return "The segments of a parallel group must be parallel to each other."
            return ""
        # a contiguous chain may turn out of its plane (a 3D sketch frame): SolidWorks takes it as one
        # group, and the corner treatment works at each corner on the two members that meet there
        return ""

    def _settings_changed(self, *args):
        if self.busy:
            return
        g = self.groups[self.current]
        g["kind"] = "Parallel" if self.kinds.checkedId() == 1 else "Planar"
        if g["kind"] != "Parallel":
            g["corner"] = CORNERS[max(0, self.corners.checkedId())] if self.corner_on.isChecked() else ""
        g["mirror"] = ("Horizontal", "Vertical")[max(0, self.mirror_axes.checkedId())] if self.mirror.isChecked() else ""
        g["rotation"] = self.rotation.value()
        a = max(0, self.anchors.checkedId())
        if [a % 3, a // 3] != list(g.get("anchor", (1, 1))):
            g.pop("pierce", None)       # a grid spot replaces a clicked sketch point
        g["anchor"] = [a % 3, a // 3]
        g["merge"] = self.merge.isChecked() and g["corner"] == "End Miter"
        g["merge_arcs"] = self.merge_arcs.isChecked()
        g["gap_in"] = self.gap_in.value()
        g["gap_out"] = self.gap_out.value()
        g["cut"] = BUTT_CUTS[max(0, self.cuts.checkedId())]
        g["protrude"] = self.protrude.isChecked()
        g["align_axis"] = ("Horizontal", "Vertical")[max(0, self.align_axes.checkedId())]
        self._show_group()
        self._changed()

    def _changed(self, *args):
        if self.busy:
            return
        obj = self.obj
        obj.Standard = self.standard.currentText()
        obj.Type = self.kind.currentText()
        obj.Size = self.size.currentText()
        obj.TransferMaterial = self.transfer.isChecked()
        obj.Groups = json.dumps(self.groups)
        sketches = []
        for g in self.groups:
            for s, _e in g["segments"]:
                sk = obj.Document.getObject(s)
                if sk is not None and sk not in sketches:
                    sketches.append(sk)
        obj.PathSketches = sketches
        try:
            _ON_PAGE[0] = True
            try:
                rebuild(obj)
            finally:
                _ON_PAGE[0] = False
            self._say()
        except Exception as error:
            self.error.setText(str(error))
            self.error.show()
        try:        # wetrimorder-050: the corner nodes follow the groups
            from . import wetrimorder
            wetrimorder.refresh(self)
        except Exception as _fw_err:
            _fw_log("wemember.py:trimorder-refresh", _fw_err)

    # ---------------------------------------------------------------- selection
    def addSelection(self, doc, name, sub, point):
        if self.locate.isChecked() and point is not None:
            # pkg461: Locate Profile (SolidWorks): click the point of the profile the path should run through
            p = App.Vector(*point)
            QtCore.QTimer.singleShot(0, lambda: self._picked_locate(doc, name, sub, p))
            return
        if self.active == "align":
            QtCore.QTimer.singleShot(0, lambda: self._picked_align(doc, name, sub))
        elif sub.startswith("Edge"):
            QtCore.QTimer.singleShot(0, lambda: self._picked(doc, name, sub))

    def _picked_locate(self, doc_name, name, sub, point):
        """Locate Profile: the profile spot nearest the click (its corners, edge middles or centre) becomes the
        pierce point, and Locate Profile lets go, as SolidWorks after the point is clicked."""
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("wemember.py:locate-clear", _fw_err)
        doc = App.getDocument(doc_name)
        g = self.groups[self.current]
        segs = {(s, e) for s, e in (tuple(x) for x in g["segments"])}
        best = None
        import Part
        spot = Part.Vertex(point)
        for o in doc.Objects:
            try:
                sup = o.AttachmentSupport if "AttachmentSupport" in o.PropertiesList else None
                if not sup or o.TypeId != "Part::FeaturePython" or o.Shape.isNull():
                    continue
                key = (sup[0][0].Name, (sup[0][1] or ("",))[0])
                if key not in segs:
                    continue
                d = o.Shape.distToShape(spot)[0]
            except Exception:
                continue
            if best is None or d < best[0]:
                best = (d, o)
        if best is None or best[0] > 1.0:
            return              # not on this group's members: wait for a click on the profile
        o = best[1]
        inv = o.Placement.inverse()
        local = inv.multVec(point)
        shape = o.Shape.copy()
        shape.transformShape(inv.toMatrix(), True)
        b = shape.BoundBox
        if b.XLength < 1e-9 or b.YLength < 1e-9:
            return
        fx, fy = (local.x - b.XMin) / b.XLength, (local.y - b.YMin) / b.YLength
        if g.get("mirror") == "Horizontal":
            fx = 1 - fx
        elif g.get("mirror") == "Vertical":
            fy = 1 - fy
        ax = min(2, max(0, int(round(2 * fx))))
        ay = min(2, max(0, int(round(2 * fy))))
        pierce = self._sketch_point(o, fx, fy)      # pkg462: a custom profile snaps to any of its sketch points
        self.busy = True
        try:
            self.anchors.button(ay * 3 + ax).setChecked(True)
            self.locate.setChecked(False)
        finally:
            self.busy = False
        g["anchor"] = [ax, ay]
        g.pop("pierce", None)
        if pierce is not None:
            g["pierce"] = pierce
        self._settings_changed()

    def _sketch_point(self, member, fx, fy):
        """The custom profile's sketch point nearest the click (corners, arc centres, its named pierce points,
        the sketch origin, the box spots), in the profile sketch's coordinates; None for a library profile."""
        if getattr(member, "CustomProfile", None) is None:
            return None
        try:
            row = find_size(self.obj.Standard, self.obj.Type, self.obj.Size)
            face, points = custom_profile(row[2])
        except Exception as _fw_err:
            _fw_log("wemember.py:locate-custom", _fw_err)
            return None
        fb = face.BoundBox
        x, y = fb.XMin + fx * fb.XLength, fb.YMin + fy * fb.YLength
        spots = [(v.Point.x, v.Point.y) for v in face.Vertexes]
        spots += [(e.Curve.Center.x, e.Curve.Center.y) for e in face.Edges if hasattr(e.Curve, "Center")]
        spots += [tuple(p[:2]) for p in points.values()] + [(0.0, 0.0)]
        spots += [(fb.XMin + fb.XLength * i / 2, fb.YMin + fb.YLength * j / 2) for i in range(3) for j in range(3)]
        sx, sy = min(spots, key=lambda s: (s[0] - x) ** 2 + (s[1] - y) ** 2)
        return [round(sx, 6), round(sy, 6)]

    def _picked_align(self, doc_name, name, sub):
        """Alignment: one straight edge, axis, plane or face; a second click on it takes it out."""
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("wemember.py:1499", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None:
            return
        from .westructure import direction_of
        try:
            direction_of(picked, sub)
        except Exception:
            return              # not something with a direction
        g = self.groups[self.current]
        g["align"] = None if g.get("align") == [picked.Name, sub] else [picked.Name, sub]
        self._show_group()
        self._changed()

    def add_segments(self, sketch, edges):
        g = self.groups[self.current]
        known = {(s, e) for s, e in (tuple(x) for gg in self.groups for x in gg["segments"])}
        curves = [e for e in edges if not is_path_curve(sketch, e)]
        edges = [e for e in edges if e not in curves]
        if curves and not edges:
            self.error.setText(NOT_A_PATH)
            self.error.show()
            return
        new = [e for e in edges if (sketch.Name, e) not in known]
        problem = self._check_kind(g["segments"] + [[sketch.Name, e] for e in new], g.get("kind") == "Parallel")
        if problem:
            self.error.setText(problem)
            self.error.show()
            return
        added = False
        for e in edges:
            if (sketch.Name, e) not in known:
                g["segments"].append([sketch.Name, e])
                added = True
        if added:
            self._show_group()
            self._changed()
        if curves:
            self.error.setText(NOT_A_PATH)
            self.error.show()

    def _picked(self, doc_name, name, sub):
        try:        # wetrimorder-050: a click on a corner node is not a pick of a path segment
            from . import wetrimorder
            if wetrimorder.swallow(self):
                return
        except Exception as _fw_err:
            _fw_log("wemember.py:trimorder-swallow", _fw_err)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("wemember.py:1535", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None:
            return
        if not is_path_sketch(picked):
            target = getattr(picked, "Target", None)          # a member: its path
            if target is None:
                return
            picked, subs = target[0], list(target[1])
            sub = subs[0] if subs else sub
        self.add_segments(picked, [sub])

    def remove_current(self):
        row = self.segments.currentRow()
        if row < 0:
            return
        del self.groups[self.current]["segments"][row]
        self._show_group()
        self._changed()

    # ---------------------------------------------------------------- closing
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:        # wetrimorder-050: the corner nodes go with the PropertyManager
            from . import wetrimorder
            wetrimorder.detach(self)
        except Exception as _fw_err:
            _fw_log("wemember.py:trimorder-detach", _fw_err)
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("wemember.py:1563", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("wemember.py:1569", _fw_err)

    def accept(self):
        if not any(g["segments"] for g in self.groups):
            self.error.setText("Select sketch segments for the path of the member.")
            self.error.show()
            return False
        if not self.new and corrected(self.obj, self.size.currentText()):
            self._changed()
        if self.tight:
            self.error.setText(self.tight)
            self.error.show()
            return False
        p = App.ParamGet(PARAMS)
        p.SetString("Standard", self.standard.currentText())
        p.SetString("Type", self.kind.currentText())
        p.SetString("Size", self.size.currentText())
        werebuild.path_known(self.obj)
        weplace.settle(self.obj.Document)
        # SolidWorks leaves the path sketch shown: its other segments are still to be picked for the next member
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        doc.abortTransaction()
        doc.recompute()
        self._close()
        return True


def is_path_sketch(obj):
    """A sketch a member's path can come from: a 2D sketch, or a FreeWorks 3D Sketch (whose Shape is its lines,
    arcs and splines as plain edges), as SolidWorks takes 2D and 3D sketch segments."""
    return obj is not None and (obj.TypeId == "Sketcher::SketchObject"
                                or getattr(getattr(obj, "Proxy", None), "Type", None) == "FreeWorksSketch3D")


def start():
    doc = App.ActiveDocument
    if doc is None:
        return
    picked = []
    for s in Gui.Selection.getSelectionEx():
        if is_path_sketch(s.Object):
            edges = [n for n in s.SubElementNames if n.startswith("Edge")]
            if not edges:
                edges = ["Edge%d" % (i + 1) for i in range(len(s.Object.Shape.Edges))]
            picked.append((s.Object, edges))
    obj = make(doc)
    panel = Panel(obj, True)
    Gui.Control.showDialog(panel)
    for sketch, edges in picked:
        panel.add_segments(sketch, edges)


def _engine_ready():
    """Weldments need nothing beyond stock FreeCAD (FreeWorks' own members: weprofile)."""
    return True


class Command:
    def GetResources(self):
        try:
            pixmap = _weicon("profile.svg")
        except Exception:
            pixmap = ""
        return {"Pixmap": pixmap, "MenuText": "Structural Member",
                "ToolTip": "Places a standard profile along sketch segments."}

    def IsActive(self):
        if App.ActiveDocument is None or not _engine_ready():
            return False
        try:
            return not Gui.Control.activeDialog()
        except Exception:
            return True

    def Activated(self):
        start()


class WeldmentCommand:
    def GetResources(self):
        try:
            pixmap = _weicon("metalwb.svg")
        except Exception:
            pixmap = ""
        return {"Pixmap": pixmap, "MenuText": "Weldment",
                "ToolTip": "Makes the part a weldment, with a cut list of its members."}

    def IsActive(self):
        return App.ActiveDocument is not None and weldment(App.ActiveDocument, create=False) is None

    def Activated(self):
        doc = App.ActiveDocument
        doc.openTransaction("Weldment")
        try:
            weldment(doc)
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        doc.commitTransaction()
        doc.recompute()


def show_tips_only(doc):
    """A reopened weldment shows what was saved: each body's newest shape, not the shapes it was made from
    (FreeCAD showed every Member / MemberTrim again on open: 1.77M -> 9.08M mm3 visible, wf gate frame)."""
    try:
        sms = structural_members(doc)
    except Exception:
        return
    if not sms:
        return
    from . import weplates, wetrim
    made, tips = [], {t.Name for t in weplates.shown(doc)}
    for sm in sms:
        made.extend(sm.Members)
        for ref in wetrim.refs_of(sm):
            t = wetrim.current_tip(doc, ref)
            if t is not None:
                tips.add(t.Name)
    for te in wetrim.chain(doc):
        made.extend(te.Created)
    for m in made:
        try:
            if m.Name not in tips and m.ViewObject.Visibility:
                m.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("wemember.py:show_tips_only", _fw_err)


_HOOKED = []


def _reopened(doc, tries=8):
    """After open: the weldment objects' own classes may still be coming back; try again a little later."""
    name = doc.Name
    if not any(is_structural_member(o) for o in doc.Objects):
        if tries > 0:
            from PySide import QtCore
            def again():
                d = App.listDocuments().get(name)
                if d is not None:
                    _reopened(d, tries - 1)
            QtCore.QTimer.singleShot(250, again)
        return
    from . import cleanopen, wecopies
    with cleanopen.unchanged(doc):          # none of this is an edit of the file: no "Save changes?" for it
        show_tips_only(doc)
        werebuild.restored(doc)
        wecopies.opened(doc)


def register():
    if not _HOOKED:
        try:
            from . import restorehook          # FreeCAD 1.1 sends no slotFinishRestoreDocument
            restorehook.on_restored(_reopened)
            _HOOKED.append(True)
        except Exception as _fw_err:
            _fw_log("wemember.py:register", _fw_err)
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
        Gui.addCommand(WELDMENT_COMMAND, WeldmentCommand())
