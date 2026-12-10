# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a feature control frame attached to a dimension.

In SolidWorks a geometric tolerance can be attached to a dimension: select the dimension and click Geometric
Tolerance (or click the dimension's text with the Geometric Tolerance PM open) and the frame goes right under the
dimension's text, without a leader, and moves with the dimension wherever its text is dragged or its view goes
(the everyday position tolerance under a hole callout "⌀6.60 THRU"). Here a frame could only be put on the sheet
or on a model edge with a leader: under a dimension it was a loose symbol that stayed behind when the
dimension's text was moved.

On:
- with the Geometric Tolerance PM open, a first click on a dimension's text (within the text's height and a few
  mm of its centre) places the frame under that text, with no leader;
- with one dimension selected when the PM opens, the PM says so and the first click places the frame under that
  dimension, wherever the click is;
- the frame keeps the dimension (hidden SWGtolDim) and its place from the dimension's text (SWGtolDimAt); on the
  sheet tick it goes back there when the dimension's text or view moved. A frame whose dimension was deleted
  stays where it is, no longer attached.

Off by default until the PC check passes: Preferences parameter "GtolAttachDimension" (Mod/FreeWorks/Drawings) =
True, read live (off: clicks place frames as before; frames already attached keep following). install()
(drawannot calls it when it loads) wraps GeometricTolerancePanel.build and sheet_click, and drawattach.follow_scale.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "GtolAttachDimension"
DIM = "SWGtolDim"
AT = "SWGtolDimAt"
REACH_X = 12.0          # sheet mm either side of a dimension text's centre that count as its text
GAP = 0.6               # sheet mm between the dimension's text and the frame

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


def _is_dim(o):
    return o is not None and getattr(o, "TypeId", "") == "TechDraw::DrawViewDimension"


def font_size(dim, DA):
    try:
        return float(dim.ViewObject.Fontsize)
    except Exception:
        return float(DA.TEXT_SIZE)


def label(dim):
    """The dimension text's centre on the sheet."""
    from . import drawings as D
    view = next((v for v, _s in (dim.References2D or [])), None)
    x0, y0 = D.view_position(view) if view is not None else (0.0, 0.0)
    return x0 + float(dim.X), y0 + float(dim.Y)


def dimension_at(DA, page, p):
    """The dimension whose text is under sheet point p, else None."""
    best = None
    for o in list(getattr(page, "Views", []) or []):
        if not _is_dim(o):
            continue
        try:
            vo = getattr(o, "ViewObject", None)
            if vo is not None and not vo.Visibility:
                continue
            x, y = label(o)
            h = font_size(o, DA)
            dx, dy = abs(p[0] - x), abs(p[1] - y)
            if dx <= REACH_X and dy <= h * 0.75:
                d = dx + dy
                if best is None or d < best[0]:
                    best = (d, o)
        except Exception as error:
            _fw_log("drawgtoldim hit", error)
    return best[1] if best else None


def under(DA, dim):
    """Where a frame goes under dim's text (its centre, sheet mm)."""
    x, y = label(dim)
    return x, y - (font_size(dim, DA) / 2.0 + DA.TEXT_SIZE + GAP)


def attach(s, dim, p):
    for name, kind, doc in ((DIM, "App::PropertyString", "the dimension the frame is attached to"),
                            (AT, "App::PropertyVector", "the frame's place from the dimension's text")):
        if name not in s.PropertiesList:
            s.addProperty(kind, name, "FreeCAD", doc)
            try:
                s.setPropertyStatus(name, ["Hidden"])
            except Exception as error:
                _fw_log("drawgtoldim hide", error)
    x, y = label(dim)
    setattr(s, DIM, dim.Name)
    setattr(s, AT, App.Vector(p[0] - x, p[1] - y, 0))


def place_on(panel, dim):
    """The PM's frame placed under dim, attached to it. The symbol, or None."""
    DA = panel._fw_da
    p = under(DA, dim)
    s = panel.place(p, None)
    if s is None:
        return None
    o = getattr(s, "_o", s)
    attach(o, dim, p)
    panel.made.append(s)
    if getattr(panel, "layer", None) is not None and not getattr(o, "SWLayer", ""):
        try:
            from . import drawpmparts as PP
            if PP.layer_of(panel) != PP.NONE_LAYER:
                PP.apply_layer(o, PP.layer_of(panel))
        except Exception as error:
            _fw_log("drawgtoldim layer", error)
    panel.doc.recompute()
    return s


def follow(doc):
    """Frames back under their dimensions' text. Returns those moved."""
    moved = []
    for s in list(doc.Objects):
        name = getattr(s, DIM, "") if DIM in getattr(s, "PropertiesList", ()) else ""
        if not name:
            continue
        try:
            dim = doc.getObject(name)
            if not _is_dim(dim):
                setattr(s, DIM, "")                  # the dimension was deleted: the frame stays, on its own
                continue
            x, y = label(dim)
            off = getattr(s, AT)
            tx, ty = x + off.x, y + off.y
            if abs(float(s.X) - tx) > 1e-6 or abs(float(s.Y) - ty) > 1e-6:
                s.X, s.Y = tx, ty
                moved.append(s)
        except Exception as error:
            _fw_log("drawgtoldim follow", error)
    return moved


def install(DA):
    if getattr(DA, "_fw_gtol_dim", False):
        return
    P = DA.GeometricTolerancePanel
    build0, click0 = P.build, P.sheet_click

    def build(self, _build0=build0):
        _build0(self)
        self._fw_da = DA
        self._fw_pre = None
        if not enabled():
            return
        try:
            import FreeCADGui as Gui
            dims = [x.Object for x in Gui.Selection.getSelectionEx("", 0) if _is_dim(x.Object)]
            if len(dims) == 1:
                self._fw_pre = dims[0]
                self.say("Click to place the frame under %s (it is attached to the dimension)."
                         % dims[0].Label)
            else:
                self.say("Build the feature control frame, then click where it points and where it goes, or "
                         "click a dimension's text to attach the frame to it.")
        except Exception as error:
            _fw_log("drawgtoldim build", error)

    def sheet_click(self, p, _click0=click0):
        if enabled() and getattr(self, "editing", None) is None and self.tip is None and \
                not getattr(self, "_jogs", None):
            try:
                dim = getattr(self, "_fw_pre", None)
                if dim is not None and getattr(dim, "Document", None) is not self.doc:
                    dim = None
                self._fw_pre = None
                dim = dim or dimension_at(DA, self.page, p)
                if dim is not None and place_on(self, dim) is not None:
                    self.say("Frame attached to %s. Click another dimension's text or where a frame points, or OK."
                             % dim.Label)
                    return True
            except Exception as error:
                _fw_log("drawgtoldim click", error)
        return _click0(self, p)
    P.build, P.sheet_click = build, sheet_click
    from . import drawattach as ATT
    scale0 = ATT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        return list(changed or []) + follow(doc)            # attached frames follow, switch on or off
    ATT.follow_scale = follow_scale
    DA._fw_gtol_dim = True
