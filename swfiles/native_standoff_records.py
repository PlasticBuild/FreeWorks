# SPDX-License-Identifier: LGPL-2.1-or-later
"""Source-year blind length edits for the measured Top Plane regular hexagonal standoff."""

from decimal import Decimal, ROUND_HALF_UP
from math import dist, sqrt
import re
from struct import pack_into, unpack_from

from . import native_body_position as native
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_rect_pad_2018 import read_hash_rows
from .native_standoff_geometry import rewrite_length
from .sldtree.archive import read_classes, read_names, read_scalars

require = native.require


def restored_pad_direction(root):
    """Normalize the two measured unit-Y rounding results from the stock Top Plane."""
    field = root.find(".//Property[@name='Direction'][@type='App::PropertyVector']/PropertyVector")
    require(field is not None, "Missing native standoff Pad direction")
    coords = tuple(float(field.attrib[key]) for key in ("valueX", "valueY", "valueZ"))
    require(coords in ((0.,1.,2e-16),(0.,1.0000000000000002,0.),(0.,1.,0.)),
            "The original standoff Pad direction changed")
    for key, part in zip(("valueX", "valueY", "valueZ"), ("0","1","0")):
        field.set(key, part)


def restored_polygon(root):
    """Verify each solved endpoint against its original named across-flats driver."""
    lines = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry/LineSegment")
    driver = root.find(".//Property[@name='Constraints']/ConstraintList/Constrain[@Name='D2']")
    require(len(lines)==6 and driver is not None and driver.get("IsDriving")=="1",
            "The original standoff across-flats driver is missing")
    flats = float(driver.attrib["Value"])
    radius = flats/sqrt(3)
    vertices = ((-radius/2,-flats/2),(radius/2,-flats/2),(radius,0.),
                (radius/2,flats/2),(-radius/2,flats/2),(-radius,0.))
    # Native and Sketcher round individual joined endpoints differently. Keep
    # the two source drivers, the full constraint graph and geometry IDs in
    # the signature. Each ordered corner must match the analytic regular hexagon.
    for i,line in enumerate(lines):
        for endpoint,point in (("Start",vertices[i]),("End",vertices[(i+1)%6])):
            for axis,expected in zip("XY",point):
                key = endpoint+axis
                require(abs(float(line.attrib[key])-expected) <= max(1e-14,3e-15*flats),
                        "The original standoff polygon vertex moved")
                line.set(key, repr(expected))


def _scalar(out, at, before, after):
    value, = unpack_from("<d", out, at)
    require(native.near(value, before), "Standoff dimension or display cache differs from its owner")
    pack_into("<d", out, at, after)


def _history(data, before, after, version, *, sketch_name="Sketch1", sketch_id=23, pad_id=35, driver_id=30):
    names = read_names(data)
    owners = {n.value:n for n in names if n.object_id is not None}
    classes = {name:off for off,name in read_classes(data)}
    require(owners[sketch_name].object_id == sketch_id and owners["Boss-Extrude1"].object_id == pad_id
            and classes["moExtrusion_c"] < owners["Boss-Extrude1"].offset, "Unexpected sketch or Pad feature IDs")
    values = [s for s in read_scalars(data,names,sw_version=version) if s.offset > owners["Boss-Extrude1"].offset]
    require(len(values) == 1 and values[0].object_id == driver_id and
            classes["ParallelPlaneDistanceDim_c"] < values[0].offset < classes["moFromEndSpec_c"],
            "Wrong standoff Pad depth driver")
    pos = values[0].offset
    out = bytearray(data)
    for delta in (0, 61, 323, 347, 485, 509):
        _scalar(out,pos + delta + (2 if delta and version in (11000,17000) else 0),before,after)

    for plane,legacy,modern in (("Front Plane",(283,434,442,473),(295,450,458,489)),
                                ("Right Plane",(283,481,489,520),(295,497,505,536))):
        start = owners[plane].offset
        h,e,l,c = legacy if version == 9000 else modern
        if version == 11000:
            e,l,c = e-4,l-4,c-4
        for offset,ratio in ((h,1.05),(e,.55),(l,-.55),(c,.5)):
            _scalar(out,start+offset,before*ratio,after*ratio)
    return bytes(out)


def _model_box(data, sketch, old, new):
    box = unpack_from("<10d",data,4)
    points = [(p["start"][0]/1000,-p["start"][1]/1000) for p in sketch["segments"][:6]]
    highs = (max(x for x,_ in points),old,max(z for _,z in points))
    lows = (min(x for x,_ in points),0.,min(z for _,z in points))
    mid = [(h+l)/2 for h,l in zip(highs,lows)]
    require(all(native.near(a,b) for a,b in zip(box,(*mid,*highs,*lows,dist(mid,highs)))),
            "Native standoff extents differ from the original sketch")
    updated = list(box)
    updated[1],updated[4] = new/2,new
    updated[9] = dist(updated[:3],updated[3:6])
    return box,updated


def _lightweight(data, before, after, old, new):
    out = bytearray(native.write_bounds(data,[4],before,after))
    bases = [pos for pos,name in read_classes(data) if name == "moLWPlaneNodeData_c"]
    require(len(bases)==1,"Unexpected standoff lightweight plane directory")
    for rel in (139,931):
        pos = bases[0] + rel
        box = list(unpack_from("<10d",data,pos))
        half, revised = old*.55, new*.55
        require(native.near(box[9],dist(box[:3],box[3:6])), "Invalid standoff plane radius")
        for i,fr,to in ((1,old/2,new/2),(4,old/2+half,new/2+revised),(7,old/2-half,new/2-revised)):
            _scalar(out,pos+8*i,fr,to)
        newbox = unpack_from("<9d",out,pos)
        _scalar(out,pos+72,box[9],dist(newbox[:3],newbox[3:6]))
        _scalar(out,pos+220,half,revised)
        _scalar(out,pos+228,-half,-revised)
    return bytes(out)


def _keywords(data,config,classes,old,new, *, pad_id=35):
    pattern = (f'<Extrusion id="{pad_id}" Name="Boss-Extrude1" Type="Boss-Extrude">'.encode()
               + rb'<Dimension Name="D1">([0-9.]+)</Dimension></Extrusion>')
    matches = list(re.finditer(pattern,data))
    unit,places = _length_format(config,classes)
    quantum = Decimal(1).scaleb(-places)
    require(len(matches)==1 and abs(float(matches[0][1]) - old/unit) <= float(quantum)/2 + 1e-12,
            "Standoff extrusion keyword disagrees with its driving dimension")
    start,end = matches[0].span(1)
    value = Decimal(str(new/unit)).quantize(quantum,rounding=ROUND_HALF_UP)
    return data[:start] + format(value.normalize(),"f").encode("ascii") + data[end:]


def changes(streams, plane, old, new, sketch, version):
    require(plane == "Top Plane" and version in (9000,17000) and sketch.get("native_hex_pattern")
            and sum(k.endswith("-ResolvedFeatures") for k in streams)==1 and (PMI in streams)==(version==17000),
            "Expected a single native 2016/2024 hexagonal standoff")
    light = streams[native.LIGHTWEIGHT]
    before,after = _model_box(light,sketch,old,new)
    config = streams[native.CONFIG]
    classes = read_classes(config)
    positions = [p+52 for p,n in classes if n=="moTransRefPlaneData_c"]
    require(len(positions)==1, "Unknown standoff configuration envelope")
    if version == 9000:
        # The old model configuration also stores the full pre-node-directory box.
        node_names = [p for p,n in classes if n=="moNodeName_c"]
        require(len(node_names)==1,"Unknown legacy standoff configuration directory")
        positions.append(node_names[0]-88)
    header = streams["Header2"]
    for position in positions:
        config = native.write_bounds(config,[position],before,after)
    out = {
        native.HISTORY: _history(streams[native.HISTORY],old,new,version),
        native.PARTITION: rewrite_length(streams[native.PARTITION],sketch,old*1000,new*1000),
        native.LIGHTWEIGHT: _lightweight(light,before,after,old,new),
        native.CONFIG: config,
        "Header2": native.write_bounds(header,[len(header)-(160 if version==17000 else 80)],before,after),
        native.KEYWORDS: _keywords(streams[native.KEYWORDS],config,classes,old,new),
    }
    if version == 17000:
        require(header == streams[native.HEADER], "Conflicting standoff headers")
        out[native.HEADER] = out["Header2"]
        pmi = streams[PMI]
        row, = [r for _,r in read_hash_rows(pmi) if b"D1@Boss-Extrude1" in r]
        require(pmi.count(row)==1,"Ambiguous native standoff depth annotation")
        off = caption_offset(row,b"D1@Boss-Extrude1",b"<DIM>",dimension_type=1,object_id=16,
                             reference_owner=b"<objID=16>")
        require(native.near(unpack_from(">d",row,off)[0],old), "Wrong standoff PMI depth")
        updated = bytearray(pmi)
        pack_into(">d",updated,pmi.index(row)+off,new)
        out[PMI] = bytes(updated)
    return out
