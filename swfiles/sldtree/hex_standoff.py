# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode the measured original six-member circular sketch pattern and its two driving dimensions."""
from math import dist, hypot, isclose, sqrt
import re
from struct import pack, unpack_from

from .legacy_markers import _curve_fields, _emit_curve, _external_record, _point_coordinates, _record_lists


def annotate(tree, data, names, scalars, version):
    items = [f for f in tree["features"] if f.get("kind") != "plane"]
    if len(items) != 2 or version not in (9000, 17000):
        return
    profile, pad = items
    if (profile["type"], pad["type"], profile["parents"], pad["parents"]) != (
            "ProfileFeature", "Extrusion", ["Top Plane"], [profile["name"]]):
        return
    owners = [n for n in names if n.object_id in (23,35)]
    if [n.value for n in owners] != [profile["name"],pad["name"]]:
        return
    start,end = (o.offset for o in owners)
    owned = data[start:end]
    groups = _record_lists(owned)
    if len(groups) != 1 or (len(groups[0].points),len(groups[0].curves)) != (11,9):
        return
    group = groups[0]
    pts = [_point_coordinates(owned, off) for off in group.points]
    if (pts[0] != (0.,0.,0.) or not _external_record(owned, group.points[2])
            or owned[group.points[2]:group.points[3]].count("Point1@Origin".encode("utf-16le")) != 1):
        return
    expected = [(4,5),(5,6),(6,7),(7,8),(8,9),(9,4),(1,1),(10,10)]
    segments = []
    resolved = set()
    for i,(off,pair) in enumerate(zip(group.curves[1:],expected)):
        at = _curve_fields(owned,off)
        if at is None or unpack_from("<HH",owned,at) != pair:
            return
        seg,err = _emit_curve(owned,off,pts)
        if (not seg or err or seg["kind"] != ("line" if i < 6 else "arc")
                or seg["construction"] != (i == 7) or i >= 6 and (
                    not seg["full_circle"] or unpack_from("<H",owned,at+20)[0] != 0)):
            return
        seg["index"] = i
        segments.append(seg)
        kind = "framed-line" if i < 6 else "framed-circle"
        for role, idx in zip(("start","end"), pair):
            resolved.add(f"{kind} at {start+off}: {role} point record {idx} at {start+group.points[idx]} is unread")
    scalars = [s for s in scalars if start < s.offset < end]
    state = 35 if version == 9000 else 37
    live = [s for s in scalars if unpack_from("<H",data,s.offset+state)[0] == 0]
    if [s.object_id for s in live] != [27,38]:
        return
    radial,flats = live
    if (not isclose(radial.value*1000,2*segments[6]["radius"],abs_tol=1e-9)
            or not isclose(flats.value*1000,2*segments[7]["radius"],abs_tol=1e-9)):
        return
    # In these documents each handle subtype has its own ID namespace.
    # D1 belongs to circle 0 (hole) and D2 to opposite line handles 4 and 1.
    step = 43
    arc_kind, arc = unpack_from("<HH",data,radial.offset+step)
    line_kind, upper = unpack_from("<HH",data,flats.offset+step)
    other_kind, lower = unpack_from("<HH",data,flats.offset+step+12)
    if arc != 0 or line_kind != other_kind or (upper, lower) != (4,1):
        return
    point_dimensions = [s for s in scalars if s.object_id == 36]
    if len(point_dimensions) != 1:
        return
    point_kind, = unpack_from("<H",data,point_dimensions[0].offset+step)
    start_rel = flats.offset-start+step+24
    end_rel = owned.find(b"moDisplayRadialDim_c",start_rel)
    if end_rel < 0:
        return
    marker = pack("<III" if version == 9000 else "<IHI",2,0,0xfffe)
    # Only inspect the non-dimensional constraints following the last sketch dimension.
    rows = {}
    for m in re.finditer(re.escape(marker), owned[start_rel:end_rel]):
        p = start_rel + m.start()
        code, = unpack_from("<I",owned,p-4)
        count = 1 if code==4 else 2
        operands = []
        for n in range(count):
            kind, index, terminal, zero = unpack_from("<HHii",owned,p+len(marker)+12*n)
            if terminal != -1 or zero != 0:
                return
            operands.append((kind,index))
        rows.setdefault(code,[]).append(tuple(operands))
    links = [(6,1),(1,2),(2,3),(3,4),(4,5),(5,6)]
    if (rows != {4:[((line_kind,1),)],9:[((point_kind,2),(point_kind,0))],
                 6:[((line_kind,1),(arc_kind,1))],
                 57:[((line_kind,a),(line_kind,b)) for a,b in links]}):
        return
    # Confirm both radial spacing and equal chord length of the pattern before projecting it to Sketcher.
    apothem = segments[7]["radius"]
    circum = 2*apothem/sqrt(3)
    if not all(abs(hypot(*p[:2])-circum)<1e-8 and abs(dist(p,pts[4+(i+1)%6])-circum)<1e-8
               for i,p in enumerate(pts[4:10])):
        return
    dims = profile.get("dimensions", [])
    names_by_position = {n.offset:n.value for n in names}
    by_name = {q["name"]: q for q in dims}
    driver_names = [names_by_position.get(d.name_offset, "") + "@" + profile["name"] for d in live]
    if len(dims) != 2 or set(by_name) != set(driver_names):
        return
    sk = profile["sketch"]
    sk["segments"] = segments
    sk["native_hex_pattern"] = (radial.value*1000,flats.value*1000)
    tree["errors"][:] = [e for e in tree["errors"] if not (
        e.get("where")==profile["name"] and e.get("error") in resolved)]
    for label,source in zip(driver_names,live):
        by_name[label].update(system_value=source.value,driving=True,native_parameter_id=source.object_id)
