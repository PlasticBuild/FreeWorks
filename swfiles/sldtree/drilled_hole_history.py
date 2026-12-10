"""Decode the measured blind, near-side-countersunk two-position Hole Wizard."""

from math import degrees, isclose, radians, tan
from struct import pack, unpack_from

from .center_cut_history import require
from .selected_contour_records import declaration, node_name


# RF offsets for the native 30, native 29.25 and linked native 29.625 mm saves.
# The standalone outputs retain the corresponding native history layout.
_LAYOUTS = {
    136959: (102095, 0, 0),
    136993: (102135, 34, -6),
    137000: (102142, 41, -6),
}
_FEATURES = ("Sketch3", "Sketch4", "3DSketch1", "Drilled-Hole1")
_DIMENSIONS = (
    (123137,16,"Hole Dia.",.012,41,(11,2)),
    (123576,19,"Hole Depth",None,1,(2,5)),
    (124027,22,"Near C'Sink Dia.",.01205,41,(4,11)),
    (124480,25,"Near C'Sink Angle",radians(90),2,(6,3)),
    (124921,28,"Drill Angle",radians(118),2,(10,1)),
)
_DEPTH_OPERANDS = (108798,110278,123576,128363,129758,129782,129968,129992,134142,134190,136788,136800)


def _feature(payload, names, start, prefix, name, object_id):
    at = start+len(prefix)
    require(payload.startswith(prefix+node_name(name),start) and
            any(record.offset == at and record.value == name and record.object_id == object_id for record in names),
            f"Invalid {name} record or feature identity")


def _point_handle(slot):
    return pack("<HHii",0x80ce,slot,-1,0)


def _same_dimension(value, expected):
    return isclose(value,expected,rel_tol=0,abs_tol=1e-15)


def _positions(payload, sketch, spatial, support_shift):
    points = []
    for slot,(row,relation) in enumerate(((259,555),(401,609))):
        count,x,y,role = unpack_from("<H2dI",payload,sketch+row)
        require(count == 30 and role == 1 and x == (-.05,.05)[slot] and y == 0 and
                payload.startswith(pack("<IHIHH",17,2,0,65534,0)+_point_handle(slot),sketch+relation),
                "Missing a fixed placement point in Sketch3")
        points.append((x,y))

    face = sketch+3764+support_shift
    require(unpack_from("<6dB",payload,face) == (0,0,.055,0,0,1,0),
            "Sketch3 is not on the measured lateral XY support plane")
    # The support tracks Boss-Extrude4 (ID 99) through the right wing's
    # two flanks and tip arc (Sketch1 segments 18, 25 and 17).
    for relative,token,segment in ((3516,0x8784,1),(3572,0x8789,18),(3600,0x8789,25),(3628,0x8789,17)):
        kind,reserved,producer,owner,feature,stamp,edge = unpack_from(
            "<4H3I",payload,sketch+relative+support_shift-8
        )
        require((kind,reserved,producer,owner,feature,edge) == (token,0,0x81ad,0x1b0,99,segment) and stamp > 0,
                "Sketch3 lost its original right lateral face selector")

    for (x,y),(row,reference,relation,slot,source_slot) in zip(
        reversed(points),((263,491,1419,0,1),(834,1062,1525,2,0)),strict=True
    ):
        require(unpack_from("<H3dI",payload,spatial+row) == (14,x,y,.055,1) and
                unpack_from("<H3dI",payload,spatial+row+405) == (14,x,y,.055,6),
                "The derived 3D position differs from its Sketch3 point")
        source_id, stamp = unpack_from("<2I",payload,spatial+reference)
        require(source_id == 116 and stamp > 0 and payload.startswith(_point_handle(source_slot),spatial+reference+8) and
                payload.startswith(pack("<IHIHH",9,2,0,65534,0)+_point_handle(slot)+_point_handle(slot+1),
                                   spatial+relation),
                "The derived 3D position lost its Sketch3 coincidence binding")
    return [(x*1000,y*1000,55) for x,y in points]


def _parameters(payload, names, scalars, shift):
    name_map = {item.offset:item.value for item in names}
    records = {(item.offset,item.object_id):item for item in scalars}
    values = []
    for offset,feature,label,nominal,kind,handles in _DIMENSIONS:
        at = offset+shift
        record = records.get((at,feature))
        require(record is not None and name_map.get(record.name_offset) == label and
                unpack_from("<BHI",payload,at+8) == (0,0,feature) and
                unpack_from("<IHH",payload,at+31) == (kind,2,0) and
                unpack_from("<HH",payload,at+45) == (handles[0],0xffff) and
                unpack_from("<HH",payload,at+57) == (handles[1],0xffff),
                f"Missing the driving Hole Wizard profile dimension {label}")
        require(nominal is None or _same_dimension(record.value,nominal),
                f"Unexpected measured Hole Wizard {label}")
        values.append(record.value)
    bore,depth,mouth,countersink_angle,point_angle = values
    require(mouth > bore > 0 and (mouth-bore)/2 < depth < .040-bore/(2*tan(point_angle/2)) and
            all(_same_dimension(unpack_from("<d",payload,offset+shift)[0],depth) for offset in _DEPTH_OPERANDS),
            "The blind Hole Wizard depth operands disagree")

    for offset,value in ((128549,bore),(131455,mouth),(132898,countersink_angle)):
        require(unpack_from("<3Id",payload,offset+shift-12) == (16,1,1,value),
                "The hole and near-side-countersink operands disagree")
    # Persisted ANSI metric size, selected size and finite blind-depth stanza.
    for at,label in ((136594,"ANSI Metric"),(136620,"Drill sizes"),(136646,"Ø12.0")):
        value = label.encode("utf-16-le")
        require(payload.startswith(bytes((255,254,255,len(label)))+value,at+shift-4),
                "Unsupported Hole Wizard standard, family or nominal size")
    near_mode,near_depth,repeat_mode,repeat_depth,far_mode,blind = unpack_from("<I4xdIdII",payload,136780+shift)
    require((near_mode,repeat_mode,far_mode,blind) == (2,2,0,1) and
            _same_dimension(near_depth,depth) and _same_dimension(repeat_depth,depth),
            "The persisted finite Hole Wizard depth mode changed")
    return {"diameter":bore*1000,"depth":depth*1000,"countersink_diameter":mouth*1000,
            "countersink_angle":degrees(countersink_angle),"point_angle":degrees(point_angle)}


def annotate_drilled_hole(nodes, payload, names, scalars):
    require(tuple(item["name"] for item in nodes) == _FEATURES and
            len(payload) in _LAYOUTS and payload.startswith(pack("<IH",117,27)),
            "Unsupported native Hole Wizard history layout")
    sketch,profile,derived,wizard = nodes
    require(all(item.get("type") == "ProfileFeature" for item in (sketch,profile,derived)) and
            wizard.get("type") == "HoleWzd" and wizard.get("kind") == "hole" and
            wizard.get("parents") == ["Sketch4","Cut-Extrude1"] and
            not any(item.get("suppressed") for item in nodes),
            "Expected the measured Hole Wizard and all its native parents")
    start,shift,support_shift = _LAYOUTS[len(payload)]
    hole,spatial,section = 106085+shift,106162+shift,108205+shift
    _feature(payload,names,start,pack("<H",0x80d5),"Sketch3",116)
    _feature(payload,names,hole,declaration("moHoleWzd_c"),"Drilled-Hole1",119)
    _feature(payload,names,spatial,declaration("mo3DProfileFeature_c"),"3DSketch1",118)
    _feature(payload,names,section,pack("<H",0x80d5),"Sketch4",117)
    require(unpack_from("<H",payload,hole+75) == (2,), "The Hole Wizard child count changed")
    points = _positions(payload,start,spatial+24,support_shift)
    parameters = _parameters(payload,names,scalars,shift)
    frame = sketch.get("sketch",{}).get("to_model",{})
    require(frame.get("origin") == [0,0,55] and frame.get("rotation") == [1,0,0,0,1,0,0,0,1],
            "Sketch3 has an unsupported placement")
    sketch["parents"] = ["Boss-Extrude4"]
    sketch["sketch"]["drill_points"] = points
    wizard.update(parents=["Sketch3","Cut-Extrude1"],drill_parameters=parameters)
