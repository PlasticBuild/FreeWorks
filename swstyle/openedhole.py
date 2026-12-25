# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Hole Wizard page for a hole that has no Hole Wizard choices: one from an opened SOLIDWORKS part.

Such a hole is a FreeCAD Hole with bare numbers, and Edit Feature showed FreeCAD's own page. read() finds the choices that
give the same hole: by the feature's name ("CBORE for M6 SHCS1", "M8x1.25 Tapped Hole1") and by its diameters. Sizes that no
table has are put into Show custom sizing. A hole that the page can't show exactly keeps FreeCAD's page.

Reading changes nothing. The choices go onto the hole with the first change that is accepted (holespec's _apply)."""
import re

import FreeCAD as App

TOL = 1e-3          # mm and degrees. An opened hole's sizes are measured: 5.999999999999998
SKETCH = "Sketcher::SketchObject"
STANDARDS = ("ISO", "ANSI Metric", "ANSI Inch", "DIN", "JIS", "BSI", "GB", "IS", "AS", "KS")
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD: %s: %r\n" % (site, err))


def _near(a, b, tol=TOL):
    return abs(a - b) <= tol


def _plain(hole):
    """The page has a control for everything that this hole uses."""
    if hole.TypeId != "PartDesign::Hole" or hole.Threaded or hole.ModelThread or hole.Tapered:
        return False
    if str(hole.DepthType) not in ("ThroughAll", "Dimension") or str(hole.HoleCutType) not in ("None", "Counterbore", "Countersink"):
        return False
    if str(getattr(hole, "StartType", "")) not in ("", "Profile plane", "ProfilePlane"):
        return False
    if str(hole.DepthType) == "Dimension" and str(hole.DrillPoint) != "Flat" and (
            hole.DrillForDepth or not _near(hole.DrillPointAngle.Value, 118.0, 0.01)):
        return False
    profile = hole.Profile
    sketch = profile[0] if isinstance(profile, tuple) else profile
    if sketch is None or sketch.TypeId != SKETCH:
        return False
    kinds = {type(g).__name__ for i, g in enumerate(sketch.Geometry) if not sketch.getConstruction(i)}
    return bool(kinds) and kinds <= {"Point", "Circle"}


# SOLIDWORKS' words in a feature's name, and ours, in one spelling
SAME = (("socket head cap screw", "shcs"), ("hex head bolt", "hex bolt"), ("hex head screw", "hex screw"), ("hex cap screw", "hex screw"),
        ("flat head machine screw", "flat head"), ("countersunk flat head", "flat head"), ("flat head screw", "flat head"),
        ("socket countersunk head cap screw", "flat head socket"), ("countersunk socket head", "flat head socket"),
        ("button head cap screw", "button head screw"), ("pan head machine screw", "pan head screw"), ("pan cross head", "pan head screw"),
        ("mm dowel", " dowel"))


def _words(text):
    """A feature's name without its number, in one spelling: SOLIDWORKS writes CBORE for M6 SHCS, M8x1.25 Tapped Hole and
    1/4-20 Tapped Hole where our names say Socket Head Cap Screw, M8 and 1/4 UNC."""
    from . import holedata, holespec
    text = re.sub(r"\d+$", "", text.strip()).strip().casefold()

    def thread(found):
        across, pitch = float(found.group(1)), float(found.group(2))
        try:
            coarse = _near(holespec._metric_pitch(across), pitch)
        except Exception:
            coarse = False
        return "m%g" % across if coarse else "m%gx%g" % (across, pitch)
    text = re.sub(r"\bm(\d+(?:\.\d+)?)x(\d+(?:\.\d+)?)", thread, text)
    found = re.match(r"(\S+(?: \d+/\d+)?) (unc|unf|unef) ", text)
    if found:
        turns = holedata.TAP_SERIES[found.group(2).upper()].get(found.group(1))
        if turns:
            text = "%s-%g %s" % (found.group(1), turns, text[found.end():])
    for theirs, one in SAME:
        text = text.replace(theirs, one)
    return re.sub(r"^(tap drill for .*) tap$", r"\1", text)


def number(label, name):
    """The number behind an opened hole's name, when that says the same as our name in SOLIDWORKS' words; else ""."""
    return re.search(r"\d*$", label).group() if _words(label) == _words(name + " 1") else ""


def _named(label, kinds):
    """The choices whose feature has this name, best standards first."""
    from . import holespec
    want = _words(label)
    if not want or want == "hole":
        return
    for standard in STANDARDS:
        for kind in kinds:
            for each in holespec.types(kind, standard):
                spec = dict(holespec.DEFAULT, kind=kind, standard=standard, type=each)
                try:
                    for size in holespec.sizes(spec):
                        spec["size"] = size
                        if _words(holespec.tree_name(spec) + " 1") == want:
                            yield dict(spec)
                except Exception as error:
                    _fw_log("openedhole.py:names of %s %s" % (standard, each), error)


def _with_bore(kind, bore):
    """The choices of a counterbore or countersink whose hole is this wide."""
    from . import holespec
    for standard in STANDARDS[:3]:
        for each in holespec.types(kind, standard):
            spec = dict(holespec.DEFAULT, kind=kind, standard=standard, type=each)
            for size in holespec.sizes(spec):
                spec["size"] = size
                thread = holespec.nominal(spec)[0]
                if thread <= bore <= 1.4 * thread + 0.5:
                    yield dict(spec)


def _fitted(spec, bore, head, deep, angle):
    """spec with the fit and the custom sizes that give this head and hole, or None."""
    from . import holespec
    for fit in ("Normal", "Close", "Loose"):
        out = dict(spec, fit=fit)
        sizes = holespec.hole_sizes(out)
        if not _near(sizes[0], bore):
            continue
        same = _near(sizes[1], head) and (_near(sizes[2], deep) if spec["kind"] == "Counterbore" else _near(sizes[3], angle))
        if not same:
            out.update(custom=True, cdia=head)
            out.update({"cdepth": deep} if spec["kind"] == "Counterbore" else {"cangle": angle})
            sizes = holespec.hole_sizes(out)
            if not (_near(sizes[0], bore) and _near(sizes[1], head)):
                continue
        return out
    return None


def _drilled(spec, bore):
    """A plain hole or a tap of this diameter."""
    from . import holespec
    if _near(holespec.hole_sizes(spec)[0], bore):
        return spec
    if spec["kind"] == "Straight Tap":
        return dict(spec, tap_diameter=bore)
    return dict(spec, custom=True, cdia=bore)


def _choices(hole):
    from . import holespec
    bore, cut = hole.Diameter.Value, str(hole.HoleCutType)
    head, deep, angle = hole.HoleCutDiameter.Value, hole.HoleCutDepth.Value, hole.HoleCutCountersinkAngle.Value
    if cut != "None":
        named = [each for each in (_fitted(spec, bore, head, deep, angle) for spec in _named(hole.Label, (cut,))) if each is not None]
        if named:
            return next((each for each in named if not each["custom"]), named[0])
    spec = next(_named(hole.Label, ("Hole", "Straight Tap")), None) if cut != "Counterbore" else None
    if spec is None and (cut == "Counterbore" or cut == "Countersink" and head > 1.4 * bore):      # else an edge that is broken
        exact = None
        for each in _with_bore(cut, bore):
            each = _fitted(each, bore, head, deep, angle)
            if each is not None and not each["custom"]:
                return each
            exact = exact or each
        if exact is not None or cut == "Counterbore":
            return exact
    if spec is None:
        spec = dict(holespec.DEFAULT)
        listed = holespec.sizes(spec)
        spec["size"] = min(listed, key=lambda s: abs(holespec.nominal(dict(spec, size=s))[0] - bore))
    spec = _drilled(spec, bore)
    if cut == "Countersink":        # SOLIDWORKS' near side countersink, on a hole or tap without a head
        spec.update(near=True, near_dia=head, near_angle=angle)
    return spec


_found = {}


def read(hole):
    """The Hole Wizard choices that give this hole as it is, or None."""
    from . import holespec
    try:
        if not _plain(hole):
            return None
        key = (hole.Label, str(hole.HoleCutType)) + tuple(getattr(hole, name).Value for name in (
            "Diameter", "HoleCutDiameter", "HoleCutDepth", "HoleCutCountersinkAngle"))
        if key not in _found:
            if len(_found) > 200:
                _found.clear()
            _found[key] = _choices(hole)
        spec = dict(_found[key]) if _found[key] is not None else None
        if spec is None:
            return None
        through = str(hole.DepthType) == "ThroughAll"
        spec.update(end="Through All" if through else "Blind", reverse=bool(hole.Reversed))
        drill, thread = holespec.tap_depths(spec)
        if through:
            spec.update(depth=drill if holespec.is_tap(spec) else 10.0)
        else:
            spec.update(depth=hole.Depth.Value)
            if str(hole.DrillPoint) == "Flat":
                spec["flat"] = flat_key(spec)
        if holespec.is_tap(spec):
            spec["tdepth"] = thread if through else min(thread, round(hole.Depth.Value, 4))
        return spec
    except Exception as error:
        _fw_log("openedhole.py:read", error)
        return None


def flat_key(spec):
    """What spec["flat"] says while the hole still is what it was: another kind or type of hole gets its drill point."""
    return "%s|%s" % (spec.get("kind"), spec.get("type"))


def flat(spec):
    return bool(spec.get("flat")) and spec["flat"] == flat_key(spec)
