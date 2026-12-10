# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a revision cloud drawn in a drawing view follows that view's scale.

In SolidWorks a revision cloud made in a view belongs to the view: move the view and it goes along, change the
view's scale and the cloud grows or shrinks with the view so it still rings the same area of the part, its arcs
kept at the Maximum arc radius and its line as set. Here clouds already moved with their view (drawattach), but a
scale change left the cloud its old size and place, ringing the wrong area.

On, a cloud attached to a view (drawattach's SWAttachedTo) whose outline is kept (drawcloudedit's SWCloudGeom)
remembers the view's scale and its centre in the view's geometry (SWCloudK, SWCloudCentre) the first time the
sheet tick sees it. When the view's scale changes, the outline is scaled by as much, drawn again with the same
arc size and line (Revision Cloud PM settings, else Document Properties), and put back over its area. A cloud on
the sheet (not attached to a view), or one made before its outline was kept, is left as it is.

Off by default until the PC check passes: Preferences parameter "RevisionCloudViewScale" (Mod/FreeWorks/Drawings)
= True, read live. install() (drawannot calls it when it loads) wraps drawattach.follow_scale (the sheet tick's
scale step).
"""

import json
import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "RevisionCloudViewScale"
K = "SWCloudK"
CENTRE = "SWCloudCentre"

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


def scaled(geom, f):
    """The cloud outline scaled by f about its centre."""
    g = dict(geom)
    if g.get("pts"):
        g["pts"] = [[x * f, y * f] for x, y in g["pts"]]
    else:
        g["w"] = float(g.get("w", 5.0)) * f
        g["h"] = float(g.get("h", 5.0)) * f
    return g


def draw(DA, s, geom):
    """The cloud drawn again from geom at its place, with its own arc size and line."""
    from . import drawcloudedit as CE, drawannotedit as AE
    look = CE._look(s)
    arc = float(look.get("arc", 3.0))
    shape = geom.get("shape", "Rectangle")
    pts = CE.outline(geom, shape, arc)
    width, dash = CE.stroke(s.Document, look)
    body = '<path d="%s" fill="none" stroke="#000" stroke-width="%g"%s/>' % (DA.cloud_path(pts, 2 * arc), width, dash)
    reach = max(math.hypot(x, y) for x, y in pts) + arc
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    if page is None:
        return False
    at = (float(s.X), float(s.Y))
    AE._redraw(s, lambda: DA.svg_symbol(page, "RevisionCloud", body, reach, at, s.Label, "RevisionCloud"))
    setattr(s, CE.GEOM, json.dumps(geom))
    if shape in ("Rectangle", "Ellipse"):
        s.SWCloud = "%s %g x %g" % (shape, 2 * geom.get("w", 0), 2 * geom.get("h", 0))
    return True


def _prop(s, name, kind, tip):
    if name not in s.PropertiesList:
        s.addProperty(kind, name, "FreeCAD", tip)
        s.setPropertyStatus(name, ["Hidden"])


def follow_cloud(DA, s):
    """s brought to its view's scale. True when it changed."""
    from . import drawviews as DV, drawings as D, drawcloudedit as CE
    doc = s.Document
    v = doc.getObject(getattr(s, "SWAttachedTo", "") or "")
    geom = CE._geom(s)
    if v is None or not geom:
        return False
    k = float(DV.view_scale(v) or 0.0)
    if k <= 0:
        return False
    x0, y0 = D.view_position(v)
    if K not in s.PropertiesList or CENTRE not in s.PropertiesList:
        _prop(s, K, "App::PropertyFloat", "the view scale the cloud was drawn at")
        _prop(s, CENTRE, "App::PropertyVector", "the cloud's centre in its view's geometry")
        s.SWCloudK = k
        s.SWCloudCentre = App.Vector((float(s.X) - x0) / k, (float(s.Y) - y0) / k, 0)
        return False
    k0 = float(s.SWCloudK)
    if k0 <= 0 or abs(k - k0) < 1e-9:
        return False
    c = s.SWCloudCentre
    s.X, s.Y = x0 + c.x * k, y0 + c.y * k
    draw(DA, s, scaled(geom, k / k0))
    s.SWCloudK = k
    if "SWAttachAt" in s.PropertiesList:
        s.SWAttachAt = App.Vector(float(v.X), float(v.Y), 0)
    return True


def follow_clouds(DA, doc):
    out = []
    for s in list(doc.Objects):
        if getattr(s, "SWAnnotation", "") != "RevisionCloud" or s.TypeId != "TechDraw::DrawViewSymbol":
            continue
        try:
            if follow_cloud(DA, s):
                out.append(s)
        except Exception as error:
            _fw_log("drawcloudscale follow", error)
    return out


def install(DA):
    from . import drawattach as AT
    if getattr(AT, "_fw_cloud_scale", False):
        return
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        if enabled():
            changed = list(changed or []) + follow_clouds(DA, doc)
        return changed
    AT.follow_scale = follow_scale
    AT._fw_cloud_scale = True
