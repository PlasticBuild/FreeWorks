# SPDX-License-Identifier: LGPL-2.1-or-later
"""A conflicting or redundant relation no longer turns the whole sketch yellow.

FreeCAD 1.1.4 paints EVERY curve and point of a sketch in InvalidSketchColor while the sketch has a
conflicting, redundant or malformed constraint, so the under-defined blue, the fully defined black and
the construction lines all go the same yellow (View/display sketch pass 11-27, gap G1). SolidWorks
keeps the colours of the geometry the clash does not touch; only the clashing items change.

While a sketch is open, a sensor on each of its curve and point colour lists puts each entry FreeCAD
painted InvalidSketchColor back to the colour it has without the clash: fully defined
(FullyConstraintElementColor, from the solver's own list of free parameters), construction
(ConstructionColor) or under defined (EditedEdgeColor). Selected and pre-selected items, and the
relations drawn red, are left as FreeCAD paints them. Only the colours in the scene change; nothing in
the document or the settings. Mod/<look> SketchKeepColoursOnConflict false turns it off.

Cost (Reviewer 11-27, vdp195): FreeCAD writes the colour lists many times per solve, so a sensor call must be
cheap. The colour and point lists are found once when the sensors are attached, each sensor looks only at
the solver status before scanning its list for yellow, and the sketch's
own facts (free geometry, layers, fixed points, colours) are read once per event-loop turn.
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
import FreeCADGui as Gui
from PySide import QtCore

VIEW = "User parameter:BaseApp/Preferences/View"
SETTING = "SketchKeepColoursOnConflict"
TOL = 0.004             # colour match (Coin keeps floats)
POLL_MS = 400

_state = {"timer": None, "sketch": None, "sensors": [], "busy": False, "mats": {}, "fields": {}, "coords": {},
          "turn": None}


ENTITY_SETTING = "SketchClashEntityColours"    # off by default (r1 sketch relations UI, 12-04)


def _entity_colours_on():
    """SOLIDWORKS draws the sketch entities of an over-defining relation in the over-defined colour and
    those of a relation it cannot solve in the not-solved colour; the rest keep blue / black. Off by
    default until a side-by-side SOLIDWORKS read confirms it: then only the clash glyphs are coloured
    and every entity keeps its own state colour (as before)."""
    try:
        from . import paths
        return paths.params().GetBool(ENTITY_SETTING, False)
    except Exception:
        return False


def _clash_geometry(sketch):
    """{geometry id: (r, g, b)} for the sketch's own geometry in a clashing relation: not solvable
    (FreeCAD's ConflictingConstraints) wins over over-defining (RedundantConstraints). Empty when off."""
    if not _entity_colours_on():
        return {}
    try:
        from .fwsketch import scene
        over, unsolved = scene.conflict_color(), scene.unsolvable_color()
        conflicting = set(sketch.ConflictingConstraints)        # FreeCAD counts from 1 there
        redundant = set(sketch.RedundantConstraints)
        constraints = sketch.Constraints
    except Exception as _fw_err:
        _fw_log("sketchconflict.py:clash_geometry", _fw_err)
        return {}
    out = {}
    for colour, numbers in ((over, redundant - conflicting), (unsolved, conflicting)):
        for number in numbers:
            if not 1 <= number <= len(constraints):
                continue
            c = constraints[number - 1]
            for attr in ("First", "Second", "Third"):
                g = getattr(c, attr, -2000)
                if isinstance(g, int) and g >= 0:
                    out[g] = colour
    return out


def _enabled():
    try:
        from . import paths
        return paths.params().GetBool(SETTING, True)
    except Exception:
        return True


def _colour(key, default):
    u = App.ParamGet(VIEW).GetUnsigned(key, default)
    return (((u >> 24) & 255) / 255.0, ((u >> 16) & 255) / 255.0, ((u >> 8) & 255) / 255.0)


def _same(a, b):
    return all(abs(x - y) <= TOL for x, y in zip(a, b))


def _editing():
    """The sketch open for editing, else None."""
    try:
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc is not None else None
        obj = getattr(vp, "Object", None)
        if obj is not None and obj.isDerivedFrom("Sketcher::SketchObject"):
            return obj
    except Exception:
        return None
    return None


def _free_geometry(sketch):
    """Ids of the geometry that is not fully defined (the solver's free parameters); None when unknown."""
    try:
        return {g for g, _pos in sketch.getGeometryWithDependentParameters()}
    except Exception:
        return None


def _materials(root):
    """{name: (SoMaterial, SoCoordinate3 or None)} of the edit root's curve and point colour lists."""
    from pivy import coin
    out = {}
    sa = coin.SoSearchAction()
    sa.setType(coin.SoMaterial.getClassTypeId())
    sa.setInterest(coin.SoSearchAction.ALL)
    sa.setSearchingAll(True)
    sa.apply(root)
    paths = sa.getPaths()
    for i in range(paths.getLength()):
        node = paths.get(i).getTail()
        name = node.getName().getString()
        if name.startswith("CurvesMaterials") or name.startswith("PointsMaterials"):
            out[name] = coin.cast(node, "SoMaterial")
    return out


def _curve_ids(sketch, construction):
    """The ids of the sketch's own curves FreeCAD draws in one layer list, in its order (normal or
    construction; points are drawn as points, not curves)."""
    out = []
    for i, g in enumerate(sketch.Geometry):
        if g.TypeId == "Part::GeomPoint":
            continue
        try:
            is_con = bool(sketch.getConstruction(i))
        except Exception:
            is_con = False
        if is_con == construction:
            out.append(i)
    return out


def _coords_for(name, root):
    """The point list drawn with the colour list `name` (PointsMaterials_0 -> PointsCoordinate0)."""
    from pivy import coin
    node = _state["coords"].get(name)
    if node is not None:
        return [tuple(c.getValue()) for c in node.point.getValues()]
    want = "PointsCoordinate" + name.split("_")[-1]
    sa = coin.SoSearchAction()
    sa.setName(coin.SbName(want))
    sa.setInterest(coin.SoSearchAction.FIRST)
    sa.setSearchingAll(True)
    sa.apply(root)
    path = sa.getPath()
    if path is None:
        return None
    node = coin.cast(path.getTail(), "SoCoordinate3")
    if name in _state["mats"]:
        _state["coords"][name] = node           # kept with the watched lists (dropped by _detach)
    return [tuple(c.getValue()) for c in node.point.getValues()]


def _fixed_vertices(sketch, free):
    """Sketch-plane (x, y) of every end, centre or point of geometry the solver says is fully defined."""
    out = []
    for i in range(len(sketch.Geometry)):
        if i in free:
            continue
        for pos in (1, 2, 3):
            try:
                p = sketch.getPoint(i, pos)
            except Exception:
                continue
            out.append((p.x, p.y))
    return out


def _has_invalid(mat, invalid, field=None):
    """True when the colour list has an entry in the clash colour (field: the list's diffuseColor, kept at
    attach: pivy's field lookup by name costs more than the scan)."""
    try:
        values = (field if field is not None else mat.diffuseColor).getValues()
        # Coin rewrites these arrays even on hover. Test RGB directly
        # without a generator, zip and Python call for every vertex.
        r, g, b = invalid
        for color in values:
            x, y, z = color.getValue()
            if abs(x - r) <= TOL and abs(y - g) <= TOL and abs(z - b) <= TOL:
                return True
        return False
    except Exception:
        return False


def _turn_facts(sketch):
    """The colours and the sketch's facts, read once per event-loop turn (a solve writes the lists many
    times in one turn); the sketch facts only when a clash is there to fix."""
    turn = _state.get("turn")
    if turn is not None and turn["sketch"] is sketch:
        return turn
    memo = {}

    def once(key, fn):
        def get(*args):
            k = (key,) + args
            if k not in memo:
                memo[k] = fn(*args)
            return memo[k]
        return get

    turn = {"sketch": sketch,
            "invalid": _colour("InvalidSketchColor", 0xD7D700FF),
            "under": _colour("EditedEdgeColor", 0x5C9DFFFF),
            "full": _colour("FullyConstraintElementColor", 0x000000FF),
            "con": _colour("ConstructionColor", 0x5C9DFFFF),
            "free": once("free", lambda: _free_geometry(sketch)),
            "ids": once("ids", lambda construction: _curve_ids(sketch, construction)),
            "fixed": lambda free: memo.setdefault(("fixed",), _fixed_vertices(sketch, free))}
    _state["turn"] = turn
    QtCore.QTimer.singleShot(0, _end_turn)
    return turn


def _end_turn():
    _state["turn"] = None


def recolour(sketch=None, mats=None):
    """Puts back the colour of each entry FreeCAD painted yellow only because of a clash elsewhere.
    Returns the number of entries changed."""
    sketch = sketch or _editing()
    if sketch is None or not _enabled():
        return 0
    if mats is None:
        try:
            mats = _state["mats"] if _state["sketch"] is sketch and _state["mats"] else \
                _materials(Gui.ActiveDocument.ActiveView.getSceneGraph())
        except Exception:
            return 0
    facts = _turn_facts(sketch)
    invalid = facts["invalid"]
    if not any(_has_invalid(m, invalid) for m in mats.values()):
        return 0                    # no clash: nothing yellow, nothing more to read
    under, full, con, free = facts["under"], facts["full"], facts["con"], facts["free"]()
    clash = _clash_geometry(sketch)
    changed = 0
    layers = {"CurvesMaterials0": (facts["ids"](False), under),
              "CurvesMaterials1": (facts["ids"](True), con)}
    _state["busy"] = True
    try:
        for name, mat in mats.items():
            n = mat.diffuseColor.getNum()
            if not n:
                continue
            cols = [tuple(c.getValue()) for c in mat.diffuseColor.getValues()]
            if not any(_same(c, invalid) for c in cols):
                continue
            ids, plain = layers.get(name, (None, under))
            fixed = None
            if name.startswith("PointsMaterials") and free is not None:
                try:
                    pts = _coords_for(name, Gui.ActiveDocument.ActiveView.getSceneGraph())
                    if pts is not None and len(pts) == n:
                        fixed = (pts, facts["fixed"](free))
                except Exception as _fw_err:
                    _fw_log("sketchconflict.py:points", _fw_err)
            out = list(cols)
            for k, c in enumerate(cols):
                if not _same(c, invalid):
                    continue
                colour = plain
                if clash and ids is not None and len(ids) == n and ids[k] in clash:
                    colour = clash[ids[k]]      # SketchClashEntityColours: the clashing entity keeps a clash colour
                elif ids is not None and len(ids) == n and free is not None and name == "CurvesMaterials0":
                    colour = under if ids[k] in free else full
                elif fixed is not None:
                    x, y = fixed[0][k][0], fixed[0][k][1]
                    if any(abs(x - fx) < 1e-6 and abs(y - fy) < 1e-6 for fx, fy in fixed[1]):
                        colour = full
                out[k] = colour
                changed += 1
            if changed:
                mat.diffuseColor.setValues(0, len(out), out)
    finally:
        _state["busy"] = False
    return changed


def _clean_solve(sketch):
    """Avoid unpacking every point and curve on ordinary hover notifications.

    Keep the colour scan for any solver problem, including a failed solve
    with no constraint numbers, and on versions missing a status property.
    """
    try:
        return not (sketch.RedundantConstraints or sketch.ConflictingConstraints
                    or sketch.MalformedConstraints or "Invalid" in sketch.State)
    except Exception:
        return False


def _arc_slots(sketch):
    """Normal layer slots for arcs whose circle is fixed by origin and size.

    The solver still reports free parameters when just the angles can move.
    The arc takes the fully defined colour but both endpoints keep their own
    solver colours. Never infer a fixed centre merely from its coordinates.
    """
    if sketch.ConstraintCount < 2 or sketch.FullyConstrained:
        return ()
    sized, centred = set(), set()
    for c in sketch.Constraints:
        if not c.IsActive or not c.Driving:
            continue
        if c.Type in ("Radius", "Diameter") and c.First >= 0:
            sized.add(c.First)
        elif c.Type == "Coincident":
            if c.FirstPos == 3 and c.Second == -1 and c.SecondPos == 1:
                centred.add(c.First)
            elif c.SecondPos == 3 and c.First == -1 and c.FirstPos == 1:
                centred.add(c.Second)
    arcs = sized & centred
    if not arcs:
        return ()
    indices = []
    count = 0
    for i, g in enumerate(sketch.Geometry):
        if g.TypeId == "Part::GeomPoint" or sketch.getConstruction(i):
            continue
        if i in arcs and g.TypeId == "Part::GeomArcOfCircle":
            indices.append(count)
        count += 1
    return (count, tuple(indices)) if indices else ()


def _paint_arcs(sketch, field):
    from pivy import coin
    count, indices = _state["arcs"]
    if field.getNum() != count:
        return
    facts = _turn_facts(sketch)
    under, full = facts["under"], facts["full"]
    if _same(under, full):
        return
    _state["busy"] = True
    try:
        for i in indices:
            if _same(field[i].getValue(), under):
                field.set1Value(i, coin.SbColor(*full))
    finally:
        _state["busy"] = False


def _refresh_arcs():
    _state["pending_arcs"] = False
    sketch = _state["sketch"]
    if sketch is None or sketch is not _editing():
        return
    try:
        _state["arcs"] = _arc_slots(sketch)
        if _state["arcs"]:
            _on_change("CurvesMaterials0")
    except Exception as err:
        _fw_log("sketchconflict.py:arc slots", err)


class _ArcWatch:
    """Rebuild the slot map once after an edit, never on mouse movement."""
    def slotChangedObject(self, obj, prop):
        if prop not in ("Geometry", "Constraints") or obj is not _state["sketch"]:
            return
        _state["arcs"] = ()
        if not _state.get("pending_arcs"):
            _state["pending_arcs"] = True
            QtCore.QTimer.singleShot(0, _refresh_arcs)


_arc_watch = _ArcWatch()


def _on_change(name):
    """One colour list changed: keep native selection and other layers intact."""
    if _state["busy"]:
        return
    mat = _state["mats"].get(name)
    sketch = _state["sketch"]
    if mat is None or sketch is None:
        return
    try:
        field = _state["fields"].get(name)
        if field is not None and not field.getNum():
            return
        if _clean_solve(sketch):
            if name == "CurvesMaterials0" and _state.get("arcs"):
                _paint_arcs(sketch, field)
            return
        if not _has_invalid(mat, _turn_facts(sketch)["invalid"], field):
            return
        recolour(sketch, {name: mat})
    except Exception as _fw_err:
        _fw_log("sketchconflict.py:sensor", _fw_err)


def _detach():
    for s in _state["sensors"]:
        try:
            s.detach()
        except Exception as _fw_err:
            _fw_log("sketchconflict.py:detach", _fw_err)
    _state["sensors"] = []
    _state["sketch"] = None
    _state["arcs"] = ()
    _state["key"] = None
    _state["mats"] = {}
    _state["fields"] = {}
    _state["coords"] = {}
    _state["turn"] = None


RESCAN_EVERY = 25          # polls between whole-scene checks while the watched lists stay (10 s)


def _still_there(root):
    """True when every colour list watched is still in the scene (a search for each node: no path lists to wrap)."""
    from pivy import coin
    try:
        for mat in _state["mats"].values():
            sa = coin.SoSearchAction()
            sa.setNode(mat)
            sa.setInterest(coin.SoSearchAction.FIRST)
            sa.setSearchingAll(True)
            sa.apply(root)
            if sa.getPath() is None:
                return False
        return bool(_state["mats"])
    except Exception:
        return False


def _poll():
    try:
        sketch = _editing() if _enabled() else None
        if sketch is None:
            if _state["sketch"] is not None:
                _detach()
            return
        from pivy import coin
        root = Gui.ActiveDocument.ActiveView.getSceneGraph()
        if _state["sketch"] is sketch and _state["sensors"] and _still_there(root):
            # perf051: the lists watched are still drawn; the whole-scene search for every material (about 30 ms a
            # poll in a 500-entity sketch, a hitch in the pointer every 0.4 s) runs only when they went, and now and
            # then in case FreeCAD added a list next to them
            _state["polls"] = _state.get("polls", 0) + 1
            if _state["polls"] % RESCAN_EVERY:
                return
        mats = _materials(root)
        key = sorted((name, int(m.this) if hasattr(m, "this") else id(m)) for name, m in mats.items())
        if _state["sketch"] is sketch and _state["sensors"] and key == _state.get("key"):
            return                  # the same lists watched already
        _detach()
        if not mats:
            return
        _state["sketch"] = sketch
        _state["key"] = key
        _state["mats"] = dict(mats)
        _state["fields"] = {name: mat.diffuseColor for name, mat in mats.items()}
        for name, mat in mats.items():
            sensor = coin.SoFieldSensor(lambda _data, _sensor, name=name: _on_change(name), None)
            sensor.setPriority(0)           # at once, before the view draws: no yellow flash
            sensor.attach(mat.diffuseColor)
            _state["sensors"].append(sensor)
        recolour(sketch, mats)
        _refresh_arcs()
    except Exception as _fw_err:
        _fw_log("sketchconflict.py:poll", _fw_err)


def install():
    if _state["timer"] is not None:
        return
    t = QtCore.QTimer(Gui.getMainWindow())
    t.setInterval(POLL_MS)
    t.timeout.connect(_poll)
    t.start()
    _state["timer"] = t
    App.addDocumentObserver(_arc_watch)


def remove():
    if _state["timer"] is not None:
        App.removeDocumentObserver(_arc_watch)
        _state["timer"].stop()
        _state["timer"] = None
    _detach()
