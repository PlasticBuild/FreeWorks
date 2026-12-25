# SPDX-License-Identifier: LGPL-2.1-or-later
"""The cosmetic threads of a hole that carries them itself: the taps of an Advanced Hole.

A tapped hole shows its thread. The Hole Wizard puts a Cosmetic Thread feature after the hole for each thread. An
Advanced Hole can have a tap in any element of its near and far side, with another depth at every position, so it
keeps the list on itself: HoleThreads, one line for each thread, written when the hole is built. Edit Feature,
Cancel, Undo, Redo and reopening the file carry the list with the hole, and the tree gets no extra features.

A line is JSON: what a Cosmetic Thread keeps in ThreadInfo (centre, direction, radius, other, length, pitch,
internal, taper; in the body's coordinates) and key ("N2.1": near side element 2 at position 1), standard, size, end
and callout. of(object) gives the threads of any object; each has what the readers of a Cosmetic Thread use
(ThreadInfo, Callout, Standard, Size, EndCondition, Diameter), so the model, section views, drawings and
interference checks need no case of their own.

A hole saved before this has no list: it is worked out when asked for and nothing is written to the file.
The threads on the copies of a pattern or mirror come from threadcopies, by the same of(), every() and find().
The cut that a Hole Series or a propagated hole of an assembly makes in a part has its list from there (asmthreads).
Switch Mod/FreeWorks AdvancedHoleThreads (default on).
"""
import json

import FreeCAD as App

V = App.Vector
PROP = "HoleThreads"
KIND = "AdvancedHole"
CUT = "FwPropagatedFrom"        # asmfeature.PROPAGATED_PROP: the cut a hole of an assembly makes in a part
PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
PARAM = "AdvancedHoleThreads"
TAPS = ("tap", "tapered", "pipe")
TOL = 1e-4
_old = {}                       # (document, hole) -> ((shape, elements), lines) of holes without the list
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return True


# --------------------------------------------------------------------------- reading them
class HoleThread:
    """One thread of a hole, read like a Cosmetic Thread feature. Anything else asked of it is the hole's."""
    SWStyleKind = "CosmeticThread"
    WithCallout = True
    ThreadClass = ""
    Edge = None
    BaseFeature = None

    def __init__(self, hole, line):
        self.hole, self.ThreadInfo, self.key = hole, line, _key(line)

    def __getattr__(self, name):
        if name.startswith("__") or name in ("hole", "ThreadInfo", "key"):
            raise AttributeError(name)
        return getattr(self.hole, name)

    def __eq__(self, other):
        if not isinstance(other, HoleThread):
            return NotImplemented
        return self.hole == other.hole and self.key == other.key

    def __hash__(self):
        return hash((self.hole.Document.Name, self.hole.Name, self.key))

    def _of(self, name):
        return json.loads(self.ThreadInfo)[name]

    @property
    def Name(self):
        return "%s:%s" % (self.hole.Name, self.key)

    @property
    def Callout(self):
        return self._of("callout")

    @property
    def Standard(self):
        return self._of("standard")

    @property
    def Size(self):
        return self._of("size")

    @property
    def EndCondition(self):
        return self._of("end")

    @property
    def Diameter(self):
        return App.Units.Quantity(2.0 * self._of("other"), App.Units.Length)


def _key(line):
    """The key of a line, which every line begins with (no need to read all of it)."""
    return line.split('"', 4)[3]


def words(thread, factor=None, digits=None):
    """A thread's callout as it is to be read: in the part's own unit and decimals, or in those given (a drawing's:
    millimetres per unit, decimals). "" when it has none."""
    from . import cosmeticthread
    if not isinstance(thread, HoleThread):
        return cosmeticthread.words(thread, factor, digits)
    if not thread.Callout:      # also a copy in a pattern: its callout stays with the thread it is a copy of
        return ""
    info = json.loads(thread.ThreadInfo)
    if factor is None:
        factor, digits = cosmeticthread.part_units(thread.hole.Document)
    return callout(info["standard"], info["size"], info["callout"].partition(" x ")[0].partition(" THRU")[0],
                   None if info["end"] == "Through" else info.get("depth", info["length"]),
                   cosmeticthread.written(factor, digits))


def plain(thread):
    """A thread's callout in millimetres: it changes when the thread does, not when a unit does."""
    from . import cosmeticthread
    return thread.Callout if isinstance(thread, HoleThread) else cosmeticthread.plain(thread)


def feature_of(thread):
    """The feature in the tree: the hole of a thread it carries, else the Cosmetic Thread itself."""
    return thread.hole if isinstance(thread, HoleThread) else thread


def _stands(hole):
    """Whether the part has the hole now: built, not suppressed and not past the rollback bar."""
    if getattr(hole, "Suppressed", False) or "Invalid" in hole.State:
        return False
    body = hole.getParentGeoFeatureGroup()
    if body is None or getattr(body, "Tip", None) is None:
        return body is not None
    group = list(body.Group)
    return hole not in group or body.Tip not in group or group.index(hole) <= group.index(body.Tip)


def lines(hole):
    """The list of an Advanced Hole (worked out for one saved without it)."""
    if not enabled():
        return []
    if PROP in hole.PropertiesList:
        return list(getattr(hole, PROP))
    if "tap" not in hole.Elements.lower():
        return []
    key = (hole.Document.Name, hole.Name)
    now = (hole.Shape.hashCode(), hole.Elements)
    if _old.get(key, (None,))[0] != now:
        found = []
        try:
            from . import advancedhole
            found = advancedhole.threads(hole, hole.BaseFeature.Shape, hole.Shape)
        except Exception as error:
            _fw_log("holethreads.py:old file", error)
        _old[key] = (now, found)
    return list(_old[key][1])


def of(obj):
    """The cosmetic threads obj shows: itself when it is a Cosmetic Thread, the threads of a standing Advanced Hole,
    those of a pattern's copies, else none."""
    if getattr(obj, "ThreadInfo", ""):
        return [obj]
    if getattr(obj, "SWStyleKind", "") != KIND and not _from_assembly(obj):
        try:
            from . import threadcopies
            return threadcopies.of(obj)
        except Exception as error:
            _fw_log("holethreads.py:copies", error)
            return []
    try:
        found = lines(obj)
        return [HoleThread(obj, line) for line in found] if found and _stands(obj) else []
    except Exception as error:
        _fw_log("holethreads.py:of", error)
        return []


def _from_assembly(obj):
    """A cut that a hole of an assembly makes in this part, with threads. Its tool is emptied when that hole is gone."""
    return bool(getattr(obj, CUT, "")) and PROP in obj.PropertiesList and not obj.Tool.isNull()


def one_look():
    """with one_look(): of() for many objects, nothing changed meanwhile (threadcopies)."""
    from . import threadcopies
    return threadcopies.one_look()


def every(objects):
    """The cosmetic threads of a list of objects."""
    with one_look():
        return [thread for obj in objects for thread in of(obj)]


def find(doc, name):
    """The thread of this Name: a Cosmetic Thread feature, or "AdvancedHole:N2.1". None when it is gone."""
    if doc is None:
        return None
    owner, colon, key = str(name or "").partition(":")
    obj = doc.getObject(owner) if owner else None
    if obj is None or not colon:
        return obj
    thread = next((thread for thread in of(obj) if thread.key == key), None)
    if thread is None:
        from . import asmthreads
        thread = asmthreads.find(obj, key)                  # of a hole made in an assembly
    return thread


# --------------------------------------------------------------------------- working them out
def named(row):
    """(standard, size, thread diameter, pitch, callout name) of a tapped element. Standard and size are Cosmetic
    Thread's, "None" when its lists do not have the thread (pipe threads, a drill diameter typed by hand)."""
    from . import cosmeticthread, holedata
    if row["standard"] and row["size"]:
        family = "Tapered Tap" if row["type"] == "Tapered Tap" else "Straight Tap"
        kind = holedata.types(family, row["standard"])[0]
        major, pitch, name = holedata.thread(family, row["standard"], kind, row["size"])
        if family == "Straight Tap":
            standard, size = "ANSI Inch", name
            if not holedata.is_inch(row["standard"]):
                standard = "ISO"
                size = "M%gx%s" % (major, "%.1f" % pitch if pitch == int(pitch) else "%g" % pitch)
            if cosmeticthread.size(standard, size) is not None:
                return standard, size, major, pitch, name
        return "None", "", major, pitch, name
    # only the drill is known: the thread is as deep as that of the metric tap nearest to it, and has no name
    drill = row["diameter"]
    _name, _major, pitch = min(cosmeticthread.METRIC, key=lambda r: (abs(r[1] - r[2] - drill), -r[2]))
    return "None", "", drill + pitch, 0.0, ""


def callout(standard, size, name, amount, length=None):
    """length(mm) writes the depth: millimetres with two decimals when not given."""
    from . import cosmeticthread
    if standard == "None" and not name:
        return ""
    return cosmeticthread.callout(standard, size, True, "Through" if amount is None else "Blind", amount or 0.0, 0.0,
                                  pipe=name, length=length)


def _span(face, centre, direction):
    """(from, to) of a round wall along the axis."""
    ts = [(v.Point - centre).dot(direction) for v in face.Vertexes]
    for edge in face.Edges:
        flat = type(getattr(edge, "Curve", None)).__name__ in ("Line", "Circle")
        points = (edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)) if flat else \
            edge.discretize(Number=33)
        ts += [(p - centre).dot(direction) for p in points]
    return min(ts), max(ts)


class Walls:
    """The round walls the taps leave in the built part. Read once: a part can have thousands of faces."""

    def __init__(self, shape, stacks):
        taps = [e for _top, _out, near, far, _exit in stacks for e in list(near) + list(far) if e[0] in TAPS]
        drills = {e[1] / 2.0 for e in taps}
        cones = any(e[0] != "tap" for e in taps)
        self.faces = []
        for face in shape.Faces if taps else ():
            surface = face.Surface
            kind = type(surface).__name__
            if kind == "Cylinder" and any(abs(surface.Radius - r) < TOL for r in drills):
                self.faces.append((V(surface.Center), V(surface.Axis), surface.Radius, face))
            elif kind == "Cone" and cones:
                self.faces.append((V(surface.Apex), V(surface.Axis), None, face))

    def runs(self, start, direction, radius, length, apex=None):
        """[(from, to)] of the walls within length of start, walls that carry on from each other as one. apex: how far
        from start the cone of a tapered tap would close."""
        spans = []
        for point, axis, r, face in self.faces:
            if (r is None) != (apex is not None) or (r is not None and abs(r - radius) > TOL):
                continue
            off = point - start
            if apex is not None and not same_apex(off.dot(direction), apex):
                continue                     # a countersink, or the other side's tapered tap
            if abs(abs(axis.dot(direction)) - axis.Length) > 1e-7 or \
                    (off - direction * off.dot(direction)).Length > TOL:
                continue
            low, high = _span(face, start, direction)
            low, high = max(low, 0.0), min(high, length)
            if high - low > TOL:
                spans.append((low, high))
        out = []
        for low, high in sorted(spans):
            if out and low <= out[-1][1] + TOL:
                out[-1][1] = max(out[-1][1], high)
            else:
                out.append([low, high])
        return out


def build(shape, stacks, near_rows, far_rows, through):
    """The lines of a built hole. stacks: (point on the near face, its normal, near elements, far elements, point on
    the far face) of each position, the elements as advancedhole.parse gives them; rows: the same elements with their
    standard and size."""
    from . import advancedhole
    walls = Walls(shape, stacks)
    out = []
    for position, (top, normal, near, far, far_top) in enumerate(stacks):
        taken = []                           # the walls that have their thread: (radius, from, to) down from top
        for side, start, direction, stack, rows in (("N", top, normal * -1, near, near_rows),
                                                    ("F", far_top, normal, far, far_rows)):
            for index, ((kind, diameter, amount), row) in enumerate(zip(stack, rows)):
                if kind in TAPS:
                    above = advancedhole._profile(list(stack[:index]) + [(kind, diameter, 0.0)], through)[1]
                    out += _element(walls, "%s%d.%d" % (side, index + 1, position + 1), start + direction * above,
                                    direction, (kind, diameter, amount), row, through, top, normal, taken)
                if kind != "countersink" and amount is None:
                    break                    # through all: nothing is left for the elements after it
    return out


def _element(walls, key, start, direction, element, row, through, top, normal, taken):
    kind, diameter, amount = element
    standard, size, major, pitch, name = named(row)
    radius = diameter / 2.0
    if major / 2.0 <= radius + TOL:
        return []                            # the drill typed for it takes the whole thread away
    cone = kind == "pipe" or (kind == "tapered" and amount is not None)
    taper = _taper(kind, radius, amount) if cone else 0.0
    out = []
    for low, high in walls.runs(start, direction, radius, through if amount is None else amount, apex_of(radius, taper)):
        centre = start + direction * low
        ends = sorted((top - p).dot(normal) for p in (centre, start + direction * high))
        if any(abs(r - radius) < TOL and a - TOL <= ends[0] and ends[1] <= b + TOL for r, a, b in taken):
            continue                         # the other side's tap goes through here too
        taken.append((radius, ends[0], ends[1]))
        text = callout(standard, size, name, amount) if not out else ""
        info = {"key": key + ("" if not out else "." + "bcdefghijklmnopqrstuvwxyz"[min(len(out) - 1, 24)]),
                "centre": _round(centre), "direction": _round(direction), "radius": round(radius + taper * low, 9),
                "other": round(major / 2.0 + taper * low, 9), "length": round(high - low, 9),
                "pitch": round(pitch, 9), "internal": True, "taper": round(taper, 12), "standard": standard,
                "size": size, "end": "Through" if amount is None else "Blind", "callout": text}
        if text and amount is not None:
            info["depth"] = round(amount, 9)     # the depth asked for: the thread is shorter where the part ends
        out.append(json.dumps(info))
    return out


def apex_of(radius, taper):
    """How far from its start a thread that narrows closes, None for a straight one."""
    return -radius / taper if taper else None


def same_apex(one, other):
    """Whether two cones on one axis are the same: a countersink next to a tapered tap is not."""
    return abs(one - other) < 1e-3 + 1e-5 * abs(other)


def _taper(kind, radius, amount):
    """How much the radius of a tapered element changes per mm."""
    from . import advancedhole
    return -0.5 / advancedhole.PIPE if kind == "pipe" else radius * (advancedhole.TAPER_TIP - 1.0) / amount


def _round(vector):
    return [round(x, 9) + 0.0 for x in vector]          # + 0.0: no -0.0 that comes and goes


def keep(hole, found):
    """The list on the hole. A hole without a tap gets no property."""
    if PROP not in hole.PropertiesList:
        if not found:
            return
        hole.addProperty("App::PropertyStringList", PROP, "Advanced Hole", "The cosmetic threads of its taps")
        hole.setEditorMode(PROP, 2)
    if list(getattr(hole, PROP)) != found:
        setattr(hole, PROP, found)
