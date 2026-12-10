# SPDX-License-Identifier: LGPL-2.1-or-later
"""advends-050: Advanced Hole end conditions beyond Blind and Through All, as SolidWorks has them.

SolidWorks' Advanced Hole element end conditions include, besides Blind and Through All, Up To Next, Up To
Vertex, Up To Surface and Offset From Surface (the end condition list it shares with the Hole Wizard).
FreeWorks' Advanced Hole had Blind (a depth) and Through All only, so a hole that should stop at the next
face, a vertex or a face of the part had to be measured and typed, and did not follow the part.

With this on, the Advanced Hole page gets an End Condition group:
- Near side end condition: Element depth (as before: each element's own Blind depth or Through All),
  Up To Next, Up To Vertex, Up To Surface or Offset From Surface. It sets the depth of the LAST near side
  element (the elements above it keep theirs): Up To Next stops where the hole first comes out of the
  material, Up To Vertex at the picked vertex's height along the hole, Up To Surface where the hole's axis
  meets the picked face or plane, Offset From Surface that far short of it (Reverse offset: past it).
- Far side end condition: the same for the last far side element, measured from the far face back into
  the part (shown while the Far Side has elements).
- Up To Vertex / Surface / Offset take their face, plane or vertex in a pick box of their own; Offset has
  its distance and Reverse offset.
- Every hole position is worked out on its own, so holes on a stepped part each stop at their own face.
  The depth follows the part: it is worked out again on every rebuild.
- A countersink cannot be the element that ends at a face (its size is an angle); the page says so, as
  it does for an end face that is not ahead of the hole.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/AdvancedHoleEnds (bool; read at start-up,
when the Advanced Hole feature is registered).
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

PARAM = "AdvancedHoleEnds"
ELEMENT = "Element depth"
ENDS = (ELEMENT, "Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface")
NEED_REF = ("Up To Vertex", "Up To Surface", "Offset From Surface")
BOX = "End Condition"
EPS = 1e-3


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _ah():
    from . import advancedhole
    return advancedhole


# ---------------------------------------------------------------- the fields
def _has_far(o):
    try:
        return bool(_ah().rows(o.Elements)[1])
    except Exception:
        return False


def fields():
    from .simplefeature import Field
    out = []
    for side, label in (("Near", "Near side"), ("Far", "Far side")):
        shown_side = (lambda o: True) if side == "Near" else _has_far
        end = lambda o, s=side: str(getattr(o, s + "End", ELEMENT))
        out += [
            Field(side + "End", "enum", "%s end condition" % label, ELEMENT, values=list(ENDS), box=BOX,
                  shown=shown_side,
                  tip="How the last %s element ends: its own depth, or up to the next face, a vertex or a face"
                      % label.lower()),
            Field(side + "EndRef", "pick", "%s: face, plane or vertex" % label, what=("Face", "Vertex"), optional=True,
                  box=BOX, shown=lambda o, e=end, sh=shown_side: sh(o) and e(o) in NEED_REF),
            Field(side + "Offset", "length", "%s offset distance" % label, 1.0, box=BOX,
                  shown=lambda o, e=end, sh=shown_side: sh(o) and e(o) == "Offset From Surface"),
            Field(side + "Reverse", "bool", "%s reverse offset" % label, False, box=BOX,
                  shown=lambda o, e=end, sh=shown_side: sh(o) and e(o) == "Offset From Surface"),
        ]
    return out


def extend(spec):
    """advancedhole.register: the End Condition group and its depths (switch on)."""
    if not enabled():
        return False
    if any(f.name == "NearEnd" for f in spec.fields):
        return True
    spec.fields = list(spec.fields) + fields()
    original = spec.compute
    spec.compute = lambda obj, base, orig=original: compute(obj, base, orig)
    return True


# ---------------------------------------------------------------- the depths
def _segments(base, start, way, through):
    """[(near, far)] distances along way from start where the line runs inside base, nearest first."""
    import Part
    line = Part.LineSegment(start, start + way * through).toShape()
    out = []
    for e in line.common(base).Edges:
        ts = sorted((v.Point - start).dot(way) for v in e.Vertexes)
        if ts:
            out.append((ts[0], ts[-1]))
    return sorted(out)


def reach(kind, top, way, base, through, ref=None, offset=0.0, reverse=False):
    """How far along way from top the stack ends for an end condition, else None."""
    import Part
    if kind == "Up To Next":
        segs = _segments(base, top + way * EPS, way, through)
        return segs[0][1] + EPS if segs else None
    if ref is None:
        return None
    if kind == "Up To Vertex":
        p = ref.Point if hasattr(ref, "Point") else (ref.Vertexes[0].Point if ref.Vertexes else None)
        if p is None:
            return None
        d = (p - top).dot(way)
        return d if d > EPS else None
    line = Part.LineSegment(top - way * through, top + way * through).toShape()
    try:
        hits = [(v.Point - top).dot(way) for v in line.section(ref).Vertexes]
    except Exception as _fw_err:
        _fw_log("advends.py:section", _fw_err)
        hits = []
    if not hits and ref.Faces:
        try:                       # a plane picked as a bounded face: its unbounded plane
            f = ref.Faces[0]
            n = f.normalAt(*f.Surface.parameter(f.CenterOfMass))
            if abs(n.dot(way)) > 1e-9:
                hits = [(f.CenterOfMass - top).dot(n) / n.dot(way)]
        except Exception as _fw_err:
            _fw_log("advends.py:plane", _fw_err)
    ahead = [h for h in hits if h > EPS]
    if not ahead:
        return None
    d = min(ahead)
    if kind == "Offset From Surface":
        d = d + offset if reverse else d - offset
    return d if d > EPS else None


def _line(kind, diameter, amount):
    return "%s %r %s" % (kind, float(diameter), "through" if amount is None else repr(float(amount)))


def ended(stack, depth, through, side="near"):
    """The stack with its last element's depth set so the stack reaches depth."""
    if not stack:
        return stack
    kind, diameter, _amount = stack[-1]
    if kind == "countersink":
        raise RuntimeError("A countersink cannot end the %s side at a face: add an element after it" % side)
    before = _ah()._profile(list(stack[:-1]) + [(kind, diameter, 0.0)], through)[1]
    own = depth - before
    if own < 0.01:
        raise RuntimeError("The %s side end condition is above the elements before the last one" % side)
    return list(stack[:-1]) + [(kind, diameter, own)]


def text_of(near, far):
    lines = [_line(*e) for e in near]
    if far:
        lines.append("far")
        lines += [_line(*e) for e in far]
    return "\n".join(lines)


class _As:
    """The feature as the Advanced Hole build reads it, with some properties replaced."""

    def __init__(self, obj, **over):
        self.__dict__["_obj"] = obj
        self.__dict__["_over"] = over

    def __getattr__(self, name):
        over = self.__dict__["_over"]
        return over[name] if name in over else getattr(self.__dict__["_obj"], name)


def _ref(obj, name):
    from . import simplefeature as sf
    got = sf.elements(obj, name)
    return got[0][1] if got else None


def _exit_point(top, down, base, through):
    import Part
    line = Part.LineSegment(top, top + down * through).toShape()
    hits = line.common(base)
    return max((v.Point for v in hits.Vertexes), key=lambda p: (p - top).Length) if hits.Vertexes else top + down * through


def compute(obj, base, original):
    """The Advanced Hole with the end conditions: each position built on its own with its last depths set."""
    near_kind = str(getattr(obj, "NearEnd", ELEMENT))
    far_kind = str(getattr(obj, "FarEnd", ELEMENT))
    if near_kind == ELEMENT and far_kind == ELEMENT:
        return original(obj, base)
    import Part
    ah = _ah()
    near, far = ah.parse(obj.Elements)
    if far_kind != ELEMENT and not far:
        far_kind = ELEMENT                  # a far end condition left set with no far side: nothing to end
    if near_kind == ELEMENT and far_kind == ELEMENT:
        return original(obj, base)
    picked = _ref(obj, "Face")
    if picked is None:
        return None, None
    face = picked
    center = face.CenterOfMass
    out = face.normalAt(*face.Surface.parameter(center))
    down = out * -1
    through = base.BoundBox.DiagonalLength * 2
    refs = {s: (_ref(obj, s + "EndRef") if k in NEED_REF else None) for s, k in (("Near", near_kind), ("Far", far_kind))}
    for s, k in (("Near", near_kind), ("Far", far_kind)):
        if k in NEED_REF and refs[s] is None:
            raise RuntimeError("Pick the face, plane or vertex the %s side goes up to" % s.lower())
    current, tools = base, []
    for point in ah._points(obj, face):
        top = point - out * out.dot(point - face.Surface.Position)
        n_stack, f_stack = list(near), list(far)
        if near_kind != ELEMENT and n_stack:
            d = reach(near_kind, top, down, base, through, refs["Near"],
                      float(getattr(obj, "NearOffset", 0.0)), bool(getattr(obj, "NearReverse", False)))
            if d is None:
                raise RuntimeError("The near side end condition is not ahead of the hole")
            n_stack = ended(n_stack, d, through, "near")
        if far_kind != ELEMENT and f_stack:
            bottom = _exit_point(top, down, base, through)
            d = reach(far_kind, bottom, out, base, through, refs["Far"],
                      float(getattr(obj, "FarOffset", 0.0)), bool(getattr(obj, "FarReverse", False)))
            if d is None:
                raise RuntimeError("The far side end condition is not ahead of the hole")
            f_stack = ended(f_stack, d, through, "far")
        proxy = _As(obj, Elements=text_of(n_stack, f_stack), Positions=None, PositionPoints=[point])
        result, tool = original(proxy, current)
        if result is not None:
            current = result
        if tool is not None:
            tools.append(tool)
    if not tools:
        return None, None
    return current, Part.makeCompound(tools)
