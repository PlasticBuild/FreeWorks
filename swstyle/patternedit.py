# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Tools > Sketch Tools > Edit Linear Pattern / Edit Circular Pattern.

A pattern kept with the check is remembered on the sketch (a hidden property): the seed entities,
the page settings and the geometry it made. Edit: select an instance (or the seed) and run the
command. The page opens again with the same seed and the settings the pattern has now (a spacing
dimension may have been changed since). While it is open the old pattern is out of the sketch, with
its relations and dimensions; the check keeps the edited one, the cross and a check with nothing
changed leave the old one untouched.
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

import json
import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

from . import contextbar, relationspm, sketchtoolpm

PROP = "FreeWorksPatterns"
DELETED_OPTION = "FwPatternDeletedInstances"      # Sketcher/General, on by default
_pending = None          # the record a page being opened for Edit takes its settings from


def records(sketch):
    try:
        return json.loads(getattr(sketch, PROP, "") or "[]")
    except Exception:
        return []


def _save(sketch, recs):
    if PROP not in sketch.PropertiesList:
        sketch.addProperty("App::PropertyString", PROP, "FreeCAD", "Sketch patterns, for Edit Pattern", 4)
        try:
            sketch.setEditorMode(PROP, 2)
        except Exception as _fw_err:
            _fw_log("patternedit.py:47", _fw_err)
    setattr(sketch, PROP, json.dumps(recs))


def _types(sketch, geos):
    return [sketch.Geometry[g].TypeId if 0 <= g < len(sketch.Geometry) else "" for g in geos]


def _ids(sketch, geos):
    """Saved geometry ids: they stay with an entity when earlier ones are deleted (indices shift)."""
    try:
        return [sketch.getGeometryId(g) for g in geos]
    except Exception as _fw_err:
        _fw_log("patternedit.py:_ids", _fw_err)
        return None


def _live(sketch, rec):
    """rec with seed/first/end/made read from the geometry ids it saved, or None when its
    geometry is gone. Records saved before ids were kept come back as they are."""
    if not rec.get("ids"):
        return rec
    where = {}
    for i in range(len(sketch.Geometry)):
        try:
            where[sketch.getGeometryId(i)] = i
        except Exception:
            pass
    seed = [where.get(g) for g in rec.get("seed_ids", [])]
    made = sorted(where[g] for g in rec["ids"] if g in where)
    if None in seed or not made:
        return None
    return dict(rec, seed=seed, made=made, first=made[0], end=made[-1] + 1, _saved=rec)


def deleted_instances_on():
    """An instance deleted from a sketch pattern shows in Edit Pattern's Instances to Skip
    (SOLIDWORKS), and the pattern does not bring it back. Off: Edit Pattern makes it again."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(DELETED_OPTION, False)
    except Exception:
        return False


def _instance_geos(page):
    """{skip key as text: geometry indices} of the instances the page made: (i, j) linear, (k,) circular."""
    inst = getattr(page, "instances", None)
    out = {}
    if isinstance(inst, dict):
        for key, geos in inst.items():
            if geos:
                out[",".join(str(int(x)) for x in key)] = [int(g) for g in geos]
    elif isinstance(inst, (list, tuple)):
        for k, mapping in enumerate(inst, 1):
            geos = list(mapping.values()) if isinstance(mapping, dict) else list(mapping or [])
            if geos:
                out[str(k)] = [int(g) for g in geos]
    return out


def deleted_keys(sketch, rec):
    """Skip keys of the instances whose entities were all deleted since the pattern was made."""
    inst = rec.get("inst_ids") or {}
    if not inst:
        return []
    have = set()
    for i in range(len(sketch.Geometry)):
        try:
            have.add(sketch.getGeometryId(i))
        except Exception:
            pass
    out = []
    for key, ids in inst.items():
        if ids and not any(g in have for g in ids):
            out.append(tuple(int(x) for x in key.split(",")))
    return sorted(out)


def with_deleted(sketch, rec):
    """rec with its deleted instances added to its Instances to Skip (option on)."""
    if not deleted_instances_on():
        return rec
    gone = deleted_keys(sketch, rec)
    if not gone:
        return rec
    state = dict(rec.get("state", {}))
    skip = [tuple(k) for k in state.get("skip", [])]
    for k in gone:
        if k not in skip:
            skip.append(k)
    state["skip"] = [list(k) for k in skip]
    return dict(rec, state=state)


def remember(page):
    """Called by a pattern page's check: record what it made."""
    sk = page.sketch
    if getattr(page, "_edit_record", None) is not None and not page._open:
        return                  # nothing to pattern: the old one stays
    first, end = page._original[0], len(sk.Geometry)
    if end <= first or not page.entities:
        return
    if getattr(page, "_edit_record", None) is not None:
        _keep(page, page._edit_record)
    state = {}
    for name in page.STATE:
        w = getattr(page, name)
        state[name] = w.isChecked() if isinstance(w, QtWidgets.QAbstractButton) else value(page, name)
    state["skip"] = [list(k) for k in getattr(page, "skip", [])]
    recs = records(sk)
    rec = {"kind": page.KIND, "seed": list(page.entities), "seed_types": _types(sk, page.entities),
           "first": first, "end": end, "state": state}
    ids, seed_ids = _ids(sk, range(first, end)), _ids(sk, page.entities)
    if ids and seed_ids:
        rec["ids"], rec["seed_ids"] = ids, seed_ids
        inst = {}
        for key, geos in _instance_geos(page).items():
            got = _ids(sk, [g for g in geos if 0 <= g < len(sk.Geometry)])
            if got:
                inst[key] = got
        if inst:
            rec["inst_ids"] = inst            # each instance's geometry ids (deleted instances)
    centre = page._centre_point() if page.KIND == "circular" else None
    if centre is not None:              # the point it goes round, for the next Edit
        g, pos = centre
        rec["centre"] = [sk.getGeometryId(g) if g >= 0 else g, pos, g >= 0, page.centre_box.item(0).text()]
    recs.append(rec)
    _save(sk, recs)


def find(sketch, geo, kind):
    """The record of kind that geo belongs to (an instance or the seed) and still matches."""
    for saved in reversed(records(sketch)):
        if saved.get("kind") != kind:
            continue
        rec = _live(sketch, saved)
        if rec is None:
            continue
        inside = geo in rec["made"] if "made" in rec else rec["first"] <= geo < rec["end"]
        if not (inside or geo in rec["seed"]):
            continue
        if rec["end"] > len(sketch.Geometry) or _types(sketch, rec["seed"]) != rec["seed_types"]:
            continue
        return rec
    return None


def recorded(sketch, entities):
    """The record of the pattern whose Patterned relation relates entities (the original and its copies), else None. The
    copies of one pattern can be the original of the next: the record has to cover both sides."""
    entities, best = set(entities), None
    for saved in records(sketch):
        rec = _live(sketch, saved)
        made = set(rec.get("made") or range(rec["first"], rec["end"])) if rec else set()
        if not made & entities or _types(sketch, rec["seed"]) != rec["seed_types"]:
            continue
        score = (-len(entities - made - set(rec["seed"])), len(made & entities))
        if best is None or score >= best[0]:
            best = score, dict(rec, made=sorted(made), _saved=saved)
    return best and best[1]


def forget(sketch, entities):
    """The record of the pattern that relates entities goes: its Patterned relation was deleted."""
    rec = recorded(sketch, entities)
    if rec is not None:
        _save(sketch, [r for r in records(sketch) if r != rec["_saved"]])


def open_edit(sketch, kind, rec):
    """Edit Pattern: the page with the pattern's settings, its geometry taken out."""
    from . import linearpattern, sketchpattern
    page = linearpattern.LinearPatternPage if kind == "linear" else sketchpattern.CircularPatternPage
    EditCommand(kind, page, "Edit %s Pattern" % kind.capitalize()).open(sketch, rec)


def remove(sketch, rec):
    """Deletes the pattern's geometry; the records above it shift down."""
    first, end = rec["first"], rec["end"]
    sketch.delGeometries(list(rec.get("made") or range(first, end)))
    n = end - first
    saved = rec.get("_saved", rec)
    out = []
    for r in records(sketch):
        if r == saved:
            continue
        if r.get("ids"):                 # ids do not shift
            out.append(r)
            continue
        if r["first"] >= end:
            r["first"] -= n
            r["end"] -= n
        r["seed"] = [g - n if g >= end else g for g in r["seed"]]
        out.append(r)
    _save(sketch, out)
    sketch.solve()


def _outside(rec, geo):
    """The index entity geo has while the pattern of rec is out of the sketch; None for one of its copies."""
    made = rec.get("made") or range(rec["first"], rec["end"])
    return None if geo in made else geo - sum(1 for g in made if g < geo)


def outside(page, geo):
    """A pick on a page, as the page keeps it: an Edit page works without the old pattern, which stands in the sketch as
    long as nothing is changed on the page."""
    rec = getattr(page, "_edit_record", None)
    return geo if rec is None or page._open else _outside(rec, geo)


def _go_round(page, rec, geo, pos, own, name):
    """The picked centre point again, while the pattern still goes round it."""
    sk = page.sketch
    if own:
        geo = next((i for i in range(len(sk.Geometry)) if sk.getGeometryId(i) == geo), None)
        if geo is None:
            return
    at = sk.getPoint(geo, pos)
    if math.hypot(at.x - page.cx.value(), at.y - page.cy.value()) < 2e-3:
        page.centre_point = (_outside(rec, geo), pos, at.x, at.y)
        page.centre_box.clear()
        page.centre_box.addItem(name)


def apply_state(page, rec):
    """Fills a freshly built page from rec (call with the page's _filling on)."""
    for name, value in rec["state"].items():
        w = getattr(page, name, None)
        if name not in page.STATE or w is None:
            continue
        if isinstance(w, QtWidgets.QAbstractButton):
            w.setChecked(bool(value))
        else:
            w.setValue(value)
    if hasattr(page, "skip"):
        page.skip = [tuple(k) for k in rec["state"].get("skip", [])]
        if hasattr(page, "_fill_skip"):
            page._fill_skip()
    if rec.get("centre"):
        _go_round(page, rec, *rec["centre"])
    names = relationspm._entity_names(page.sketch.Geometry)
    page.entities = [_outside(rec, g) for g in rec["seed"]]
    page.list.clear()
    for g in rec["seed"]:
        page.list.addItem(names[g])


class EditCommand:
    def __init__(self, kind, page_class, menu):
        self.kind, self.page_class, self.menu = kind, page_class, menu

    def GetResources(self):
        return {"Pixmap": self.page_class.PIXMAP, "MenuText": self.menu,
                "ToolTip": "Select an instance of a sketch pattern to change its settings",
                "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            return
        rec = None
        for sub in relationspm.picked_subs(sketch):
            item = sketchtoolpm.item_of(sketch, sub)
            if item is not None and item.geo >= 0:
                rec = find(sketch, item.geo, self.kind)
                if rec is not None:
                    break
        if rec is None:
            # SolidWorks just waits for a pattern pick; say so in the status bar (no modal box)
            try:
                Gui.getMainWindow().statusBar().showMessage(
                    "%s: select an instance of the pattern first." % self.menu.rstrip("."), 6000)
            except Exception as _fw_err:
                _fw_log("patternedit.py:154", _fw_err)
            App.Console.PrintMessage("%s: select an instance of the pattern first (%d remembered)\n"
                                     % (self.menu.rstrip("."), len(records(sketch))))
            return
        self.open(sketch, rec)

    def open(self, sketch, rec):
        global _pending
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("patternedit.py:161", _fw_err)
        before = sketchtoolpm.current()
        if before is not None:
            before.reject()             # (its Cancel would take back what this page begins)
        rec = with_deleted(sketch, rec)
        _pending = dict(rec, state=state_now(sketch, rec))
        try:
            page = self.page_class(sketch)
        finally:
            _pending = None
        sketchtoolpm.open_page(page)


def take_out(page):
    """The old pattern goes as an Edit page begins to calculate, in the page's own history step: Cancel
    brings the sketch back as it was, and one Undo takes back the edit."""
    rec = getattr(page, "_edit_record", None)
    if rec is None:
        return
    sk = page.sketch
    page._edit_dims = _dims(sk, set(rec.get("made") or range(rec["first"], rec["end"])), rec["seed"])
    remove(sk, rec)
    page._original = (len(sk.Geometry), len(sk.Constraints))


def unchanged(page):
    """An Edit page with nothing changed on it: the pattern stays as it is, with all that was added to its copies."""
    return getattr(page, "_edit_record", None) is not None and _settings(page) == page._edit_settings


def value(page, name):
    """The number in a box of the page; on an Edit page the pattern's own, with all its digits, while the box says what
    it said when the page opened (it shows three decimals)."""
    now = getattr(page, name).value()
    was, own = getattr(page, "_edit_values", {}).get(name, (None, None))
    return own if now == was else now


def opened(page, rec):
    """The page stands with the settings of rec."""
    page._edit_record = rec
    page._edit_settings = _settings(page)
    page._edit_values = {name: (getattr(page, name).value(), rec["state"][name]) for name in page.STATE
                         if name in rec["state"] and not isinstance(getattr(page, name), QtWidgets.QAbstractButton)}


def _settings(page):
    return [getattr(page, name).isChecked() if isinstance(getattr(page, name), QtWidgets.QAbstractButton)
            else getattr(page, name).value() for name in page.STATE], sorted(page.skip), list(page.entities), \
        (getattr(page, "centre_point", None) or ())[:2]


def _expression(sketch, index, name):
    for path, text in sketch.ExpressionEngine:
        if path.lstrip(".") in ("Constraints[%d]" % index, "Constraints.%s" % name if name else None):
            return text
    return None


def _dims(sketch, geos, seed):
    """[(type, value, name, equation)] of the driving sizes in the pattern: on geos, and on nothing else but the seed."""
    own = geos | set(seed)
    out = []
    for i, c in enumerate(sketch.Constraints):
        if c.Type in ("Distance", "DistanceX", "DistanceY", "Angle", "Radius", "Diameter") and c.Driving and \
                geos & {c.First, c.Second, c.Third} and {g for g in (c.First, c.Second, c.Third) if g > -2000} <= own:
            out.append((c.Type, c.Value, c.Name, _expression(sketch, i, c.Name)))
    return out


def _keep(page, old):
    """What the edited pattern has from the old one: a copy that is still there keeps its geometry ids (a later sketch or
    feature on it finds its edge), a size that is still the same its name and equation."""
    sk = page.sketch
    for key, geos in _instance_geos(page).items():
        ids = (old.get("inst_ids") or {}).get(key)
        if ids and len(ids) == len(geos):
            for g, i in zip(geos, ids):
                sk.setGeometryId(g, i)
    names, used = {c.Name for c in sk.Constraints if c.Name}, set()
    for kind, value, name, equation in page._edit_dims:
        if not name and not equation:
            continue
        for i in range(page._original[1], len(sk.Constraints)):
            c = sk.Constraints[i]
            if i in used or c.Type != kind or not c.Driving or abs(c.Value - value) > 1e-6:
                continue
            used.add(i)
            if name and name not in names and not c.Name:
                sk.renameConstraint(i, name)
                names.add(name)
            now = sk.Constraints[i].Name
            if equation and _expression(sk, i, now) is None:
                sk.setExpression("Constraints.%s" % now if now else "Constraints[%d]" % i, equation)
            break


def state_now(sketch, rec):
    """The settings of a pattern as it is now: a size of it can have been changed since it was made. Those it was made
    with where its copies don't stand in a pattern any more."""
    try:
        return (_linear_now if rec["kind"] == "linear" else _circular_now)(sketch, rec) or rec["state"]
    except Exception as _fw_err:
        _fw_log("patternedit.py:state_now", _fw_err)
        return rec["state"]


def _anchors(sketch, rec):
    """(the seed's anchor point, {instance key: its copy's})."""
    from .fwsketch import helpers
    from .sketchpattern import anchor
    where = {sketch.getGeometryId(i): i for i in range(len(sketch.Geometry))}
    seeds = sorted(set(helpers.with_helpers(sketch, rec["seed"])))
    g, pos = anchor(sketch, seeds[0])
    out = {}
    for key, ids in (rec.get("inst_ids") or {}).items():
        if len(ids) >= len(seeds) and ids[0] in where and \
                sketch.Geometry[where[ids[0]]].TypeId == sketch.Geometry[g].TypeId:
            out[tuple(int(x) for x in key.split(","))] = sketch.getPoint(where[ids[0]], pos)
    return sketch.getPoint(g, pos), out


def _near_angle(angle, was):
    """angle (degrees) with the turns of the value it was; that value where it is the same."""
    off = (angle - was + 180.0) % 360.0 - 180.0
    return was if abs(off) < 1e-5 else round(was + off, 6)


def _linear_now(sketch, rec):
    base, copies = _anchors(sketch, rec)
    ij = [(i, j, p.x - base.x, p.y - base.y) for (i, j), p in copies.items()]
    a, b, c = (sum(r[m] * r[n] for r in ij) for m, n in ((0, 0), (0, 1), (1, 1)))
    ways = {}
    if a * c - b * b > 1e-9:            # both directions, from all copies together
        for n in (2, 3):
            p, q = sum(r[0] * r[n] for r in ij), sum(r[1] * r[n] for r in ij)
            ways[n] = (p * c - q * b) / (a * c - b * b), (q * a - p * b) / (a * c - b * b)
    elif a and not c:
        ways = {n: (sum(r[0] * r[n] for r in ij) / a, 0.0) for n in (2, 3)}
    elif c and not a:
        ways = {n: (0.0, sum(r[1] * r[n] for r in ij) / c) for n in (2, 3)}
    else:
        return None
    if any(abs(r[0] * ways[n][0] + r[1] * ways[n][1] - r[n]) > 1e-4 for r in ij for n in (2, 3)):
        return None
    state = dict(rec["state"])
    for k, some in ((0, a), (1, c)):
        x, y = ways[2][k], ways[3][k]
        length = math.hypot(x, y)
        if some and length > 1e-6:
            s, t, back = "s%d" % (k + 1), "a%d" % (k + 1), -1.0 if state["rev%d" % (k + 1)] else 1.0
            if abs(length - state[s]) > 1e-5:
                state[s] = round(length, 6)
            state[t] = _near_angle(math.degrees(math.atan2(back * y, back * x)), state[t])
    return state


def _hub(sketch, rec, base, p):
    """(x, y) where the spokes of a circular pattern meet, as far from base as from p; None without spokes."""
    starts = [sketch.getPoint(g, 1) for g in rec.get("made") or range(rec["first"], rec["end"])
              if sketch.getConstruction(g) and sketch.Geometry[g].TypeId == "Part::GeomLineSegment"]
    for n, c in enumerate(starts):
        if any((c - other).Length < 1e-6 for other in starts[:n]) and \
                abs((c - base).Length - (c - p).Length) < 1e-5:
            return c.x, c.y
    return None


def _circular_now(sketch, rec):
    from .sketchpattern import _spacing
    base, copies = _anchors(sketch, rec)
    state = dict(rec["state"])
    sign = -1.0 if state["reverse"] else 1.0
    was = _spacing(state["count"], state["angle"], state["equal"]) * sign
    points = [(k[0], p) for k, p in sorted(copies.items())]
    if not points:
        return None
    centre = None
    (k1, p), rest = points[0], points[1:]
    for _k, q in rest:                  # the circle through the seed and two copies
        ax, ay, bx, by = p.x - base.x, p.y - base.y, q.x - base.x, q.y - base.y
        d = 2.0 * (ax * by - ay * bx)
        if abs(d) > 1e-6 * (ax * ax + ay * ay + bx * bx + by * by):
            aa, bb = ax * ax + ay * ay, bx * bx + by * by
            centre = base.x + (by * aa - ay * bb) / d, base.y + (ax * bb - bx * aa) / d
            break
    if centre is None:                  # one copy: where its spokes meet
        centre = _hub(sketch, rec, base, p)
    if centre is None:                  # no spokes: the angle is the one it was made with
        half = math.radians(was * k1) / 2.0
        if abs(math.sin(half)) < 1e-9:
            return None
        dx, dy, lift = p.x - base.x, p.y - base.y, 0.5 * math.cos(half) / math.sin(half)
        centre = base.x + 0.5 * dx - lift * dy, base.y + 0.5 * dy + lift * dx

    def turn(q):
        return math.degrees(math.atan2(q.y - centre[1], q.x - centre[0]))
    step = _near_angle((turn(p) - turn(base)), was * k1) / k1
    radius = math.hypot(base.x - centre[0], base.y - centre[1])
    for k, q in points:
        a = math.radians(turn(base) + step * k)
        if math.hypot(centre[0] + radius * math.cos(a) - q.x, centre[1] + radius * math.sin(a) - q.y) > 1e-4:
            return None
    for name, value in zip(("cx", "cy"), centre):
        if abs(value - state[name]) > 1e-5:
            state[name] = round(value, 6) + 0.0
    if abs(step - was) > 1e-5:
        if step * sign < 0:
            return None
        if state["equal"] and abs(abs(state["angle"]) - 360.0) > 1e-9:
            state["angle"] = round(step * sign * (state["count"] - 1), 6)
        else:
            state["equal"], state["angle"] = False, round(step * sign, 6)
    return state
