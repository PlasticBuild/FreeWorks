"""Recognize the fourth selected Pad and validate its native shared sketch."""

from math import dist, isclose, sqrt
from struct import pack, unpack_from

from .center_cut_history import annotate_center_cut, read_center_cut
from .drilled_hole_history import annotate_drilled_hole
from .lateral_contours import read_lateral_depths
from .selected_slot_bores import _apply_depth, _join_boss, _measure
from .tab_contours import read_tab_depth


_DIMENSIONS = (
    (17161, 35, "BoreRadius", .010), (17347, 39, "TrialInnerRadius", .005),
    (17518, 53, "CenterBossRadius", .0275), (17679, 27, "D1", .076), (17820, 28, "D2", .100),
    (17989, 36, "BoreCenterOffset", .025), (18191, 37, "BoreCenterAngle", .9599310885968814),
)
_ROLES = ((4,5,23),(6,7,3),(8,9,24),(10,11,25))
_SHARED_SKETCHES = ["Sketch1<8>", "Sketch1<9>", "Sketch1<10>", "Sketch1<11>"]
_BOSS_NAMES = [f"Boss-Extrude{number}" for number in range(1,6)]


def _radius_and_joins(payload, names, scalars, *, shift):
    offset_shift, alias_shift = shift
    display_names = {item.offset: item.value for item in names}
    records = {(item.offset, item.object_id): item for item in scalars}
    for offset, identity, label, value in _DIMENSIONS:
        record = records.get((offset + offset_shift, identity))
        if (record is None or display_names.get(record.name_offset) != label or
                not isclose(record.value, value, abs_tol=1e-15, rel_tol=0)):
            raise ValueError("Missing authoritative lateral-sketch driving dimension")

    checks = (
        (17547, pack("<HIH",0,3,2)), (17561,pack("<HHii",0x80d4+alias_shift,10,-1,0)),
        (10455, pack("<Hdd",30,0,0)), (10597,pack("<Hdd",30,.0275,0)),
        (16251, pack("<II",16,11)), (16323,pack("<HHIdiH",25,25,1,-1,1,24)),
        (18434, pack("<IHIHHHHii",17,2,0,0xfffe,0,0x80bb+alias_shift,24,-1,0)),
    )
    if not all(payload.startswith(marker,offset+offset_shift) for offset,marker in checks):
        raise ValueError("Center circle is not tied to the driving radius and fixed origin")

    point_ids = (26,29,30,33,35,38,40,43)
    for index, point in enumerate(point_ids):
        marker = pack("<IIHIHHiiHHii",9,2,0,65534,0x80d4+alias_shift,10,-1,0,0x80bb+alias_shift,point,-1,0)
        if not payload.startswith(marker,19868 + 106*index + offset_shift):
            raise ValueError("A native flank endpoint lost its coincident center-circle relation")
    for index in range(4):
        line_at = 14391 + 184*index + offset_shift
        arc_at = 16371 + 112*index + offset_shift
        if (unpack_from("<I",payload,line_at-8) != (17+2*index,) or
                unpack_from("<I",payload,line_at+84) != (18+2*index,) or
                unpack_from("<I",payload,arc_at-8) != (25+index,)):
            raise ValueError("Unexpected native flank and tip segment identities")
        first, tip_start = unpack_from("<HH",payload,line_at+64)
        tip_end, second = unpack_from("<HH",payload,line_at+156)
        if (first,second) != point_ids[2*index:2*index+2] or unpack_from("<HH",payload,arc_at+64) != (tip_start,tip_end):
            raise ValueError("The flank and tip curves no longer share their native endpoints")


def _lobe_matches(segments, x, y, distance, radius):
    flank_a, flank_b, tip = segments
    if ([item["kind"] for item in segments] != ["line","line","arc"] or
            any(item["construction"] for item in segments) or tip.get("full_circle") or tip.get("direction") != -1):
        return False
    projection = (27.5-radius)/distance
    cross = sqrt(1-projection**2)
    high = (x*projection-y*cross, y*projection+x*cross)
    low = (x*projection+y*cross, y*projection-x*cross)
    center = (x*distance,y*distance,0)
    start = (center[0]+radius*high[0],center[1]+radius*high[1],0)
    end = (center[0]+radius*low[0],center[1]+radius*low[1],0)
    expected = ((27.5*high[0],27.5*high[1],0), start, end, (27.5*low[0],27.5*low[1],0), start, end, center)
    points = (flank_a["start"],flank_a["end"],flank_b["start"],flank_b["end"],tip["start"],tip["end"],tip["center"])
    return all(dist(a,b) < 1e-8 for a,b in zip(points,expected,strict=True)) and abs(tip["radius"]-radius) < 1e-8


def _geometry(sketch):
    sketch_data = sketch.get("sketch") or {}
    indexed = {item["index"]: item for item in sketch_data.get("segments", ())}
    if set(indexed) != set(range(29)):
        return None
    geometry = []
    for roles, dimensions in zip(_ROLES, ((1,0,50,12),(-1,0,50,12),(0,1,45,10),(0,-1,45,10)),strict=True):
        curves = [indexed[index] for index in roles]
        if not _lobe_matches(curves,*dimensions):
            return None
        geometry.extend(curves)
    for index, y in ((27,45),(26,-45)):
        circle = indexed[index]
        if (circle["construction"] or not circle.get("full_circle") or dist(circle["center"],(0,y,0)) >= 1e-8 or
                abs(circle["radius"]-5) >= 1e-8):
            return None
        geometry.append(circle)
    original = {**sketch_data, "segments": [segment for segment in indexed.values() if segment not in geometry]}
    values = _measure({**sketch, "sketch":original},27.5)
    return (values, geometry) if values is not None else None


def is_lateral_stack(tree):
    return any(item["name"] == _BOSS_NAMES[3] for item in tree["features"]) and any(
        item["name"] == "Sketch1" and any(dim["name"] == "CenterBossRadius@Sketch1" for dim in item.get("dimensions", ()))
        for item in tree["features"])


def annotate_lateral_stack(tree, payload, names, scalars):
    modeling = [item for item in tree["features"] if item.get("kind") != "plane"]
    drill = modeling[-4:] if modeling[-1]["name"] == "Drilled-Hole1" else []
    if drill:
        modeling = modeling[:-4]
    center_cut = modeling[-2:] if [item["name"] for item in modeling[-2:]] == ["Sketch2","Cut-Extrude1"] else []
    if center_cut:
        modeling = modeling[:-2]
    if drill and not center_cut:
        return False
    labels = [item["name"] for item in modeling]
    tabs = _BOSS_NAMES[4] in labels
    count = 5 if tabs else 4
    occurrences = zip(_BOSS_NAMES[1:count],_SHARED_SKETCHES[:count-1],strict=True)
    wanted = ["Sketch1",_BOSS_NAMES[0],*(name for pair in occurrences for name in pair)]
    if labels != wanted:
        return False
    sketch, first, *children = modeling
    bosses = [first,*children[::2]]
    aliases = children[1::2]
    try:
        shift = (595,19) if drill else (357,11) if center_cut else (119,4) if tabs else (0,0)
        _radius_and_joins(payload,names,scalars,shift=shift)
        depths, cursor = read_lateral_depths(payload,names,scalars)
        if tabs:
            depths += (read_tab_depth(cursor,names,scalars,predecessor_depth=depths[3],base_depth=depths[0]),)
        if center_cut:
            annotate_center_cut(*center_cut,read_center_cut(payload,names,scalars,drill=bool(drill)))
        if drill:
            annotate_drilled_hole(drill,payload,names,scalars)
    except ValueError:
        return False
    geometry = _geometry(sketch)
    sketch_parents = ["Sketch1","Sketch1",*_SHARED_SKETCHES[:count-2]]
    parents = [[sketch_parents[index],_BOSS_NAMES[index-1]] if index else ["Sketch1"] for index in range(count)]
    if (geometry is None or any(not _join_boss(item) or item.get("draft") or item.get("parents") != binding
                                for item,binding in zip(bosses,parents,strict=True)) or
            any(alias.get("type") != "ProfileFeature" or alias.get("sketch") or alias.get("suppressed") for alias in aliases)):
        return False
    values, lateral_curves = geometry
    sketch["sketch"].update(slot_bores=values, lateral_curves=lateral_curves)
    for index, (boss, depth) in enumerate(zip(bosses,depths,strict=True)):
        _apply_depth(boss,depth)
        if index:
            boss["parents"] = ["Sketch1",_BOSS_NAMES[index-1]]
        if index < 3:
            boss["selected_slot_bores"] = (values["BoreRadius"],values["TrialInnerRadius"],index==1,27.5,index==2)
        elif index == 3:
            boss["selected_lateral_regions"] = True
        else:
            boss["selected_tab_regions"] = True
    for alias in [*aliases,*drill[1:3]]:
        tree["features"].remove(alias)
    return True
