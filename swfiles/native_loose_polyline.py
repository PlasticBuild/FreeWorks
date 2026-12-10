# SPDX-License-Identifier: LGPL-2.1-or-later
"""Standalone dimension writeback for the measured SOLIDWORKS 2024 three-line loose sketch."""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import dist, hypot, isfinite
import re
from struct import pack_into, unpack_from
from xml.sax.saxutils import escape

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_loose_principal_planes import source_plane, world, world_bounds
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_patterned_pmi import read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists
from .sldtree.unconsumed_dimensions import point_dimension


_EMPTY = "38f2a8c89e330d8f5dae7e4ff5bbef5996d994c2bfa799b696b93ed36a264f71"
_DISPLAY = "Contents/DisplayLists"
_LINE_STYLE = b"\xff\xfe\xff\x0a" + "CONTINUOUS".encode("utf-16le") + bytes.fromhex("5000000004000000")
_TOL = 2e-13


def _write(out, offset, old, new):
    actual = unpack_from(f"<{len(old)}d", out, offset)
    require(all(abs(a-b) < _TOL for a,b in zip(actual,old)), "Loose sketch geometry disagrees with its display records")
    for i, (a,b) in enumerate(zip(old,new,strict=True)):
        if a != b:
            pack_into("<d", out, offset + 8*i, b)


def _display_bounds(points):
    xs, ys = zip(*points)
    x, y = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
    dx, dy = (max(xs)-min(xs))*.55, (max(ys)-min(ys))*.55
    require(dx>0 and dy>0, "The saved loose sketch must have finite planar extent")
    mid = (x,y,0.)
    tight = (*mid,max(xs),max(ys),0.,min(xs),min(ys),0.,hypot(x-min(xs),y-min(ys)))
    # With no body and no Z extent, SOLIDWORKS makes each side plane square
    # about Z=0, using its own projected extent on the other axis.
    xy = (*mid,x+dx,y+dy,0.,x-dx,y-dy,0.,hypot(dx,dy))
    xz = (x,0.,0.,x+dx,0.,dx,x-dx,0.,-dx,hypot(dx,dx))
    yz = (0.,y,0.,0.,y+dy,dy,0.,y-dy,-dy,hypot(dy,dy))
    views = ((xy,(dx,-dx,dy,-dy),(x-dx,y+dy,0.)),
             (xz,(dx,-dx,dx,-dx),(x-dx,0.,-dx)),
             (yz,(dy,-dy,dy,-dy),(0.,y+dy,dy)))
    return tight,views


def _drivers(history, *, sketch_name="Open guide", axis="x"):
    names = read_names(history)
    owners = {n.value:n for n in names if n.object_id is not None}
    classes = {name:p for p,name in read_classes(history)}
    require(sketch_name in owners and owners[sketch_name].object_id == 26
            and max(n.offset for n in owners.values()) == owners[sketch_name].offset,
            "Expected the original terminal loose sketch")
    start = owners[sketch_name].offset
    drivers = read_scalars(history,names,sw_version=17000)
    if len(drivers) in (2, 3):   # D1 re-added once (27 retired, 28 live) or twice (27, 28 retired, 29 live)
        *retired, driver = sorted(drivers, key=lambda scalar: scalar.offset)
        require(axis == "x" and [s.object_id for s in drivers if s in retired] == list(range(27, 26 + len(drivers)))
                and driver.object_id == 26 + len(drivers)
                and all(unpack_from("<I", history, s.offset + 35)[0] == 0x10002 for s in retired)
                and point_dimension(history, driver, start, len(history)) == ("x", True, (0, 1)),
                "The new D1 must control the original horizontal segment")
    else:
        require(len(drivers) == 1 and drivers[0].object_id == 27,
                "Expected the original loose sketch driving D1")
        driver, = drivers
    require(any(n.offset == driver.name_offset and n.value == "D1" for n in names),
            "Expected the original loose sketch driving D1")
    d = driver.offset
    require(axis in ("x","y") and start < classes.get("sgPntPntHorDist" if axis=="x" else "sgPntPntVertDist",0) < classes.get("moLengthParameter_c",0) < d
            and (classes.get("moDisplayDistanceDim_c"),classes.get("moSkDimHandleValG2_c"))==(d+179,d+763)
            and unpack_from("<II",history,d+31)==(1,2), "Unsupported loose sketch dimension record")
    operands = [unpack_from("<HHII",history,d+i) for i in (43,55)]
    require(operands==[(0x80a7,0,0xffffffff,0),(0x80a7,1,0xffffffff,0)],
            "Loose dimension selection is no longer the first segment endpoints")
    lists = _record_lists(history[start:])
    require(len(lists)==1 and len(lists[0].points)==4 and len(lists[0].curves)==3,
            "Expected a single native three-edge open chain")
    owned = history[start:]
    coords = []
    for pos in lists[0].points:
        field = _record_fields(owned,pos)
        require(field is not None and unpack_from("<H",owned,field)[0]==0x1e,"Unexpected native sketch point")
        coords.append(start+field+2)
    for i,c in enumerate(lists[0].curves):
        at = _curve_fields(owned,c)
        require(at is not None and unpack_from("<HH",owned,at)==(i,i+1), "Sketch line order or topology changed")
    points = tuple(unpack_from("<2d",history,p) for p in coords)
    old = driver.value
    component = 0 if axis=="x" else 1
    require(old>0 and abs(points[1][component]-points[0][component]-old)<_TOL and
            abs(points[1][1-component]-points[0][1-component])<_TOL,"The native horizontal dimension disagrees with the sketch")
    return owners,d,old,coords,points


def _captions(streams, before, after, *, sketch_name="Open guide", object_id=10):
    db = streams[PMI]
    rows = read_hash_rows(db)
    require(len(rows)==1,"Unexpected number of loose sketch PMI rows")
    _, row = rows[0]
    require(db.count(row)==1,"Ambiguous loose sketch PMI row")
    pos = caption_offset(row, ("D1@"+sketch_name).encode("utf-8"), b"<DIM>", object_id=object_id)
    require(abs(unpack_from(">d",row,pos)[0]-before)<_TOL, "Native PMI length does not match D1")
    output = bytearray(db)
    pack_into(">d",output,db.index(row)+pos,after)
    keywords = streams[KEYWORDS]
    label = escape(sketch_name, {'"': '&quot;'}).encode("utf-8")
    pattern = (rb'<Sketch id="26" Name="' + re.escape(label)
               + rb'" Dissectable="true" DissectableRoot="true"><Dimension Name="D1">([.0-9]+)</Dimension></Sketch>')
    matches = list(re.finditer(pattern, keywords))
    unit, places = _length_format(streams[CONFIG], read_classes(streams[CONFIG]))
    tolerance = .5 * 10 ** -places + 1e-9
    require(len(matches) == 1 and abs(float(matches[0][1])-before/unit) <= tolerance,
            "Unexpected loose sketch keyword dimension")
    a,b = matches[0].span(1)
    displayed = (Decimal(str(after))/Decimal(str(unit))).quantize(
        Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return {PMI:bytes(output), KEYWORDS:keywords[:a]+format(displayed, "f").encode("ascii")+keywords[b:]}


def _geometry_caches(streams, history, owners, display, bounds_points, bounds_target, *,
                     source_role="XY_Plane", target_role="XY_Plane", source_views=None):
    def bounds(points,role):
        if role == "XY_Plane":
            return _display_bounds(points)
        return world_bounds([world(role,pt) for pt in points])
    initial,views = bounds(bounds_points,source_role)
    if source_views is not None:
        views = source_views
    final,new_views = bounds(bounds_target,target_role)
    light = bytearray(streams[LIGHTWEIGHT])
    hdr = bytearray(streams[HEADER])
    require(len(light)==1437 and bytes(hdr)==streams["Header2"] and len(hdr)>=160
            and light[:4]==streams["ModelStamps"][4:8], "Loose sketch display and model headers disagree")
    # Both boxes occur in defined visualization headers. The second follows the
    # configuration's native name, which may move on a subsequent save.
    config_name = "Default".encode("utf-16le")+b"\x00\x00\x00\x00"
    second = [m.end() for m in re.finditer(re.escape(config_name),display)
              if display[m.end():m.end()+80]==light[4:84]]
    require(len(second)==1, "Missing loose sketch display configuration bounds")
    for data,pos in ((light,4),(hdr,len(hdr)-160),(display,8),(display,second[0])):
        _write(data,pos,initial,final)
    plane_layouts = (("Front Plane",287,434,481,341,298),
                     ("Top Plane",283,477,524,735,544),
                     ("Right Plane",287,481,528,1133,794))
    for (name,corner,halves,center,lw,draw),v,nv in zip(plane_layouts,views,new_views,strict=True):
        at = owners[name].offset
        _write(history,at+corner,v[2],nv[2])
        _write(history,at+halves,v[1],nv[1])
        _write(history,at+center,v[0][:3],nv[0][:3])
        _write(light,lw,v[0],nv[0])
        _write(light,lw+204,v[1],nv[1])
        _write(display,second[0]+draw,v[1],nv[1])
    return {HISTORY:bytes(history),LIGHTWEIGHT:bytes(light),HEADER:bytes(hdr),"Header2":bytes(hdr),
               _DISPLAY:bytes(display)}


def _geometry_records(streams, *, points_mm, dimension_mm, sketch_name, role="XY_Plane", axis="x"):
    require(sum(k.endswith("-ResolvedFeatures") for k in streams)==1 and
            sha256(streams[PARTITION]).hexdigest()==_EMPTY,
            "Expected the measured zero-body loose sketch partition")
    history = bytearray(streams[HISTORY])
    owners,d,old,coords,points = _drivers(history, sketch_name=sketch_name,axis=axis)
    if role != "XY_Plane":
        relation = unpack_from("<I", history, d + 135)[0]
        require(relation == (5 if axis == "y" else 4),
                "The first line no longer has its original native alignment relation")
    target = tuple(tuple(a/1000 for a in pair) for pair in points_mm)
    value = dimension_mm/1000
    component = 0 if axis=="x" else 1
    require(len(target)==4 and all(len(p)==2 and all(isfinite(v) for v in p) for p in target)
            and isfinite(value) and value>0 and abs(target[1][component]-target[0][component]-value)<_TOL
            and abs(target[1][1-component]-target[0][1-component])<_TOL and all(dist(a,b)>1e-9 for a,b in zip(target,target[1:])),
            "The freehand sketch must keep the driving horizontal first edge and three connected segments")
    for pos,old_pt,new_pt in zip(coords,points,target,strict=True):
        _write(history,pos,old_pt,new_pt)
    # After a second re-add (live ID 29) SOLIDWORKS also caches the value at +1286 and +1302 (zero otherwise).
    second = unpack_from("<2d",history,d+1286)!=(0.,0.)
    for delta in (0,1198,1222,1286,1302) if second else (0,1198,1222):
        _write(history,d+delta,(old,),(value,))
    for i,delta in enumerate((980,1004,1028,1052)):
        _write(history,d+delta,(*points[i//2],0.),(*target[i//2],0.))
    display = bytearray(streams[_DISPLAY])
    display_offsets = [m.end() for m in re.finditer(re.escape(_LINE_STYLE),display)]
    require(len(display_offsets)==3 and display_offsets[1]-display_offsets[0]==107 and
            display_offsets[2]-display_offsets[1]==107, "Unknown source display line roster")
    for i,pos in enumerate(display_offsets):
        for j in (0,1):
            _write(display,pos+24*j,world(role,points[i+j]),world(role,target[i+j]))
    changes = _geometry_caches(streams,history,owners,display,points,target,source_role=role,target_role=role)
    return changes, old


def rewrite_archive(source_bytes, *, points_mm, dimension_mm, sketch_name="Open guide", role="XY_Plane", axis="x"):
    """Retain the zero-solid native archive; apply D1 and the user-solved sketch coordinates."""
    codec,_ = codecs()
    arch = codec["parse_archive"](source_bytes)
    streams = {key:entry.expanded for key,entry in arch.streams.items()}
    if role!="XY_Plane":
        require(role==source_plane(streams[HISTORY]) and axis in ("x","y"), "Changed native sketch datum")
    changes, old = _geometry_records(streams, points_mm=points_mm, dimension_mm=dimension_mm,
                                     sketch_name=sketch_name,role=role,axis=axis)
    # A reattached D1 is driver 28 and owns the replacement semantic row 11.
    history = changes[HISTORY]
    driver_count = len(read_scalars(history, read_names(history), sw_version=17000))
    changes.update(_captions(streams, old, dimension_mm / 1000, sketch_name=sketch_name,
                             object_id=9 + driver_count))
    raw = codec["rewrite_archive"](arch,changes,relocate=True)
    return omit_stale_thumbnails(codec,codec["parse_archive"](raw))

