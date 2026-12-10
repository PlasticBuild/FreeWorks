# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: sensors in an assembly (Sensors folder > Add Sensor in an assembly).

- Mass Properties: the assembly's mass, volume, surface area, center of mass and bounding box, over its shown
  components as the assembly places them (or the components picked), each component with its own part's material;
- Interference Detection: the volume where components overlap (each pair of different components; or among the
  components picked), the alert usually "Is greater than 0";
- Proximity (assembly only): the clearance between the first component picked and the others picked (or all the
  other shown components): the closest distance between them, 0 when they touch or overlap, the alert usually
  "Is less than" a clearance. It is measured again at every rebuild, so dragging or re-mating a component that comes
  too close sets the alert (the sensor's warning mark, the alert balloon, the Report view message).
- Picks on a component (a face of a part in the assembly) take the whole component, as SolidWorks does.

Before this a sensor in an assembly read nothing: the components are links with no shape of their own, so Mass
Properties read 0 and Interference Detection never alerted; there was no Proximity sensor.

Off by default until the PC check passes: Preferences parameter "AssemblySensors" (Mod/FreeWorks/Sensors) = True.
install() (sensorpm calls it when it loads) wraps sensorpm.value, watched, display_scale and SensorPanel's
__init__, picked and accept. A part's sensors take the old path unchanged.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Sensors"
PARAM = "AssemblySensors"
PROXIMITY = "Proximity"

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


# --------------------------------------------------------------------------- the assembly's components
def assembly(doc):
    try:
        from . import asmcore
        return asmcore.assembly_of(doc)
    except Exception as error:
        _fw_log("sensorasm assembly", error)
        return None


def components(doc):
    """The assembly's shown components."""
    asm = assembly(doc)
    if asm is None:
        return []
    try:
        from . import asmcore
        comps = list(asmcore.components(asm))
    except Exception as error:
        _fw_log("sensorasm components", error)
        comps = [o for o in asm.OutList if o.TypeId == "App::Link"]
    out = []
    for c in comps:
        vo = getattr(c, "ViewObject", None)
        if vo is not None and not vo.Visibility:
            continue
        out.append(c)
    return out


def shape_of(comp):
    """The component's solids as the assembly places it (None when it has none)."""
    import Part
    try:
        s = Part.getShape(comp, "", needSubElement=False, transform=True)
        pl = App.Placement()
        g = comp.getParentGeoFeatureGroup()
        while g is not None:
            pl = App.Placement(g.Placement).multiply(pl)
            g = g.getParentGeoFeatureGroup()
        if not pl.isIdentity():
            s = s.copy()
            s.transformShape(pl.toMatrix())
        return s if not s.isNull() and s.Solids else None
    except Exception as error:
        _fw_log("sensorasm shape", error)
        return None


def density_of(comp, fallback):
    """kg/mm^3 of the component's own part (its material)."""
    base = getattr(comp, "LinkedObject", None) or comp
    try:
        from . import material
        d = material.density(base.Document)
        return float(d) * 1e-9 if d else fallback
    except Exception:
        return fallback


def watched_components(obj):
    """The sensor's components: those picked (that still exist) or every shown one."""
    doc = obj.Document
    picked = [b for b in (getattr(obj, "Bodies", None) or []) if b is not None and b.Document == doc]
    return picked or components(doc)


def is_assembly_sensor(obj):
    return enabled() and assembly(obj.Document) is not None


# --------------------------------------------------------------------------- values
def mass_value(obj, prop):
    """A mass property over the components (mm, mm^2, mm^3, kg, kg/mm^3)."""
    fallback = float(getattr(obj, "Density", 7.85e-6) or 7.85e-6)
    rows = []
    for c in watched_components(obj):
        s = shape_of(c)
        if s is not None:
            rows.append((s, density_of(c, fallback)))
    if not rows:
        return 0.0
    vol = sum(s.Volume for s, _d in rows)
    mass = sum(s.Volume * d for s, d in rows)
    if prop == "Volume":
        return vol
    if prop == "Mass":
        return mass
    if prop == "Density":
        return mass / vol if vol else 0.0
    if prop == "Surface Area":
        return sum(s.Area for s, _d in rows)
    if prop.startswith("Center of Mass"):
        c = App.Vector()
        for s, d in rows:
            for so in s.Solids:
                c += so.CenterOfMass * (so.Volume * d)
        c = c * (1.0 / mass) if mass else c
        return getattr(c, prop[-1].lower())
    box = rows[0][0].BoundBox
    for s, _d in rows[1:]:
        box.add(s.BoundBox)
    return {"Length": box.XLength, "Width": box.YLength, "Height": box.ZLength}.get(prop.split()[-1], 0.0)


def interference_value(obj):
    """mm^3 where two different components overlap."""
    shapes = [s for s in (shape_of(c) for c in watched_components(obj)) if s is not None]
    vol = 0.0
    for i in range(len(shapes)):
        for j in range(i + 1, len(shapes)):
            a, b = shapes[i], shapes[j]
            try:
                if a.BoundBox.intersect(b.BoundBox):
                    vol += a.common(b).Volume
            except Exception as error:
                _fw_log("sensorasm common", error)
    return vol


def proximity_value(obj):
    """mm between the first component picked and the others (0 when touching or overlapping); None when there
    is nothing to measure."""
    doc = obj.Document
    picked = [b for b in (getattr(obj, "Bodies", None) or []) if b is not None and b.Document == doc]
    if not picked:
        return None
    first = shape_of(picked[0])
    others = picked[1:] or [c for c in components(doc) if c != picked[0]]
    best = None
    for c in others:
        s = shape_of(c)
        if first is None or s is None:
            continue
        try:
            if first.BoundBox.intersect(s.BoundBox) and first.common(s).Volume > 1e-9:
                return 0.0
            d = first.distToShape(s)[0]
        except Exception as error:
            _fw_log("sensorasm distance", error)
            continue
        best = d if best is None else min(best, d)
    return best


def component_of(doc, obj, sub):
    """The top-level component a pick is on: the link picked, or the first link in the pick's path."""
    asm = assembly(doc)
    if asm is None or obj is None:
        return None
    if obj in components(doc) or obj in asm.OutList:
        return obj
    for part in str(sub or "").split(".")[:-1]:
        c = doc.getObject(part)
        if c is not None and (c in asm.OutList or c in components(doc)):
            return c
    return None


# --------------------------------------------------------------------------- into sensorpm
def install(SP):
    if getattr(SP, "_fw_asm_sensors", False):
        return
    value0, watched0, scale0, missing0 = SP.value, SP.watched, SP.display_scale, SP.missing

    def missing(obj, _missing0=missing0):
        if getattr(obj, "SensorType", "") == PROXIMITY:
            return "pick the component to watch (and the ones to keep clear of)"
        return _missing0(obj)

    def value(obj, _value0=value0):
        kind = getattr(obj, "SensorType", "") or "Mass Properties"
        if kind == PROXIMITY:
            return proximity_value(obj) if enabled() else None
        if is_assembly_sensor(obj):
            if kind == "Mass Properties":
                return mass_value(obj, getattr(obj, "Property", "Mass"))
            if kind == "Interference Detection":
                return interference_value(obj)
        return _value0(obj)

    def watched(obj, _watched0=watched0):
        if getattr(obj, "SensorType", "") == PROXIMITY:
            return "Clearance"
        return _watched0(obj)

    def display_scale(doc, kind, prop, _scale0=scale0):
        if kind == PROXIMITY:
            k, unit = _scale0(doc, "Mass Properties", "Bounding Box Length")
            return k, unit
        return _scale0(doc, kind, prop)
    SP.value, SP.watched, SP.display_scale, SP.missing = value, watched, display_scale, missing
    _panel(SP)
    SP._fw_asm_sensors = True


def _panel(SP):
    P = SP.SensorPanel
    init0, picked0, accept0 = P.__init__, P.picked, P.accept

    def __init__(self, doc, sensor=None, _init0=init0):
        _init0(self, doc, sensor)
        if not (enabled() and assembly(doc) is not None):
            return
        try:
            self.type.blockSignals(True)
            for t in ("Simulation Data", "Costing Data"):      # part-only types: not offered in an assembly
                i = self.type.findText(t)
                if i >= 0 and (sensor is None or sensor.SensorType != t):
                    self.type.removeItem(i)
            if self.type.findText(PROXIMITY) < 0:
                self.type.addItem(PROXIMITY)
            if sensor is not None and getattr(sensor, "SensorType", "") == PROXIMITY:
                self.type.setCurrentText(PROXIMITY)
            self.type.blockSignals(False)
            self.picks.setToolTip("Components: click them in the view (Proximity: the first one is watched "
                                  "against the others, or against every other component when it is the only one)")
            self._show(sensor is None)
        except Exception as error:
            _fw_log("sensorasm panel", error)

    def picked(self, obj, sub, _picked0=picked0):
        if enabled() and assembly(self.doc) is not None and self.type.currentText() != "Measurement":
            comp = component_of(self.doc, obj, sub)
            if comp is not None:
                return _picked0(self, comp, "")
        return _picked0(self, obj, sub)

    def accept(self, _accept0=accept0):
        if self.type.currentText() != PROXIMITY:
            return _accept0(self)
        return accept_proximity(SP, self)
    P.__init__, P.picked, P.accept = __init__, picked, accept


def accept_proximity(SP, panel):
    """OK on a Proximity sensor (the page's own OK knows only the part types)."""
    from . import evaluate2
    import FreeCADGui as Gui
    from PySide import QtWidgets
    doc = panel.doc
    if not panel.picked_bodies:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), SP.TITLE, "Pick the component to watch first.")
        return False
    doc.openTransaction("Edit Sensor" if panel.sensor is not None else "Sensor")
    try:
        s = panel.sensor
        if s is None:
            s = doc.addObject("App::FeaturePython", "Sensor")
            evaluate2.Sensor(s)
        SP.ensure(s)
        s.SensorType = PROXIMITY
        s.Bodies = list(panel.picked_bodies)
        s.References = []
        s.Dimension = s.Measurement = s.SimProperty = s.CostProperty = ""
        s.Alert = panel.alert.isChecked()
        s.Operator = panel.rule.currentText()
        k, _unit = panel.scale()
        s.Limit1, s.Limit2 = panel.l1.value() / k, panel.l2.value() / k
        if panel.sensor is None:
            s.Label = "Sensor - Proximity"
        s.touch()
        doc.recompute()
    finally:
        doc.commitTransaction()
    panel.made = s
    panel._close()
    return True
