# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover a 2018 camera board's native construction geometry from its complete typed point roster."""
import re
from struct import pack, unpack_from

from .legacy_markers import _curve_fields, _emit_curve, _point_coordinates, _record_lists


def _constraints(data, end, drivers, labels):
    """Resolve live selectors by operand type and local handle in the profile roster."""
    ordered = {labels[s.name_offset]: s for s in drivers}
    ordered = [ordered[f"D{i}"] for i in range(1,7)]
    refs = [unpack_from("<H", data, s.offset + 43)[0] for s in ordered]
    pt, line, circle = refs[0],refs[4],refs[5]
    if refs != [pt,pt,pt,pt,line,circle] or len(set(refs)) != 3:
        return
    selections = [[2,1],[0,2],[4,8],[4,7],[5,3],[3]]
    for s,kind,ids in zip(ordered,refs,selections):
        if any(unpack_from("<HHii", data, s.offset+43+12*i) != (kind,k,-1,0) for i,k in enumerate(ids)):
            return
    start = ordered[4].offset + 67
    marker = pack("<IHI",2,0,0xfffe)
    expected = [(5,[(line,2)]),(4,[(line,1)]),(5,[(line,4)]),(4,[(line,3)]),
                (5,[(line,6)]),(4,[(line,5)]),(5,[(line,8)]),(4,[(line,7)]),
                (4,[(line,0)]),(4,[(line,9)]),(9,[(pt,6),(pt,0)]),
                (9,[(line,2),(pt,10)]),(9,[(line,4),(pt,11)]),(14,[(line,0),(line,9)]),
                (14,[(circle,3),(circle,2)]),(14,[(circle,2),(circle,1)]),(14,[(circle,1),(circle,0)])]
    locations = [start + m.start() for m in re.finditer(re.escape(marker), data[start:end])]
    if len(locations) != len(expected):
        return
    for off,(code,pairs) in zip(locations,expected):
        if unpack_from("<I", data, off-4)[0] != code or any(
            unpack_from("<HHii",data,off+len(marker)+12*i) != (*pair,-1,0) for i,pair in enumerate(pairs)
        ):
            return
    return [s.value*1000 for s in ordered]


def annotate(tree, data, names, scalars):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if len(features) != 2:
        return
    profile, pad = features
    if (profile.get("name"), profile.get("type"), pad.get("type"), pad.get("parents")) != (
            "Sketch2", "ProfileFeature", "Extrusion", ["Sketch2"]):
        return
    owners = [n for n in names if n.object_id in (26, 69)]
    if len(owners) != 2 or [r.value for r in owners] != ["Sketch2", pad["name"]]:
        return
    start, end = (r.offset for r in owners)
    owned = data[start:end]
    lists = _record_lists(owned)
    if len(lists) != 1 or (len(lists[0].points), len(lists[0].curves)) != (15, 14):
        return
    row = lists[0]
    points = [_point_coordinates(owned, off) for off in row.points]
    # All original references from these contours are local. Slot 6 is an external
    # sketch-origin reference and is not used by any of the fourteen segments.
    pairs = [(4,10),(0,3),(0,2),(2,1),(3,1),(4,8),(4,7),(7,5),(8,5),(8,11),(9,9),(12,12),(13,13),(14,14)]
    reconstructed = []
    proven_diagnostics = set()
    for i, (off, pair) in enumerate(zip(row.curves, pairs)):
        fields = _curve_fields(owned, off)
        if fields is None or unpack_from("<HH", owned, fields) != pair:
            return
        segment, warning = _emit_curve(owned, off, points)
        expected = "line" if i < 10 else "arc"
        construction = i == 0 or 5 <= i < 10
        if warning or not segment or segment["kind"] != expected or segment["construction"] != construction:
            return
        if expected == "arc" and (not segment["full_circle"]
                or unpack_from("<H", owned, fields+20)[0] != (4,8,5,7)[i-10]):
            return
        segment["index"] = i
        reconstructed.append(segment)
        layout = "framed-line" if expected == "line" else "framed-circle"
        for key, index in zip(("start", "end"), pair):
            proven_diagnostics.add(f"{layout} at {start+off}: {key} point record {index} at {start+row.points[index]} is unread")
    # Distinguish the six actual drivers from the many retired, same-named records.
    live = [s for s in scalars if start < s.offset < end and unpack_from("<H", data, s.offset+37)[0] == 0]
    if [s.object_id for s in live] != [53, 32, 34, 36, 38, 47]:
        return
    dimensions = {d["name"]: d for d in profile.get("dimensions", [])}
    name_map = {n.offset:n.value for n in names}
    if set(dimensions) != {f"D{i}@Sketch2" for i in range(1,7)}:
        return
    for s in live:
        if name_map.get(s.name_offset, "") + "@Sketch2" not in dimensions:
            return
    profile["sketch"]["segments"] = reconstructed
    controls = _constraints(data, end, live, name_map)
    if controls:
        profile["sketch"]["native_camera_board"] = controls
    for s in live:
        d = dimensions[name_map[s.name_offset] + "@Sketch2"]
        d.update(system_value=s.value, driving=True, native_parameter_id=s.object_id)
    tree["errors"][:] = [e for e in tree["errors"] if not (
        e.get("where") == profile["name"] and e.get("error") in proven_diagnostics)]
