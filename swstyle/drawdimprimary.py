# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the drawing Dimension PM's Primary Value changes the model.

In SolidWorks the Primary Value box of a model dimension (one Model Items brought in) shows its name in the
model (D1@Sketch1) and its value, and typing a new value there changes the part: the part rebuilds and the
drawing follows. Before this our Primary Value was read-only text ("Label@view"); only a double-click (the
Modify box) changed the part.

On, for a model dimension (drawselect.model_sketch / model_feature find its sketch constraint or feature
property):
- the name box shows its model name, "<constraint>@<sketch>" or "<property>@<feature>";
- the value box takes a new value (Enter or leaving the box). A plain number uses the displayed unit and a
  unit may be typed ("1 in", "30 deg"). The part takes it as one undo step ("Modify") in the part document, and
  the part and the drawing recompute;
- Cancel puts the model value back (as SolidWorks' Cancel does), OK keeps it. With the part in the drawing's own
  document the change is part of the PM's one undo step;
- a value the part can't take (a sketch that fails to solve, a bad number) is put back, and the PM says why.
A driven model dimension, or one the drawing measured itself (not from the model), keeps its value read-only,
with a tooltip saying why (no dead control: the box only shows the value, as it did).

On by default. Switch: Preferences parameter "DimensionPrimaryValueEdit"
(Mod/FreeWorks/Drawings) = True, read when the PM opens. install() (drawdimpm calls it when it loads) wraps
DimensionPanel's __init__ and _end.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DimensionPrimaryValueEdit"
DRIVEN_TIP = "A driven dimension shows a value; it cannot be changed."
REFERENCE_TIP = "This dimension is measured in the drawing, not taken from the model; its value cannot be changed here."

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


class Source:
    """Where a drawing dimension's value lives in the model: a sketch constraint or a feature property."""

    def __init__(self, dim):
        from . import drawselect as DS
        self.sketch, self.ci = DS.model_sketch(dim)
        self.feature, self.prop = (None, None) if self.sketch is not None else DS.model_feature(dim)

    def found(self):
        return self.sketch is not None or self.feature is not None

    def owner(self):
        return self.sketch if self.sketch is not None else self.feature

    def load(self, drawing_doc):
        """The part loaded whole, so that it can be saved with the new value. False when it could not be."""
        from . import drawmodeldocs
        now = drawmodeldocs.whole(drawing_doc, self.owner())
        if now is None:
            return False
        if self.sketch is not None:
            self.sketch = now
        else:
            self.feature = now
        return True

    def driving(self):
        if self.sketch is not None:
            return bool(self.sketch.Constraints[self.ci].Driving)
        return self.feature is not None

    def is_angle(self):
        if self.sketch is not None:
            return self.sketch.Constraints[self.ci].Type == "Angle"
        q = getattr(self.feature, self.prop, None)
        return "deg" in str(getattr(q, "Unit", "")).lower() or "Angle" in self.prop

    def name(self):
        o = self.owner()
        if self.sketch is not None:
            c = self.sketch.Constraints[self.ci].Name or "D%d" % (self.ci + 1)
            return "%s@%s" % (c, o.Label)
        return "%s@%s" % (self.prop, o.Label)

    def get(self):
        """The model value (a Quantity)."""
        if self.sketch is not None:
            return self.sketch.getDatum(self.ci)
        return getattr(self.feature, self.prop)

    def set(self, q):
        if self.sketch is not None:
            from .fwsketch import modifybox
            modifybox.set_datum(self.sketch, self.ci, q, self.sketch.Constraints[self.ci].Type)
        else:
            setattr(self.feature, self.prop, q)


def parse(text, angle, unit=("mm", 1.)):
    """Parse in the displayed unit, with the same explicit units and fractions as sketch input."""
    from . import unitbox
    t = str(text).strip()
    if angle:
        value = unitbox.parse(t.replace("°", " deg"), unit="deg")
    else:
        value = unitbox.parse_length(t, *unit)
    if value is None:
        raise ValueError(t)
    return App.Units.Quantity(value, App.Units.Angle if angle else App.Units.Length)


def rebuild(src, drawing_doc):
    """The part recomputed, its dependents with it, then the drawing's views. True when the part solved."""
    owner = src.owner()
    part = owner.Document
    owner.touch()
    part.recompute()
    bad = "Invalid" in owner.State or "Error" in owner.State
    for o in part.Objects:
        if owner in getattr(o, "OutListRecursive", []):
            o.touch()
    part.recompute()
    if drawing_doc is not None and drawing_doc is not part:
        for o in drawing_doc.Objects:
            if o.TypeId.startswith("TechDraw::DrawView"):
                o.touch()
        drawing_doc.recompute()
    return not bad


def _say(panel, text):
    try:
        from . import drawings as D
        D._status(text)
    except Exception as error:
        _fw_log("drawdimprimary status", error)
    try:
        panel.value.setToolTip(text)
    except Exception as error:
        _fw_log("drawdimprimary tip", error)


def apply_value(panel, text=None):
    """The typed Primary Value into the model. True when the part took it."""
    src = getattr(panel, "_fw_primary", None)
    if src is None or panel.closing:
        return False
    unit = getattr(panel, "_fw_primary_input", None) if text is None else None
    panel._fw_primary_input = None
    if text is None:
        text = panel.value.text()
        if not panel.value.isModified() and text == getattr(panel, "_primary_display", None):
            panel.show_value()  # leaving a rounded display must never round the actual constraint
            return True
    try:
        q = parse(text, src.is_angle(), unit or panel.primary_unit())
    except Exception as error:
        _say(panel, "Not a value: %s" % error)
        panel.show_value()
        return False
    old = src.get()
    try:
        if abs(float(q.Value) - float(old.Value)) < 1e-9:
            panel.show_value()
            return True
    except Exception as error:
        _fw_log("drawdimprimary compare", error)
    if not src.load(panel.doc):
        _say(panel, "The part could not be opened, so its value was not changed.")
        panel._fw_primary = None                # its part is closed now
        panel.value.setReadOnly(True)
        return False
    part = src.owner().Document
    if getattr(panel, "_fw_primary_old", None) is None:
        panel._fw_primary_old = old             # what Cancel puts back
    same = part is panel.doc
    if same:
        # the part is in the drawing's own document: the change joins the PM's undo step (Cancel aborts it)
        if not panel.started:
            panel.doc.openTransaction("Dimension")
            panel.started = True
    else:
        part.openTransaction("Modify")
    try:
        src.set(q)
        ok = rebuild(src, panel.doc)
    except Exception as error:
        ok = False
        _fw_log("drawdimprimary set", error)
    if not ok:
        try:
            src.set(old)
            rebuild(src, panel.doc)
        except Exception as error:
            _fw_log("drawdimprimary put back", error)
        if not same:
            part.commitTransaction()
        _say(panel, "The part could not take %s; its value was put back." % text)
        panel.show_value()
        return False
    if not same:
        part.commitTransaction()
    panel.show_value()
    panel.value.setToolTip("")
    return True


def setup(panel):
    """The Primary Value of a model dimension made editable (called when the PM opens)."""
    if getattr(panel, "others", None):
        return                                   # several dimensions: the group is hidden
    src = Source(panel.dim)
    if not src.found():
        panel.value.setToolTip(REFERENCE_TIP)
        return
    panel.name.setText(src.name())
    if not src.driving():
        panel.value.setToolTip(DRIVEN_TIP)
        return
    if src.get().Unit not in (App.Units.Length, App.Units.Angle):
        return
    panel._fw_primary = src
    panel._fw_primary_old = None
    panel._fw_primary_input = None
    panel.show_value()

    from . import unitbox

    def started(text, replace):
        if not text:
            panel._fw_primary_input = None
        elif replace or panel._fw_primary_input is None:
            panel._fw_primary_input = panel.primary_unit()
    unitbox.watch_input(panel.value, started)
    panel.value.setReadOnly(False)
    panel.value.setToolTip("Type a new value to change the model; Enter applies it.")
    panel.value.editingFinished.connect(lambda: apply_value(panel))


def put_back(panel):
    """Cancel: the model value the PM opened with."""
    src = getattr(panel, "_fw_primary", None)
    old = getattr(panel, "_fw_primary_old", None)
    if src is None or old is None:
        return
    part = src.owner().Document
    if part is panel.doc:
        src.set(old)                             # the PM's own undo step: its abort takes the rest back
        rebuild(src, panel.doc)
    else:
        part.openTransaction("Modify")
        try:
            src.set(old)
            rebuild(src, panel.doc)
        finally:
            part.commitTransaction()
    panel._fw_primary_old = None


def install(host):
    P = host.DimensionPanel
    if getattr(P, "_fw_primary_edit", False):
        return
    init0, end0 = P.__init__, P._end

    def __init__(self, dim, others=(), _init0=init0):
        _init0(self, dim, others)
        if enabled():
            try:
                setup(self)
            except Exception as error:
                _fw_log("drawdimprimary setup", error)

    def _end(self, keep, _end0=end0):
        if not keep and not self.closing:
            try:
                put_back(self)
            except Exception as error:
                _fw_log("drawdimprimary cancel", error)
        return _end0(self, keep)
    P.__init__, P._end = __init__, _end
    P._fw_primary_edit = True
