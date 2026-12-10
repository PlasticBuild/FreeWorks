# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a Hole Table lists holes and slots, not every arc of the view.

A SolidWorks Hole Table lists the holes of the face or edges picked: round holes (full circles), and slots, one
row each, tagged, located at the slot's centre, sized by width and length, with THRU or its depth. Here the table read every circle and
arc of the view: a plate's rounded corners came in as holes (a "⌀10.00" for each R5 corner), and a slot came in
as two holes, one for each end cap, with no row for the slot itself.

On, a Hole Table (and its Next View rows) takes only full circles as holes, then lists the view's slots after
them: a tag group of their own (the next letter, or the next numbers), X LOC / Y LOC of the slot's centre (the
middle of its centre line or of its centre-path arc) from the table's origin, and SIZE "width X length" (the
length end to end, over both caps) for a straight slot, "width X R path radius, sweep°" for an arc slot, then THRU or "↧ depth" read from the
model at its end cap as a hole's is (the depth leaves with Document Properties' Show hole depth off). Combine
same sizes and Combine same tags group slots of one size as they do holes; a Holes box pick takes a slot when one
of its cap centres or its centre is picked. Fillets and other partial arcs are left out.

Off by default until the PC check passes: Preferences parameter "HoleTableSlots" (Mod/FreeWorks/Drawings) = True,
read live (off: the table as before). install() (drawannot calls it when it loads) wraps drawtables.hole_rows,
at once when drawtables is loaded, else on the first sheet tick (drawattach.follow_scale).
"""

import math
import re
import sys

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "HoleTableSlots"
TOL = 1e-4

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


def _line_along(DA, view, c1, c2, r):
    """True when the view has a straight side of the slot c1-c2 (a line parallel to it, r off its centre line)."""
    d = c2 - c1
    n = d.Length
    if n < 1e-9:
        return False
    u = (d.x / n, d.y / n)
    for _i, e in DA.edges(view):
        try:
            if type(e.Curve).__name__ not in ("Line", "LineSegment") or len(e.Vertexes) < 2:
                continue
            p, q = e.Vertexes[0].Point, e.Vertexes[-1].Point
            ex, ey = q.x - p.x, q.y - p.y
            L = math.hypot(ex, ey)
            if L < 1e-9 or abs(ex * u[1] - ey * u[0]) / L > 1e-6:
                continue
            off = abs((p.x - c1.x) * u[1] - (p.y - c1.y) * u[0])
            if abs(off - r) < TOL:
                return True
        except Exception as error:
            _fw_log("drawholeslots side", error)
    return False


def _arc_path(DA, view, c1, c2, r):
    """(path centre, path radius, start angle, sweep) of an arc slot with caps c1, c2, else None."""
    for _i, e in DA.edges(view):
        cv = e.Curve
        if type(cv).__name__ != "Circle" or e.isClosed() or len(e.Vertexes) < 2:
            continue
        C = App.Vector(cv.Center.x, cv.Center.y, 0)
        R1, R2 = (c1 - C).Length, (c2 - C).Length
        if R1 < 1e-6 or abs(R1 - R2) > TOL:
            continue
        if abs(cv.Radius - (R1 + r)) > TOL and abs(cv.Radius - (R1 - r)) > TOL:
            continue
        a1 = math.atan2(c1.y - C.y, c1.x - C.x)
        a2 = math.atan2(c2.y - C.y, c2.x - C.x)
        sw = (a2 - a1) % (2 * math.pi)
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        am = (math.atan2(m.y - C.y, m.x - C.x) - a1) % (2 * math.pi)
        if am > sw:
            a1, sw = a2, 2 * math.pi - sw
        return C, R1, a1, sw
    return None


def slots(DA, view):
    """[(centre, size key, size text pieces, cap centres)] of the view's slots."""
    out = []
    for pair in DA.round_edges(view)["slots"]:
        (_i1, c1, r), (_i2, c2, _r2) = pair
        c1, c2 = App.Vector(c1.x, c1.y, 0), App.Vector(c2.x, c2.y, 0)
        if _line_along(DA, view, c1, c2, r):
            mid = (c1 + c2) * 0.5
            out.append((mid, ("line", round(2 * r, 6), round((c2 - c1).Length + 2 * r, 6)), (c1, c2)))
            continue
        arc = _arc_path(DA, view, c1, c2, r)
        if arc is not None:
            C, R, a0, sw = arc
            am = a0 + sw / 2.0
            mid = App.Vector(C.x + R * math.cos(am), C.y + R * math.sin(am), 0)
            out.append((mid, ("arc", round(2 * r, 6), round(R, 6), round(math.degrees(sw), 4)), (c1, c2)))
    return out


def depth_of(DA, view, cap, r, digits):
    """" THRU", " ↧ depth" or "" for the slot whose end cap is the circle cap, r: read from the model's cylinder
    face at the cap as a hole's is (Document Properties' Show hole depth off: the depth is left out)."""
    try:
        text = DA._hole_text(view, cap, r)
    except Exception as error:
        _fw_log("drawholeslots depth", error)
        return ""
    if "THRU" in text:
        return " THRU"
    m = re.search(r"↧\s*([0-9.]+)", text)
    if not m:
        return ""
    try:
        if not bool(DA._doc_row(view.Document, "Hole Callout", "Show hole depth", True)):
            return ""
    except Exception as error:
        _fw_log("drawholeslots depth row", error)
    return " ↧ %.*f" % (digits, float(m.group(1)))


def size_text(key, digits):
    f = lambda v: "%.*f" % (digits, v)
    if key[0] == "line":
        return "%s X %s" % (f(key[1]), f(key[2])) + key[3]
    return "%s X R%s, %s°" % (f(key[1]), f(key[2]), ("%.2f" % key[3]).rstrip("0").rstrip(".")) + key[4]


def _digits(rows):
    """The decimals the table writes locations at (read off a row it wrote), None when it has no row yet."""
    for r in rows:
        if len(r) > 1 and r[0] != "TAG" and r[1]:
            s = str(r[1])
            return len(s.split(".", 1)[1]) if "." in s else 0
    return None


def _picked(pick, s):
    if not pick:
        return True
    pts = [s[0]] + list(s[2])
    return any(math.hypot(p.x - q.x, p.y - q.y) < 1e-3 for p in pts for q in pick)


def slot_rows(DA, DT, DV, view, origin, rows, tags, control="Alpha", start="A", combine_sizes=False,
              combine_tags=False, picked=None, digits=None):
    """The slot rows to put after the holes', and their tags."""
    found = [s for s in slots(DA, view) if _picked(picked, s)]
    if not found:
        return [], []
    if digits is None:
        digits = _digits(rows)
    if digits is None:
        try:
            digits = DT.radius_digits(view.Document)
        except Exception:
            digits = 2
    found = [(mid, key + (depth_of(DA, view, caps[0], key[1] / 2.0, digits),), caps) for mid, key, caps in found]
    numeric = control == "Numerical"
    used = [t for t, _c, _r in tags]
    if numeric:
        nums = [int(t) for t in used if str(t).isdigit()]
        count = (max(nums) + 1) if nums else (int(start) if str(start).isdigit() else 1)
    else:
        letters = [str(t).rstrip("0123456789") for t in used if t]
        letter = DV._next_letter(max(letters, key=lambda s: (len(s), s))) if letters else \
            ((str(start) or "A")[:1].upper() if str(start)[:1].isalpha() else "A")
    width = len(rows[0]) if rows else (5 if combine_sizes else 4)
    fx = lambda v: "%.*f" % (digits, 0.0 if abs(v) < 0.5 * 10 ** -digits else v)
    out, out_tags = [], []
    keys = sorted({s[1] for s in found}, key=lambda k: (k[0], k[1:]))
    for gi, key in enumerate(keys):
        same = sorted([s for s in found if s[1] == key], key=lambda s: (-s[0].y, s[0].x))
        for n, (mid, _k, _caps) in enumerate(same):
            if combine_tags:
                tag = str(count + gi) if numeric else letter
            elif numeric:
                tag = str(count)
                count += 1
            else:
                tag = "%s%d" % (letter, n + 1)
            row = [tag, fx(mid.x - origin.x), fx(mid.y - origin.y), size_text(key, digits)]
            if combine_sizes:
                if n == 0:
                    row.append(str(len(same)))
                else:
                    row[3] = ""
                    row.append("")
            row += [""] * (width - len(row))
            out.append(row)
            out_tags.append((tag, mid, key[1] / 2.0))
        if not numeric:
            letter = DV._next_letter(letter)
    return out, out_tags


def _wrap_tables(DA):
    from . import drawtables as DT, drawviews as DV
    if getattr(DT, "_fw_hole_slots", False):
        return
    rows0 = DT.hole_rows

    def hole_rows(view, origin, control="Alpha", start="A", combine_sizes=False, combine_tags=False, picked=None,
                  ansi=False, header=True, _rows0=rows0):
        if not enabled():
            return _rows0(view, origin, control, start, combine_sizes, combine_tags, picked, ansi, header)
        circles0 = DA.circles

        def circles(v, _circles0=circles0):
            if v is not view:
                return _circles0(v)
            full = DA.round_edges(v)["holes"]
            return [(i, c, r) for i, c, r in _circles0(v)
                    if any(abs(r - rr) < 1e-6 and (c - cc).Length < 1e-6 for _j, cc, rr in full)]
        DA.circles = circles                        # holes are full circles: fillets and slot caps left out
        try:
            rows, tags = _rows0(view, origin, control, start, combine_sizes, combine_tags, picked, ansi, header)
        finally:
            DA.circles = circles0
        try:
            more, more_tags = slot_rows(DA, DT, DV, view, origin, rows, tags, control, start, combine_sizes,
                                        combine_tags, picked)
            rows, tags = list(rows) + more, list(tags) + more_tags
        except Exception as error:
            _fw_log("drawholeslots rows", error)
        return rows, tags
    DT.hole_rows = hole_rows
    DT._fw_hole_slots = True


def install(DA):
    if getattr(DA, "_fw_hole_slots", False):
        return
    pkg = DA.__name__.rsplit(".", 1)[0]
    if pkg + ".drawtables" in sys.modules:
        try:
            _wrap_tables(DA)
        except Exception as error:
            _fw_log("drawholeslots wrap", error)
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        try:
            _wrap_tables(DA)                         # loaded by now: the sheet is open
        except Exception as error:
            _fw_log("drawholeslots wrap", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_hole_slots = True
