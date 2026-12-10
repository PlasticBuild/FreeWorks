# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a datum target on the far side of the part has a dashed leader, and a target area keeps to its
view's scale.

- Far side: ASME Y14.5 and SolidWorks' Datum Target PM draw the leader of a target on the hidden (far) side of
  the part dashed, so near- and far-side targets read apart. Here every target leader was solid.
- Target area at the view's scale: a circular or rectangular target area is drawn on the part at the view's scale
  (its size in model mm). Here it was drawn once at the scale of that moment: scale the view and the area kept
  its old size on the sheet while the part grew or shrank under it (the target's place already follows its edge:
  drawdatumedge).

On, the Datum Target PM's Leader group has "Far side (hidden leader)": the leader is drawn dashed (the target
point / area stays as it is). Its control is named SWDatumTarget*, so pick-to-edit keeps it. And a target with a
circular or rectangular area and kept PM settings remembers its view's scale (hidden SWTargetK); on the sheet
tick (drawattach.follow_scale), when that scale changed, the target is drawn again through its own PM settings
(drawsymleader.draw_to, as a leader-end drag draws it), so its area is the right size again.

Off by default until the PC check passes: Preferences parameter "DatumTargetFarSide" (Mod/FreeWorks/Drawings) =
True (the control is there when the PM opens with it on; the scale follow reads it live). install() (drawannot
calls it when it loads) wraps DatumTargetPanel's build and place, and drawattach.follow_scale.
"""

import json
import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DatumTargetFarSide"
K = "SWTargetK"
HIDDEN_DASH = "2.5,1.2"
R = 5.0                    # DatumTargetPanel's symbol radius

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


def leader_svg(DA, p, tip, symbol, bent):
    """The solid leader DatumTargetPanel.place draws (the same text), None when it draws none."""
    tx, ty = DA._rel(p, tip)
    L = math.hypot(tx, ty)
    r0 = R if symbol else 0.0
    if bent and abs(tx) > r0 + 4:
        sx = (r0 + 4) * (1 if tx > 0 else -1)
        return '<path d="M%g 0 L%g 0 L%g %g" fill="none" stroke="#000" stroke-width="%g"/>' % (
            r0 * (1 if tx > 0 else -1), sx, tx, ty, DA.STROKE)
    if L > r0:
        return '<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="%g"/>' % (
            tx * r0 / L, ty * r0 / L, tx, ty, DA.STROKE)
    return None


def dashed(svg):
    return svg.replace('stroke-width=', 'stroke-dasharray="%s" stroke-width=' % HIDDEN_DASH, 1)


def _view_of(DA, s, tip):
    from . import drawviews as DV
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    return DV.view_at(page, tip) if page is not None else None


def follow_one(DA, s):
    from . import drawviews as DV
    try:
        data = json.loads(getattr(s, "SWPMSettings", "") or "{}")
    except ValueError:
        return False
    tip = data.get("tip")
    kind = str(getattr(s, "SWTarget", "")).split(" ")[0]
    if not tip or kind not in ("Circle", "Rectangle"):
        return False
    view = _view_of(DA, s, tip)
    if view is None:
        return False
    k = float(DV.view_scale(view) or 1.0)
    if K not in s.PropertiesList:
        s.addProperty("App::PropertyFloat", K, "FreeCAD", "the view scale the target area was drawn at")
        try:
            s.setPropertyStatus(K, ["Hidden"])
        except Exception as error:
            _fw_log("drawtargetside hide", error)
        setattr(s, K, k)
        return False
    if abs(float(getattr(s, K)) - k) < 1e-9:
        return False
    from . import drawsymleader as SL
    try:
        SL.draw_to(DA, s, (float(tip[0]), float(tip[1])))
    finally:
        SL.done(s)
    setattr(s, K, k)
    return True


def follow_doc(DA, doc):
    out = []
    for s in list(doc.Objects):
        if getattr(s, "SWAnnotation", "") != "DatumTarget":
            continue
        try:
            if follow_one(DA, s):
                out.append(s)
        except Exception as error:
            _fw_log("drawtargetside follow", error)
    return out


def install(DA):
    if getattr(DA, "_fw_target_side", False):
        return
    from PySide import QtWidgets
    P = DA.DatumTargetPanel
    build0, place0 = P.build, P.place

    def build(self, _build0=build0):
        _build0(self)
        self.far = None
        if not enabled():
            return
        try:
            box = self.bent.parentWidget()
            self.far = QtWidgets.QCheckBox("Far side (hidden leader)", box)
            self.far.setObjectName("SWDatumTargetFarSide")
            self.far.setToolTip("The target is on the far side of the part: its leader is drawn dashed")
            box.layout().addWidget(self.far)
        except Exception as error:
            _fw_log("drawtargetside build", error)

    def place(self, p, tip, _place0=place0):
        s = _place0(self, p, tip)
        far = getattr(self, "far", None)
        if s is None or far is None or not far.isChecked() or tip is None:
            return s
        try:
            o = getattr(s, "_o", s)
            solid = leader_svg(DA, p, tip, self.symbol.isChecked(), self.bent.isChecked())
            if solid and solid in o.Symbol:
                o.Symbol = o.Symbol.replace(solid, dashed(solid), 1)
        except Exception as error:
            _fw_log("drawtargetside place", error)
        return s
    P.build, P.place = build, place
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        if enabled():
            changed = list(changed or []) + follow_doc(DA, doc)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_target_side = True
