"""Decode the native face sketch and Up To Next cut of the measured tutorial part."""

from math import hypot, isclose, isfinite
from struct import pack, unpack_from

from .selected_contour_records import EDGE_NAMESPACE, declaration, node_name


_LAYOUTS = {
    101959:(93974,98146,98857,100075),
    101944:(93958,98131,98842,100060),
    101897:(93910,98084,98795,100013),
}
_DRILLED_LAYOUTS = {
    136959:(94112,98286,98997,100215),
    136993:(94154,98326,99037,100255),
    137000:(94160,98333,99044,100262),
}
_FROM_SKETCH_BODY = bytes.fromhex("0000000000000000000000009ebbe442c0915f00a01c172300000000000000000100000000000000")


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _measure_diameter(payload, start, names, scalars, aliases):
    at = start+711
    records = [item for item in scalars if item.offset == at and item.object_id == 109]
    require(len(records) == 1,"Expected the driving Sketch2 diameter ID109")
    record = records[0]
    diameter = record.value
    require(isfinite(diameter) and 0 < diameter < .055 and record.name_offset == start+649 and
            any(item.offset == record.name_offset and item.value == "CenterCutDiameter" for item in names),
            "The circle diameter parameter is not bound to Sketch2")
    require(all(unpack_from("<d",payload,start+offset) == (diameter,) for offset in (711,1649,1907)),
            "Inconsistent copies of the center cut diameter")
    x,y = unpack_from("<2d",payload,start+403)
    require(isclose(hypot(x,y),diameter/2,rel_tol=0,abs_tol=1e-15),"Sketch2 rim point does not match its radius")
    require(unpack_from("<II",payload,start+497) == (2,1) and
            unpack_from("<HHIdiH",payload,start+569) == (1,1,1,-1.0,1,0) and
            unpack_from("<HHii",payload,at+43) == (0x80df+aliases,0,-1,0) and
            unpack_from("<IHIHHHHii",payload,start+850) == (17,2,0,65534,0,0x80c6+aliases,0,-1,0),
            "Sketch2's driving circle or fixed-origin constraint is missing")
    return diameter*1000


def _support(payload, face, aliases):
    require(payload.startswith(declaration("moFaceRefPlnData_c"),face) and
            unpack_from("<6dB",payload,face+24) == (0,0,.065,0,0,1,0) and
            payload.startswith(declaration("moCompFace_c"),face+169),
            "The Sketch2 support is not the measured upper planar face")
    at = face+273
    require(unpack_from("<H4I",payload,at) == (0x869a+aliases,1,0,3,512) and
            payload.startswith(EDGE_NAMESPACE,at+22),"Invalid Sketch2 face selector namespace")
    common = (0,0x81a5+aliases,0x1a8+aliases,92)
    for offset, alias, segment in ((40,0x877c,1),(68,0x8781,16)):
        kind, reserved, producer, owner, feature, stamp, identity = unpack_from("<4H3I",payload,at+offset)
        require(kind == alias+aliases and (reserved,producer,owner,feature) == common and stamp > 0 and identity == segment,
                "Sketch2's planar face no longer points to native Boss-Extrude3 and its centered circle")


def read_center_cut(payload, names, scalars, *, drill=False):
    """Verify both feature IDs, top face, driving diameter and actual Up To Next mode."""
    layouts, header, aliases = (_DRILLED_LAYOUTS,(117,27),8) if drill else (_LAYOUTS,(115,25),0)
    require(len(payload) in layouts and payload.startswith(pack("<IH",*header)),"Unsupported center-cut layout")
    sketch, face, cut, end = layouts[len(payload)]
    require(payload.startswith(pack("<H",0x80cd+aliases)+node_name("Sketch2"),sketch) and
            payload.startswith(pack("<H",0x86c5+aliases)+node_name("Cut-Extrude1"),cut) and
            any(item.offset == sketch+2 and item.object_id == 108 and item.value == "Sketch2" for item in names) and
            any(item.offset == cut+2 and item.object_id == 115 and item.value == "Cut-Extrude1" for item in names),
            "Invalid native Sketch2 or Cut-Extrude1 feature identity")
    require(unpack_from("<IHHH",payload,cut+52) == (0,0,1,3206+aliases),
            "Cut-Extrude1 lost its captured Sketch2 reference")
    diameter = _measure_diameter(payload,sketch,names,scalars,aliases)
    _support(payload,face,aliases)
    end_spec = pack("<HHI10xIIH",0x86b9+aliases,0,1,11,0,0x816e+aliases)
    from_sketch = pack("<H",0x86c3+aliases) + _FROM_SKETCH_BODY
    starts_from_sketch = (payload.startswith(from_sketch[:-4],cut+3060) if drill else payload.endswith(from_sketch))
    require(payload.startswith(end_spec,end) and starts_from_sketch,
            "The native cut does not have the measured Up To Next end condition")
    height = [item for item in scalars if item.offset == end+733 and item.object_id == 110]
    require(len(height) == 1 and height[0].value == .065,"Unexpected dependent cut height")
    return diameter


def annotate_center_cut(sketch,cut,diameter):
    require(sketch.get("type") == "ProfileFeature" and cut.get("type") == "Cut" and cut.get("kind") == "extrude" and
            not (sketch.get("suppressed") or cut.get("suppressed") or cut.get("both_directions") or cut.get("draft")),
            "Unsupported native face sketch or cut feature type")
    sketch_data = sketch.get("sketch") or {}
    curves = sketch_data.get("segments",())
    frame = sketch_data.get("to_model",{})
    require(len(curves) == 1 and frame.get("origin") == [0.0,0.0,65.0] and
            frame.get("rotation") == [1.0,0.0,0.0,0.0,1.0,0.0,0.0,0.0,1.0],
            "The measured Sketch2 has one profile circle on the 65 mm face")
    circle = curves[0]
    require(circle.get("full_circle") and not circle.get("construction") and circle.get("center") == [0.0,0.0,0.0] and
            isclose(circle["radius"],diameter/2,rel_tol=0,abs_tol=1e-9),
            "The Sketch2 geometry disagrees with its driving diameter")
    sketch["parents"] = ["Boss-Extrude3"]
    sketch_data["center_cut_diameter"] = diameter
    cut.update(parents=["Sketch2","Boss-Extrude5"],end="up_to_next",center_cut_up_to_next=True)
