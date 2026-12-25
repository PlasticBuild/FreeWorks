# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Centerline PM also takes a single cylindrical or conical face. Click inside a view on a
cylinder, a hole or a cone seen from the side (between its outline edges, not on an edge) and its centerline goes
along its axis, past its ends by the Centerlines extension, as Auto Insert would put it for that one face. Faces on
the same axis that touch (a counterbore and its hole, a stepped shaft) share the one centerline, as in Auto Insert.

Before this a centerline needed two straight edges clicked one after the other (or Select View for all of them).

On by default. Switch: Preferences parameter "CenterlineFacePick" (Mod/FreeWorks/Drawings) =
True. A click on a straight edge still starts the two-edge centerline. install() (drawannot calls it when it loads)
wraps CenterlinePanel.sheet_click.
"""

import FreeCAD as App

from . import cosmeticsafe

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CenterlineFacePick"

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def axes(view):
    """[(direction, point, [(lo, hi, radius)] of each face, [(lo, hi)] merged)] of the view's cylinder and cone axes
    seen from the side (view geometry, unscaled, centred; lo / hi along direction from point); the merged spans join
    the faces on one axis that touch."""
    from . import drawannot as DA, drawviews as DV
    V = App.Vector
    out = []
    for o in DV.source_shapes(view):
        try:
            faces = DA.shown_shape(o).Faces
        except Exception:
            continue
        for f in faces:
            srf = f.Surface
            kind = type(srf).__name__
            if kind not in ("Cylinder", "Cone"):
                continue
            try:
                u0, u1, v0, v1 = f.ParameterRange
                a3 = f.valueAt((u0 + u1) / 2, v0)
                b3 = f.valueAt((u0 + u1) / 2, v1)
                ax = srf.Axis
                c = srf.Center if hasattr(srf, "Center") else srf.Apex
                r = max(((a3 - c) - ax * ax.dot(a3 - c)).Length,      # the face's largest radius (a cone's
                        ((b3 - c) - ax * ax.dot(b3 - c)).Length)       # wide end)
                a3 = c + ax * ax.dot(a3 - c)
                b3 = c + ax * ax.dot(b3 - c)
            except Exception:
                continue
            pa, pb = DA._project(view, a3), DA._project(view, b3)
            d = pb - pa
            if d.Length < 1e-6:
                continue                            # seen end-on: a center mark's job
            d = d * (1.0 / d.Length)
            if d.x < -1e-9 or (abs(d.x) < 1e-9 and d.y < 0):
                d = d * -1.0
            span = tuple(sorted((0.0, (pb - pa).dot(d))))
            for line in out:
                n = V(-line[0].y, line[0].x, 0)
                if abs(abs(line[0].dot(d)) - 1) < 1e-6 and abs((pa - line[1]).dot(n)) < 1e-4:
                    t = (pa - line[1]).dot(line[0])
                    line[2].append([t + span[0], t + span[1], r])
                    break
            else:
                out.append([d, pa, [[span[0], span[1], r]]])
    for line in out:
        line[2].sort()
        merged = []
        for lo, hi, _r in line[2]:
            if merged and lo <= merged[-1][1] + 1e-6:
                merged[-1][1] = max(merged[-1][1], hi)
            else:
                merged.append([lo, hi])
        line.append([tuple(m) for m in merged])
        line[2] = [tuple(f) for f in line[2]]
    return [tuple(line) for line in out]


def face_at(view, g):
    """(direction, point, lo, hi) of the cylinder / cone axis span whose side-on outline holds geometry point g
    (the nearest axis when several do), else None."""
    best = None
    for d, p0, faces, merged in axes(view):
        q = g - p0
        t = q.dot(d)
        off = abs(q.x * d.y - q.y * d.x)
        for lo, hi, r in faces:                     # the face's own outline (its radius) holds g
            if lo - 1e-6 <= t <= hi + 1e-6 and off <= r + 1e-6 and (best is None or off < best[0]):
                m = next((s for s in merged if s[0] - 1e-6 <= t <= s[1] + 1e-6), (lo, hi))
                best = (off, d, p0, m[0], m[1])
    return best[1:] if best else None


def centerline_on_face(view, g, over=None):
    """The centerline of the face under g. Returns its tag, "" when the face already has one, None when g is on
    no such face."""
    from . import drawannot as DA, drawviews as DV
    got = face_at(view, g)
    if got is None:
        return None
    d, p0, lo, hi = got
    over = DA.CENTERLINE_OVER[0] if over is None else over
    k = DV.view_scale(view)
    a, b = p0 + d * (lo - over / k), p0 + d * (hi + over / k)
    for s, e in DA._centerline_ends(view):
        if (abs(s.x - a.x) < 1e-3 and abs(s.y - a.y) < 1e-3 and abs(e.x - b.x) < 1e-3 and abs(e.y - b.y) < 1e-3) or \
                (abs(s.x - b.x) < 1e-3 and abs(s.y - b.y) < 1e-3 and abs(e.x - a.x) < 1e-3 and abs(e.y - a.y) < 1e-3):
            return ""
    tag = DA._styled(view, cosmeticsafe.line(view, a, b))
    DA._keep(view, "SWCenterlines", [tag])
    return tag


def face_click(panel, p):
    """A Centerline PM click on a face (not an edge): its centerline. True when it handled the click."""
    from . import drawannot as DA, drawviews as DV
    if panel.auto.isChecked() or panel.first is not None:
        return None                                 # Select View, or the second of two edges: as before
    view = DV.any_view_at(panel.page, p)
    if view is None:
        return None
    g = DV.to_geometry(view, p)
    k = DV.view_scale(view)
    hit = DA.line_at(view, g, 2.0 / k)
    if hit is not None and not any((hit[1] - s).Length < 1e-3 and (hit[2] - e).Length < 1e-3 or
                                   (hit[1] - e).Length < 1e-3 and (hit[2] - s).Length < 1e-3
                                   for s, e in DA._centerline_ends(view)):
        return None                                 # on an edge (not on a centerline): the two-edge centerline
    with DA.quiet_view(view):
        tag = centerline_on_face(view, App.Vector(g[0], g[1], 0))
    if tag is None:
        return None
    if tag == "":
        panel.say("That face already has a centerline. Click another face, or two edges.")
        return True
    panel.doc.recompute()
    panel.say("Centerline added. Click another face, or two edges, or OK.")
    return True


def install(cls):
    if getattr(cls, "_fw_face", False):
        return
    click0 = cls.sheet_click

    def sheet_click(self, p, _click0=click0):
        if enabled():
            try:
                if face_click(self, p):
                    return True
            except Exception as error:
                _fw_log("drawclface click", error)
        return _click0(self, p)
    cls.sheet_click = sheet_click
    cls._fw_face = True
