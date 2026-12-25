# SPDX-License-Identifier: LGPL-2.1-or-later
"""dimdisp-1127 (Menus): Display As Linear and Foreshorten on a sketch's diameter and radius dimensions.

SolidWorks 2024 (read 11-19, READ-LIST-1119 D3/D4):
- a diameter dimension's icon row is Display As Radius | Display As Diameter | Display As Linear | Preview, and its
  Display Options > lists Center Dimension, Display As Radius, Display As Linear, Show Parentheses, Foreshorten,
  Show as Inspection;
- a radius dimension's icon row has the same set, and its Display Options > lists Center Dimension, Display As
  Diameter, Show Parentheses, Foreshorten, Show as Inspection.

The choice is kept with the sketch as display flags (rcextras' FWDimDisplay, "<name>:DisplayAsLinear" and
"<name>:Foreshorten"), so drawings' model items can read it too. FreeCAD still owns the dimension (its value, the
double-click to edit, the drag): after each redraw, paint() reshapes FreeCAD's own label node (fwsketch/glyphs.paint
calls it), as fwsketch already does for the Symmetric relation:
- Display As Linear: the diameter becomes a linear dimension across the circle, with two extension lines;
- Foreshorten: the leader is cut short near the arc and ends in a zigzag, for a centre far away. A foreshortened
  diameter shows one arrow, from just past the centre.
No geometry or relation is added."""

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import math

import FreeCAD as App

LINEAR, FORESHORTEN = "DisplayAsLinear", "Foreshorten"
T_LINEAR, T_FORESHORTEN = "Display As Linear", "Foreshorten"
JOG_NODE = "FWDimJogs"
painted = {}            # {constraint index: "linear" | "foreshorten"} of the last paint, for checks


def _rcx():
    from . import rcextras
    return rcextras


def _rc():
    from . import rcmenus
    return rcmenus


def display_flags(sketch):
    x = _rcx()
    return set(x._flags(sketch, x.DISPLAY_PROP))


def display_key(c, index):
    """rcmenus._mark_key from the constraint already read in this paint."""
    return (c.Name or "#%d" % index) + ":"


def flag(sketch, index, name):
    try:
        return _rcx().display_flag(sketch, index, name)
    except Exception:
        return False


def side_projection(offset, radius):
    """A point beyond exactly one pair of tangents locates a linear diameter."""
    x, y = offset.x, offset.y
    if abs(x) > radius and abs(y) <= radius:
        return App.Vector(0, 1, 0), -x, y
    if abs(y) > radius and abs(x) <= radius:
        return App.Vector(1, 0, 0), y, x
    return None


def diameter_styles(sketch):
    from . import dimensionpm
    return dimensionpm.styles(sketch)


def diameter_projection(g, c, styles=None):
    """Positive axis, signed normal offset and position along the line."""
    if (c.LabelPosition, c.LabelDistance) == (10., 10.):
        # These are the two unset label fields on 26.3, not a ten-radian ray.
        return App.Vector(0, 1, 0), -1.65 * g.Radius, .77 * g.Radius
    ray = App.Vector(math.cos(c.LabelPosition), math.sin(c.LabelPosition), 0)
    # A size edit keeps the gap from the rim and the fractional position
    # between the two witness lines. A moved label overrides the anchor.
    if styles and c.Name:
        try:
            reference, angle, length = styles[c.Name]["linear_anchor"]
            if (0 < reference < math.inf and abs(angle - c.LabelPosition) < 1e-6
                    and math.isclose(length, c.LabelDistance, abs_tol=1e-6, rel_tol=1e-6)):
                side = side_projection(ray * (reference + length), reference)
                if side:
                    axis, gap, at = side
                    return (axis, math.copysign(g.Radius + (abs(gap) - reference), gap),
                            at * (g.Radius / reference))
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    offset = ray * (g.Radius + c.LabelDistance)
    # Display As Linear on an oblique leader outside both tangent pairs.
    return side_projection(offset, g.Radius) or (ray, 1.4 * g.Radius, 0.)


def diameter_layout(g, c, flat=False, styles=None, size=None):
    """The same extension lines in the sketch plane for preview and selection. "size": the height of the
    text, for arrowheads and a gap that go with it; without it they go with the circle."""
    axis, distance, position = diameter_projection(g, c, styles)
    r = g.Radius
    normal = App.Vector(-axis.y, axis.x, 0)
    a, b = g.Center - axis * r, g.Center + axis * r
    x, y = a + normal * distance, b + normal * distance
    tip = .09 * r if size is None else min(size, .24 * r)
    h, w = axis * tip, normal * ((.021 * r) if size is None else .22 * tip)
    runs = [(a, x, y, b), (x+h+w, x, x+h-w), (y-h+w, y, y-h-w)]
    heading = math.degrees(math.atan2(axis.y, axis.x))
    if heading > 90 or heading <= -90:
        heading += 180
        normal = -normal
    gap = (.19 if flat else .035) * r if size is None else (size if flat else .25 * size)
    return (x + y) * .5 + axis * position + normal * gap, heading, runs


def _set_flag(sketch, index, name, on):
    """Inside a history step: the flag on or off (the dimension gets its stable name first)."""
    x = _rcx()
    key = "%s:%s" % (_rc().stable_key(sketch, index), name)
    now = x._flags(sketch, x.DISPLAY_PROP)
    if on and key not in now:
        x._set_flags(sketch, x.DISPLAY_PROP, now + [key])
    elif not on and key in now:
        x._set_flags(sketch, x.DISPLAY_PROP, [k for k in now if k != key])


def _linked_value(sketch, index, name):
    """A radius and a diameter have different numeric values for the same geometry."""
    import re
    keys = [r"Constraints\[%d\]" % index]
    if name:
        keys.append(r"Constraints\." + re.escape(name) + r"(?!\w)")
        keys.append(r"Constraints\.<<" + re.escape(name) + ">>")
    path = "(?:%s)" % "|".join(keys)
    owner = "(?:%s|<<%s>>)" % (re.escape(sketch.Name), re.escape(sketch.Label))
    external = re.compile(r"(?<!\w)%s\.%s" % (owner, path))
    local = re.compile(r"(?<![\w.>])\.?%s" % path)
    for obj in [sketch] + sketch.InList:
        for target, expr in getattr(obj, "ExpressionEngine", ()) or ():
            if obj == sketch and (local.fullmatch(target) or local.search(expr or "")):
                return True
            if external.search(expr or ""):
                return True
    return False


def change_kind(sketch, index, kind):
    """Use the caller's transaction. Both radial modes measure the label offset from the rim."""
    import Sketcher
    from . import dimensionpm
    constraints = sketch.Constraints
    old = constraints[index]
    if old.Type not in ("Radius", "Diameter"):
        return
    want = "Diameter" if kind == "Linear" else kind
    if old.Type != want:
        if _linked_value(sketch, index, old.Name):
            import FreeCADGui as Gui
            message = "Changing radius or diameter would affect an equation. The dimension is unchanged."
            Gui.getMainWindow().statusBar().showMessage(message, 7000)
            raise ValueError(message)
        # Keep the index used by selection, the open panel and other relations.
        # Deleting and appending moves the dimension and resets both label coordinates.
        value = old.Value * (2.0 if want == "Diameter" else 0.5)
        new = Sketcher.Constraint(want, old.First, value)
        new.Name = old.Name
        constraints[index] = new
        sketch.Constraints = constraints
        if not old.Driving:
            sketch.setDriving(index, False)
        if not old.IsActive:
            sketch.setActive(index, False)
        if old.InVirtualSpace:
            sketch.setVirtualSpace(index, True)
        sketch.setLabelDistance(index, old.LabelDistance)
        sketch.setLabelPosition(index, old.LabelPosition)
    _set_flag(sketch, index, LINEAR, kind == "Linear")
    anchor = None
    if kind == "Linear":
        c = sketch.Constraints[index]
        anchor = [c.Value * .5, c.LabelPosition, c.LabelDistance]
    dimensionpm.set_style(sketch, index, leader=kind, linear_anchor=anchor)


def set_kind(sketch, index, kind):
    """Display As Radius / Diameter / Linear, as one history step."""
    rc = _rc()
    c = sketch.Constraints[index]
    want = "Diameter" if kind == "Linear" else kind
    text = {"Radius": rc.T_AS_RADIUS, "Diameter": rc.T_AS_DIAMETER, "Linear": T_LINEAR}[kind]
    if c.Type == want and flag(sketch, index, LINEAR) == (kind == "Linear"):
        return
    rc._sketch_transaction(sketch, text, lambda: change_kind(sketch, index, kind))


def toggle_linear(sketch, index):
    set_kind(sketch, index, "Diameter" if flag(sketch, index, LINEAR) else "Linear")


def toggle_foreshorten(sketch, index):
    on = not flag(sketch, index, FORESHORTEN)
    _rc()._sketch_transaction(sketch, T_FORESHORTEN, lambda: _set_flag(sketch, index, FORESHORTEN, on))


def display_options(sketch, index, items):
    """Display Options > of a radius or diameter dimension in SolidWorks' order (see the module text)."""
    rc = _rc()
    try:
        c = sketch.Constraints[index]
    except Exception:
        return items
    if c.Type not in ("Radius", "Diameter"):
        return items
    out = list(items)
    at = next((k for k, it in enumerate(out) if getattr(it, "key", "") == "DisplayAsDiameter"), None)
    if at is not None:
        other = "Radius" if c.Type == "Diameter" else "Diameter"
        out[at].run = lambda: set_kind(sketch, index, other)
        if c.Type == "Diameter":
            out.insert(at + 1, rc.action(LINEAR, T_LINEAR, lambda: toggle_linear(sketch, index),
                                         checked=flag(sketch, index, LINEAR)))
    fore = rc.action(FORESHORTEN, T_FORESHORTEN, lambda: toggle_foreshorten(sketch, index),
                     checked=flag(sketch, index, FORESHORTEN))
    at = next((k for k, it in enumerate(out) if getattr(it, "key", "") == "ShowAsInspection"), len(out))
    out.insert(at, fore)
    return out


def icon_row(sketch, index, out, pressed, icon, tip):
    """The radius / diameter / linear icon set over a radius or diameter dimension."""
    from . import contextbar
    rc = _rc()
    linear = flag(sketch, index, LINEAR) and sketch.Constraints[index].Type == "Diameter"
    for e in out:
        if e.key == "DisplayAsRadius":
            e.run = lambda: set_kind(sketch, index, "Radius")
        elif e.key == "DisplayAsDiameter":
            e.run = lambda: set_kind(sketch, index, "Diameter")
    out = list(out) + [contextbar.Entry("DisplayAsLinear", T_LINEAR, icon(T_LINEAR, "DIMENSIONS_LINEAR", "DIMENSIONS_HORIZ"),
                                        tip(T_LINEAR), lambda: set_kind(sketch, index, "Linear"))]
    if linear:
        pressed = (set(pressed) - {"DisplayAsDiameter"}) | {"DisplayAsLinear"}
    return out, pressed


# --- drawing ------------------------------------------------------------------------------------------
def _parent_and_group(view):
    from .fwsketch import glyphrows
    return glyphrows.find(view)


def _drop_jogs(parent):
    for k in range(parent.getNumChildren() - 1, -1, -1):
        try:
            if parent.getChild(k).getName().getString() == JOG_NODE:
                parent.removeChild(k)
        except Exception as _fw_err:
            _fw_log("dimdisplay.py:drop", _fw_err)


def _pixel(view):
    """Model length of one screen pixel (the sketch faces the screen while it is edited)."""
    try:
        a, b = view.getPoint(0, 0), view.getPoint(100, 0)
        return max((a - b).Length / 100.0, 1e-9)
    except Exception:
        return 0.05


def _zigzag(j, d, px):
    """A jog at j, going on along -d (towards the centre): SolidWorks' foreshortened leader."""
    n = (-d[1], d[0])
    step, side = 5.0 * px, 6.0 * px
    return [(j[0], j[1]),
            (j[0] - d[0] * step + n[0] * side, j[1] - d[1] * step + n[1] * side),
            (j[0] - d[0] * 2 * step - n[0] * side, j[1] - d[1] * 2 * step - n[1] * side),
            (j[0] - d[0] * 3 * step, j[1] - d[1] * 3 * step)]


def paint(view, sketch):
    """Reshapes FreeCAD's label of each flagged radius or diameter dimension (after each redraw)."""
    painted.clear()
    parent, group = _parent_and_group(view)
    if parent is None:
        return painted
    _drop_jogs(parent)
    flags = display_flags(sketch)
    # A pending Smart Dimension is transient until its placing click.
    from .fwsketch import toolbase
    tool = toolbase.active()
    pending = getattr(tool, "_side_diameter", None)
    if pending is not None and (tool.sketch != sketch or pending not in tool.indexes):
        pending = None
    if pending is None and not any(f.endswith(":" + LINEAR) or f.endswith(":" + FORESHORTEN) for f in flags):
        return painted
    geometry = styles = None
    px = _pixel(view)
    jogs, z = [], 0.0
    for i, c in enumerate(sketch.Constraints):
        if c.Type not in ("Radius", "Diameter") or i >= group.getNumChildren():
            continue
        key = display_key(c, i)
        linear = c.Type == "Diameter" and (i == pending or key + LINEAR in flags)
        fore = key + FORESHORTEN in flags
        if not (linear or fore):
            continue
        sep = group.getChild(i)
        try:
            if sep.getNumChildren() < 1 or sep.getChild(0).getTypeId().getName().getString() != "SoDatumLabel":
                continue
            label = sep.getChild(0)
            if label.pnts.getNum() < 2:
                continue
            p0, p1 = tuple(label.pnts[0]), tuple(label.pnts[1])
            length = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            if length < 1e-9:
                continue
            d = ((p1[0] - p0[0]) / length, (p1[1] - p0[1]) / length)
            z = p0[2]
            if linear:
                import Part
                if geometry is None:
                    geometry = sketch.Geometry
                g = geometry[c.First] if c.First >= 0 else None
                label.set("datumtype DISTANCE")
                if isinstance(g, Part.Circle):
                    if styles is None:
                        styles = diameter_styles(sketch)
                    axis, gap, at = diameter_projection(g, c, styles)
                    a, b = g.Center - axis * g.Radius, g.Center + axis * g.Radius
                    label.pnts.set1Value(0, a.x, a.y, z)
                    label.pnts.set1Value(1, b.x, b.y, z)
                    label.param1.setValue(gap)
                    label.param2.setValue(at)
                else:
                    label.param1.setValue(0.5 * length + max(0.2 * length, 25 * px))
                    label.param2.setValue(0.0)
                painted[i] = "linear"
                continue
            if c.Type == "Radius":
                keep = min(0.6 * length, 60 * px)
                j = (p1[0] - d[0] * keep, p1[1] - d[1] * keep)
            else:
                label.set("datumtype RADIUS")
                past = min(0.25 * length, 25 * px)
                m = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
                j = (m[0] - d[0] * past, m[1] - d[1] * past)
            label.pnts.set1Value(0, j[0], j[1], z)
            jogs.append((_zigzag(j, d, px), tuple(label.textColor.getValue()), label.lineWidth.getValue()))
            painted[i] = "foreshorten"
        except Exception as _fw_err:
            _fw_log("dimdisplay.py:paint", _fw_err)
    if jogs:
        from pivy import coin
        node = coin.SoSeparator()
        node.setName(JOG_NODE)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        node.addChild(pick)
        node.addChild(light)
        for jog, colour, width in jogs:        # each in its dimension's colour (picked, clashing ...)
            sep = coin.SoSeparator()
            col = coin.SoBaseColor()
            col.rgb = colour
            style = coin.SoDrawStyle()
            style.lineWidth = width
            co = coin.SoCoordinate3()
            co.point.setValues(0, len(jog), [(p[0], p[1], z) for p in jog])
            ls = coin.SoLineSet()
            ls.numVertices.setValue(len(jog))
            for n in (col, style, co, ls):
                sep.addChild(n)
            node.addChild(sep)
        parent.addChild(node)
    return painted


ANGLE_NODE = "FreeWorksAngleText"


def _angle_scale(view, sketch):
    """Only replace the ordinary angle label while looking at the sketch face on."""
    from . import featuredims
    if featuredims.flat_to_screen():
        return None
    normal = sketch.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))
    if normal.dot(App.Vector(*view.getViewDirection())) > -0.99999:
        return None
    return _pixel(view)


def _arc_text(layout, text, scale, colour, width, key):
    from pivy import coin
    point, heading, runs = layout
    group = coin.SoSeparator()
    # The separator belongs to the constraint. Keep the cache with it, not in
    # a global map holding scene objects after an edit or an Undo.
    info = coin.SoInfo()
    info.string = key
    pick = coin.SoPickStyle()
    pick.style = coin.SoPickStyle.UNPICKABLE
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    ink = coin.SoBaseColor()
    ink.rgb = colour
    style = coin.SoDrawStyle()
    style.lineWidth = width
    coords = coin.SoCoordinate3()
    arc = runs[0]
    coords.point.setValues(0, len(arc), [tuple(p) for p in arc])
    lines = coin.SoLineSet()
    lines.numVertices.setValue(len(arc))
    pos = coin.SoTranslation()
    pos.translation = tuple(point)
    rot = coin.SoRotation()
    rot.rotation.setValue(*App.Rotation(App.Vector(0, 0, 1), heading).Q)
    font = coin.SoFont()
    font.name = "Arial"
    font.size = scale
    value = coin.SoAsciiText()
    value.justification = coin.SoAsciiText.CENTER
    value.string.setValue(text)
    for child in (info, pick, light, ink, style, coords, lines, pos, rot, font, value):
        group.addChild(child)
    return group


def _angle_switch(label, group, spaces):
    """Hide the old text immediately when Sketcher rewrites the dimension.

    Keep this connection in the scene. Undo and drag can redraw the native
    label before the next PropertyManager refresh.
    """
    from pivy import coin
    switch = coin.SoSwitch()
    switch.setName(ANGLE_NODE)
    switch.addChild(group)
    switch.addChild(coin.SoSeparator())
    changed = coin.SoOnOff()
    if not changed.on.connectFrom(label.string) or not switch.whichChild.connectFrom(changed.isOn):
        return None
    label.string.setValue(spaces)
    changed.off.touch()
    return switch


def angle_label(view, sketch, c, sep, label, text):
    """Draw a tangent value. The full-size native label remains the drag and edit target."""
    from . import previewstyle
    from .fwsketch import glyphrows
    old = sep.getChild(1) if sep.getNumChildren() == 2 else None
    if old is not None and old.getName() != ANGLE_NODE:
        return False
    if old is None and sep.getNumChildren() != 1:
        return False
    previous = old.getChild(0) if old is not None else None
    key = previous.getChild(0).string.getValue().getString() if previous is not None else ""
    width = float(key.split("|", 1)[0]) if key else label.lineWidth.getValue()
    try:
        if not text or c.First < 0 or c.Second < 0 or not c.Driving or not c.IsActive:
            return False
        if c.InVirtualSpace or abs(c.LabelPosition) > 1e-6 or label.strikethrough.getValue():
            return False
        if not hasattr(sketch, "_angle_px"):
            sketch._angle_px = _angle_scale(view, sketch)
        if not sketch._angle_px:
            return False
        size = label.size.getValue()
        scale = 1.16 * size * sketch._angle_px
        if scale <= 0 or 2 * c.LabelDistance * c.Value < scale * (len(text) + 2):
            return False
        colour = tuple(label.textColor.getValue().getValue())
        token = str(width) + "|" + repr((text, colour, round(scale, 7), c.Value,
                                        c.LabelDistance, tuple(label.pnts[0]),
                                        label.param2.getValue(), c.First, c.Second))
        stroke = max(1.0, width * .5)
        # Preserve the full-size native text hit area. Reducing the font
        # removes the arrowheads and makes a double-click miss the dimension.
        spaces = " " * (2 * len(text))
        if token != key or old.whichChild.getValue() != 0 or str(label.string[0]) != spaces:
            layout = previewstyle._angle_layout(sketch.Geometry, c, scale, False)
            if layout is None:
                return False
            group = _arc_text(layout, text, scale, colour, stroke, token)
            switch = _angle_switch(label, group, spaces)
            if switch is None:
                return False
            try:
                if old is None:
                    sep.addChild(switch)
                else:
                    sep.replaceChild(1, switch)
            except Exception:
                label.string.setValue(text)
                raise
            glyphrows.changed(sep)
        if label.lineWidth.getValue() != stroke:
            label.lineWidth = stroke
        old = None
        return True
    finally:
        if old is not None:
            if not str(label.string[0]).strip():
                label.string.setValue(str(previous.getChild(previous.getNumChildren() - 1).string[0]))
            label.lineWidth = width
            sep.removeChild(1)
            glyphrows.changed(sep)
