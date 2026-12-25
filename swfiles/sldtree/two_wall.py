"""Narrow SW2024 single-line two-wall cut. Retain the unmodified fallback on uncertain evidence."""
import math


def unique(items):
    value, = items
    return value


def evidence(tree, raw, payload, names, scalars, operations):
    feature = tree["features"][-1]
    if (feature["type"] != "Cut" or feature.get("suppressed") or feature.get("reverse")
            or feature.get("end") != "through_all_both" or not feature.get("both_directions")
            or feature.get("open_profile_replaced")):
        return
    label = feature["name"]
    record = unique(r for r in raw if r["name"] == label)
    owner = unique(n for n in names if n.value == label)
    tag = b"moCutThin_c"
    if (payload[owner.offset-len(tag):owner.offset] != tag or payload.count(tag) != 1
            or not owner.object_id or record["source_id"] != owner.object_id
            or record["xml_tag"] != "Extrusion" or record["suppressed"]
            or set(record["parameters"]) != {"D5","D6"}):
        return
    op = operations[owner.offset]
    # This decoder emits join for the thin record. Only the direct class proves subtraction.
    if op != {"operation":"join", "end":"through_all_both", "both_directions":True} or feature["operation"] != op["operation"]:
        return
    parent, = feature["parents"]
    profile = unique(r for r in raw if r["name"] == parent)
    if (profile["kind"] != "Sketch" or profile["suppressed"]
            or str(profile["source_id"]) != record["properties"]["DissectableChildren"]
            or unique(n for n in names if n.value == parent).object_id != profile["source_id"]):
        return
    sketch = unique(x for x in tree["features"] if x["name"] == parent)
    segment, = sketch["sketch"]["segments"]
    if segment["kind"] != "line" or segment["construction"] or sketch.get("suppressed"):
        return
    later = [n for n in names if n.offset > owner.offset]
    if [n.value for n in later] != ["D5","D6","D7"] or any(n.object_id is not None for n in later):
        return
    dims = feature["dimensions"]
    if len(dims) != 2:
        return
    ids, widths = set(), []
    for n in later:
        rec = unique(x for x in scalars if x.name_offset == n.offset)
        if rec.retired or not rec.object_id or rec.object_id in ids:
            return
        ids.add(rec.object_id)
        if n.value == "D7":
            if rec.value != 0:
                return
            continue
        d = unique(x for x in dims if x["name"] == n.value + "@" + label)
        mm = rec.value * 1000
        if (not math.isfinite(mm) or mm <= 0 or d["system_value"] != rec.value
                or not math.isclose(mm, float(record["parameters"][n.value]), rel_tol=0, abs_tol=1e-8)):
            return
        widths.append(mm)
    if abs(widths[0]-widths[1]) <= 1e-6:
        return
    return dict(offsets=widths, start=segment["start"], end=segment["end"])


def annotate(tree, raw, payload, names, scalars, operations):
    try:
        proof = evidence(tree, raw, payload, names, scalars, operations)
    except (TypeError, KeyError, ValueError, IndexError, AttributeError, OverflowError):
        return
    if proof:
        tree["features"][-1].update(type="CutThin", operation="cut", thin={"two_wall":proof})

def build(builder, feature, sketch, proof):
    import FreeCAD as App
    import Part
    from swstyle import contours

    start, end = (App.Vector(*proof[key]) for key in ("start","end"))
    line, = sketch.Geometry
    if (not isinstance(line, Part.LineSegment) or sketch.getConstruction(0)
            or (line.StartPoint-start).Length > 1e-6 or (line.EndPoint-end).Length > 1e-6):
        raise ValueError("Thin sketch orientation changed")
    axis = end-start
    axis.normalize()
    left = App.Vector(0,0,1).cross(axis)
    t1,t2 = proof["offsets"]
    if feature["operation"] != "cut" or feature["type"] != "CutThin":
        raise ValueError("Missing subtractive thin operation")
    profile = builder.body.newObject("PartDesign::Pocket", "Feature")
    profile.Label = feature["name"]
    profile.Profile = (sketch, [])
    profile.SideType = "Two sides"
    profile.Type = profile.Type2 = "ThroughAll"
    helper = contours.set_options(profile, Thin=True, ThinType="Two-Direction", ThinT1=t1,
                                  ThinT2=t2, ThinReverse=True, CapEnds=False, AutoFillet=False)
    if (not helper or contours.helper_of(profile) != helper or contours.sketch_of(profile) != sketch
            or not builder.recompute_ok(profile) or builder.body.Tip != profile):
        raise ValueError("Unresolved thin profile")
    # Both slot walls must span the original directed segment at their respective offsets.
    inv = sketch.Placement.inverse()
    for shape in (profile.Shape, builder.ref):
        solid, = shape.Solids
        if not solid.isValid() or len(shape.Faces) != len(solid.Faces):
            raise ValueError("Incomplete thin result")
        for offset in (-t1,t2):
            hits = 0
            for face in solid.Faces:
                pts = [inv.multVec(v.Point)-start for v in face.Vertexes]
                if len(pts)!=4 or any(abs(p.dot(left)-offset)>1e-6 for p in pts):
                    continue
                along = sorted(p.dot(axis) for p in pts)
                if all(abs(x-y)<1e-6 for x,y in zip(along,[0,0,(end-start).Length,(end-start).Length])):
                    hits += 1
            if hits != 1:
                raise ValueError("Missing unique signed thin wall")
    shared = profile.Shape.common(builder.ref).Volume
    if not all(math.isfinite(v) and abs(v-shared)<1e-6 for v in (profile.Shape.Volume,builder.ref.Volume)):
        raise ValueError("Thin cut differs from stored solid")
    sketch.Visibility = helper.Visibility = False
    builder.made[feature["name"]] = profile
    builder.note(feature["name"],"rebuilt",kind="cut thin",wall=t1,wall2=t2)
